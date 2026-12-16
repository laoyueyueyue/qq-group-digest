<script setup>
defineProps({
  modelOptions: { type: Array, default: () => [] },
  selectedModel: { type: String, default: "" },
  selectedContextMode: { type: String, default: "hybrid" },
  question: { type: String, default: "" },
  pendingQuote: { type: String, default: "" },
  streaming: { type: Boolean, default: false },
  refreshingModels: { type: Boolean, default: false },
});

const emit = defineEmits([
  "update:selectedModel",
  "update:selectedContextMode",
  "update:question",
  "clear-quote",
  "refresh-models",
  "context-mode-change",
  "send",
]);

function onKeydown(e) {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    emit("send");
  }
}
</script>

<template>
  <div class="qa-composer">
    <div
      v-if="pendingQuote"
      class="qa-turn-quote"
      style="margin-bottom: 0; display: flex; justify-content: space-between; gap: 8px;"
    >
      <span>📌 本轮追加引用：{{ pendingQuote.slice(0, 110) }}{{ pendingQuote.length > 110 ? "…" : "" }}</span>
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        style="padding: 0 6px; font-size: 11px;"
        @click="emit('clear-quote')"
      >
        ✕
      </button>
    </div>

    <div class="qa-composer-controls">
      <select
        :value="selectedModel"
        title="选择本次回答使用的 AI 模型（支持每轮自由切换）"
        @change="emit('update:selectedModel', $event.target.value)"
      >
        <option v-for="m in modelOptions" :key="m" :value="m">🤖 {{ m }}</option>
      </select>
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        :disabled="refreshingModels"
        title="从 Magpie 实时拉取全部可用模型"
        @click="emit('refresh-models')"
      >
        {{ refreshingModels ? "拉取中..." : "🔄 刷新模型" }}
      </button>
      <select
        :value="selectedContextMode"
        title="选择回答参考范围"
        @change="emit('update:selectedContextMode', $event.target.value); emit('context-mode-change')"
      >
        <option value="hybrid">🧠 日报+群聊+深度分析（推荐）</option>
        <option value="chat_strict">📚 严格群聊原文溯源</option>
        <option value="cross_group">🌐 跨群联合检索分析</option>
      </select>
    </div>

    <div class="qa-composer-input-row">
      <textarea
        :value="question"
        rows="2"
        placeholder="输入你的追问（Enter 发送，Shift+Enter 换行）..."
        :disabled="streaming"
        @input="emit('update:question', $event.target.value)"
        @keydown="onKeydown"
      ></textarea>
      <button
        type="button"
        class="btn btn-primary"
        :disabled="streaming || !question.trim()"
        @click="emit('send')"
      >
        {{ streaming ? "生成中..." : "🚀 发送" }}
      </button>
    </div>
  </div>
</template>
