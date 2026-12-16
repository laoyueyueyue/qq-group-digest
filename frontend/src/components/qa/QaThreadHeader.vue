<script setup>
import { openArchiveInTab } from "@/core/store";

const SOURCE_LABELS = {
  summary_quote: "📝 日报引用追问",
  group_qa: "💬 单群记录问答",
  cross_group_qa: "🌐 跨群联合问答",
};

defineProps({
  session: { type: Object, default: null },
  draft: { type: Object, default: null },
  title: { type: String, default: "" },
  category: { type: String, default: "" },
  tags: { type: String, default: "" },
  activeSummaryId: { type: Number, default: null },
  activeSummaryTitle: { type: String, default: "" },
  showCloseButton: { type: Boolean, default: false },
  showJumpToHistory: { type: Boolean, default: false },
});

const emit = defineEmits([
  "update:title",
  "update:category",
  "update:tags",
  "save-meta",
  "toggle-pin",
  "delete",
  "close",
  "jump-to-history",
]);
</script>

<template>
  <div class="qa-thread-header">
    <div class="qa-thread-header-top">
      <input
        :value="title"
        type="text"
        class="qa-title-input"
        placeholder="问答主题（留空将自动按首问生成）"
        @input="emit('update:title', $event.target.value)"
        @blur="emit('save-meta')"
        @keydown.enter="$event.target.blur()"
      />
      <div class="reader-actions" style="flex-shrink: 0;">
        <button
          v-if="session"
          type="button"
          class="btn btn-ghost btn-sm"
          :title="session.pinned ? '取消置顶' : '置顶会话'"
          @click="emit('toggle-pin')"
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
          @click="emit('jump-to-history', session.id)"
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
          @click="emit('delete')"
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
        :value="category"
        type="text"
        class="qa-inline-input"
        placeholder="专题分类（如 投研）"
        @input="emit('update:category', $event.target.value)"
        @blur="emit('save-meta')"
      />
      <input
        :value="tags"
        type="text"
        class="qa-inline-input"
        style="max-width: 190px;"
        placeholder="标签（逗号分隔，如 算力,风控）"
        @input="emit('update:tags', $event.target.value)"
        @blur="emit('save-meta')"
      />
    </div>
  </div>
</template>
