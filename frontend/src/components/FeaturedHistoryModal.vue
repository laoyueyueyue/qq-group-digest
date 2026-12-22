<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ChatTimeline from "./ChatTimeline.vue";
import MemberReportPanel from "./MemberReportPanel.vue";
import { api } from "@/core/api";
import { openMemberPicker, openProfileInTab, store } from "@/core/store";
import { formatShortTime, formatTime, getDateOffsetStr } from "@/core/time";
import ChatAvatar from "./ChatAvatar.vue";

const props = defineProps({
  group: { type: Object, required: true },
  sender: { type: String, required: true },
  archive: { type: Object, default: null },
  memberMode: { type: Boolean, default: false },
  senderName: { type: String, default: "" },
  hasProfile: { type: Boolean, default: null },
});
const emit = defineEmits(["close"]);

const dialog = ref(null);
const timeline = ref(null);
const members = computed(() => props.group.featured_members || []);
const selected = ref(props.sender);
const activeMember = computed(() => {
  const hit = members.value.find(m => m.identifier === selected.value);
  if (hit) return hit;
  return {
    identifier: selected.value,
    name: props.senderName || selected.value,
  };
});
const isFeaturedSender = computed(() => Boolean(props.group.featured_senders?.includes(selected.value)));
const isBlocked = computed(() => props.group.blocked_senders?.includes(selected.value));
const isNumericQq = computed(() => /^\d{5,13}$/.test(String(selected.value || "").trim()));
const memberSearch = ref("");
const matches = computed(() => {
  const query = memberSearch.value.trim().toLowerCase();
  return members.value.filter(m => !query || m.name.toLowerCase().includes(query) ||
    m.identifier.toLowerCase().includes(query));
});
const showReport = ref(false);
const keyword = ref("");
const start = ref("");
const end = ref("");
const range = ref(props.memberMode ? "all" : (props.archive ? "archive" : "all"));
const ranges = computed(() => [
  ...(props.archive ? [["archive", "本篇时段"]] : []),
  ["all", "全部历史"], ["today", "今天"], ["yesterday", "昨天"],
  ["3days", "近 3 天"], ["7days", "近 7 天"], ["week", "本周"], ["custom", "自定义"],
]);

const items = ref([]);
const total = ref(0);
const loading = ref(false);
const loadingMore = ref(false);
const error = ref("");
const retention = ref(null);
const offset = ref(0);
const reachedStart = ref(false);
const hasOlder = computed(() => !reachedStart.value && items.value[0]?.floor > 1 && offset.value < total.value);
const path = computed(() =>
  `/api/groups/${encodeURIComponent(props.group.group_id)}/${props.memberMode ? "member-history" : "featured-history"}`
);
const profileBtnLabel = computed(() => {
  if (!props.memberMode) return "👤 查看/生成画像";
  if (props.hasProfile === true) return "👤 查看完整画像";
  if (props.hasProfile === false) return "✨ 前往建档";
  return "👤 查看/生成画像";
});
let controller;

function manageMembers() {
  emit("close");
  openMemberPicker({
    mode: "dashboard", featured: true, groupId: props.group.group_id,
    groupName: props.group.name, initialSelected: props.group.featured_senders,
  });
}

function openMemberProfile() {
  emit("close");
  openProfileInTab(props.group.group_id, selected.value);
}

function onEscape(event) {
  if (event.key === "Escape" && !event.defaultPrevented && !store.memberPicker.open) emit("close");
}
onMounted(() => {
  dialog.value?.focus();
  window.addEventListener("keydown", onEscape);
});
onBeforeUnmount(() => window.removeEventListener("keydown", onEscape));

function setRange(key) {
  const tz = store.activeTimeZone;
  const today = getDateOffsetStr(0, tz);
  const monday = -((new Date(today).getUTCDay() + 6) % 7);
  const days = { today: 0, yesterday: -1, "3days": -2, "7days": -6, week: monday };
  range.value = key;
  if (key === "custom") {
    start.value ||= today;
    end.value ||= today;
  } else if (key in days) {
    start.value = getDateOffsetStr(days[key], tz);
    end.value = key === "yesterday" ? start.value : today;
  } else {
    start.value = end.value = "";
  }
}

async function fetchHistory(signal, older = false) {
  const params = new URLSearchParams({
    sender: selected.value, keyword: keyword.value.trim(), limit: 100, offset: offset.value,
  });
  if (range.value === "archive") params.set("summary_id", props.archive.id);
  if (start.value) params.set("start_date", start.value);
  if (end.value) params.set("end_date", end.value);
  error.value = "";
  if (older) loadingMore.value = true;
  try {
    const data = await api(`${path.value}?${params}`, { signal });
    if (signal.aborted) return;
    total.value = data.total;
    retention.value = data.retention_days;
    offset.value += data.items.length;
    if (older) {
      if (!data.items.length) {
        reachedStart.value = true;
      } else {
        // 翻阅时若群里有新消息，偏移分页的交界处可能重复。
        const seen = new Set(items.value.map(m => m.id));
        const previous = data.items.filter(m => !seen.has(m.id));
        if (previous.length) {
          const applyPrepend = () => {
            items.value = [...previous, ...items.value];
          };
          if (timeline.value) {
            await timeline.value.prependKeepingPosition(applyPrepend);
          } else {
            applyPrepend();
          }
        }
      }
    } else {
      items.value = data.items;
      timeline.value?.scrollToBottomInstant();
    }
  } catch (err) {
    if (!signal.aborted) error.value = err.message;
  } finally {
    if (!signal.aborted) loading.value = loadingMore.value = false;
  }
}

function loadOlder() {
  if (!loading.value && !loadingMore.value && hasOlder.value) {
    fetchHistory(controller.signal, true);
  }
}

watch([keyword, selected, range, start, end, showReport], ([search], [prevSearch], onCleanup) => {
  if (showReport.value) return;
  items.value = [];
  total.value = offset.value = 0;
  reachedStart.value = false;
  loading.value = loadingMore.value = false;
  error.value = "";
  if (start.value && end.value && start.value > end.value) {
    error.value = "结束日期不能早于开始日期";
    return;
  }
  loading.value = true;
  controller = new AbortController();
  const timer = setTimeout(() => fetchHistory(controller.signal), search && search !== prevSearch ? 250 : 0);
  onCleanup(() => {
    clearTimeout(timer);
    controller.abort();
  });
}, { immediate: true });
</script>

<template>
  <div class="modal">
    <div class="modal-backdrop" @click="$emit('close')"></div>
    <div ref="dialog" class="modal-dialog history-dialog" :class="{ 'is-single-member': memberMode }" tabindex="-1"
      role="dialog" aria-modal="true" :aria-label="memberMode ? '群友历史发言' : '精选群友'">
      <div class="modal-header">
        <div v-if="memberMode" class="history-member-head">
          <ChatAvatar class="member-avatar" :identifier="selected" :name="activeMember?.name || selected" />
          <div class="history-member-title">
            <h3>{{ activeMember?.name || selected }}</h3>
            <span class="muted small">
              {{ group.name }}<template v-if="isNumericQq"> · QQ {{ selected }}</template>
            </span>
          </div>
        </div>
        <h3 v-else>⭐ 精选群友 · {{ group.name }}</h3>
        <div class="reader-actions">
          <button v-if="!memberMode" type="button" class="btn btn-secondary btn-sm" @click="manageMembers">管理精选</button>
          <button type="button" class="btn btn-ghost btn-sm" @click="$emit('close')">✕ 关闭</button>
        </div>
      </div>
      <div class="history-layout" :class="{ 'is-single-member': memberMode }">
        <aside v-if="!memberMode" class="member-rail">
          <div class="member-find">
            <input v-model="memberSearch" type="text" :placeholder="`搜索 ${members.length} 位群友`" aria-label="搜索昵称或 QQ 号" />
          </div>
          <div class="member-results">
            <button v-for="m in matches" :key="m.identifier" type="button" class="member-option"
              :aria-pressed="m.identifier === selected" :title="`${m.name} · ${m.identifier}`"
              @click="selected = m.identifier">
              <ChatAvatar class="member-avatar" :identifier="m.identifier" :name="m.name" />
              <span class="member-label">{{ m.name }}<small v-if="m.name !== m.identifier">{{ m.identifier }}</small></span>
            </button>
            <span v-if="!matches.length" class="muted small">未找到匹配的群友</span>
          </div>
        </aside>

        <div class="member-main">
          <div class="member-switch">
            <strong>
              {{ memberMode ? `本群历史发言（共 ${total} 条）` : activeMember?.name }}
              <span v-if="isBlocked" class="blocked-count">已屏蔽</span>
            </strong>
            <div class="reader-actions">
              <button
                type="button"
                class="btn btn-secondary btn-sm"
                title="跳转到群友画像页查看或生成长期个人画像"
                @click="openMemberProfile"
              >
                {{ profileBtnLabel }}
              </button>
              <div v-if="!memberMode || isFeaturedSender" class="reader-mode-bar">
                <button type="button" class="mode-tab" :class="{ active: !showReport }" @click="showReport = false">历史发言</button>
                <button type="button" class="mode-tab" :class="{ active: showReport }" @click="showReport = true">深度报告</button>
              </div>
            </div>
          </div>
          <MemberReportPanel v-if="showReport" :key="selected" :group="group" :sender="selected"
            :initial-start="range === 'archive' ? formatTime(archive.start_ts, store.activeTimeZone).slice(0, 10) : start"
            :initial-end="range === 'archive' ? formatTime(archive.end_ts, store.activeTimeZone).slice(0, 10) : end" />
          <ChatTimeline v-else ref="timeline" :items="items" :loading="loading" :group-id="group.group_id"
            id-prefix="featured" modal-mode single-sender :highlight="keyword.trim()" @older="loadOlder">
            <template #filters>
              <div class="history-ranges">
                <button v-for="[key, label] in ranges" :key="key" type="button" class="history-range"
                  :aria-pressed="range === key" @click="setRange(key)">{{ label }}</button>
                <span v-if="range === 'archive'" class="muted small">
                  {{ formatShortTime(archive.start_ts, store.activeTimeZone) }} 至 {{ formatShortTime(archive.end_ts, store.activeTimeZone) }}
                </span>
                <span v-if="range === 'custom'" class="history-dates">
                  <input v-model="start" type="date" aria-label="开始日期" />
                  <span class="muted small">至</span>
                  <input v-model="end" type="date" aria-label="结束日期" />
                </span>
              </div>
              <input v-model="keyword" type="text" placeholder="搜索此人的发言…" aria-label="搜索历史发言" />
              <button v-if="keyword" type="button" class="btn btn-ghost btn-sm" @click="keyword = ''">清空搜索</button>
            </template>
            <template #empty>
              <span v-if="isBlocked">已在本群屏蔽。可到群卡片的「成员筛选 → 黑名单」解除屏蔽。</span>
              <span v-else>{{ error || (range !== "all" || keyword ? "本地没有符合条件的发言" : "本地还没有这位群友的发言记录") }}</span>
            </template>
          </ChatTimeline>
          <div v-if="!showReport" class="history-footer">
            <span class="muted small" role="status">
              <template v-if="loading">加载中…</template>
              <template v-else-if="error">{{ error }}</template>
              <template v-else>已加载 {{ items.length }} / {{ total }} 条</template>
              <template v-if="retention"> · 原消息保留 {{ retention }} 天</template>
            </span>
            <div class="reader-actions">
              <button v-if="hasOlder" type="button" class="btn btn-ghost btn-sm"
                :disabled="loadingMore" @click="loadOlder">{{ loadingMore ? "加载中…" : "加载更早" }}</button>
              <button type="button" class="btn btn-secondary btn-sm" @click="timeline?.scrollToBottomInstant()">回到最新</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
