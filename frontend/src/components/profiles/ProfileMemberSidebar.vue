<script setup>
import ChatAvatar from "@/components/ChatAvatar.vue";

defineProps({
  loading: Boolean,
  items: { type: Array, default: () => [] },
  summary: { type: Object, default: () => ({ total_members: 0, qualified_members: 0, profiled_members: 0 }) },
  activeSenderId: { type: String, default: "" },
  selectedIds: { type: Object, required: true }, // Set
  filterMode: { type: String, default: "all" },
  sortBy: { type: String, default: "effective" },
  keyword: { type: String, default: "" },
});

const emit = defineEmits([
  "update:filterMode",
  "update:sortBy",
  "update:keyword",
  "select",
  "toggle-check",
  "select-all-qualified",
  "clear-checks",
]);

const FILTER_TABS = [
  { key: "all", label: "全部" },
  { key: "profiled", label: "已建档" },
  { key: "qualified_unprofiled", label: "达标待建" },
  { key: "has_new", label: "有新发言" },
];
</script>

<template>
  <aside class="prof-sidebar">
    <div class="card prof-filter-box">
      <div class="prof-summary-strip small muted">
        <span>共 <strong>{{ summary.total_members || 0 }}</strong> 人</span>
        <span>达标 <strong>{{ summary.qualified_members || 0 }}</strong></span>
        <span>已建档 <strong>{{ summary.profiled_members || 0 }}</strong></span>
      </div>

      <div class="syn-mode-tabs">
        <button
          v-for="tab in FILTER_TABS"
          :key="tab.key"
          type="button"
          class="syn-chip"
          :class="{ active: filterMode === tab.key }"
          @click="emit('update:filterMode', tab.key)"
        >
          {{ tab.label }}
        </button>
      </div>

      <input
        :value="keyword"
        type="text"
        placeholder="搜索昵称 / QQ / 标签 / 备注..."
        aria-label="搜索群成员"
        @input="emit('update:keyword', $event.target.value)"
      />

      <div class="prof-sidebar-tools">
        <select
          :value="sortBy"
          aria-label="排序方式"
          class="prof-sort-select"
          @change="emit('update:sortBy', $event.target.value)"
        >
          <option value="effective">按已建档与有效发言</option>
          <option value="new_msgs">按新增未分析发言</option>
          <option value="recent">按最近活跃时间</option>
          <option value="updated">按画像最近更新</option>
        </select>
        <button
          v-if="selectedIds.size > 0"
          type="button"
          class="btn btn-ghost btn-sm"
          @click="emit('clear-checks')"
        >
          清空勾选 ({{ selectedIds.size }})
        </button>
        <button
          v-else
          type="button"
          class="btn btn-ghost btn-sm"
          title="勾选当前列表所有达标成员"
          @click="emit('select-all-qualified')"
        >
          勾选达标
        </button>
      </div>
    </div>

    <div v-if="loading" class="card empty-state" style="padding: 28px 14px">
      加载成员列表...
    </div>

    <div v-else-if="!items.length" class="card empty-state" style="padding: 28px 14px">
      <p class="muted small">当前筛选条件下暂无群友</p>
    </div>

    <div v-else class="prof-member-list">
      <div
        v-for="m in items"
        :key="m.sender_id"
        class="prof-member-item"
        :class="{ active: m.sender_id === activeSenderId }"
        @click="emit('select', m.sender_id)"
      >
        <label class="prof-check-wrap" @click.stop>
          <input
            type="checkbox"
            :checked="selectedIds.has(m.sender_id)"
            :aria-label="`勾选 ${m.display_name}`"
            @change="emit('toggle-check', m.sender_id)"
          />
        </label>

        <ChatAvatar class="prof-list-avatar" :identifier="m.sender_id" :name="m.display_name" />

        <div class="prof-member-info">
          <div class="prof-member-top">
            <span class="prof-member-name" :title="`${m.display_name} (${m.sender_id})`">
              <span v-if="m.pinned">📌 </span>{{ m.display_name }}
            </span>
            <span v-if="m.has_profile" class="prof-badge prof-badge-done">v{{ m.profile_version }}</span>
            <span v-else-if="m.qualified" class="prof-badge prof-badge-ready">达标</span>
            <span v-else class="prof-badge prof-badge-low">语料少</span>
          </div>

          <div class="prof-member-meta small muted">
            <span>有效 {{ m.effective_msgs }} 条</span>
            <span>· {{ m.total_chars }} 字</span>
            <span v-if="m.has_profile && m.new_effective_since_profile > 0" class="prof-new-dot">
              +{{ m.new_effective_since_profile }} 新
            </span>
          </div>

          <div v-if="m.one_liner" class="prof-member-oneliner small muted">
            {{ m.one_liner }}
          </div>
        </div>
      </div>
    </div>
  </aside>
</template>
