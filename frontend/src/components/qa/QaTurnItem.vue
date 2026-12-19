<script setup>
import { computed } from "vue";
import { collect } from "@/core/knowledge";
import { highlightHtmlKeywords, renderMarkdown } from "@/core/markdown";
import { showToast, store } from "@/core/store";
import { formatTime } from "@/core/time";
import { copyToClipboard, escapeHtml } from "@/core/utils";

const props = defineProps({
  turn: { type: Object, required: true },
  filterTerms: { type: Array, default: () => [] },
  collapsed: { type: Boolean, default: false },
  pinned: { type: Boolean, default: false },
});

const emit = defineEmits(["pin", "toggle-collapse", "collect-turn"]);

const questionHtml = computed(() => {
  const safe = escapeHtml(String(props.turn.userMsg?.content || "")).replace(/\n/g, "<br>");
  return props.filterTerms.length ? highlightHtmlKeywords(safe, props.filterTerms) : safe;
});

const answerHtml = computed(() => {
  const html = renderMarkdown(props.turn.assistantMsg?.content || "");
  return props.filterTerms.length ? highlightHtmlKeywords(html, props.filterTerms) : html;
});

async function copyAnswer(text) {
  const ok = await copyToClipboard(text);
  showToast(ok ? "已复制回答内容" : "复制失败", ok ? "success" : "error");
}
</script>

<template>
  <div :id="turn.anchorId" class="qa-turn-block">
    <div v-if="turn.userMsg" class="qa-turn-user">
      <div v-if="turn.userMsg.quoted_text" class="qa-turn-quote">📌 引用：{{ turn.userMsg.quoted_text }}</div>
      <div style="white-space: pre-wrap;" v-html="questionHtml"></div>
      <div class="qa-turn-meta">
        <span class="qa-turn-num">Q{{ turn.turnNumber }}</span>
        <button class="kb-link" type="button" @click="emit('pin', turn)">
          {{ pinned ? "📌 已钉对照" : "📌 对照本轮" }}
        </button>
        <button
          class="kb-link"
          type="button"
          @click="collect('qa', turn.userMsg.id, turn.userMsg.content, turn.userMsg.content)"
        >
          ☆ 收藏提问
        </button>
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
            @click="emit('pin', turn)"
          >
            {{ pinned ? "📌 已钉对照" : "📌 对照" }}
          </button>
          <button class="kb-link" type="button" @click="emit('toggle-collapse', turn.key)">
            {{ collapsed ? "展开回答 ⌄" : "收起回答 ⌃" }}
          </button>
          <button class="kb-link" type="button" @click="emit('collect-turn', turn.assistantMsg)">
            ☆ 收藏本轮
          </button>
          <span v-if="turn.assistantMsg.total_tokens">
            ⚡ {{ turn.assistantMsg.total_tokens.toLocaleString() }} Token
          </span>
          <span v-if="turn.assistantMsg.context_refs?.matched_profiles">
            👤 参考 {{ turn.assistantMsg.context_refs.matched_profiles }} 份群友画像
          </span>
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
        v-if="collapsed"
        class="qa-answer-collapsed-bar"
        @click="emit('toggle-collapse', turn.key)"
      >
        <span>已折叠回答（约 {{ (turn.assistantMsg.content || "").length }} 字）</span>
        <span>点击展开 ⌄</span>
      </div>
      <template v-else>
        <details v-if="turn.assistantMsg.reasoning" class="qa-reasoning-box">
          <summary>💭 查看深度思考过程 ({{ turn.assistantMsg.reasoning.length }} 字)</summary>
          <div class="qa-reasoning-body">{{ turn.assistantMsg.reasoning }}</div>
        </details>

        <article class="markdown-body" v-html="answerHtml"></article>
      </template>
    </div>
  </div>
</template>
