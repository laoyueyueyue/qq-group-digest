<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ChatAvatar from "@/components/ChatAvatar.vue";
import { NEW_MSG_THRESHOLD_PRESETS, selectMembersByNewThreshold } from "@/core/profiles";

const PAGE_SIZE = 40;

const props = defineProps({
  loading: Boolean,
  items: { type: Array, default: () => [] },
  summary: {
    type: Object,
    default: () => ({
      total_members: 0,
      qualified_members: 0,
      profiled_members: 0,
      unprofiled_qualified_members: 0,
      has_new_members: 0,
    }),
  },
  activeSenderId: { type: String, default: "" },
  selectedIds: { type: Object, required: true }, // Set
  filterMode: { type: String, default: "all" },
  sortBy: { type: String, default: "effective" },
  keyword: { type: String, default: "" },
  batchMode: { type: Boolean, default: false },
});

const emit = defineEmits([
  "update:filterMode",
  "update:sortBy",
  "update:keyword",
  "update:batchMode",
  "select",
  "toggle-check",
  "select-all-qualified",
  "select-by-new-threshold",
  "clear-checks",
  "batch-generate",
]);

const newMsgThreshold = ref(30);
const matchedNewThresholdCount = computed(
  () => selectMembersByNewThreshold(props.items, newMsgThreshold.value).length
);

const filterTabs = computed(() => {
  const s = props.summary || {};
  const total = Number(s.total_members || 0);
  const profiled = Number(s.profiled_members || 0);
  const unprofiledQualified =
    s.unprofiled_qualified_members !== undefined
      ? Number(s.unprofiled_qualified_members || 0)
      : Math.max(0, Number(s.qualified_members || 0) - profiled);
  const hasNew = Number(s.has_new_members || 0);
  return [
    { key: "all", label: "全部", count: total },
    { key: "profiled", label: "已建档", count: profiled },
    { key: "qualified_unprofiled", label: "待建", count: unprofiledQualified },
    { key: "has_new", label: "有更新", count: hasNew },
  ];
});

function toggleBatchMode() {
  const next = !props.batchMode;
  emit("update:batchMode", next);
  if (!next && props.selectedIds?.size > 0) {
    emit("clear-checks");
  }
}

const listEl = ref(null);
const visibleCount = ref(PAGE_SIZE);
const avatarUnlocked = ref(new Set());
const hasIntersectionObserver = typeof window !== "undefined" && "IntersectionObserver" in window;

const visibleItems = computed(() => (props.items || []).slice(0, visibleCount.value));
const remainingCount = computed(() => Math.max(0, (props.items || []).length - visibleItems.value.length));

let observer = null;
const observedEls = new Map();

function shouldDeferAvatar(senderId) {
  if (!hasIntersectionObserver) return false;
  return !avatarUnlocked.value.has(senderId);
}

function setupObserver() {
  if (!hasIntersectionObserver || !listEl.value) return;
  observer?.disconnect();
  observer = new IntersectionObserver(
    (entries) => {
      let changed = false;
      const next = new Set(avatarUnlocked.value);
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const sid = entry.target?.dataset?.senderId;
        if (sid && !next.has(sid)) {
          next.add(sid);
          changed = true;
        }
        observer?.unobserve(entry.target);
      }
      if (changed) avatarUnlocked.value = next;
    },
    {
      root: listEl.value,
      rootMargin: "120px 0px",
      threshold: 0.01,
    }
  );
  for (const [sid, el] of observedEls.entries()) {
    if (el && !avatarUnlocked.value.has(sid)) {
      observer.observe(el);
    }
  }
}

function bindRowEl(senderId, el) {
  const prev = observedEls.get(senderId);
  if (prev === el) return;
  if (prev && prev !== el) {
    observer?.unobserve(prev);
  }
  if (el) {
    observedEls.set(senderId, el);
    if (observer && !avatarUnlocked.value.has(senderId)) {
      observer.observe(el);
    }
  } else {
    observedEls.delete(senderId);
  }
}

function loadMore() {
  if (remainingCount.value <= 0) return;
  visibleCount.value = Math.min((props.items || []).length, visibleCount.value + PAGE_SIZE);
}

function onListScroll(e) {
  const el = e.target;
  if (!el || remainingCount.value <= 0) return;
  if (el.scrollHeight - el.scrollTop - el.clientHeight < 220) {
    loadMore();
  }
}

function ensureActiveVisible() {
  if (!props.activeSenderId || !props.items?.length) return;
  const idx = props.items.findIndex((m) => m.sender_id === props.activeSenderId);
  if (idx >= visibleCount.value) {
    visibleCount.value = Math.min(props.items.length, idx + 12);
  }
}

watch(
  () => [props.filterMode, props.sortBy, props.keyword],
  () => {
    visibleCount.value = PAGE_SIZE;
    ensureActiveVisible();
    if (listEl.value) listEl.value.scrollTop = 0;
  }
);

watch(
  () => props.activeSenderId,
  () => ensureActiveVisible(),
  { immediate: true }
);

watch(
  () => [props.loading, props.items?.length || 0],
  async ([isLoading, len]) => {
    if (!isLoading && len > 0) {
      ensureActiveVisible();
      await nextTick();
      setupObserver();
    }
  }
);

onMounted(() => {
  setupObserver();
});

onBeforeUnmount(() => {
  observer?.disconnect();
  observer = null;
  observedEls.clear();
});
</script>

<template>
  <aside class="prof-sidebar">
    <div class="card prof-filter-box">
      <div class="prof-filter-pills" role="tablist" aria-label="成员状态筛选">
        <button
          v-for="tab in filterTabs"
          :key="tab.key"
          type="button"
          class="prof-filter-pill"
          :class="{ active: filterMode === tab.key }"
          @click="emit('update:filterMode', tab.key)"
        >
          <span>{{ tab.label }}</span>
          <span class="prof-pill-count">{{ tab.count }}</span>
        </button>
      </div>

      <div class="prof-search-sort-row">
        <input
          :value="keyword"
          type="text"
          class="prof-search-input"
          placeholder="搜索昵称 / QQ / 标签..."
          aria-label="搜索群成员"
          @input="emit('update:keyword', $event.target.value)"
        />
        <select
          :value="sortBy"
          aria-label="排序方式"
          class="prof-sort-select"
          @change="emit('update:sortBy', $event.target.value)"
        >
          <option value="effective">默认排序</option>
          <option value="new_msgs">新增优先</option>
          <option value="recent">最近活跃</option>
          <option value="updated">最近更新</option>
        </select>
        <button
          type="button"
          class="prof-batch-toggle"
          :class="{ active: batchMode }"
          :aria-pressed="batchMode"
          :title="batchMode ? '退出批量选择模式' : '开启批量选择与批量生成'"
          @click="toggleBatchMode"
        >
          {{ batchMode ? "完成" : "批量" }}
        </button>
      </div>

      <div v-if="batchMode" class="prof-batch-bar">
        <div class="prof-batch-bar-left">
          <button
            v-if="selectedIds.size > 0"
            type="button"
            class="btn btn-ghost btn-sm"
            @click="emit('clear-checks')"
          >
            清空 ({{ selectedIds.size }})
          </button>
          <button
            v-else-if="filterMode !== 'has_new'"
            type="button"
            class="btn btn-ghost btn-sm"
            title="勾选当前列表所有达标成员"
            @click="emit('select-all-qualified')"
          >
            勾选达标
          </button>
          <button
            v-else
            type="button"
            class="btn btn-ghost btn-sm"
            :disabled="matchedNewThresholdCount === 0"
            :title="`仅勾选新增有效发言达到 ${newMsgThreshold} 条以上的已建档成员`"
            @click="emit('select-by-new-threshold', newMsgThreshold)"
          >
            勾选新增 ≥ {{ newMsgThreshold }} 条 ({{ matchedNewThresholdCount }})
          </button>
        </div>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="selectedIds.size === 0"
          @click="emit('batch-generate')"
        >
          批量生成<template v-if="selectedIds.size > 0"> ({{ selectedIds.size }})</template>
        </button>
      </div>

      <div v-if="batchMode && filterMode === 'has_new'" class="prof-new-threshold-bar">
        <span class="small muted">新增门槛</span>
        <div class="prof-threshold-chips" role="group" aria-label="有更新批量勾选门槛">
          <button
            v-for="th in NEW_MSG_THRESHOLD_PRESETS"
            :key="th"
            type="button"
            class="prof-threshold-chip"
            :class="{ active: newMsgThreshold === th }"
            @click="newMsgThreshold = th"
          >
            ≥{{ th }}
          </button>
        </div>
        <button
          type="button"
          class="btn btn-ghost btn-sm prof-threshold-apply"
          :disabled="matchedNewThresholdCount === 0"
          @click="emit('select-by-new-threshold', newMsgThreshold)"
        >
          套用 ({{ matchedNewThresholdCount }})
        </button>
      </div>
    </div>

    <div v-if="loading" class="card empty-state" style="padding: 28px 14px">
      加载成员列表...
    </div>

    <div v-else-if="!items.length" class="card empty-state" style="padding: 28px 14px">
      <p class="muted small">当前筛选条件下暂无群友</p>
    </div>

    <div v-else class="card prof-list-card">
      <div ref="listEl" class="prof-member-list" @scroll.passive="onListScroll">
        <div
          v-for="m in visibleItems"
          :key="m.sender_id"
          :ref="(el) => bindRowEl(m.sender_id, el)"
          :data-sender-id="m.sender_id"
          class="prof-member-item"
          :class="{ active: m.sender_id === activeSenderId, 'is-checked': batchMode && selectedIds.has(m.sender_id) }"
          @click="emit('select', m.sender_id)"
        >
          <label v-if="batchMode" class="prof-check-wrap" @click.stop>
            <input
              type="checkbox"
              :checked="selectedIds.has(m.sender_id)"
              :aria-label="`勾选 ${m.display_name}`"
              @change="emit('toggle-check', m.sender_id)"
            />
          </label>

          <ChatAvatar
            class="prof-list-avatar"
            :identifier="m.sender_id"
            :name="m.display_name"
            :defer="shouldDeferAvatar(m.sender_id)"
          />

          <div class="prof-member-info">
            <div class="prof-member-top">
              <span class="prof-member-name" :title="`${m.display_name} (${m.sender_id})`">
                <span v-if="m.pinned" class="prof-pin-mark">📌</span>{{ m.display_name }}
              </span>
              <span
                v-if="m.has_profile && m.new_effective_since_profile > 0"
                class="prof-badge prof-badge-new"
                :title="`已有画像，新增 ${m.new_effective_since_profile} 条未分析有效发言`"
              >
                +{{ m.new_effective_since_profile }} 新
              </span>
              <span v-else-if="m.has_profile" class="prof-status-done" title="已建档">
                <span class="prof-status-dot" aria-hidden="true" />已建档
              </span>
              <span v-else-if="m.qualified" class="prof-badge prof-badge-ready">待建</span>
              <span v-else class="prof-badge prof-badge-low">语料少</span>
            </div>

            <div class="prof-member-meta">
              <span>{{ m.effective_msgs }} 条有效</span>
              <span class="prof-meta-sep">·</span>
              <span>{{ m.total_chars }} 字</span>
            </div>

            <div v-if="m.one_liner" class="prof-member-oneliner" :title="m.one_liner">
              {{ m.one_liner }}
            </div>
          </div>
        </div>

        <button
          v-if="remainingCount > 0"
          type="button"
          class="btn btn-ghost btn-sm prof-load-more-btn"
          @click="loadMore"
        >
          加载更多（还有 {{ remainingCount }} 人 / 共 {{ items.length }} 人）
        </button>
      </div>
    </div>
  </aside>
</template>
