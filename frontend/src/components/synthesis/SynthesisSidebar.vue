<script setup>
import { store } from "@/core/store";
import { formatTime } from "@/core/time";

defineProps({
  filterMode: { type: String, default: "" },
  filterPinned: { type: Boolean, default: false },
  filterKeyword: { type: String, default: "" },
  loading: { type: Boolean, default: false },
  items: { type: Array, default: () => [] },
  total: { type: Number, default: 0 },
  activeId: { type: Number, default: null },
});

const emit = defineEmits([
  "update:filterMode",
  "update:filterPinned",
  "update:filterKeyword",
  "select",
  "create",
]);
</script>

<template>
  <aside class="syn-sidebar">
    <div class="card syn-filter-box">
      <input
        :value="filterKeyword"
        type="text"
        aria-label="搜索知识整合"
        placeholder="搜索标题、专题或正文..."
        @input="emit('update:filterKeyword', $event.target.value)"
      />
      <div class="syn-mode-tabs">
        <button
          type="button"
          class="syn-chip"
          :class="{ active: filterMode === '' }"
          @click="emit('update:filterMode', '')"
        >
          全部 ({{ total }})
        </button>
        <button
          type="button"
          class="syn-chip"
          :class="{ active: filterMode === 'period' }"
          @click="emit('update:filterMode', 'period')"
        >
          📅 周期综述
        </button>
        <button
          type="button"
          class="syn-chip"
          :class="{ active: filterMode === 'topic' }"
          @click="emit('update:filterMode', 'topic')"
        >
          🧭 专题整合
        </button>
        <button
          type="button"
          class="syn-chip"
          :class="{ active: filterPinned }"
          @click="emit('update:filterPinned', !filterPinned)"
        >
          📌 仅看置顶
        </button>
      </div>
    </div>

    <div class="syn-list">
      <div v-if="loading && !items.length" class="card small muted" style="padding: 16px; text-align: center">
        加载中…
      </div>
      <div v-else-if="!items.length" class="card empty-state" style="padding: 20px">
        <p class="muted small">还没有跨日报知识整合记录。</p>
        <button type="button" class="btn btn-primary btn-sm" style="margin-top: 8px" @click="emit('create')">
          立即创建第一份整合
        </button>
      </div>
      <button
        v-for="item in items"
        v-else
        :key="item.id"
        type="button"
        class="syn-list-item"
        :class="{ active: activeId === item.id }"
        @click="emit('select', item.id)"
      >
        <div class="kb-line">
          <span class="pill pill-info pill-compact">
            {{ item.mode === "topic" ? "专题" : "周期" }}
          </span>
          <span v-if="item.pinned" class="small">📌</span>
          <span class="small muted" style="margin-left: auto">{{ item.source_count }} 份素材</span>
        </div>
        <div class="syn-list-title">{{ item.title }}</div>
        <div class="small muted">
          {{ item.period_label || item.topic_query || (item.group_names || []).join("、") }}
        </div>
        <div class="small muted">
          {{ formatTime(item.updated_at || item.created_at, store.activeTimeZone) }} · {{ item.total_tokens }} Token
        </div>
      </button>
    </div>
  </aside>
</template>
