<script setup>
import { computed, nextTick, ref, watch } from "vue";
import { store, showToast } from "@/core/store";
import { formatClock, formatTime, getDatePartsInTz } from "@/core/time";
import { buildSenderCounts, formatSourceText, getAvatarStyle, isNoiseMessage } from "@/core/utils";

const props = defineProps({
  items: { type: Array, default: () => [] },
  groupId: { type: String, default: "" },
  idPrefix: { type: String, default: "src" },
  modalMode: { type: Boolean, default: false },
  loading: { type: Boolean, default: false },
  expired: { type: Boolean, default: false },
  retentionDays: { type: Number, default: 15 },
  expectedCount: { type: Number, default: 0 },
  senderWhitelistActive: { type: Boolean, default: false },
  allowedSenders: { type: Array, default: () => [] },
  includeAll: { type: Boolean, default: false },
  onebotConnected: { type: Boolean, default: false },
  fontLarge: { type: Boolean, default: false },
});

const emit = defineEmits(["update:includeAll", "pullGap"]);

const keyword = ref("");
const senderFilter = ref("");
const hideNoise = ref(true);
const sortOrder = ref("asc");
const jumpFloorInput = ref("");
const timelineEl = ref(null);
const failedAvatars = ref(new Set());

watch(
  () => props.groupId,
  () => {
    keyword.value = "";
    senderFilter.value = "";
    jumpFloorInput.value = "";
  }
);

const senderCounts = computed(() => buildSenderCounts(props.items));

const filteredItems = computed(() => {
  const kw = keyword.value.trim().toLowerCase();
  return (props.items || []).filter((m) => {
    if (hideNoise.value && isNoiseMessage(m)) return false;
    if (senderFilter.value && m.sender_name !== senderFilter.value) return false;
    if (kw) {
      const hay = `${m.sender_name}\n${m.content}\n${m.reply_preview || ""}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });
});

const timelineModel = computed(() => {
  const tz = store.activeTimeZone;
  const filtered = filteredItems.value;
  if (!filtered.length) return { count: 0, hours: [], blocks: [] };

  const ordered = sortOrder.value === "desc" ? [...filtered].reverse() : filtered;

  const daySet = new Set();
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
  }

  const multiDay = daySet.size > 1;
  const hours = Array.from(hourCounts.values()).map((h) => ({
    anchorId: `${props.idPrefix}-hour-${h.key}`,
    label: multiDay ? `${h.md} ${h.hour}时 (${h.count})` : `${h.hour}时 (${h.count})`,
  }));

  const canFillGap = Boolean(props.groupId && /^\d+$/.test(String(props.groupId)) && props.onebotConnected);
  const blocks = [];
  let prevTs = 0;
  let prevMsg = null;
  let currentGroup = null;
  const placedHourAnchors = new Set();

  for (const m of ordered) {
    const gap = prevTs ? Math.abs(m.timestamp - prevTs) : 999999;
    if (gap >= 600) {
      if (currentGroup) {
        blocks.push({ kind: "group", key: `grp_${blocks.length}`, data: currentGroup });
        currentGroup = null;
      }
      const label = prevTs
        ? `${formatTime(m.timestamp, tz)} · 间隔 ${Math.round(gap / 60)} 分钟`
        : `${formatTime(m.timestamp, tz)} · ${sortOrder.value === "desc" ? "最新消息" : "讨论开始"}`;
      let gapFill = null;
      if (canFillGap && prevMsg && gap >= 1800) {
        const gapStartTs = Math.min(prevMsg.timestamp, m.timestamp);
        const gapEndTs = Math.max(prevMsg.timestamp, m.timestamp);
        const anchorMsgId = m.timestamp >= prevMsg.timestamp ? m.message_id || "" : prevMsg.message_id || "";
        gapFill = { groupId: String(props.groupId), anchorMsgId: String(anchorMsgId), gapStartTs, gapEndTs };
      }
      blocks.push({ kind: "divider", key: `div_${blocks.length}`, label, gapFill });
    }

    const hKey = hourKeyOf(m.timestamp).key;
    let anchorId = "";
    if (!placedHourAnchors.has(hKey)) {
      placedHourAnchors.add(hKey);
      anchorId = `${props.idPrefix}-hour-${hKey}`;
    }

    const bubble = {
      key: `${m.message_id || m.id || m.floor}_${m.timestamp}`,
      floor: m.floor ?? "",
      floorText: m.floor != null ? `#${m.floor} · ${formatClock(m.timestamp, tz)}` : formatClock(m.timestamp, tz),
      anchorId,
      typeCls: m.msg_type === "card" ? "type-card" : m.msg_type === "file" ? "type-file" : "",
      noiseCls: isNoiseMessage(m) ? "is-noise" : "",
      replyPreview: m.reply_preview || "",
      html: formatSourceText(m.content, keyword.value.trim()),
    };

    const canMerge =
      currentGroup &&
      currentGroup.sender_name === m.sender_name &&
      Math.abs(m.timestamp - currentGroup.last_ts) <= 180 &&
      currentGroup.bubbles.length < 8;

    if (canMerge) {
      currentGroup.bubbles.push(bubble);
      currentGroup.last_ts = m.timestamp;
    } else {
      if (currentGroup) blocks.push({ kind: "group", key: `grp_${blocks.length}`, data: currentGroup });
      const pal = getAvatarStyle(m.sender_name);
      const sid = String(m.sender_id || "").trim();
      currentGroup = {
        sender_id: sid,
        sender_name: m.sender_name || "群友",
        initial: Array.from(String(m.sender_name || "群"))[0],
        palette: pal,
        hasRealQQ: /^\d{5,13}$/.test(sid),
        first_ts_clock: formatClock(m.timestamp, tz),
        last_ts: m.timestamp,
        bubbles: [bubble],
      };
    }

    prevTs = m.timestamp;
    prevMsg = m;
  }
  if (currentGroup) blocks.push({ kind: "group", key: `grp_${blocks.length}`, data: currentGroup });

  return { count: filtered.length, hours, blocks };
});

function toggleSenderFilter(senderName) {
  senderFilter.value = senderFilter.value === senderName ? "" : senderName;
}

function toggleSortOrder() {
  sortOrder.value = sortOrder.value === "asc" ? "desc" : "asc";
  if (props.modalMode && timelineEl.value) {
    nextTick(() => {
      timelineEl.value.scrollTop = 0;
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
  const target = document.getElementById(anchorId);
  if (target) scrollAndFlash(target);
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

function scrollToTop() {
  timelineEl.value?.scrollTo({ top: 0, behavior: "smooth" });
}

function scrollToBottom() {
  if (timelineEl.value) {
    timelineEl.value.scrollTo({ top: timelineEl.value.scrollHeight, behavior: "smooth" });
  }
}

function onAvatarError(qq) {
  const next = new Set(failedAvatars.value);
  next.add(qq);
  failedAvatars.value = next;
}

defineExpose({
  scrollToBottomInstant() {
    nextTick(() => {
      if (timelineEl.value) {
        timelineEl.value.scrollTop = sortOrder.value === "desc" ? 0 : timelineEl.value.scrollHeight;
      }
    });
  },
});
</script>

<template>
  <div class="source-pane" :class="{ 'modal-mode': modalMode, 'digest-article-lg': fontLarge }">
    <div class="source-toolbar">
      <input
        v-model="keyword"
        type="text"
        placeholder="🔍 在原文中搜索关键词（实时高亮）..."
        style="flex: 1; min-width: 170px;"
      />
      <select v-model="senderFilter" style="max-width: 195px;">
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
        {{ sortOrder === "desc" ? "⇅ 最新在前" : "⇅ 最早在前" }}
      </button>
      <div class="jump-floor-box">
        <input
          v-model="jumpFloorInput"
          type="number"
          min="1"
          placeholder="#楼层"
          @keydown.enter="jumpToFloor"
        />
        <button type="button" class="btn btn-ghost btn-sm" @click="jumpToFloor">跳</button>
      </div>
      <template v-if="modalMode">
        <button type="button" class="btn btn-ghost btn-sm" title="跳到顶部" @click="scrollToTop">⬆️</button>
        <button type="button" class="btn btn-ghost btn-sm" title="直达最底部" @click="scrollToBottom">⬇️</button>
      </template>
      <label class="checkbox-label small">
        <input v-model="hideNoise" type="checkbox" />
        <span>隐藏噪音</span>
      </label>
      <span v-if="senderWhitelistActive" class="pill pill-info pill-compact">
        {{ includeAll ? "已临时展开全员" : `🛡️ 仅看白名单 ${allowedSenders.length} 人 · 含引用摘要` }}
      </span>
      <label
        v-if="senderWhitelistActive"
        class="checkbox-label small"
        title="临时查看未过滤的全员消息（不影响白名单设置）"
      >
        <input
          type="checkbox"
          :checked="includeAll"
          @change="emit('update:includeAll', $event.target.checked)"
        />
        <span>临时看全员</span>
      </label>
      <span class="muted small">
        {{ expired ? "已过期清理" : `显示 ${timelineModel.count} / ${items.length} 条` }}
      </span>

      <div v-if="timelineModel.hours.length >= 2 && !expired" class="hour-jump-bar">
        <span class="hour-jump-label">🕒 按时段直达：</span>
        <button
          v-for="h in timelineModel.hours"
          :key="h.anchorId"
          type="button"
          class="hour-chip"
          @click="jumpToHour(h.anchorId)"
        >
          {{ h.label }}
        </button>
      </div>
    </div>

    <slot name="banner"></slot>

    <div ref="timelineEl" class="source-timeline">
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
        暂无消息记录
      </div>

      <div v-else-if="!timelineModel.blocks.length" class="empty-state" style="padding: 44px 16px;">
        没有匹配当前筛选条件的聊天消息，试试清空搜索词或取消“隐藏噪音”。
      </div>

      <template v-else>
        <template v-for="blk in timelineModel.blocks" :key="blk.key">
          <div v-if="blk.kind === 'divider'" class="chat-time-divider">
            <span class="chat-time-pill">{{ blk.label }}</span>
            <button
              v-if="blk.gapFill"
              type="button"
              class="gap-fill-btn"
              title="从该断层处向前分页补抓离线期间漏掉的消息（最多 5000 条）"
              @click="emit('pullGap', blk.gapFill)"
            >
              📥 补抓此断层
            </button>
          </div>

          <div v-else class="chat-group">
            <div
              class="chat-avatar"
              :style="{ background: blk.data.palette.bg, color: blk.data.palette.fg }"
            >
              {{ blk.data.initial }}
              <img
                v-if="blk.data.hasRealQQ && !failedAvatars.has(blk.data.sender_id)"
                class="chat-avatar-img"
                :src="`/api/avatar/${blk.data.sender_id}`"
                loading="lazy"
                alt=""
                @error="onAvatarError(blk.data.sender_id)"
              />
            </div>

            <div class="chat-group-body">
              <div class="chat-group-header">
                <span
                  class="chat-sender-name"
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
                :data-floor="b.floor"
                class="chat-bubble"
                :class="[b.typeCls, b.noiseCls]"
              >
                <div v-if="b.replyPreview" class="chat-reply-box">↪ 回复 {{ b.replyPreview }}</div>
                <div class="chat-bubble-row">
                  <div class="chat-bubble-text" v-html="b.html"></div>
                  <span class="chat-floor-tag">{{ b.floorText }}</span>
                </div>
              </div>
            </div>
          </div>
        </template>
      </template>
    </div>
  </div>
</template>
