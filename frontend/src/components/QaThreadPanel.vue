<script setup>
import { collect } from "@/core/knowledge";
import { computed, nextTick, ref, watch } from "vue";
import { api, apiJson, streamSsePost } from "@/core/api";
import { highlightHtmlKeywords, matchesAllTerms, parseFilterTerms, renderMarkdown } from "@/core/markdown";
import { isComparePinned, togglePinCompareItem } from "@/core/reading";
import {
  notifyQaChanged,
  openArchiveInTab,
  refreshAvailableModels,
  setLastUsedQaModel,
  showToast,
  store,
} from "@/core/store";
import { formatTime } from "@/core/time";
import { copyToClipboard, escapeHtml } from "@/core/utils";

const props = defineProps({
  sessionId: { type: Number, default: null },
  draft: { type: Object, default: null },
  showCloseButton: { type: Boolean, default: false },
  showJumpToHistory: { type: Boolean, default: false },
  enableReadingTools: { type: Boolean, default: false },
});

const emit = defineEmits(["close", "deleted", "sessionCreated", "jumpToHistory"]);

const loading = ref(false);
const streaming = ref(false);
const refreshingModels = ref(false);

const session = ref(null);
const messages = ref([]);
const titleInput = ref("");
const categoryInput = ref("");
const tagsInput = ref("");
const selectedModel = ref("");
const selectedContextMode = ref("hybrid");
const questionInput = ref("");
const pendingTurnQuote = ref("");

// 流式输出临时气泡状态
const liveReasoning = ref("");
const liveContent = ref("");
const liveModel = ref("");
const scrollEl = ref(null);

// 长对话轮次阅读增强：篇内筛词、折叠回答、轮次速跳与上一轮返回
const turnFilter = ref("");
const allAnswersCollapsed = ref(false);
const collapsedTurnKeys = ref(new Set());
const activeTurnAnchor = ref("");
const prevTurnScrollTop = ref(null);

function resetTurnReading() {
  turnFilter.value = "";
  allAnswersCollapsed.value = false;
  collapsedTurnKeys.value = new Set();
  activeTurnAnchor.value = "";
  prevTurnScrollTop.value = null;
}

const turns = computed(() => {
  const list = messages.value || [];
  const out = [];
  let i = 0;
  while (i < list.length) {
    const m = list[i];
    if (m.role === "user") {
      const next = list[i + 1];
      if (next && next.role !== "user") {
        out.push({ userMsg: m, assistantMsg: next });
        i += 2;
      } else {
        out.push({ userMsg: m, assistantMsg: null });
        i += 1;
      }
    } else {
      out.push({ userMsg: null, assistantMsg: m });
      i += 1;
    }
  }
  const sid = session.value?.id || "draft";
  return out.map((t, idx) => {
    const num = idx + 1;
    const rawQ = String(t.userMsg?.content || "").trim().replace(/\s+/g, " ");
    const preview = rawQ ? rawQ.slice(0, 18) + (rawQ.length > 18 ? "…" : "") : `第 ${num} 轮`;
    return {
      ...t,
      turnNumber: num,
      key: `t-${t.userMsg?.id ?? t.assistantMsg?.id ?? idx}`,
      anchorId: `qa-turn-${sid}-${num}`,
      questionPreview: preview,
      searchText: [
        t.userMsg?.quoted_text,
        t.userMsg?.content,
        t.assistantMsg?.content,
        t.assistantMsg?.model,
      ]
        .filter(Boolean)
        .join("\n"),
    };
  });
});

const filterTerms = computed(() => parseFilterTerms(turnFilter.value));

const filteredTurns = computed(() => {
  if (!filterTerms.value.length) return turns.value;
  return turns.value.filter((t) => matchesAllTerms(t.searchText, filterTerms.value));
});

const showReadingBar = computed(
  () => turns.value.length >= 2 || (props.enableReadingTools && turns.value.length >= 1)
);

function renderQuestionHtml(text) {
  const safe = escapeHtml(String(text || "")).replace(/\n/g, "<br>");
  return filterTerms.value.length ? highlightHtmlKeywords(safe, filterTerms.value) : safe;
}

function renderAnswerHtml(md) {
  const html = renderMarkdown(md || "");
  return filterTerms.value.length ? highlightHtmlKeywords(html, filterTerms.value) : html;
}

function isTurnCollapsed(turnKey) {
  return collapsedTurnKeys.value.has(turnKey);
}

function toggleTurnCollapse(turnKey) {
  const next = new Set(collapsedTurnKeys.value);
  if (next.has(turnKey)) next.delete(turnKey);
  else next.add(turnKey);
  collapsedTurnKeys.value = next;
  allAnswersCollapsed.value =
    turns.value.length > 0 && turns.value.every((t) => !t.assistantMsg || next.has(t.key));
}

function toggleAllAnswersCollapse() {
  const nextCollapsed = !allAnswersCollapsed.value;
  allAnswersCollapsed.value = nextCollapsed;
  if (nextCollapsed) {
    collapsedTurnKeys.value = new Set(turns.value.filter((t) => t.assistantMsg).map((t) => t.key));
  } else {
    collapsedTurnKeys.value = new Set();
  }
}

function jumpToTurn(turn) {
  if (!turn || !scrollEl.value) return;
  prevTurnScrollTop.value = scrollEl.value.scrollTop;
  activeTurnAnchor.value = turn.anchorId;
  // 跳到目标轮次时自动展开它的回答
  if (collapsedTurnKeys.value.has(turn.key)) {
    const next = new Set(collapsedTurnKeys.value);
    next.delete(turn.key);
    collapsedTurnKeys.value = next;
  }
  nextTick(() => {
    const el = document.getElementById(turn.anchorId);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "start" });
    el.classList.remove("reader-jump-flash");
    void el.offsetWidth;
    el.classList.add("reader-jump-flash");
    setTimeout(() => el.classList.remove("reader-jump-flash"), 1400);
  });
}

function jumpPrevTurn() {
  if (prevTurnScrollTop.value === null || !scrollEl.value) return;
  const dest = prevTurnScrollTop.value;
  prevTurnScrollTop.value = scrollEl.value.scrollTop;
  scrollEl.value.scrollTo({ top: dest, behavior: "smooth" });
}

function turnPinKey(turn) {
  return `qa:${session.value?.id || "draft"}:${turn.key}`;
}

function isTurnPinned(turn) {
  return isComparePinned(turnPinKey(turn));
}

function pinTurn(turn) {
  const sid = session.value?.id || null;
  const qText = turn.userMsg?.content || "";
  const aText = turn.assistantMsg?.content || "";
  const parts = [];
  if (qText) {
    parts.push(`<blockquote><p><strong>🙋 Q${turn.turnNumber}：</strong>${escapeHtml(qText).replace(/\n/g, "<br>")}</p></blockquote>`);
  }
  if (aText) {
    parts.push(renderMarkdown(aText));
  }
  const plainParts = [];
  if (qText) plainParts.push(`Q${turn.turnNumber}：${qText}`);
  if (aText) plainParts.push(aText);
  togglePinCompareItem({
    key: turnPinKey(turn),
    kind: "qa_turn",
    badge: `Q${turn.turnNumber}`,
    title: qText ? qText.slice(0, 60) + (qText.length > 60 ? "…" : "") : `第 ${turn.turnNumber} 轮回答`,
    meta: [session.value?.title || "历史问答", turn.assistantMsg?.model].filter(Boolean).join(" · "),
    html: parts.join("\n"),
    plainText: plainParts.join("\n\n"),
    sourceAction: sid ? { type: "qa", id: sid, anchorId: turn.anchorId } : null,
  });
}

const SOURCE_LABELS = {
  summary_quote: "📝 日报引用追问",
  group_qa: "💬 单群记录问答",
  cross_group_qa: "🌐 跨群联合问答",
};

const modelOptions = computed(() => {
  const seen = new Set();
  const list = [];
  const push = (m) => {
    const v = String(m || "").trim();
    if (v && !seen.has(v)) {
      seen.add(v);
      list.push(v);
    }
  };
  push(selectedModel.value);
  push(store.lastUsedQaModel);
  push(store.meta.llm_model);
  push(store.meta.llm_map_model);
  for (const m of store.availableModels) push(m);
  return list;
});

const activeQuoteText = computed(
  () => session.value?.quoted_text || props.draft?.quotedText || ""
);
const activeQuoteSection = computed(
  () => session.value?.quote_section || props.draft?.quoteSection || ""
);
const activeSummaryId = computed(
  () => session.value?.summary_id ?? props.draft?.summaryId ?? null
);
const activeSummaryTitle = computed(
  () => session.value?.summary_title || props.draft?.summaryTitle || ""
);

function scrollToBottom() {
  nextTick(() => {
    if (scrollEl.value) {
      scrollEl.value.scrollTop = scrollEl.value.scrollHeight;
    }
  });
}

let request = 0;
function initFromDraft(d) {
  request++;
  loading.value = false;
  session.value = null;
  messages.value = [];
  titleInput.value = "";
  categoryInput.value = "";
  tagsInput.value = "";
  selectedContextMode.value = d?.contextMode || (d?.summaryId ? "hybrid" : "chat_strict");
  selectedModel.value = store.lastUsedQaModel || store.meta.llm_model || "deepseek-chat";
  questionInput.value = d?.initialQuestion || "";
  pendingTurnQuote.value = "";
  liveReasoning.value = "";
  liveContent.value = "";
  resetTurnReading();
}

async function loadSession(id) {
  const current = ++request;
  if (!id) return;
  loading.value = true;
  resetTurnReading();
  try {
    const data = await api(`/api/qa/sessions/${id}`);
    if (current !== request) return;
    session.value = data;
    messages.value = data.messages || [];
    titleInput.value = data.title || "";
    categoryInput.value = data.category || "";
    tagsInput.value = (data.tags || []).join(", ");
    selectedContextMode.value = data.context_mode || "hybrid";
    selectedModel.value = data.default_model || store.lastUsedQaModel || store.meta.llm_model || "deepseek-chat";
    pendingTurnQuote.value = "";
    scrollToBottom();
  } catch (err) {
    if (current !== request) return;
    showToast(`加载问答记录失败: ${err.message}`, "error");
  } finally {
    if (current === request) loading.value = false;
  }
}

watch(
  () => [props.sessionId, props.draft],
  async ([sid, d]) => {
    if (sid) {
      await loadSession(sid);
    } else if (d) {
      initFromDraft(d);
    }
  },
  { immediate: true }
);

async function saveMetaChanges() {
  if (!session.value) return;
  const tags = tagsInput.value
    .split(/[,，\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  try {
    const updated = await apiJson(`/api/qa/sessions/${session.value.id}`, "PATCH", {
      title: titleInput.value.trim(),
      category: categoryInput.value.trim(),
      tags,
      context_mode: selectedContextMode.value,
      default_model: selectedModel.value,
    });
    session.value = { ...session.value, ...updated };
    notifyQaChanged();
  } catch (err) {
    showToast(`更新会话信息失败: ${err.message}`, "error");
  }
}

async function togglePin() {
  if (!session.value) return;
  try {
    const updated = await apiJson(`/api/qa/sessions/${session.value.id}`, "PATCH", {
      pinned: !session.value.pinned,
    });
    session.value = { ...session.value, ...updated };
    notifyQaChanged();
    showToast(updated.pinned ? "已置顶该条问答" : "已取消置顶", "info");
  } catch (err) {
    showToast(`操作失败: ${err.message}`, "error");
  }
}

async function onDelete() {
  if (!session.value) return;
  if (!confirm(`确定删除这条问答记录「${session.value.title || "未命名问答"}」吗？`)) return;
  try {
    await api(`/api/qa/sessions/${session.value.id}`, { method: "DELETE" });
    const removedId = session.value.id;
    session.value = null;
    messages.value = [];
    notifyQaChanged();
    showToast("问答记录已删除", "success");
    emit("deleted", removedId);
  } catch (err) {
    showToast(`删除失败: ${err.message}`, "error");
  }
}

async function onRefreshModels() {
  refreshingModels.value = true;
  await refreshAvailableModels(false);
  refreshingModels.value = false;
}

function collectTurn(answer) {
  const qid = answer.context_refs?.question_id;
  const question = [...messages.value].reverse().find(m =>
    m.role === "user" && m.id < answer.id && (!qid || qid === m.id)
  );
  const preview = question
    ? `提问\n\n${question.content}\n\n回答\n\n${answer.content}`
    : answer.content;
  collect("qa", answer.id, question?.content || session.value?.title, preview);
}

async function copyAnswer(text) {
  const ok = await copyToClipboard(text);
  showToast(ok ? "已复制回答内容" : "复制失败", ok ? "success" : "error");
}

async function sendQuestion() {
  const q = questionInput.value.trim();
  if (!q || streaming.value) return;

  const model = selectedModel.value || store.meta.llm_model || "deepseek-chat";
  setLastUsedQaModel(model);

  streaming.value = true;
  liveReasoning.value = "";
  liveContent.value = "";
  liveModel.value = model;

  try {
    // 若当前处于草稿模式，先创建持久化会话
    if (!session.value) {
      const d = props.draft || {};
      const tags = tagsInput.value
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await apiJson("/api/qa/sessions", "POST", {
        title: titleInput.value.trim(),
        source_type: d.sourceType || (d.summaryId ? "summary_quote" : "group_qa"),
        category: categoryInput.value.trim(),
        tags,
        summary_id: d.summaryId ?? null,
        group_ids: d.groupIds || [],
        quoted_text: d.quotedText || "",
        quote_section: d.quoteSection || "",
        context_mode: selectedContextMode.value,
        default_model: model,
      });
      session.value = created;
      titleInput.value = created.title || "";
      categoryInput.value = created.category || "";
      tagsInput.value = (created.tags || []).join(", ");
      emit("sessionCreated", created);
    }

    const sid = session.value.id;
    const turnQuote = pendingTurnQuote.value.trim();
    questionInput.value = "";
    pendingTurnQuote.value = "";

    let streamError = "";
    await streamSsePost(
      `/api/qa/sessions/${sid}/ask`,
      {
        question: q,
        model,
        quoted_text: turnQuote,
        context_mode: selectedContextMode.value,
        group_ids: session.value.group_ids || props.draft?.groupIds || [],
      },
      {
        onEvent(ev) {
          if (ev.type === "meta" && ev.user_message) {
            messages.value.push(ev.user_message);
            if (!titleInput.value.trim()) {
              titleInput.value = q.slice(0, 48) + (q.length > 48 ? "…" : "");
            }
            scrollToBottom();
          } else if (ev.type === "reasoning" && ev.delta) {
            liveReasoning.value += ev.delta;
            scrollToBottom();
          } else if (ev.type === "content" && ev.delta) {
            liveContent.value += ev.delta;
            scrollToBottom();
          } else if (ev.type === "done" && ev.assistant_message) {
            messages.value.push(ev.assistant_message);
            liveReasoning.value = "";
            liveContent.value = "";
            if (ev.session) {
              session.value = ev.session;
              titleInput.value = ev.session.title || titleInput.value;
            }
            notifyQaChanged();
            scrollToBottom();
          } else if (ev.type === "error") {
            streamError = ev.message || "模型生成失败";
          }
        },
      }
    );

    if (streamError) {
      showToast(`AI 回答异常: ${streamError}`, "error");
    }
  } catch (err) {
    showToast(`发送失败: ${err.message}`, "error");
  } finally {
    streaming.value = false;
    liveReasoning.value = "";
    liveContent.value = "";
  }
}

function onComposerKeydown(e) {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendQuestion();
  }
}

defineExpose({
  attachFollowupQuote(quoteText) {
    pendingTurnQuote.value = quoteText || "";
  },
});
</script>

<template>
  <div class="qa-thread-shell">
    <!-- 顶部标题、分类标签与操作栏 -->
    <div class="qa-thread-header">
      <div class="qa-thread-header-top">
        <input
          v-model="titleInput"
          type="text"
          class="qa-title-input"
          placeholder="问答主题（留空将自动按首问生成）"
          @blur="saveMetaChanges"
          @keydown.enter="$event.target.blur()"
        />
        <div class="reader-actions" style="flex-shrink: 0;">
          <button
            v-if="session"
            type="button"
            class="btn btn-ghost btn-sm"
            :title="session.pinned ? '取消置顶' : '置顶会话'"
            @click="togglePin"
          >
            {{ session.pinned ? "⭐ 已置顶" : "☆ 置顶" }}
          </button>
          <button
            v-if="activeSummaryId"
            type="button"
            class="btn btn-secondary btn-sm"
            title="回到这篇关联的日报归档"
            @click="openArchiveInTab(activeSummaryId)"
          >
            📖 原日报
          </button>
          <button
            v-if="showJumpToHistory && session"
            type="button"
            class="btn btn-ghost btn-sm"
            title="在左侧「历史提问库」中全屏查看"
            @click="emit('jumpToHistory', session.id)"
          >
            🗂️ 提问库
          </button>
          <a
            v-if="session"
            class="btn btn-ghost btn-sm"
            :href="`/api/qa/sessions/${session.id}/export`"
            download
            title="导出本段多轮问答为 Markdown"
          >
            ⬇️ .md
          </a>
          <button
            v-if="session"
            type="button"
            class="btn btn-danger btn-sm"
            title="删除这条问答记录"
            @click="onDelete"
          >
            🗑️
          </button>
          <button
            v-if="showCloseButton"
            type="button"
            class="btn btn-ghost btn-sm"
            @click="emit('close')"
          >
            ✕
          </button>
        </div>
      </div>

      <div class="qa-thread-meta-row">
        <span class="pill pill-info pill-compact">
          {{ SOURCE_LABELS[session?.source_type || draft?.sourceType || "summary_quote"] || "💬 AI 追问" }}
        </span>
        <span v-if="activeSummaryTitle" class="muted">📄 {{ activeSummaryTitle }}</span>
        <input
          v-model="categoryInput"
          type="text"
          class="qa-inline-input"
          placeholder="专题分类（如 投研）"
          @blur="saveMetaChanges"
        />
        <input
          v-model="tagsInput"
          type="text"
          class="qa-inline-input"
          style="max-width: 190px;"
          placeholder="标签（逗号分隔，如 东瑞,风控）"
          @blur="saveMetaChanges"
        />
      </div>
    </div>

    <!-- 引用原文卡片 -->
    <div v-if="activeQuoteText" class="qa-quote-banner">
      <div class="qa-quote-banner-head">
        <span>📌 引用自日报{{ activeQuoteSection ? ` · ${activeQuoteSection}` : "" }}</span>
      </div>
      <div class="qa-quote-banner-body">{{ activeQuoteText }}</div>
    </div>

    <!-- 多轮对话阅读工具条：篇内筛词 + 折叠全部回答 + 轮次目录速跳 -->
    <div v-if="showReadingBar" class="qa-reading-bar">
      <div class="qa-reading-row">
        <input
          v-model="turnFilter"
          type="text"
          class="qa-reading-search"
          placeholder="🔍 筛查本会话轮次（空格分隔多词）..."
          aria-label="筛查本会话轮次"
          @keydown.esc="turnFilter = ''"
        />
        <span v-if="filterTerms.length" class="small muted">
          命中 <strong>{{ filteredTurns.length }}</strong> / {{ turns.length }} 轮
        </span>
        <button
          v-if="turnFilter"
          type="button"
          class="kb-link"
          @click="turnFilter = ''"
        >
          清空
        </button>
        <button
          type="button"
          class="reading-tool-btn"
          :title="allAnswersCollapsed ? '展开全部轮次的 AI 回答' : '折叠全部长回答，快速浏览所有提问'"
          @click="toggleAllAnswersCollapse"
        >
          {{ allAnswersCollapsed ? "📂 展开回答" : "📁 折叠回答" }}
        </button>
        <button
          type="button"
          class="reading-tool-btn"
          :disabled="prevTurnScrollTop === null"
          title="返回跳转前刚才阅读的轮次位置"
          @click="jumpPrevTurn"
        >
          ↩ 上一轮
        </button>
      </div>
      <div v-if="filteredTurns.length >= 2" class="qa-turn-pills">
        <button
          v-for="t in filteredTurns"
          :key="t.key"
          type="button"
          class="qa-turn-pill"
          :class="{ active: activeTurnAnchor === t.anchorId }"
          :title="`Q${t.turnNumber}: ${t.userMsg?.content || t.questionPreview}`"
          @click="jumpToTurn(t)"
        >
          <strong>Q{{ t.turnNumber }}</strong> {{ t.questionPreview }}
        </button>
      </div>
    </div>

    <!-- 多轮消息流 -->
    <div ref="scrollEl" class="qa-messages-scroll">
      <div v-if="loading" class="empty-state" style="padding: 40px 0;">
        ⏳ 正在加载历史对话...
      </div>

      <div v-else-if="!messages.length && !streaming" class="empty-state" style="padding: 40px 16px;">
        <div style="font-size: 30px; margin-bottom: 8px;">💡</div>
        <div style="font-weight: 600; color: #0f172a; margin-bottom: 6px;">
          {{ activeQuoteText ? "已锁定引用内容，选好模型直接追问！" : "开始你的多轮 AI 追问" }}
        </div>
        <div class="muted small">
          支持自由切换不同模型（如 DeepSeek / 深度推理模型），所有多轮问答都会自动保存并关联到本篇日报与左侧「历史提问库」。
        </div>
      </div>

      <template v-else>
        <div v-if="filterTerms.length && !filteredTurns.length" class="reader-filter-empty">
          <div>未在本会话中找到包含「<strong>{{ turnFilter }}</strong>」的轮次</div>
          <button type="button" class="btn btn-secondary btn-sm" @click="turnFilter = ''">清空筛选</button>
        </div>

        <div
          v-for="turn in filteredTurns"
          :id="turn.anchorId"
          :key="turn.key"
          class="qa-turn-block"
        >
          <div v-if="turn.userMsg" class="qa-turn-user">
            <div v-if="turn.userMsg.quoted_text" class="qa-turn-quote">📌 引用：{{ turn.userMsg.quoted_text }}</div>
            <div style="white-space: pre-wrap;" v-html="renderQuestionHtml(turn.userMsg.content)"></div>
            <div class="qa-turn-meta">
              <span class="qa-turn-num">Q{{ turn.turnNumber }}</span>
              <button class="kb-link" type="button" @click="pinTurn(turn)">
                {{ isTurnPinned(turn) ? "📌 已钉对照" : "📌 对照本轮" }}
              </button>
              <button class="kb-link" type="button" @click="collect('qa', turn.userMsg.id, turn.userMsg.content, turn.userMsg.content)">☆ 收藏提问</button>
              <span>{{ formatTime(turn.userMsg.created_at, store.activeTimeZone) }}</span>
            </div>
          </div>

          <div v-if="turn.assistantMsg" class="qa-turn-assistant">
            <div class="qa-turn-assistant-head">
              <span class="kb-line" style="gap: 6px;">
                <span v-if="!turn.userMsg" class="qa-turn-num">Q{{ turn.turnNumber }}</span>
                <span>🤖 <strong>{{ turn.assistantMsg.model || "AI" }}</strong></span>
              </span>
              <div class="kb-line">
                <button
                  class="kb-link"
                  type="button"
                  title="钉住本轮提问与回答到右侧并排对照"
                  @click="pinTurn(turn)"
                >
                  {{ isTurnPinned(turn) ? "📌 已钉对照" : "📌 对照" }}
                </button>
                <button
                  class="kb-link"
                  type="button"
                  @click="toggleTurnCollapse(turn.key)"
                >
                  {{ isTurnCollapsed(turn.key) ? "展开回答 ⌄" : "收起回答 ⌃" }}
                </button>
                <button class="kb-link" type="button" @click="collectTurn(turn.assistantMsg)">☆ 收藏本轮</button>
                <span v-if="turn.assistantMsg.total_tokens">⚡ {{ turn.assistantMsg.total_tokens.toLocaleString() }} Token</span>
                <span v-if="turn.assistantMsg.context_refs?.matched_messages">
                  💬 参考 {{ turn.assistantMsg.context_refs.matched_messages }} 条群消息
                </span>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  style="padding: 2px 7px; font-size: 11px;"
                  @click="copyAnswer(turn.assistantMsg.content)"
                >
                  📋 复制
                </button>
              </div>
            </div>

            <div
              v-if="isTurnCollapsed(turn.key)"
              class="qa-answer-collapsed-bar"
              @click="toggleTurnCollapse(turn.key)"
            >
              <span>已折叠回答（约 {{ (turn.assistantMsg.content || "").length }} 字）</span>
              <span>点击展开 ⌄</span>
            </div>
            <template v-else>
              <details v-if="turn.assistantMsg.reasoning" class="qa-reasoning-box">
                <summary>💭 查看深度思考过程 ({{ turn.assistantMsg.reasoning.length }} 字)</summary>
                <div class="qa-reasoning-body">{{ turn.assistantMsg.reasoning }}</div>
              </details>

              <article class="markdown-body" v-html="renderAnswerHtml(turn.assistantMsg.content)"></article>
            </template>
          </div>
        </div>

        <!-- 实时流式生成气泡 -->
        <div v-if="streaming" class="qa-turn-assistant">
          <div class="qa-turn-assistant-head">
            <span style="display: inline-flex; align-items: center; gap: 6px;">
              <span class="qa-streaming-dot"></span>
              🤖 <strong>{{ liveModel }}</strong> 正在生成...
            </span>
          </div>
          <details v-if="liveReasoning" class="qa-reasoning-box" open>
            <summary>💭 正在深度思考...</summary>
            <div class="qa-reasoning-body">{{ liveReasoning }}</div>
          </details>
          <article
            v-if="liveContent"
            class="markdown-body"
            v-html="renderMarkdown(liveContent)"
          ></article>
          <div v-else-if="!liveReasoning" class="muted small">正在检索上下文并连接模型...</div>
        </div>
      </template>
    </div>

    <!-- 底部提问栏：选模型 + 选上下文模式 + 输入框 -->
    <div class="qa-composer">
      <div v-if="pendingTurnQuote" class="qa-turn-quote" style="margin-bottom: 0; display: flex; justify-content: space-between; gap: 8px;">
        <span>📌 本轮追加引用：{{ pendingTurnQuote.slice(0, 110) }}{{ pendingTurnQuote.length > 110 ? "…" : "" }}</span>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          style="padding: 0 6px; font-size: 11px;"
          @click="pendingTurnQuote = ''"
        >
          ✕
        </button>
      </div>

      <div class="qa-composer-controls">
        <select v-model="selectedModel" title="选择本次回答使用的 AI 模型（支持每轮自由切换）">
          <option v-for="m in modelOptions" :key="m" :value="m">🤖 {{ m }}</option>
        </select>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :disabled="refreshingModels"
          title="从 Magpie 实时拉取全部可用模型"
          @click="onRefreshModels"
        >
          {{ refreshingModels ? "拉取中..." : "🔄 刷新模型" }}
        </button>
        <select v-model="selectedContextMode" title="选择回答参考范围" @change="saveMetaChanges">
          <option value="hybrid">🧠 日报+群聊+深度分析（推荐）</option>
          <option value="chat_strict">📚 严格群聊原文溯源</option>
          <option value="cross_group">🌐 跨群联合检索分析</option>
        </select>
      </div>

      <div class="qa-composer-input-row">
        <textarea
          v-model="questionInput"
          rows="2"
          placeholder="输入你的追问（Enter 发送，Shift+Enter 换行）..."
          :disabled="streaming"
          @keydown="onComposerKeydown"
        ></textarea>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="streaming || !questionInput.trim()"
          @click="sendQuestion"
        >
          {{ streaming ? "生成中..." : "🚀 发送" }}
        </button>
      </div>
    </div>
  </div>
</template>
