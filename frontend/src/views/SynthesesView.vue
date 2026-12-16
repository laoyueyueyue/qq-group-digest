<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ReadingOutline from "@/components/ReadingOutline.vue";
import SynthesisBuilderModal from "@/components/SynthesisBuilderModal.vue";
import SynthesisSidebar from "@/components/synthesis/SynthesisSidebar.vue";
import SynthesisSourcesSection from "@/components/synthesis/SynthesisSourcesSection.vue";
import { api, apiJson } from "@/core/api";
import { collect } from "@/core/knowledge";
import { renderDigestCards, renderMarkdown } from "@/core/markdown";
import { compareStore, isComparePinned, togglePinCompareItem } from "@/core/reading";
import {
  openArchiveInTab,
  openQaHistorySession,
  openQuoteAskDrawer,
  showToast,
  store,
} from "@/core/store";
import { pinSynthesisSourceToCompare } from "@/core/synthesisCompare";
import { formatTime } from "@/core/time";
import { useArticleReading } from "@/core/useArticleReading";
import { copyToClipboard } from "@/core/utils";

const filterMode = ref("");
const filterPinned = ref(false);
const filterKeyword = ref("");
const listLoading = ref(false);
const items = ref([]);
const total = ref(0);

const current = ref(null);
const fontLarge = ref(false);
const listCollapsed = ref(false);
const renaming = ref(false);
const renameInput = ref("");
const highlightedRef = ref("");
const previewSource = ref(null);

// 新建弹窗与运行中任务
const builderOpen = ref(false);
const builderPreset = ref({});
const activeTask = ref(null);
let pollTimer = null;
let openRequest = 0;

// 划词浮窗
const articleEl = ref(null);
const selectionPop = ref({
  visible: false,
  x: 0,
  y: 0,
  text: "",
  sectionTitle: "",
});

const tocForOutline = computed(() => rendered.value.toc || []);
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

const rendered = computed(() =>
  renderDigestCards(current.value?.content || "", [], current.value?.sources || [], {
    filterKeyword: inPageFilter.value,
  })
);

const pinnedAnchorIds = computed(() => {
  const sid = current.value?.id;
  if (!sid) return [];
  const prefix = `synthesis:${sid}:`;
  return compareStore.items
    .filter((x) => x.key.startsWith(prefix))
    .map((x) => x.key.slice(prefix.length));
});

const wholeSynthesisPinned = computed(() => {
  const sid = current.value?.id;
  return Boolean(sid && isComparePinned(`synthesis:${sid}:full`));
});

const sourceByRef = computed(() => {
  const map = new Map();
  for (const s of current.value?.sources || []) {
    map.set(s.ref_key, s);
  }
  return map;
});

const taskPercent = computed(() => {
  const t = activeTask.value;
  if (!t) return 0;
  const tot = Math.max(1, Number(t.total || 1));
  const cur = Math.min(tot, Math.max(0, Number(t.current || 0)));
  return Math.round((cur / tot) * 100);
});

function makeSynthesisContentClickHandler(rec) {
  const map = new Map((rec?.sources || []).map((s) => [s.ref_key, s]));
  return (ev) => {
    const refBtn = ev.target?.closest?.("[data-syn-ref]");
    if (!refBtn) return;
    ev.preventDefault();
    ev.stopPropagation();
    const key = refBtn.getAttribute("data-syn-ref");
    jumpToSource(map.get(key));
  };
}

function pinSynthesisItem(itemId) {
  const rec = current.value;
  if (!rec) return;
  const item = rendered.value.items?.[itemId];
  if (!item) return;
  togglePinCompareItem({
    key: `synthesis:${rec.id}:${itemId}`,
    kind: item.kind,
    badge: item.badge || "章节",
    title: item.title,
    meta: rec.title,
    html: item.html,
    plainText: item.plainText,
    sourceAction: { type: "synthesis", id: rec.id, anchorId: itemId },
    onContentClick: makeSynthesisContentClickHandler(rec),
  });
}

function pinWholeSynthesis() {
  const rec = current.value;
  if (!rec) return;
  const byRef = new Map((rec.sources || []).map((s) => [String(s.ref_key || ""), s]));
  togglePinCompareItem({
    key: `synthesis:${rec.id}:full`,
    kind: "synthesis",
    badge: rec.mode === "topic" ? "专题整合" : "周期综述",
    title: rec.title,
    meta: rec.period_label || rec.topic_query || "知识整合",
    html: renderMarkdown(rec.content || "", null, byRef),
    plainText: rec.content || "",
    sourceAction: { type: "synthesis", id: rec.id },
    onContentClick: makeSynthesisContentClickHandler(rec),
  });
}

async function pinSourceSnapshot(src) {
  await pinSynthesisSourceToCompare(current.value, src);
}

function hideSelectionPop() {
  selectionPop.value.visible = false;
}

async function loadList(selectId = null) {
  listLoading.value = true;
  try {
    const qs = new URLSearchParams();
    if (filterMode.value) qs.set("mode", filterMode.value);
    if (filterPinned.value) qs.set("pinned_only", "true");
    if (filterKeyword.value.trim()) qs.set("keyword", filterKeyword.value.trim());
    const data = await api(`/api/syntheses?${qs.toString()}`);
    items.value = data.items || [];
    total.value = data.total || 0;

    if (selectId) {
      await openSynthesis(selectId);
    } else if (
      (!current.value || !items.value.some((x) => x.id === current.value.id)) &&
      items.value.length
    ) {
      await openSynthesis(items.value[0].id);
    } else if (!items.value.length) {
      current.value = null;
    }
  } catch (err) {
    showToast(`加载知识整合列表失败: ${err.message}`, "error");
  } finally {
    listLoading.value = false;
  }
}

async function openSynthesis(id) {
  const req = ++openRequest;
  hideSelectionPop();
  renaming.value = false;
  highlightedRef.value = "";
  resetReadingState();
  try {
    const detail = await api(`/api/syntheses/${id}`);
    if (req !== openRequest) return;
    current.value = detail;
  } catch (err) {
    if (req !== openRequest) return;
    showToast(`加载整合详情失败: ${err.message}`, "error");
  }
}

function startRename() {
  if (!current.value) return;
  renameInput.value = current.value.title || "";
  renaming.value = true;
}

async function saveRename() {
  if (!current.value) return;
  const clean = renameInput.value.trim();
  if (!clean) {
    showToast("标题不能为空", "error");
    return;
  }
  try {
    const updated = await apiJson(`/api/syntheses/${current.value.id}`, "PATCH", { title: clean });
    current.value = updated;
    renaming.value = false;
    const hit = items.value.find((x) => x.id === updated.id);
    if (hit) hit.title = updated.title;
    showToast("已更新标题", "success");
  } catch (err) {
    showToast(`修改标题失败: ${err.message}`, "error");
  }
}

async function togglePin() {
  if (!current.value) return;
  try {
    const updated = await apiJson(`/api/syntheses/${current.value.id}`, "PATCH", {
      pinned: !current.value.pinned,
    });
    current.value = updated;
    await loadList(updated.id);
    showToast(updated.pinned ? "已置顶" : "已取消置顶", "success");
  } catch (err) {
    showToast(`操作失败: ${err.message}`, "error");
  }
}

async function copyMarkdown() {
  if (!current.value) return;
  const ok = await copyToClipboard(current.value.content || "");
  showToast(ok ? "已复制整合正文 Markdown" : "复制失败", ok ? "success" : "error");
}

function saveFavorite(excerpt = "") {
  const rec = current.value;
  if (!rec) return;
  if (excerpt.length > 50000) {
    showToast("选中的内容超过 5 万字，请缩小范围或收藏整篇", "info");
    return;
  }
  const title = excerpt ? excerpt.split("\n")[0] : rec.title;
  collect("synthesis", rec.id, title, excerpt || rec.content, {
    excerpt,
    summary_revision: rec.revision,
  });
  hideSelectionPop();
  window.getSelection()?.removeAllRanges?.();
}

async function removeCurrent() {
  if (!current.value) return;
  const rec = current.value;
  if (!confirm(`确定删除知识整合「${rec.title}」？原日报、知识收藏与历史问答都会保留。`)) return;
  try {
    await api(`/api/syntheses/${rec.id}`, { method: "DELETE" });
    showToast("已删除该知识整合", "success");
    current.value = null;
    await loadList();
  } catch (err) {
    showToast(`删除失败: ${err.message}`, "error");
  }
}

function jumpToSource(src) {
  if (!src) return;
  if (src.exists && src.source_kind === "summary") {
    openArchiveInTab(src.source_id);
    return;
  }
  if (src.exists && src.source_kind === "qa") {
    openQaHistorySession(src.source_id);
    return;
  }
  highlightedRef.value = src.ref_key;
  previewSource.value = src;
  const el = document.getElementById(`syn-src-${src.ref_key}`);
  el?.scrollIntoView?.({ behavior: "smooth", block: "center" });
}

function askWithQuote(text, sectionTitle = "") {
  const rec = current.value;
  if (!rec || !text.trim()) return;
  const gids = rec.group_ids || [];
  openQuoteAskDrawer({
    groupIds: gids,
    summaryId: null,
    quotedText: text.length > 4000 ? text.slice(0, 4000) + "…（仅引用前 4000 字）" : text,
    quoteSection: sectionTitle || rec.title,
    sourceType: gids.length === 1 ? "group_qa" : "cross_group_qa",
    contextMode: gids.length === 1 ? "hybrid" : "cross_group",
  });
  hideSelectionPop();
  window.getSelection()?.removeAllRanges?.();
}

function onArticleClick(ev) {
  const pinBtn = ev.target.closest("[data-pin-item]");
  if (pinBtn) {
    ev.preventDefault();
    ev.stopPropagation();
    pinSynthesisItem(pinBtn.getAttribute("data-pin-item"));
    return;
  }
  const refBtn = ev.target.closest("[data-syn-ref]");
  if (refBtn) {
    ev.preventDefault();
    ev.stopPropagation();
    const key = refBtn.getAttribute("data-syn-ref");
    jumpToSource(sourceByRef.value.get(key));
    return;
  }
  const askBtn = ev.target.closest("[data-quick-ask]");
  if (askBtn) {
    ev.preventDefault();
    ev.stopPropagation();
    const kind = askBtn.getAttribute("data-quick-ask");
    if (kind === "question") {
      const li = askBtn.closest("li");
      const qText = li?.querySelector(".question-item-text")?.innerText?.trim() || "";
      if (qText) askWithQuote(qText, "延伸关注与待答问题");
    } else if (kind === "topic") {
      const card = askBtn.closest(".topic-card");
      const topicTitle = card?.getAttribute("data-topic-title") || "";
      const bodyText = card?.querySelector(".digest-body")?.innerText?.trim() || "";
      askWithQuote(`【${topicTitle}】\n${bodyText}`, topicTitle);
    }
  }
}

function onArticleMouseUp() {
  const sel = window.getSelection?.();
  if (!sel || sel.isCollapsed || !articleEl.value) {
    hideSelectionPop();
    return;
  }
  const text = sel.toString().trim();
  if (text.length < 4) {
    hideSelectionPop();
    return;
  }
  const range = sel.getRangeAt(0);
  if (!articleEl.value.contains(range.commonAncestorContainer)) {
    hideSelectionPop();
    return;
  }
  const rect = range.getBoundingClientRect();
  const secEl = (
    range.commonAncestorContainer.nodeType === 1
      ? range.commonAncestorContainer
      : range.commonAncestorContainer.parentElement
  )?.closest?.("[data-section-title]");
  selectionPop.value = {
    visible: true,
    x: Math.min(window.innerWidth - 230, Math.max(12, rect.left + rect.width / 2 - 110)),
    y: Math.max(12, rect.top - 48),
    text,
    sectionTitle: secEl?.getAttribute("data-section-title") || current.value?.title || "",
  };
}

// ---------- 任务轮询与取消 ----------

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function startPolling(taskId) {
  stopPolling();
  const poll = async () => {
    try {
      const t = await api(`/api/tasks/${taskId}`);
      activeTask.value = t;
      if (t.status === "done") {
        stopPolling();
        showToast("跨日报知识整合已生成并归档", "success");
        const synId = t.result?.synthesis_id || null;
        activeTask.value = null;
        await loadList(synId);
      } else if (t.status === "failed") {
        stopPolling();
        showToast(`知识整合失败: ${t.error || t.message}`, "error");
        activeTask.value = null;
      } else if (t.status === "cancelled") {
        stopPolling();
        showToast(t.message || "已停止知识整合", "info");
        activeTask.value = null;
      }
    } catch (_) {
      stopPolling();
      activeTask.value = null;
    }
  };
  poll();
  pollTimer = setInterval(poll, 1200);
}

function onTaskStarted(res) {
  if (res.already_running) {
    showToast("已有知识整合任务正在运行，已为你接入实时进度", "info");
  } else {
    showToast("已启动跨日报知识整合任务", "info");
  }
  activeTask.value = res.task || { task_id: res.task_id, status: "running", message: "任务启动中..." };
  startPolling(res.task_id);
}

async function cancelActiveTask() {
  if (!activeTask.value?.task_id) return;
  try {
    await api(`/api/tasks/${activeTask.value.task_id}/cancel`, { method: "POST" });
    showToast("已发送停止指令，正在安全中断...", "info");
  } catch (err) {
    showToast(`停止失败: ${err.message}`, "error");
  }
}

function openBuilder(preset = {}) {
  builderPreset.value = preset;
  builderOpen.value = true;
}

watch([filterMode, filterPinned], () => loadList());

let kwTimer = null;
watch(filterKeyword, () => {
  clearTimeout(kwTimer);
  kwTimer = setTimeout(() => loadList(), 220);
});

watch(
  () => store.pendingOpenSynthesisId,
  async (id) => {
    if (id) {
      store.pendingOpenSynthesisId = null;
      await loadList(id);
    }
  }
);

watch(
  () => store.pendingSynthesisBuilder,
  (preset) => {
    if (preset) {
      store.pendingSynthesisBuilder = null;
      openBuilder(preset);
    }
  }
);

onMounted(async () => {
  const pendingId = store.pendingOpenSynthesisId;
  if (pendingId) store.pendingOpenSynthesisId = null;
  await loadList(pendingId || null);

  if (store.pendingSynthesisBuilder) {
    const preset = store.pendingSynthesisBuilder;
    store.pendingSynthesisBuilder = null;
    openBuilder(preset);
  }
});

onBeforeUnmount(() => {
  stopPolling();
  clearTimeout(kwTimer);
});
</script>

<template>
  <section class="tab-panel active syn-page">
    <div class="page-header">
      <div>
        <h1>🧩 跨日报知识整合</h1>
        <p class="muted">
          基于已归档日报、知识收藏与历史问答二次提炼周报/月报与专题演化笔记；原始聊天清理后仍可随时整合，不改动增量进度。
        </p>
      </div>
      <div class="header-actions">
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :title="listCollapsed ? '展开左侧历史整合列表' : '收起左侧列表，让正文占满屏幕'"
          @click="listCollapsed = !listCollapsed"
        >
          {{ listCollapsed ? "📂 展开列表" : "◀ 收起列表" }}
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          @click="store.zenMode = !store.zenMode"
        >
          {{ store.zenMode ? "↩️ 退出宽屏" : "🖥️ 沉浸宽屏" }}
        </button>
        <button type="button" class="btn btn-primary" @click="openBuilder()">
          ➕ 新建知识整合
        </button>
      </div>
    </div>

    <!-- 运行中任务进度条 -->
    <div v-if="activeTask" class="syn-task-banner" role="status" aria-live="polite">
      <div class="syn-task-info">
        <div class="kb-line">
          <strong>🧩 正在整合：{{ activeTask.title || activeTask.group_name }}</strong>
          <span class="small muted">{{ activeTask.message }}</span>
        </div>
        <div class="syn-task-bar">
          <div class="syn-task-fill" :style="{ width: Math.max(8, taskPercent) + '%' }" />
        </div>
      </div>
      <button type="button" class="btn btn-danger btn-sm" @click="cancelActiveTask">
        ⏹️ 停止生成
      </button>
    </div>

    <div class="syn-layout" :class="{ 'is-list-collapsed': listCollapsed }">
      <SynthesisSidebar
        v-if="!listCollapsed"
        v-model:filter-mode="filterMode"
        v-model:filter-pinned="filterPinned"
        v-model:filter-keyword="filterKeyword"
        :loading="listLoading"
        :items="items"
        :total="total"
        :active-id="current?.id ?? null"
        @select="openSynthesis"
        @create="openBuilder()"
      />

      <!-- 右侧阅读器 -->
      <main class="card syn-reader">
        <div v-if="!current" class="empty-state" style="padding: 48px 20px">
          <h3>选择左侧整合笔记，或新建一份跨日报整合</h3>
          <p class="muted small">支持按周期汇总周报/月报，也支持按专题串联多天观点演化，所有结论均可点击角标跳回原日报。</p>
          <button type="button" class="btn btn-primary" style="margin-top: 12px" @click="openBuilder()">
            ➕ 新建知识整合
          </button>
        </div>

        <template v-else>
          <header class="syn-reader-head">
            <div style="flex: 1 1 320px; min-width: 0">
              <div class="kb-line">
                <span class="pill pill-info pill-compact">
                  {{ current.mode === "topic" ? "🧭 专题整合" : "📅 周期综述" }}
                </span>
                <span v-if="current.period_label" class="small muted">{{ current.period_label }}</span>
                <span v-if="current.topic_query" class="small muted">专题：{{ current.topic_query }}</span>
              </div>

              <div v-if="renaming" class="syn-rename-row">
                <input v-model="renameInput" type="text" @keydown.enter="saveRename" />
                <button type="button" class="btn btn-primary btn-sm" @click="saveRename">保存</button>
                <button type="button" class="btn btn-ghost btn-sm" @click="renaming = false">取消</button>
              </div>
              <h2 v-else class="syn-reader-title">
                <span v-if="current.pinned">📌 </span>{{ current.title }}
              </h2>

              <div class="small muted">
                群聊：{{ (current.group_names || []).join("、") || "跨群" }}
                · 引用 <strong>{{ current.source_count }}</strong> 份素材
                · 模型 <code>{{ current.model }}</code>
                · {{ current.total_tokens }} Token
                · {{ formatTime(current.created_at, store.activeTimeZone) }}
              </div>
            </div>

            <div class="syn-reader-actions">
              <button type="button" class="btn btn-ghost btn-sm" @click="fontLarge = !fontLarge">
                {{ fontLarge ? "标准字号" : "大字号" }}
              </button>
              <button type="button" class="btn btn-ghost btn-sm" @click="togglePin">
                {{ current.pinned ? "取消置顶" : "📌 置顶" }}
              </button>
              <button type="button" class="btn btn-ghost btn-sm" @click="startRename">重命名</button>
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                :class="{ 'btn-secondary': wholeSynthesisPinned }"
                title="把整篇知识整合钉到右侧分屏对照"
                @click="pinWholeSynthesis"
              >
                {{ wholeSynthesisPinned ? "📌 已钉对照" : "📌 对照整篇" }}
              </button>
              <button type="button" class="btn btn-secondary btn-sm" @click="saveFavorite()">⭐ 收藏整篇</button>
              <button type="button" class="btn btn-ghost btn-sm" @click="copyMarkdown">📋 复制</button>
              <a class="btn btn-ghost btn-sm" download :href="`/api/syntheses/${current.id}/download`">
                ⬇️ 下载 .md
              </a>
              <button type="button" class="kb-link kb-error" @click="removeCurrent">删除</button>
            </div>
          </header>

          <!-- 正文阅读区 + 右侧常驻大纲与筛词 -->
          <div class="reading-with-outline syn-reading-grid">
            <div class="reading-main-col">
              <div
                v-if="rendered.filterStats.active && rendered.filterStats.matchedCount === 0"
                class="reader-filter-empty"
              >
                <div>未在本篇知识整合中找到包含「<strong>{{ inPageFilter }}</strong>」的条目</div>
                <button type="button" class="btn btn-secondary btn-sm" @click="inPageFilter = ''">
                  清空篇内筛选
                </button>
              </div>
              <article
                ref="articleEl"
                class="digest-article"
                :class="{ 'font-lg': fontLarge }"
                @click="onArticleClick"
                @mouseup="onArticleMouseUp"
                v-html="rendered.html"
              />
            </div>

            <ReadingOutline
              v-if="rendered.toc.length >= 1"
              v-model:filter-keyword="inPageFilter"
              :toc="rendered.toc"
              :filter-stats="rendered.filterStats"
              :active-id="activeOutlineId"
              :has-prev-jump="prevScrollY !== null"
              :all-collapsed="allCollapsed"
              :can-pin-whole="true"
              :whole-pinned="wholeSynthesisPinned"
              :pinned-ids="pinnedAnchorIds"
              @jump="scrollToAnchor"
              @jump-prev="jumpBack"
              @toggle-all-collapse="toggleAllCollapse"
              @pin-item="pinSynthesisItem"
              @pin-whole="pinWholeSynthesis"
            />
          </div>

          <SynthesisSourcesSection
            :synthesis-id="current.id"
            :sources="current.sources || []"
            :highlighted-ref="highlightedRef"
            :preview-source="previewSource"
            @pin-source="pinSourceSnapshot"
            @close-preview="previewSource = null"
          />
        </template>
      </main>
    </div>

    <!-- 划词引用浮窗 -->
    <div
      v-if="selectionPop.visible"
      class="selection-quote-popover"
      :style="{ left: selectionPop.x + 'px', top: selectionPop.y + 'px' }"
    >
      <button
        type="button"
        class="btn btn-primary btn-sm"
        @click="askWithQuote(selectionPop.text, selectionPop.sectionTitle)"
      >
        💬 引用追问
      </button>
      <button type="button" class="btn btn-secondary btn-sm" @click="saveFavorite(selectionPop.text)">
        ⭐ 收藏片段
      </button>
      <button type="button" class="btn btn-ghost btn-sm" @click="hideSelectionPop">✕</button>
    </div>

    <!-- 新建知识整合向导弹窗 -->
    <SynthesisBuilderModal
      v-if="builderOpen"
      :initial-preset="builderPreset"
      @close="builderOpen = false"
      @started="onTaskStarted"
    />
  </section>
</template>
