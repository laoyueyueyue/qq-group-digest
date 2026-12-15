<script setup>
import { computed, ref } from "vue";
import { compareStore, setCompareOpen } from "@/core/reading";

const props = defineProps({
  toc: { type: Array, default: () => [] },
  filterKeyword: { type: String, default: "" },
  filterStats: {
    type: Object,
    default: () => ({ active: false, matchedCount: 0, totalCount: 0 }),
  },
  activeId: { type: String, default: "" },
  hasPrevJump: { type: Boolean, default: false },
  allCollapsed: { type: Boolean, default: false },
  canPinWhole: { type: Boolean, default: false },
  wholePinned: { type: Boolean, default: false },
  pinnable: { type: Boolean, default: true },
  pinnedIds: { type: Array, default: () => [] },
  placeholder: { type: String, default: "篇内筛词（空格分隔多词）..." },
});

const emit = defineEmits([
  "update:filterKeyword",
  "jump",
  "jumpPrev",
  "toggleAllCollapse",
  "pinItem",
  "pinWhole",
]);

const railCollapsed = ref(false);

const pinnedSet = computed(() => new Set(props.pinnedIds || []));

const visibleToc = computed(() => {
  if (!props.filterStats?.active) return props.toc || [];
  return (props.toc || []).filter((item) => item.matched !== false);
});

function onInput(ev) {
  emit("update:filterKeyword", ev.target.value);
}

function clearFilter() {
  emit("update:filterKeyword", "");
}
</script>

<template>
  <aside
    class="reading-outline"
    :class="{ 'is-collapsed': railCollapsed }"
    aria-label="篇内大纲与筛选"
  >
    <div v-if="railCollapsed" class="reading-outline-mini">
      <button
        type="button"
        class="btn btn-secondary btn-sm"
        title="展开右侧大纲与篇内筛选"
        @click="railCollapsed = false"
      >
        📑 大纲 ({{ (toc || []).length }})
      </button>
    </div>

    <div v-else class="reading-outline-card">
      <div class="reading-outline-head">
        <span class="reading-outline-title">📑 篇内大纲</span>
        <button
          type="button"
          class="kb-link"
          title="收起大纲栏"
          @click="railCollapsed = true"
        >
          收起
        </button>
      </div>

      <!-- 篇内即时筛词 -->
      <div class="reading-filter-box">
        <input
          :value="filterKeyword"
          type="text"
          class="reading-filter-input"
          :placeholder="placeholder"
          aria-label="篇内关键词筛选"
          @input="onInput"
          @keydown.esc="clearFilter"
        />
        <button
          v-if="filterKeyword"
          type="button"
          class="reading-filter-clear"
          title="清空筛选"
          @click="clearFilter"
        >
          ✕
        </button>
      </div>

      <div v-if="filterStats?.active" class="reading-filter-status">
        <span v-if="filterStats.matchedCount > 0">
          命中 <strong>{{ filterStats.matchedCount }}</strong> / {{ filterStats.totalCount }} 条
        </span>
        <span v-else class="kb-error">未命中任何条目</span>
        <button type="button" class="kb-link" @click="clearFilter">重置</button>
      </div>

      <!-- 一键折叠 / 返回上一处 / 钉住整篇 -->
      <div class="reading-outline-tools">
        <button
          type="button"
          class="reading-tool-btn"
          :title="allCollapsed ? '展开所有条目卡片' : '将所有条目缩为紧凑标题清单，只点开想看的那几条'"
          @click="emit('toggleAllCollapse')"
        >
          {{ allCollapsed ? "📂 全展开" : "📁 全折叠" }}
        </button>
        <button
          type="button"
          class="reading-tool-btn"
          :disabled="!hasPrevJump"
          title="跳回点击大纲前刚才所在的位置"
          @click="emit('jumpPrev')"
        >
          ↩ 上一处
        </button>
        <button
          v-if="canPinWhole"
          type="button"
          class="reading-tool-btn"
          :class="{ active: wholePinned }"
          title="将整篇钉到右侧分屏对照（方便跨日报对照）"
          @click="emit('pinWhole')"
        >
          {{ wholePinned ? "📌 已钉整篇" : "📌 钉整篇" }}
        </button>
        <button
          v-if="compareStore.items.length && !compareStore.open"
          type="button"
          class="reading-tool-btn active"
          @click="setCompareOpen(true)"
        >
          📌 对照({{ compareStore.items.length }})
        </button>
      </div>

      <!-- 可滚动目录项 -->
      <nav v-if="visibleToc.length" class="reading-outline-list">
        <div
          v-for="item in visibleToc"
          :key="item.id"
          class="reading-outline-row"
          :class="[
            item.level === 'topic' ? 'is-topic' : 'is-section',
            { 'is-active': activeId === item.id, 'is-pinned': pinnedSet.has(item.id) },
          ]"
        >
          <button
            type="button"
            class="reading-outline-link"
            :title="item.fullTitle || item.label"
            @click="emit('jump', item.id)"
          >
            {{ item.label }}
          </button>
          <button
            v-if="pinnable"
            type="button"
            class="reading-outline-pin"
            :class="{ active: pinnedSet.has(item.id) }"
            :title="pinnedSet.has(item.id) ? '已在右侧对照栏中（点击定位或取消）' : '直接钉住此条到右侧对照栏'"
            @click.stop="emit('pinItem', item.id)"
          >
            📌
          </button>
        </div>
      </nav>
      <div v-else class="small muted" style="padding: 8px 4px; text-align: center;">
        {{ filterStats?.active ? "没有匹配的目录项" : "当前内容无分段目录" }}
      </div>
    </div>
  </aside>
</template>
