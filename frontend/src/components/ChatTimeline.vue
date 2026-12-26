<script setup>
import { computed, nextTick, ref, shallowReactive, watch } from "vue";
import { collectMessage } from "@/core/knowledge";
import { normalizeMediaEntry } from "@/core/lightbox";
import { onImageOcrResult } from "@/core/useImageOcr";
import { store, showToast } from "@/core/store";
import { formatClock, formatTime, getDatePartsInTz } from "@/core/time";
import { buildSenderCounts, formatSourceText, isBareMediaPlaceholder, isNoiseMessage } from "@/core/utils";
import ChatAvatar from "./ChatAvatar.vue";
import MediaThumbGrid from "./MediaThumbGrid.vue";

const props = defineProps({
  items: { type: Array, default: () => [] },
  groupId: { type: String, default: "" },
  idPrefix: { type: String, default: "src" },
  modalMode: { type: Boolean, default: false },
  singleSender: { type: Boolean, default: false },
  highlight: { type: String, default: "" },
  loading: { type: Boolean, default: false },
  expired: { type: Boolean, default: false },
  retentionDays: { type: Number, default: 15 },
  expectedCount: { type: Number, default: 0 },
  senderWhitelistActive: { type: Boolean, default: false },
  allowedSenders: { type: Array, default: () => [] },
  blockedCount: { type: Number, default: 0 },
  includeAll: { type: Boolean, default: false },
  onebotConnected: { type: Boolean, default: false },
  fontLarge: { type: Boolean, default: false },
});

const emit = defineEmits(["update:includeAll", "pullGap", "older"]);

const keyword = ref("");
const senderFilter = ref("");
const hideNoise = ref(!props.singleSender);
const onlyMedia = ref(false);
const sortOrder = ref("asc");
const jumpFloorInput = ref("");
const jumpNavExpanded = ref(false);
const selectedJumpDay = ref("");
const activeHourAnchor = ref("");
const timelineEl = ref(null);
const failedAvatars = ref(new Set());
// 点击箭头时跳到边界，手动翻页时才保留当前消息的位置。
let edgeTarget = null;
let lastScrollTop = null;
let scrollAdjustmentPending = false;

watch(
  () => props.groupId,
  () => {
    keyword.value = "";
    senderFilter.value = "";
    onlyMedia.value = false;
    jumpFloorInput.value = "";
    jumpNavExpanded.value = false;
    selectedJumpDay.value = "";
    activeHourAnchor.value = "";
  }
);

watch(
  () => props.loading,
  (isLoading) => {
    if (isLoading) {
      edgeTarget = null;
      lastScrollTop = null;
    }
  }
);

const senderCounts = computed(() => buildSenderCounts(props.items));

// The gallery normalizes copies. Keep overrides only for the lifetime of source attachments.
const ocrResults = shallowReactive(new WeakMap());
onImageOcrResult(({ id, ocr_status, ocr_text, ocr_error }) => {
  for (const message of props.items) {
    for (const item of message.media || []) {
      if (item && item.media_type !== "audio" && String(item.id) === String(id)) {
        ocrResults.set(item, { ocr_status, ocr_text, ocr_error });
      }
    }
  }
});

const mediaMsgCount = computed(() =>
  (props.items || []).reduce((sum, m) => sum + (Array.isArray(m?.media) && m.media.length > 0 ? 1 : 0), 0)
);

const filteredItems = computed(() => {
  const kw = keyword.value.trim().toLowerCase();
  return (props.items || []).filter((m) => {
    if (onlyMedia.value && !(Array.isArray(m.media) && m.media.length > 0)) return false;
    if (hideNoise.value && isNoiseMessage(m)) return false;
    if (senderFilter.value && m.sender_name !== senderFilter.value) return false;
    if (kw) {
      const mediaText = (m.media || [])
        .map((it) => it?.media_type === "audio"
          ? it.transcript_text
          : ocrResults.get(it)?.ocr_text ?? it?.ocr_text ?? it?.transcript_text)
        .filter(Boolean)
        .join("\n");
      const hay = `${m.sender_name}\n${m.content}\n${m.reply_preview || ""}\n${mediaText}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });
});

const timelineModel = computed(() => {
  const tz = store.activeTimeZone;
  const filtered = filteredItems.value;
  if (!filtered.length) return { count: 0, dayCount: 0, useDayNav: false, days: [], hours: [], blocks: [], allMedia: [] };

  const ordered = sortOrder.value === "desc" ? [...filtered].reverse() : filtered;

  const daySet = new Set();
  const dayCounts = new Map();
  const hourCounts = new Map();
  const hourKeyOf = (ts) => {
    const p = getDatePartsInTz(ts, tz);
    const day = `${p.year}-${p.month}-${p.day}`;
    daySet.add(day);
    return { key: `${day}_${p.hour}`, day, md: `${p.month}-${p.day}`, hour: p.hour };
  };

  for (const m of ordered) {
    const info = hourKeyOf(m.timestamp);
    if (!hourCounts.has(info.key)) hourCounts.set(info.key, { ...info, count: 0 });
    hourCounts.get(info.key).count += 1;

    if (!dayCounts.has(info.day)) {
      dayCounts.set(info.day, {
        day: info.day,
        md: info.md,
        count: 0,
        anchorId: `${props.idPrefix}-hour-${info.key}`,
        hours: [],
      });
    }
    dayCounts.get(info.day).count += 1;
  }

  const dayCount = daySet.size;
  const multiDay = dayCount > 1;
  const useDayNav = dayCount >= 3;
  const hours = Array.from(hourCounts.values()).map((h) => {
    const anchorId = `${props.idPrefix}-hour-${h.key}`;
    const dayEntry = dayCounts.get(h.day);
    if (dayEntry) {
      dayEntry.hours.push({
        key: h.key,
        hour: h.hour,
        count: h.count,
        anchorId,
        label: `${h.hour}时 (${h.count})`,
      });
    }
    return {
      key: h.key,
      day: h.day,
      anchorId,
      label: multiDay ? `${h.md} ${h.hour}时 (${h.count})` : `${h.hour}时 (${h.count})`,
    };
  });

  const days = Array.from(dayCounts.values()).map((d) => ({
    day: d.day,
    md: d.md,
    count: d.count,
    anchorId: d.anchorId,
    label: `${d.md} (${d.count})`,
    hours: d.hours,
  }));

  const canFillGap = Boolean(props.groupId && /^\d+$/.test(String(props.groupId)) && props.onebotConnected);
  const blocks = [];
  const allMedia = [];
  const usedBubbleKeys = new Map();
  const uniqueKey = (base) => {
    const count = usedBubbleKeys.get(base) || 0;
    usedBubbleKeys.set(base, count + 1);
    return count ? `${base}#${count}` : base;
  };
  let prevTs = 0;
  let prevDay = "";
  let prevMsg = null;
  let currentGroup = null;
  const placedHourAnchors = new Set();
  const flushGroup = () => {
    if (!currentGroup) return;
    blocks.push({ kind: "group", key: `grp_${currentGroup.bubbles[0].key}`, data: currentGroup });
    currentGroup = null;
  };

  for (const m of ordered) {
    const baseKey =
      m.id != null && m.id !== ""
        ? `id:${m.id}`
        : m.message_id
          ? `mid:${m.message_id}_${m.timestamp ?? ""}`
          : m.floor != null && m.floor !== ""
            ? `flr:${m.floor}_${m.timestamp ?? ""}`
            : `ts:${m.timestamp ?? ""}_${m.sender_id || m.sender_name || ""}`;
    const bubbleKey = uniqueKey(baseKey);
    const gap = prevTs ? Math.abs(m.timestamp - prevTs) : 999999;
    const hour = hourKeyOf(m.timestamp);
    if (gap >= 600 || hour.day !== prevDay) {
      flushGroup();
      const label = prevTs
        ? `${formatTime(m.timestamp, tz)} · 间隔 ${Math.round(gap / 60)} 分钟`
        : `${formatTime(m.timestamp, tz)} · ${sortOrder.value === "desc" ? "最新消息" : singleStartLabel()}`;
      let gapFill = null;
      if (canFillGap && prevMsg && gap >= 1800) {
        const gapStartTs = Math.min(prevMsg.timestamp, m.timestamp);
        const gapEndTs = Math.max(prevMsg.timestamp, m.timestamp);
        const anchorMsgId = m.timestamp >= prevMsg.timestamp ? m.message_id || "" : prevMsg.message_id || "";
        gapFill = { groupId: String(props.groupId), anchorMsgId: String(anchorMsgId), gapStartTs, gapEndTs };
      }
      blocks.push({ kind: "divider", key: `div_${bubbleKey}`, label, gapFill });
    }

    prevDay = hour.day;
    const hKey = hour.key;
    let anchorId = "";
    if (!placedHourAnchors.has(hKey)) {
      placedHourAnchors.add(hKey);
      anchorId = `${props.idPrefix}-hour-${hKey}`;
    }

    const bubbleMedia = Array.isArray(m.media) && m.media.length
      ? m.media
          .map((item) =>
            normalizeMediaEntry(ocrResults.has(item) ? { ...item, ...ocrResults.get(item) } : item, {
              sender_name: m.sender_name || "群友",
              timestamp: m.timestamp,
              group_id: m.group_id || props.groupId,
              message_id: m.message_id,
            })
          )
          .filter(Boolean)
      : [];
    if (bubbleMedia.length) {
      allMedia.push(...bubbleMedia.filter((it) => it.media_type !== "audio"));
    }

    const activeKw = props.highlight || keyword.value.trim();
    const hasAudio = bubbleMedia.some((it) => it.media_type === "audio");
    const bubble = {
      source: m,
      key: bubbleKey,
      floor: m.floor ?? "",
      floorText: m.floor != null ? `#${m.floor} · ${formatClock(m.timestamp, tz)}` : formatClock(m.timestamp, tz),
      anchorId,
      typeCls: m.msg_type === "card" ? "type-card" : m.msg_type === "file" ? "type-file" : "",
      noiseCls: isNoiseMessage(m) ? "is-noise" : "",
      replyPreview: m.reply_preview || "",
      html: formatSourceText(m.content, activeKw),
      media: bubbleMedia,
      highlight: activeKw,
      hideText: Boolean(bubbleMedia.length && (hasAudio || !activeKw) && isBareMediaPlaceholder(m.content)),
    };

    const canMerge =
      currentGroup &&
      currentGroup.sender_name === m.sender_name &&
      currentGroup.sender_id === String(m.sender_id || "").trim() &&
      Math.abs(m.timestamp - currentGroup.last_ts) <= 180 &&
      currentGroup.bubbles.length < 8;

    if (canMerge) {
      currentGroup.bubbles.push(bubble);
      currentGroup.last_ts = m.timestamp;
    } else {
      flushGroup();
      const sid = String(m.sender_id || "").trim();
      currentGroup = {
        sender_id: sid,
        sender_name: m.sender_name || "群友",
        first_ts_clock: formatClock(m.timestamp, tz),
        last_ts: m.timestamp,
        bubbles: [bubble],
      };
    }

    prevTs = m.timestamp;
    prevMsg = m;
  }
  flushGroup();

  return { count: filtered.length, dayCount, useDayNav, days, hours, blocks, allMedia };
});

const mainJumpItems = computed(() =>
  timelineModel.value.useDayNav ? timelineModel.value.days : timelineModel.value.hours
);

const showJumpNav = computed(
  () => !props.singleSender && !props.expired && mainJumpItems.value.length >= 2
);

const selectedDayObj = computed(() => {
  if (!timelineModel.value.useDayNav || !selectedJumpDay.value) return null;
  return timelineModel.value.days.find((d) => d.day === selectedJumpDay.value) || null;
});

function toggleSenderFilter(senderName) {
  senderFilter.value = senderFilter.value === senderName ? "" : senderName;
}

function singleStartLabel() {
  return props.singleSender ? "已加载的最早发言" : "讨论开始";
}

function toggleSortOrder() {
  edgeTarget = null;
  sortOrder.value = sortOrder.value === "asc" ? "desc" : "asc";
  if (props.modalMode && timelineEl.value) {
    scrollAdjustmentPending = true;
    nextTick(() => {
      scrollAdjustmentPending = false;
      const el = timelineEl.value;
      if (!el) return;
      el.scrollTop =
        props.singleSender && sortOrder.value === "asc"
          ? Math.max(0, el.scrollHeight - el.clientHeight)
          : 0;
      lastScrollTop = el.scrollTop;
    });
  }
}

function scrollAndFlash(el) {
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("flash-highlight");
  void el.offsetWidth;
  el.classList.add("flash-highlight");
}

function jumpToHour(anchorId) {
  if (!anchorId) return;
  const target =
    timelineEl.value?.querySelector(`[id="${anchorId}"]`) ||
    (typeof document !== "undefined" ? document.getElementById(anchorId) : null);
  if (target) scrollAndFlash(target);
}

function jumpToDay(dayItem) {
  if (!dayItem) return;
  selectedJumpDay.value = dayItem.day;
  activeHourAnchor.value = dayItem.anchorId;
  jumpToHour(dayItem.anchorId);
}

function selectHourJump(hourItem) {
  if (!hourItem) return;
  activeHourAnchor.value = hourItem.anchorId;
  jumpToHour(hourItem.anchorId);
}

function onChipTrackWheel(ev) {
  const el = ev.currentTarget;
  if (!el || jumpNavExpanded.value) return;
  if (el.scrollWidth <= el.clientWidth) return;
  if (Math.abs(ev.deltaY) > Math.abs(ev.deltaX)) {
    el.scrollLeft += ev.deltaY;
    ev.preventDefault();
  }
}

function jumpToFloor() {
  const num = Number(jumpFloorInput.value);
  if (!num || num < 1) {
    showToast("请输入要跳转的楼层号（如 120）", "info");
    return;
  }
  const target = timelineEl.value?.querySelector(`.chat-bubble[data-floor="${num}"]`);
  if (!target) {
    showToast(`未找到 #${num} 楼（可能被“隐藏噪音”或搜索条件过滤了）`, "info");
    return;
  }
  scrollAndFlash(target);
}

function jumpToEdge(bottom) {
  const el = timelineEl.value;
  if (!el) return;
  const top = bottom ? Math.max(0, el.scrollHeight - el.clientHeight) : 0;
  if (!props.singleSender) {
    el.scrollTo({ top, behavior: "smooth" });
    return;
  }
  const towardOlder = sortOrder.value === "desc" ? bottom : !bottom;
  el.scrollTop = top;
  edgeTarget = towardOlder ? el.scrollTop : null;
  lastScrollTop = el.scrollTop;
  if (towardOlder) emit("older");
}

function onAvatarError(qq) {
  const next = new Set(failedAvatars.value);
  next.add(qq);
  failedAvatars.value = next;
}

function onTimelineScroll() {
  if (!props.singleSender || props.loading || scrollAdjustmentPending) return;
  const el = timelineEl.value;
  if (!el) return;
  const currentTop = el.scrollTop;
  const prevTop = lastScrollTop;
  lastScrollTop = currentTop;
  if (edgeTarget !== null && Math.abs(currentTop - edgeTarget) <= 2) return;
  edgeTarget = null;
  const remaining = el.scrollHeight - el.clientHeight;
  if (remaining <= 60) return;
  const movingTowardOlder =
    prevTop === null || (sortOrder.value === "asc" ? currentTop < prevTop : currentTop > prevTop);
  if (!movingTowardOlder) return;
  const distToOlder = sortOrder.value === "asc" ? currentTop : remaining - currentTop;
  if (distToOlder < 32) {
    emit("older");
  }
}

function prependKeepingPosition(update) {
  const el = timelineEl.value;
  if (el && edgeTarget !== null && Math.abs(el.scrollTop - edgeTarget) <= 2) {
    scrollAdjustmentPending = true;
    try {
      update();
    } catch (err) {
      scrollAdjustmentPending = false;
      throw err;
    }
    return nextTick().then(() => {
      scrollAdjustmentPending = false;
      if (el !== timelineEl.value) return;
      const target = sortOrder.value === "desc" ? Math.max(0, el.scrollHeight - el.clientHeight) : 0;
      el.scrollTop = target;
      edgeTarget = el.scrollTop;
      lastScrollTop = el.scrollTop;
    });
  }
  if (!el || sortOrder.value === "desc") {
    scrollAdjustmentPending = true;
    try {
      update();
    } catch (err) {
      scrollAdjustmentPending = false;
      throw err;
    }
    return nextTick().then(() => {
      scrollAdjustmentPending = false;
      if (el && el === timelineEl.value) lastScrollTop = el.scrollTop;
    });
  }
  // 补入旧发言后，同一人的连续气泡可能重新分组。以首条可见消息为锚点，精确保持其视口位置。
  const top = el.getBoundingClientRect().top;
  const bubbles = Array.from(el.querySelectorAll(".chat-bubble"));
  const anchor = bubbles.find((bubble) => bubble.getBoundingClientRect().bottom > top);
  const anchorKey = anchor?.dataset.msgKey || "";
  const anchorFloor = anchor?.dataset.floor || "";
  const before = anchor ? anchor.getBoundingClientRect().top : null;
  scrollAdjustmentPending = true;
  try {
    update();
  } catch (err) {
    scrollAdjustmentPending = false;
    throw err;
  }
  return nextTick().then(() => {
    scrollAdjustmentPending = false;
    if (el !== timelineEl.value || sortOrder.value !== "asc") return;
    let current = null;
    if (anchorKey) {
      current = Array.from(el.querySelectorAll(".chat-bubble")).find(
        (bubble) => bubble.dataset.msgKey === anchorKey,
      );
    }
    if (!current && anchorFloor) {
      current = el.querySelector(`.chat-bubble[data-floor="${anchorFloor}"]`);
    }
    if (current && before !== null) {
      const delta = current.getBoundingClientRect().top - before;
      if (delta) el.scrollTop += delta;
    }
    lastScrollTop = el.scrollTop;
  });
}

defineExpose({
  prependKeepingPosition,
  scrollToBottomInstant() {
    edgeTarget = null;
    scrollAdjustmentPending = true;
    return nextTick().then(() => {
      scrollAdjustmentPending = false;
      const el = timelineEl.value;
      if (!el) return;
      el.scrollTop = sortOrder.value === "desc" ? 0 : Math.max(0, el.scrollHeight - el.clientHeight);
      lastScrollTop = el.scrollTop;
    });
  },
});
</script>

<template>
  <div class="source-pane" :class="{ 'modal-mode': modalMode, 'digest-article-lg': fontLarge }">
    <div class="source-toolbar">
      <slot name="filters"></slot>
      <input
        v-if="!singleSender"
        v-model="keyword"
        type="text"
        class="source-search-input"
        placeholder="🔍 在原文中搜索关键词（实时高亮）..."
      />
      <select v-if="!singleSender" v-model="senderFilter" class="source-sender-select">
        <option value="">全部群友 ({{ items.length }} 条)</option>
        <option v-for="s in senderCounts" :key="s.name" :value="s.name">
          {{ s.name }} ({{ s.count }} 条)
        </option>
      </select>
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        title="切换消息排序方向"
        @click="toggleSortOrder"
      >
        {{ singleSender ? (sortOrder === "desc" ? "⇅ 最新在上" : "⇅ 最新在下") : (sortOrder === "desc" ? "⇅ 最新在前" : "⇅ 最早在前") }}
      </button>
      <div v-if="!singleSender" class="jump-floor-box">
        <input
          v-model="jumpFloorInput"
          type="number"
          min="1"
          placeholder="#楼层"
          @keydown.enter="jumpToFloor"
        />
        <button type="button" class="btn btn-ghost btn-sm" @click="jumpToFloor">跳</button>
      </div>
      <span v-if="modalMode" class="timeline-arrows">
        <button type="button" class="btn btn-ghost btn-sm" title="跳到顶部" aria-label="跳到顶部" @click="jumpToEdge(false)">⬆️</button>
        <button type="button" class="btn btn-ghost btn-sm" title="直达最底部" aria-label="跳到底部" @click="jumpToEdge(true)">⬇️</button>
      </span>
      <label class="checkbox-label small">
        <input v-model="hideNoise" type="checkbox" />
        <span>隐藏噪音</span>
      </label>
      <label
        class="checkbox-label small"
        title="仅本地筛选包含图片或语音附件的消息"
      >
        <input v-model="onlyMedia" type="checkbox" />
        <span>仅看含图/语音<template v-if="mediaMsgCount"> ({{ mediaMsgCount }})</template></span>
      </label>
      <span v-if="senderWhitelistActive" class="pill pill-info pill-compact">
        {{ includeAll ? "白名单已临时关闭" : `🛡️ 仅看白名单 ${allowedSenders.length} 人 · 含引用摘要` }}
      </span>
      <label
        v-if="senderWhitelistActive"
        class="checkbox-label small"
        title="仅放宽白名单，黑名单始终生效"
      >
        <input
          type="checkbox"
          :checked="includeAll"
          @change="emit('update:includeAll', $event.target.checked)"
        />
        <span>{{ blockedCount ? "临时取消仅看" : "临时看全员" }}</span>
      </label>
      <span v-if="blockedCount" class="blocked-count" title="已屏蔽的发言与引用摘要不显示">已屏蔽 {{ blockedCount }} 人</span>
      <span v-if="!singleSender" class="muted small source-count-tag">
        {{ expired ? "已过期清理" : `显示 ${timelineModel.count} / ${items.length} 条` }}
      </span>

      <div v-if="showJumpNav" class="hour-jump-bar" :class="{ 'is-expanded': jumpNavExpanded }">
        <div class="hour-jump-row">
          <span class="hour-jump-label">
            {{ timelineModel.useDayNav ? "📅 按日期直达：" : "🕒 按时段直达：" }}
          </span>
          <div class="jump-chips-track" @wheel="onChipTrackWheel">
            <template v-if="timelineModel.useDayNav">
              <button
                v-for="d in timelineModel.days"
                :key="d.day"
                type="button"
                class="hour-chip"
                :class="{ 'is-active': selectedJumpDay === d.day }"
                :aria-pressed="selectedJumpDay === d.day"
                :title="`跳至 ${d.day} 首条消息（共 ${d.count} 条），并展开该日小时时段`"
                @click="jumpToDay(d)"
              >
                {{ d.label }}
              </button>
            </template>
            <template v-else>
              <button
                v-for="h in timelineModel.hours"
                :key="h.anchorId"
                type="button"
                class="hour-chip"
                :class="{ 'is-active': activeHourAnchor === h.anchorId }"
                @click="selectHourJump(h)"
              >
                {{ h.label }}
              </button>
            </template>
          </div>
          <button
            v-if="mainJumpItems.length > 6"
            type="button"
            class="jump-expand-btn"
            :aria-expanded="jumpNavExpanded"
            @click="jumpNavExpanded = !jumpNavExpanded"
          >
            {{ jumpNavExpanded ? "收起 ▴" : `展开全部 (${mainJumpItems.length}) ▾` }}
          </button>
        </div>

        <div
          v-if="selectedDayObj && selectedDayObj.hours.length >= 2"
          class="hour-jump-row is-sub-hours"
        >
          <span class="hour-jump-label">🕒 {{ selectedDayObj.md }} 时段：</span>
          <div class="jump-chips-track" @wheel="onChipTrackWheel">
            <button
              v-for="h in selectedDayObj.hours"
              :key="h.anchorId"
              type="button"
              class="hour-chip is-hour-sub"
              :class="{ 'is-active': activeHourAnchor === h.anchorId }"
              @click="selectHourJump(h)"
            >
              {{ h.label }}
            </button>
          </div>
          <button
            type="button"
            class="jump-expand-btn"
            title="收起该日小时导航"
            @click="selectedJumpDay = ''"
          >
            收起时段 ✕
          </button>
        </div>
      </div>
    </div>

    <slot name="banner"></slot>

    <div ref="timelineEl" class="source-timeline" @scroll.passive="onTimelineScroll">
      <div v-if="loading" class="empty-state" style="padding: 40px 0;">
        ⏳ 正在加载原始聊天记录...
      </div>

      <div v-else-if="expired" class="empty-state" style="padding: 50px 20px;">
        <div class="empty-icon">🧹</div>
        <div style="font-weight: 600; margin-bottom: 6px;">
          原始聊天记录已超过 {{ retentionDays }} 天自动清理期
        </div>
        <div class="muted small">
          当初汇总时的 {{ expectedCount }} 条原始消息已按隐私/省空间策略删除，当前永久保留的是上方的 Markdown 精读总结。
        </div>
      </div>

      <div v-else-if="!items.length" class="empty-state" style="padding: 40px 0;">
        <slot name="empty">暂无消息记录</slot>
      </div>

      <div v-else-if="!timelineModel.blocks.length" class="empty-state" style="padding: 44px 16px;">
        没有匹配当前筛选条件的聊天消息，试试清空搜索词或取消“隐藏噪音 / 仅看含图/语音”。
      </div>

      <template v-else>
        <template v-for="blk in timelineModel.blocks" :key="blk.key">
          <div v-if="blk.kind === 'divider'" class="chat-time-divider">
            <span class="chat-time-pill">{{ blk.label }}</span>
            <button
              v-if="blk.gapFill"
              type="button"
              class="gap-fill-btn"
              title="从该断层处向前分页补抓离线期间漏掉的消息（最多 10000 条）"
              @click="emit('pullGap', blk.gapFill)"
            >
              📥 补抓此断层
            </button>
          </div>

          <div v-else class="chat-group" :data-profile-group="groupId">
            <ChatAvatar :data-profile-name="blk.data.sender_name" :data-profile-sender="blk.data.sender_id"
              :identifier="blk.data.sender_id" :name="blk.data.sender_name"
              :failed="failedAvatars.has(blk.data.sender_id)" @error="onAvatarError" />

            <div class="chat-group-body">
              <div class="chat-group-header">
                <strong v-if="singleSender" :data-profile-name="blk.data.sender_name" :data-profile-sender="blk.data.sender_id">{{ blk.data.sender_name }}</strong>
                <span
                  v-else
                  class="chat-sender-name" tabindex="0"
                  :data-profile-name="blk.data.sender_name" :data-profile-sender="blk.data.sender_id"
                  title="点击只看 TA 的发言"
                  @click="toggleSenderFilter(blk.data.sender_name)"
                >
                  {{ blk.data.sender_name }}
                </span>
                <span class="chat-time">{{ blk.data.first_ts_clock }}</span>
              </div>

              <div
                v-for="b in blk.data.bubbles"
                :id="b.anchorId || undefined"
                :key="b.key"
                :data-msg-key="b.key"
                :data-floor="b.floor"
                class="chat-bubble"
                :class="[b.typeCls, b.noiseCls]"
              >
                <div v-if="b.replyPreview" class="chat-reply-box">↪ 回复 {{ b.replyPreview }}</div>
                <div class="chat-bubble-row">
                  <div v-if="!b.hideText" class="chat-bubble-text" v-html="b.html"></div>
                  <div v-else class="chat-bubble-text">
                    <MediaThumbGrid
                      :media="b.media"
                      :gallery="timelineModel.allMedia"
                      :highlight="b.highlight"
                      :sender-name="blk.data.sender_name"
                      :timestamp="b.source.timestamp"
                    />
                  </div>
                  <button v-if="b.source.id" type="button" class="kb-link" @click="collectMessage(b.source)">☆ 收藏</button>
                  <span class="chat-floor-tag">{{ b.floorText }}</span>
                </div>
                <MediaThumbGrid
                  v-if="b.media.length && !b.hideText"
                  :media="b.media"
                  :gallery="timelineModel.allMedia"
                  :highlight="b.highlight"
                  :sender-name="blk.data.sender_name"
                  :timestamp="b.source.timestamp"
                />
              </div>
            </div>
          </div>
        </template>
      </template>
    </div>
  </div>
</template>
