<script setup>
import { ensureMiniIndex, getMiniNameMap, miniIndexVersion } from "@/core/profileMini";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { collect, showCitation } from "@/core/knowledge";
import ChatTimeline from "@/components/ChatTimeline.vue";
import FeaturedHistoryModal from "@/components/FeaturedHistoryModal.vue";
import ReadingOutline from "@/components/ReadingOutline.vue";
import { api } from "@/core/api";
import { renderDigestCards, renderMarkdown } from "@/core/markdown";
import { compareStore, isComparePinned, togglePinCompareItem } from "@/core/reading";
import { useArticleReading } from "@/core/useArticleReading";
import {
  getModeLabel,
  openExistingQaDrawer,
  openQuoteAskDrawer,
  openSynthesisBuilder,
  showToast,
  startPullTask,
  store,
} from "@/core/store";
import { formatShortTime, formatTime } from "@/core/time";
import { copyToClipboard } from "@/core/utils";

const filterGroup = ref("");
const filterMode = ref("");
const filterKeyword = ref("");
const stripCollapsed = ref(false);
const fontLarge = ref(false);

const archives = ref([]);
const currentArchive = ref(null);
const readerMode = ref("summary"); // "summary" | "source"
const sourceLoading = ref(false);
const sourceData = ref(null);
const sourceIncludeAll = ref(false);

// 本篇归档关联的历史提问列表
const linkedQaSessions = ref([]);
const qaListExpanded = ref(true);

// 划词引用浮窗状态
const articleEl = ref(null);
const selectionPop = ref({
  visible: false,
  x: 0,
  y: 0,
  text: "",
  sectionTitle: "",
});

const groups = computed(() => store.dashboard?.groups || []);
watch(() => currentArchive.value?.group_id, (gid) => { if (gid) ensureMiniIndex(gid); }, { immediate: true });
watch(
  currentArchive,
  (rec) => {
    store.activeArchiveContext = rec
      ? {
          id: rec.id,
          group_id: rec.group_id,
          group_name: rec.group_name,
          start_ts: rec.start_ts,
          end_ts: rec.end_ts,
        }
      : null;
  },
  { immediate: true }
);
const archiveGroup = computed(() => groups.value.find((g) => g.group_id === currentArchive.value?.group_id));
const historySender = ref("");
const onebotConnected = computed(() => Boolean(store.dashboard?.onebot?.connected));
const tocForOutline = computed(() => renderedDigest.value.toc || []);
const {
  inPageFilter,
  allCollapsed,
  activeOutlineId,
  prevScrollY,
  resetReadingState,
  scrollToAnchor,
  jumpBack,
  toggleAllCollapse,
} = useArticleReading(articleEl, tocForOutline);

const profileNameMap = computed(() => {
  void miniIndexVersion.value;
  const gid = currentArchive.value?.group_id;
  return gid ? getMiniNameMap(gid) : null;
});

const renderedDigest = computed(() =>
  renderDigestCards(currentArchive.value?.content || "", currentArchive.value?.citations || [], [], {
    filterKeyword: inPageFilter.value,
    profileNameMap: profileNameMap.value,
  })
);

const pinnedAnchorIds = computed(() => {
  const sid = currentArchive.value?.id;
  if (!sid) return [];
  const prefix = `archive:${sid}:`;
  return compareStore.items
    .filter((x) => x.key.startsWith(prefix))
    .map((x) => x.key.slice(prefix.length));
});

const wholeArchivePinned = computed(() => {
  const sid = currentArchive.value?.id;
  return Boolean(sid && isComparePinned(`archive:${sid}:full`));
});
let openRequest = 0;
let sourceRequest = 0;

function makeArchiveContentClickHandler(rec) {
  return (ev) => {
    const cite = ev.target?.closest?.("[data-citation]");
    if (!cite || !rec) return;
    const refItem = rec.citations?.find((c) => c.id === Number(cite.dataset.citation));
    if (refItem) showCitation(rec, refItem);
  };
}

function pinDigestItem(itemId) {
  const rec = currentArchive.value;
  if (!rec) return;
  const item = renderedDigest.value.items?.[itemId];
  if (!item) return;
  togglePinCompareItem({
    key: `archive:${rec.id}:${itemId}`,
    kind: item.kind,
    badge: item.badge || "条目",
    title: item.title,
    meta: `${rec.group_name} · ${rec.summary_date}`,
    html: item.html,
    plainText: item.plainText,
    sourceAction: { type: "archive", id: rec.id, anchorId: itemId },
    onContentClick: makeArchiveContentClickHandler(rec),
  });
}

function pinWholeArchive() {
  const rec = currentArchive.value;
  if (!rec) return;
  const byQuote = new Map(
    (rec.citations || []).map((c) => [c.anchor.replace(/^>\s*/, "").replace(/\t/g, "  ").trim(), c])
  );
  togglePinCompareItem({
    key: `archive:${rec.id}:full`,
    kind: "summary",
    badge: "整篇日报",
    title: `${rec.group_name} · ${rec.summary_date}`,
    meta: `${getModeLabel(rec.range_mode || "incremental")} · ${rec.message_count} 条消息`,
    html: renderMarkdown(rec.content || "", byQuote),
    plainText: rec.content || "",
    sourceAction: { type: "archive", id: rec.id },
    onContentClick: makeArchiveContentClickHandler(rec),
  });
}

function saveSummary(excerpt = "") {
  const rec = currentArchive.value;
  if (!rec) return;
  if (excerpt.length > 50000) {
    showToast("选中的内容超过 5 万字，请缩小范围或收藏整篇", "info");
    return;
  }
  const title = excerpt ? excerpt.split("\n")[0] : rec.group_name + " · " + rec.summary_date;
  collect("summary", rec.id, title, excerpt || rec.content, { excerpt, summary_revision: rec.revision });
  hideSelectionPop();
  window.getSelection()?.removeAllRanges?.();
}

async function loadArchives(selectId = null) {
  try {
    const qs = new URLSearchParams();
    if (filterGroup.value) qs.set("group_id", filterGroup.value);
    if (filterMode.value) qs.set("range_mode", filterMode.value);
    if (filterKeyword.value.trim()) qs.set("keyword", filterKeyword.value.trim());
    const data = await api(`/api/archives?${qs.toString()}`);
    archives.value = data.items || [];

    if (selectId) {
      await openArchive(selectId);
    } else if (
      (!currentArchive.value || !archives.value.some((x) => x.id === currentArchive.value.id)) &&
      archives.value.length
    ) {
      await openArchive(archives.value[0].id);
    }
  } catch (err) {
    showToast(`加载归档列表失败: ${err.message}`, "error");
  }
}

async function loadLinkedQaSessions(summaryId) {
  if (!summaryId) {
    linkedQaSessions.value = [];
    return;
  }
  try {
    const res = await api(`/api/qa/sessions?summary_id=${summaryId}&limit=50`);
    if (currentArchive.value?.id !== summaryId) return;
    linkedQaSessions.value = res.items || [];
    // 同步左侧归档卡片上的追问计数
    const hit = archives.value.find((a) => a.id === summaryId);
    if (hit) hit.qa_count = linkedQaSessions.value.length;
  } catch (_) {
    if (currentArchive.value?.id === summaryId) linkedQaSessions.value = [];
  }
}

async function openArchive(id) {
  const request = ++openRequest;
  try {
    hideSelectionPop();
    const rec = await api(`/api/archives/${id}`);
    if (request !== openRequest) return;
    sourceRequest++;
    linkedQaSessions.value = [];
    hideSelectionPop();
    resetReadingState();
    currentArchive.value = rec;
    sourceData.value = null;
    sourceIncludeAll.value = false;
    readerMode.value = "summary";
    await loadLinkedQaSessions(rec.id);
  } catch (err) {
    if (request !== openRequest) return;
    showToast(`打开归档失败: ${err.message}`, "error");
  }
}

async function switchReaderMode(mode) {
  hideSelectionPop();
  readerMode.value = mode;
  if (mode === "source") {
    await ensureSourceLoaded(false);
  }
}

async function ensureSourceLoaded(forceReload = false) {
  if (!currentArchive.value) return;
  if (!forceReload && sourceData.value && sourceData.value.summary_id === currentArchive.value.id) {
    return;
  }
  const request = ++sourceRequest;
  sourceLoading.value = true;
  try {
    const data = await api(
      `/api/archives/${currentArchive.value.id}/messages?include_all=${sourceIncludeAll.value ? "true" : "false"}`
    );
    if (request !== sourceRequest) return;
    sourceData.value = data;
    sourceIncludeAll.value = Boolean(data.include_all);
  } catch (err) {
    if (request !== sourceRequest) return;
    showToast(`加载原文失败: ${err.message}`, "error");
  } finally {
    if (request === sourceRequest) sourceLoading.value = false;
  }
}

function onSourceIncludeAllChange(val) {
  sourceIncludeAll.value = val;
  ensureSourceLoaded(true);
}

async function onPullGapFromArchive(gf) {
  const minutes = Math.max(1, Math.round((gf.gapEndTs - gf.gapStartTs) / 60));
  showToast(`开始回填约 ${minutes} 分钟断层（温和节流分页，最多 10000 条）...`, "info");
  await startPullTask(
    "/api/onebot/pull-history",
    {
      group_id: gf.groupId,
      anchor_message_id: gf.anchorMsgId || null,
      target_start_ts: gf.gapStartTs,
      target_end_ts: gf.gapEndTs,
      stop_on_overlap: false,
      async_mode: true,
    },
    {
      onDone: async () => {
        if (currentArchive.value) await ensureSourceLoaded(true);
      },
    }
  );
}

// ---------- 划词引用浮窗 & 一键追问 ----------

function hideSelectionPop() {
  selectionPop.value.visible = false;
}

function detectSectionFromNode(node) {
  let el = node?.nodeType === 1 ? node : node?.parentElement;
  while (el && el !== articleEl.value) {
    if (el.dataset?.topicTitle) return el.dataset.topicTitle;
    if (el.dataset?.sectionTitle) return el.dataset.sectionTitle;
    el = el.parentElement;
  }
  return "";
}

function onArticleMouseUp() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !articleEl.value) {
    hideSelectionPop();
    return;
  }
  if (!articleEl.value.contains(sel.focusNode) || !articleEl.value.contains(sel.anchorNode)) {
    hideSelectionPop();
    return;
  }
  const fragment = sel.getRangeAt(0).cloneContents();
  fragment.querySelectorAll("button,.kb-unverified").forEach(el => el.remove());
  fragment.querySelectorAll("p,li,h1,h2,h3,h4,br,tr").forEach(el => el.after("\n"));
  const text = fragment.textContent.replace(/\n{3,}/g, "\n\n").trim();
  if (text.length < 2) {
    hideSelectionPop();
    return;
  }
  const anchorNode = sel.anchorNode;
  if (!anchorNode || !articleEl.value.contains(anchorNode)) {
    hideSelectionPop();
    return;
  }
  const rect = sel.getRangeAt(0).getBoundingClientRect();
  if (!rect || (rect.width === 0 && rect.height === 0)) {
    hideSelectionPop();
    return;
  }
  const pad = Math.min(175, window.innerWidth / 2);
  const cx = Math.min(window.innerWidth - pad, Math.max(pad, rect.left + rect.width / 2));
  const cy = Math.max(60, rect.top - 10);
  selectionPop.value = {
    visible: true,
    x: cx,
    y: cy,
    text,
    sectionTitle: detectSectionFromNode(anchorNode),
  };
}

function openQuoteDrawerWith(quotedText, quoteSection = "", initialQuestion = "") {
  if (!currentArchive.value) return;
  hideSelectionPop();
  window.getSelection()?.removeAllRanges?.();
  openQuoteAskDrawer({
    summaryId: currentArchive.value.id,
    summaryTitle: `${currentArchive.value.group_name} · ${currentArchive.value.summary_date}`,
    groupIds: [currentArchive.value.group_id],
    quotedText: quotedText.length > 4000 ? quotedText.slice(0, 4000) + "…（仅引用前 4000 字）" : quotedText,
    quoteSection,
    sourceType: "summary_quote",
    contextMode: "hybrid",
    initialQuestion,
  });
}

function onArticleClick(e) {
  const pinBtn = e.target?.closest?.("[data-pin-item]");
  if (pinBtn) {
    e.preventDefault();
    e.stopPropagation();
    pinDigestItem(pinBtn.dataset.pinItem);
    return;
  }
  const cite = e.target?.closest?.("[data-citation]");
  if (cite) {
    const rec = currentArchive.value;
    const ref = rec.citations?.find(c => c.id === Number(cite.dataset.citation));
    if (ref) showCitation(rec, ref);
    return;
  }
  const btn = e.target?.closest?.("[data-quick-ask]");
  if (!btn) return;
  e.preventDefault();
  e.stopPropagation();

  const kind = btn.dataset.quickAsk;
  if (kind === "question") {
    const li = btn.closest("li");
    const qText = (li?.querySelector(".question-item-text")?.textContent || "").trim();
    const secTitle = detectSectionFromNode(li) || "❓ 待跟进的好问题";
    if (qText) {
      openQuoteDrawerWith(qText, secTitle, `请深入分析并解答这个问题：${qText}`);
    }
  } else if (kind === "topic") {
    const card = btn.closest(".topic-card");
    const topicTitle = card?.dataset?.topicTitle || "";
    const bodyText = (card?.querySelector(".digest-body")?.textContent || "").trim().slice(0, 600);
    const quote = topicTitle ? `【${topicTitle}】\n${bodyText}` : bodyText;
    openQuoteDrawerWith(quote, topicTitle || "核心干货与深度讨论", "");
  }
}

async function onCopySelectedText() {
  const ok = await copyToClipboard(selectionPop.value.text);
  hideSelectionPop();
  showToast(ok ? "已复制选中内容" : "复制失败", ok ? "success" : "error");
}

async function onCopyMd() {
  if (!currentArchive.value) return;
  const ok = await copyToClipboard(currentArchive.value.content);
  showToast(ok ? "已复制到剪贴板" : "复制失败，请手动选中复制", ok ? "success" : "error");
}

async function onDeleteArchive() {
  if (!currentArchive.value) return;
  if (!confirm(`确定删除「${currentArchive.value.group_name} · ${currentArchive.value.summary_date}」这份归档吗？`)) {
    return;
  }
  try {
    await api(`/api/archives/${currentArchive.value.id}`, { method: "DELETE" });
    currentArchive.value = null;
    sourceData.value = null;
    linkedQaSessions.value = [];
    showToast("归档已删除", "success");
    await loadArchives();
  } catch (err) {
    showToast(`删除失败: ${err.message}`, "error");
  }
}

function onGlobalMouseDown(e) {
  if (selectionPop.value.visible && !e.target?.closest?.(".selection-quote-popover")) {
    hideSelectionPop();
  }
}

watch(
  () => store.pendingOpenArchiveId,
  async (sid) => {
    if (sid) {
      store.pendingOpenArchiveId = null;
      await loadArchives(sid);
    }
  }
);

watch(
  () => store.qaChangeVersion,
  () => {
    if (currentArchive.value) {
      loadLinkedQaSessions(currentArchive.value.id);
    }
  }
);

onMounted(async () => {
  document.addEventListener("mousedown", onGlobalMouseDown);
  const pendingId = store.pendingOpenArchiveId;
  store.pendingOpenArchiveId = null;
  await loadArchives(pendingId);
});

onBeforeUnmount(() => {
  document.removeEventListener("mousedown", onGlobalMouseDown);
  store.activeArchiveContext = null;
});
</script>

<template>
  <section class="tab-panel active">
    <div class="page-header archive-page-header">
      <div>
        <h1>每日总结归档</h1>
        <p class="muted">
          总结永久保存在本地 <code>archives/</code> 目录；<strong>划词选中任意段落</strong>可收藏或追问。点击「查看原话」核对引用及前后消息。
        </p>
      </div>
      <div class="header-actions">
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          @click="openSynthesisBuilder({ groupIds: filterGroup ? [filterGroup] : [] })"
        >
          🧩 跨日报整合
        </button>
        <button type="button" class="btn btn-secondary btn-sm" @click="store.zenMode = !store.zenMode">
          {{ store.zenMode ? "↩️ 退出沉浸阅读" : "🖥️ 沉浸宽屏阅读" }}
        </button>
      </div>
    </div>

    <!-- 顶部紧凑归档筛选与切换条 -->
    <div class="archive-topbar">
      <div class="archive-filter-bar">
        <select v-model="filterGroup" style="max-width: 190px;" @change="loadArchives()">
          <option value="">全部群聊</option>
          <option v-for="g in groups" :key="g.group_id" :value="g.group_id">{{ g.name }}</option>
        </select>
        <select v-model="filterMode" style="max-width: 175px;" @change="loadArchives()">
          <option value="">全部类型</option>
          <option value="today">☀️ 今天全天</option>
          <option value="other">📂 其他（非今天全天）</option>
          <option value="incremental">⚡ 增量总结</option>
          <option value="yesterday">📅 昨天全天</option>
          <option value="this_week">🗓️ 本周汇总</option>
          <option value="last_week">📆 上周周报</option>
          <option value="custom">🔎 自定义日期</option>
        </select>
        <input
          v-model="filterKeyword"
          type="text"
          placeholder="搜索总结内容 / 关键词..."
          style="max-width: 250px;"
          @keydown.enter="loadArchives()"
        />
        <button type="button" class="btn btn-secondary btn-sm" @click="loadArchives()">🔍 搜索</button>
        <span class="muted small" style="margin-left: auto;">共 {{ archives.length }} 份归档</span>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          @click="stripCollapsed = !stripCollapsed"
        >
          {{ stripCollapsed ? "展开列表 ▼" : "收起列表 ▲" }}
        </button>
      </div>

      <div v-if="!stripCollapsed" class="archive-strip">
        <div
          v-if="!archives.length"
          class="muted small"
          style="padding: 12px; grid-column: 1 / -1; text-align: center;"
        >
          暂无符合条件的归档日报
        </div>
        <div
          v-for="item in archives"
          v-else
          :key="item.id"
          class="archive-item"
          :class="{ active: currentArchive && currentArchive.id === item.id }"
          @click="openArchive(item.id)"
        >
          <div class="archive-item-head">
            <div class="archive-item-title">{{ item.group_name }} · {{ item.summary_date }}</div>
            <span
              class="mode-badge"
              :class="{
                'mode-today': item.range_mode === 'today',
                'mode-incremental': (item.range_mode || 'incremental') === 'incremental',
              }"
            >
              {{ getModeLabel(item.range_mode || "incremental") }}
            </span>
          </div>
          <div class="archive-item-meta">
            {{ item.message_count }} 条消息 · {{ item.total_tokens }} Token ·
            {{ formatTime(item.created_at, store.activeTimeZone) }}
            <span v-if="item.qa_count > 0" style="color: #2563eb; font-weight: 600;">
              · 💬 {{ item.qa_count }}追问
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- 宽屏精排阅读区 -->
    <div class="archive-reader-shell">
      <div v-if="!currentArchive" class="empty-state card">
        <div class="empty-icon">📖</div>
        <div>从上方选择一份总结日报开始阅读</div>
      </div>

      <div v-else>
        <div class="reader-hero-card">
          <div class="reader-hero-top">
            <div>
              <div class="reader-kicker">DAILY BRIEFING · 群聊干货内参 · 支持划词引用向 AI 追问</div>
              <h2 class="reader-main-title">
                {{ currentArchive.group_name }} · {{ currentArchive.summary_date }}
              </h2>
            </div>
            <div class="reader-actions">
              <button
                type="button"
                class="btn btn-primary btn-sm"
                @click="openQuoteDrawerWith('', '全篇总结', '')"
              >
                💬 基于本篇提问
              </button>
              <button
                type="button"
                class="btn btn-secondary btn-sm"
                @click="switchReaderMode(readerMode === 'source' ? 'summary' : 'source')"
              >
                {{ readerMode === "source" ? "📰 返回总结" : "💬 阅读原文" }}
              </button>
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                title="切换舒适字号"
                @click="fontLarge = !fontLarge"
              >
                {{ fontLarge ? "Aa 标准字号" : "Aa 放大字号" }}
              </button>
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                :class="{ 'btn-secondary': wholeArchivePinned }"
                title="把整篇日报钉到右侧对照栏（方便跨日报并排对照）"
                @click="pinWholeArchive"
              >
                {{ wholeArchivePinned ? "📌 已钉对照" : "📌 对照整篇" }}
              </button>
              <button type="button" class="btn btn-ghost btn-sm" @click="saveSummary()">☆ 收藏整篇</button>
              <button type="button" class="btn btn-ghost btn-sm" @click="onCopyMd">📋 复制</button>
              <a
                class="btn btn-ghost btn-sm"
                :href="`/api/archives/${currentArchive.id}/download`"
                download
              >
                ⬇️ .md
              </a>
              <button type="button" class="btn btn-danger btn-sm" @click="onDeleteArchive">🗑️ 删除</button>
            </div>
          </div>

          <div class="reader-meta-chips">
            <span class="meta-chip">🏷️ {{ getModeLabel(currentArchive.range_mode || "incremental") }}</span>
            <span class="meta-chip">
              🕒 {{ formatTime(currentArchive.start_ts, store.activeTimeZone) }} ~
              {{ formatTime(currentArchive.end_ts, store.activeTimeZone) }}
            </span>
            <span
              class="meta-chip clickable"
              :title="`点击阅读这 ${currentArchive.message_count} 条聊天原文`"
              @click="switchReaderMode('source')"
            >
              💬 原始 {{ currentArchive.message_count }} 条（清洗后 {{ currentArchive.cleaned_count }} 行）→ 看原文
            </span>
            <span class="meta-chip">🤖 {{ currentArchive.model }}</span>
            <span class="meta-chip">⚡ {{ (currentArchive.total_tokens || 0).toLocaleString() }} Token</span>
            <span
              v-if="linkedQaSessions.length"
              class="meta-chip clickable"
              @click="qaListExpanded = !qaListExpanded"
            >
              🗂️ 本篇已追问 {{ linkedQaSessions.length }} 个话题 {{ qaListExpanded ? "▲" : "▼" }}
            </span>
          </div>

          <div class="reader-mode-bar">
            <button
              type="button"
              class="mode-tab"
              :class="{ active: readerMode === 'summary' }"
              @click="switchReaderMode('summary')"
            >
              📰 精读总结
            </button>
            <button
              type="button"
              class="mode-tab"
              :class="{ active: readerMode === 'source' }"
              @click="switchReaderMode('source')"
            >
              💬 聊天原文 ({{ currentArchive.message_count }}条)
            </button>
          </div>

          <button v-if="archiveGroup?.featured_members?.length" type="button"
            class="tool-link-btn tool-featured-active archive-members"
            @click="historySender = archiveGroup.featured_members[0].identifier">
            ⭐ 精选群友 ({{ archiveGroup.featured_members.length }}) · 查看本篇发言
          </button>
          <FeaturedHistoryModal
            v-if="historySender && archiveGroup"
            :group="archiveGroup"
            :sender="historySender"
            :archive="currentArchive"
            @close="historySender = ''"
          />
        </div>

        <!-- 本篇总结关联的历史提问记录（打开总结自动显示！） -->
        <div v-if="linkedQaSessions.length" class="summary-qa-panel">
          <div class="summary-qa-head">
            <div class="summary-qa-title">
              <span>🗂️ 本篇总结的历史追问记录（{{ linkedQaSessions.length }}）</span>
              <span class="muted small" style="font-weight: 400;">点击任意卡片可回看回答或继续多轮追问</span>
            </div>
            <button
              type="button"
              class="btn btn-ghost btn-sm"
              @click="qaListExpanded = !qaListExpanded"
            >
              {{ qaListExpanded ? "收起 ▲" : "展开 ▼" }}
            </button>
          </div>
          <div v-if="qaListExpanded" class="summary-qa-list">
            <div
              v-for="s in linkedQaSessions"
              :key="s.id"
              class="summary-qa-card"
              @click="openExistingQaDrawer(s.id)"
            >
              <div class="summary-qa-card-top">
                <span class="summary-qa-card-name">
                  {{ s.pinned ? "⭐ " : "" }}{{ s.title || "未命名追问" }}
                </span>
                <span class="pill pill-info pill-compact">{{ s.turn_count }} 轮</span>
              </div>
              <div v-if="s.quoted_text" class="summary-qa-quote">{{ s.quoted_text }}</div>
              <div class="summary-qa-meta">
                <span v-if="s.default_model">🤖 {{ s.default_model }}</span>
                <span v-if="s.category">· {{ s.category }}</span>
                <span>· {{ formatShortTime(s.updated_at, store.activeTimeZone) }}</span>
              </div>
            </div>
          </div>
        </div>

        <div v-if="readerMode === 'summary'" class="reading-with-outline">
          <div class="reading-main-col">
            <div
              v-if="renderedDigest.filterStats.active && renderedDigest.filterStats.matchedCount === 0"
              class="reader-filter-empty"
            >
              <div>未在本篇日报中找到包含「<strong>{{ inPageFilter }}</strong>」的条目</div>
              <button type="button" class="btn btn-secondary btn-sm" @click="inPageFilter = ''">
                清空篇内筛选
              </button>
            </div>
            <article
              ref="articleEl"
              :data-profile-group="currentArchive.group_id"
              class="digest-article"
              :class="{ 'font-lg': fontLarge }"
              @mouseup="onArticleMouseUp"
              @click="onArticleClick"
              v-html="renderedDigest.html"
            ></article>
          </div>

          <ReadingOutline
            v-if="renderedDigest.toc.length >= 1"
            v-model:filter-keyword="inPageFilter"
            :toc="renderedDigest.toc"
            :filter-stats="renderedDigest.filterStats"
            :active-id="activeOutlineId"
            :has-prev-jump="prevScrollY !== null"
            :all-collapsed="allCollapsed"
            :can-pin-whole="true"
            :whole-pinned="wholeArchivePinned"
            :pinned-ids="pinnedAnchorIds"
            @jump="scrollToAnchor"
            @jump-prev="jumpBack"
            @toggle-all-collapse="toggleAllCollapse"
            @pin-item="pinDigestItem"
            @pin-whole="pinWholeArchive"
          />
        </div>

        <ChatTimeline
          v-else
          :items="sourceData?.items || []"
          :group-id="sourceData?.group_id || currentArchive.group_id"
          id-prefix="src"
          :modal-mode="false"
          :loading="sourceLoading"
          :expired="Boolean(sourceData?.expired)"
          :retention-days="sourceData?.retention_days || store.meta.retention_days || 15"
          :expected-count="sourceData?.expected_count || currentArchive.message_count"
          :sender-whitelist-active="Boolean(sourceData?.sender_whitelist_active)"
          :allowed-senders="sourceData?.allowed_senders || []"
          :blocked-count="sourceData?.blocked_count || 0"
          :include-all="sourceIncludeAll"
          :onebot-connected="onebotConnected"
          :font-large="fontLarge"
          @update:include-all="onSourceIncludeAllChange"
          @pull-gap="onPullGapFromArchive"
        />
      </div>
    </div>

    <!-- 鼠标划词悬浮引用气泡（类似 Agent 划词引用体验） -->
    <div
      v-if="selectionPop.visible"
      class="selection-quote-popover"
      :style="{ left: `${selectionPop.x}px`, top: `${selectionPop.y}px` }"
    >
      <button
        type="button"
        class="sel-pop-btn sel-pop-primary"
        @click="openQuoteDrawerWith(selectionPop.text, selectionPop.sectionTitle, '')"
      >
        💬 引用向 AI 提问
      </button>
      <button type="button" class="sel-pop-btn" @click="saveSummary(selectionPop.text)">☆ 收藏片段</button>
      <button type="button" class="sel-pop-btn" @click="onCopySelectedText">📋 复制</button>
    </div>
  </section>
</template>
