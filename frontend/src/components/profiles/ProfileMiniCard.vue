<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ChatAvatar from "@/components/ChatAvatar.vue";
import { computeMiniCardPosition, ensureMiniIndex, resolveMiniCardItem } from "@/core/profileMini";
import { openMemberHistoryModal, openProfileInTab, store } from "@/core/store";

const HOVER_OPEN_DELAY_MS = 150;
const HOVER_CLOSE_DELAY_MS = 260;

const item = ref(null);
const card = ref(null);
const position = ref({});
const placement = ref({ x: "right", y: "bottom" });

let anchor = null;
let pendingAnchor = null;
let openTimer = null;
let closeTimer = null;
let request = 0;

const displayName = computed(() => String(item.value?.display_name || item.value?.sender_id || "群友"));
const avatarIdentifier = computed(() => String(item.value?.sender_id || "").trim());
const isNumericQq = computed(() => /^\d{5,13}$/.test(avatarIdentifier.value));
const isProfiled = computed(() => Boolean(item.value?.has_profile));

const subtitleText = computed(() => {
  const cur = item.value;
  if (!cur) return "";
  const parts = [];
  if (isNumericQq.value) parts.push(`QQ ${avatarIdentifier.value}`);
  if (isProfiled.value) {
    if (cur.effective_msgs > 0) parts.push(`有效发言 ${cur.effective_msgs} 条`);
    else if (cur.msg_count > 0) parts.push(`本地发言 ${cur.msg_count} 条`);
  } else if (cur.msg_count > 0) {
    parts.push(`本地近期 ${cur.msg_count} 条发言`);
  } else if (cur.ambiguous) {
    parts.push("群内存在同名成员");
  } else {
    parts.push("本地暂无近期发言");
  }
  return parts.join(" · ");
});

const mergedTags = computed(() => {
  const cur = item.value;
  if (!cur) return [];
  const userTags = (cur.user_tags || []).map((t) => ({ text: t, custom: true }));
  const seen = new Set(userTags.map((x) => x.text));
  const aiTags = (cur.tags || [])
    .filter((t) => t && !seen.has(t))
    .map((t) => ({ text: t, custom: false }));
  return [...userTags, ...aiTags].slice(0, 6);
});

const topFacts = computed(() => (item.value?.facts || []).slice(0, 2));

const canOpenHistory = computed(() => {
  const cur = item.value;
  return Boolean(cur?.group_id && (cur.sender_id || cur.display_name) && !cur.ambiguous);
});

function clearOpenTimer() {
  clearTimeout(openTimer);
  openTimer = null;
  pendingAnchor = null;
}

function clearCloseTimer() {
  clearTimeout(closeTimer);
  closeTimer = null;
}

function hide() {
  clearOpenTimer();
  clearCloseTimer();
  request++;
  item.value = null;
  anchor = null;
}

function scheduleClose() {
  clearCloseTimer();
  closeTimer = setTimeout(hide, HOVER_CLOSE_DELAY_MS);
}

function onCardMouseEnter() {
  clearCloseTimer();
  clearOpenTimer();
}

function onCardMouseLeave(event) {
  if (anchor?.contains?.(event.relatedTarget)) {
    clearCloseTimer();
    return;
  }
  scheduleClose();
}

function findGroupBlocked(groupId) {
  const grp = (store.dashboard?.groups || []).find((g) => String(g.group_id) === String(groupId));
  return grp?.blocked_senders || [];
}

async function openForElement(el, group) {
  clearOpenTimer();
  clearCloseTimer();
  if (!el?.isConnected) return;
  if (anchor === el && item.value) return;

  const seq = ++request;
  anchor = el;
  await ensureMiniIndex(group);
  if (request !== seq || !el.isConnected) return;

  const resolved = resolveMiniCardItem(group, {
    senderId: el.dataset.profileSender || "",
    name: el.dataset.profileName || "",
    blockedSenders: findGroupBlocked(group),
  });
  if (!resolved) {
    anchor = null;
    item.value = null;
    return;
  }

  item.value = resolved;
  position.value = { visibility: "hidden", top: "0px", left: "0px" };
  await nextTick();
  if (!card.value || request !== seq || !el.isConnected) return;

  const rect = el.getBoundingClientRect();
  const cardRect = card.value.getBoundingClientRect();
  const pos = computeMiniCardPosition(
    rect,
    { width: cardRect.width, height: cardRect.height },
    { width: window.innerWidth, height: window.innerHeight }
  );
  placement.value = { x: pos.placementX, y: pos.placementY };
  position.value = {
    top: `${pos.top}px`,
    left: `${pos.left}px`,
  };
}

function hasActiveTextSelection() {
  try {
    const sel = window.getSelection?.();
    return Boolean(sel && !sel.isCollapsed && sel.toString().trim().length > 0);
  } catch (_) {
    return false;
  }
}

function show(event) {
  const target = event.target;
  if (card.value?.contains?.(target)) {
    clearCloseTimer();
    return;
  }
  if (event.type === "mouseover" && event.buttons) return;

  const el = target?.closest?.("[data-profile-name]");
  const group = el?.closest?.("[data-profile-group]")?.dataset?.profileGroup;
  if (!el || !group) {
    if (event.type === "click") hide();
    return;
  }

  if (event.type === "click" && hasActiveTextSelection()) return;

  clearCloseTimer();
  if (anchor === el && item.value) {
    clearOpenTimer();
    return;
  }

  if (event.type === "mouseover") {
    if (pendingAnchor === el) return;
    clearOpenTimer();
    pendingAnchor = el;
    openTimer = setTimeout(() => {
      openForElement(el, group);
    }, HOVER_OPEN_DELAY_MS);
    return;
  }

  openForElement(el, group);
}

function onOut(event) {
  if (pendingAnchor?.contains?.(event.target) && !pendingAnchor.contains(event.relatedTarget)) {
    clearOpenTimer();
  }
  if (anchor?.contains?.(event.target) && !anchor.contains(event.relatedTarget)) {
    if (card.value?.contains?.(event.relatedTarget)) {
      clearCloseTimer();
      return;
    }
    scheduleClose();
  }
}

function onScroll(event) {
  if (!card.value?.contains?.(event.target)) hide();
}

function onKey(event) {
  if (event.key === "Escape") hide();
  if (["Enter", " "].includes(event.key) && event.target?.matches?.("[data-profile-name]")) {
    show(event);
  }
}

function openProfile(crossGroup = false) {
  const cur = item.value;
  if (!cur) return;
  openProfileInTab(cur.group_id, cur.sender_id || "", {
    crossGroup,
    keyword: !cur.sender_id && cur.display_name ? cur.display_name : "",
  });
  hide();
}

function openHistory() {
  const cur = item.value;
  if (!cur) return;
  const sender = cur.sender_id || cur.display_name;
  if (!sender) return;
  openMemberHistoryModal({
    groupId: cur.group_id,
    sender,
    senderName: cur.display_name || sender,
    hasProfile: Boolean(cur.has_profile),
  });
  hide();
}

const handlers = {
  mouseover: show,
  mouseout: onOut,
  click: show,
  focusin: show,
  focusout: onOut,
  keydown: onKey,
  scroll: onScroll,
};

watch(() => store.activeTab, hide);
onMounted(() => {
  for (const [name, fn] of Object.entries(handlers)) document.addEventListener(name, fn, true);
  window.addEventListener("resize", hide);
});
onBeforeUnmount(() => {
  hide();
  for (const [name, fn] of Object.entries(handlers)) document.removeEventListener(name, fn, true);
  window.removeEventListener("resize", hide);
});

defineExpose({
  item,
  position,
  placement,
  openForElement,
  hide,
  openProfile,
  openHistory,
});
</script>

<template>
  <aside
    v-if="item"
    ref="card"
    class="card prof-mini"
    :class="[
      isProfiled ? 'is-profiled' : 'is-unprofiled',
      `place-y-${placement.y}`,
      `place-x-${placement.x}`,
    ]"
    :style="position"
    aria-label="群友画像速览"
    @mouseenter="onCardMouseEnter"
    @mouseleave="onCardMouseLeave"
  >
    <!-- 紧凑抬头：真实 QQ 头像 + 昵称 + 状态徽标 + 轻量副标 -->
    <div class="prof-mini-head">
      <ChatAvatar
        :key="`${item.group_id}:${avatarIdentifier}:${displayName}`"
        class="prof-mini-avatar"
        :identifier="avatarIdentifier"
        :name="displayName"
      />
      <div class="prof-mini-identity">
        <div class="prof-mini-title-row">
          <strong class="prof-mini-name" :title="displayName">{{ displayName }}</strong>
          <span class="prof-mini-badge" :class="isProfiled ? 'is-profiled' : 'is-unprofiled'">
            {{ isProfiled ? "已建档" : "未建档" }}
          </span>
        </div>
        <div v-if="subtitleText" class="prof-mini-sub" :title="subtitleText">{{ subtitleText }}</div>
      </div>
      <button type="button" class="prof-mini-close" aria-label="关闭预览" @click="hide">×</button>
    </div>

    <!-- 已建档：3 秒速览主体 -->
    <template v-if="isProfiled">
      <p v-if="item.one_liner" class="prof-mini-oneliner" :title="item.one_liner">
        {{ item.one_liner }}
      </p>

      <!-- 用户手动备注：最高优置顶浅黄便签块 -->
      <div v-if="item.user_note" class="prof-mini-note" title="我的私人备注">
        <span class="prof-mini-note-label">📌 我的备注</span>
        <span class="prof-mini-note-text">{{ item.user_note }}</span>
      </div>

      <!-- 精选 4~6 个特征标签 -->
      <div v-if="mergedTags.length" class="prof-mini-tags">
        <span
          v-for="tag in mergedTags"
          :key="tag.text"
          class="prof-mini-tag"
          :class="{ 'is-custom': tag.custom }"
        >
          {{ tag.text }}
        </span>
      </div>

      <!-- 核心维度摘要：独立可滚动展示完整内容，不截断残影 -->
      <div v-if="topFacts.length" class="prof-mini-facts">
        <div
          v-for="field in topFacts"
          :key="field.label"
          class="prof-mini-fact"
          :title="field.evidence ? `${field.label}：${field.value}\n出处：${field.evidence}` : `${field.label}：${field.value}`"
        >
          <span class="prof-mini-fact-label">{{ field.label }}</span>
          <span class="prof-mini-fact-sep">·</span>
          <span class="prof-mini-fact-val">{{ field.value }}</span>
        </div>
      </div>
    </template>

    <!-- 未建档：0 Token 兜底轻量卡 -->
    <div v-else class="prof-mini-fallback-body">
      <p v-if="item.ambiguous" class="prof-mini-fallback-tip">
        群内存在多位同名成员，暂无法唯一定位档案。可前往画像页按 QQ 号检索或查看原话。
      </p>
      <p v-else-if="item.msg_count > 0" class="prof-mini-fallback-tip">
        尚未生成 AI 画像 · 本地保留 <strong>{{ item.msg_count }}</strong> 条本群发言，可先翻看历史原话或一键建档。
      </p>
      <p v-else class="prof-mini-fallback-tip">
        尚未生成 AI 画像 · 本地暂无近期发言缓存，可前往群友画像页核查或建档。
      </p>
    </div>

    <!-- 底部操作栏 -->
    <div class="prof-mini-actions">
      <button
        type="button"
        class="btn btn-primary btn-sm prof-mini-btn-main"
        @click="openProfile(false)"
      >
        {{ isProfiled ? "查看完整画像" : "前往建档" }}
      </button>
      <button
        v-if="canOpenHistory"
        type="button"
        class="btn btn-secondary btn-sm prof-mini-btn-sub"
        @click="openHistory"
      >
        历史发言
      </button>
      <button
        v-if="item.has_cross_group"
        type="button"
        class="btn btn-ghost btn-sm prof-mini-btn-cross"
        title="查看该 QQ 在多个白名单群的跨群总档案"
        @click="openProfile(true)"
      >
        跨群
      </button>
    </div>
  </aside>
</template>
