<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ChatAvatar from "@/components/ChatAvatar.vue";
import MediaThumbGrid from "@/components/MediaThumbGrid.vue";
import { api } from "@/core/api";
import { collectMessage, editor, evidence } from "@/core/knowledge";
import { lightboxState, normalizeMediaEntry } from "@/core/lightbox";
import { buildPairTimeline } from "@/core/pairChat";
import { store } from "@/core/store";
import { formatClock } from "@/core/time";
import { formatSourceText, isBareMediaPlaceholder } from "@/core/utils";

const props = defineProps({
  groupId: { type: String, required: true },
  memberA: { type: Object, required: true },
  memberB: { type: Object, required: true },
});

const emit = defineEmits(["close", "focus-member", "open-profile"]);

const loading = ref(false);
const loadingMore = ref(false);
const error = ref("");
const order = ref("asc");
const directionFilter = ref("all"); // "all" | "a_to_b" | "b_to_a"
const keyword = ref("");

const data = ref(null);
const items = ref([]);
const hasMore = ref(false);
let activeController = null;

const nameA = computed(
  () => data.value?.member_a?.display_name || props.memberA?.display_name || props.memberA?.id || ""
);
const nameB = computed(
  () => data.value?.member_b?.display_name || props.memberB?.display_name || props.memberB?.id || ""
);

const mergedMemberA = computed(() => ({
  ...props.memberA,
  ...(data.value?.member_a || {}),
  display_name: nameA.value,
}));
const mergedMemberB = computed(() => ({
  ...props.memberB,
  ...(data.value?.member_b || {}),
  display_name: nameB.value,
}));

const timelineEntries = computed(() =>
  buildPairTimeline(items.value, {
    memberA: mergedMemberA.value,
    memberB: mergedMemberB.value,
    directionFilter: directionFilter.value,
    keyword: keyword.value,
    order: order.value,
    timeZone: store.activeTimeZone,
  })
);

const pairGallery = computed(() => {
  const out = [];
  const seen = new Set();
  const pushList = (list, sender, ts) => {
    for (const raw of list || []) {
      const item = normalizeMediaEntry(raw, { sender_name: sender, timestamp: ts, group_id: props.groupId });
      if (!item || item.media_type === "audio") continue;
      const key = item.id != null ? `id:${item.id}` : item.url;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(item);
    }
  };
  for (const entry of timelineEntries.value) {
    if (entry.showQuote && entry.item.target_media?.length) {
      pushList(entry.item.target_media, entry.item.to_name, entry.item.target_timestamp);
    }
    if (entry.item.media?.length) {
      pushList(entry.item.media, entry.item.from_name, entry.item.timestamp);
    }
  }
  return out;
});

async function fetchReplies({ append = false } = {}) {
  if (!props.groupId || !props.memberA?.id || !props.memberB?.id) return;
  activeController?.abort();
  const controller = new AbortController();
  activeController = controller;

  const offset = append ? items.value.length : 0;
  if (append) {
    loadingMore.value = true;
  } else {
    loading.value = true;
    error.value = "";
  }

  try {
    const qs = new URLSearchParams({
      member_a: props.memberA.id,
      member_b: props.memberB.id,
      limit: "80",
      offset: String(offset),
      order: order.value,
    });
    const res = await api(
      `/api/profiles/groups/${encodeURIComponent(props.groupId)}/interaction-replies?${qs}`,
      { signal: controller.signal }
    );
    if (controller.signal.aborted) return;
    data.value = res;
    if (append) {
      const seen = new Set(items.value.map((x) => x.id));
      items.value = [...items.value, ...(res.items || []).filter((x) => !seen.has(x.id))];
    } else {
      items.value = res.items || [];
    }
    hasMore.value = Boolean(res.has_more);
  } catch (err) {
    if (!controller.signal.aborted) {
      error.value = err.message || "加载互回记录失败";
    }
  } finally {
    if (!controller.signal.aborted) {
      loading.value = false;
      loadingMore.value = false;
    }
  }
}

function toggleOrder() {
  order.value = order.value === "asc" ? "desc" : "asc";
}

function openContext(rowId, senderName, content, ts) {
  if (!rowId) return;
  evidence.value = {
    message_row: rowId,
    group_id: props.groupId,
    group_name: data.value?.group_name || props.groupId,
    sender_name: senderName,
    excerpt: content,
    sent_at: ts,
  };
}

function starReply(item) {
  collectMessage({ id: item.id, content: item.content });
}

function onKeydown(evt) {
  // 若上层已打开灯箱、上下文/收藏弹窗或追问抽屉，让上层优先处理 Esc
  if (evt.key === "Escape" && !evt.defaultPrevented && !lightboxState.open && !evidence.value && !editor.value && !store.qaDrawer.open) {
    emit("close");
  }
}

onMounted(() => {
  window.addEventListener("keydown", onKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKeydown);
  activeController?.abort();
});

watch(
  [() => props.groupId, () => props.memberA?.id, () => props.memberB?.id, order],
  (_, __, onCleanup) => {
    directionFilter.value = "all";
    fetchReplies({ append: false });
    onCleanup(() => {
      activeController?.abort();
    });
  },
  { immediate: true }
);
</script>

<template>
  <div class="prof-pair-drawer-overlay">
    <div class="prof-pair-drawer-backdrop" @click="$emit('close')" />
    <section
      class="prof-pair-drawer-panel"
      role="dialog"
      aria-modal="true"
      aria-label="双人互回原话"
    >
      <header class="prof-pair-drawer-head">
        <div class="prof-pair-top">
          <div class="prof-pair-hero">
            <button
              type="button"
              class="prof-pair-user is-side-a"
              :title="`左侧气泡 · 点击聚焦 ${nameA}`"
              @click="$emit('focus-member', memberA.id)"
            >
              <ChatAvatar class="prof-pair-avatar" :identifier="memberA.id" :name="nameA" />
              <span class="prof-pair-name">{{ nameA }}</span>
            </button>
            <span class="prof-pair-arrow" aria-hidden="true">⇄</span>
            <button
              type="button"
              class="prof-pair-user is-side-b"
              :title="`右侧蓝色气泡 · 点击聚焦 ${nameB}`"
              @click="$emit('focus-member', memberB.id)"
            >
              <ChatAvatar class="prof-pair-avatar" :identifier="memberB.id" :name="nameB" />
              <span class="prof-pair-name">{{ nameB }}</span>
            </button>
          </div>

          <div class="prof-pair-top-actions">
            <span class="pill pill-safe pill-compact">0 Token</span>
            <button type="button" class="btn btn-ghost btn-sm" @click="$emit('close')">✕ 关闭</button>
          </div>
        </div>

        <div class="prof-pair-bar">
          <div class="prof-pair-filters" role="group" aria-label="按发言人筛选">
            <button
              type="button"
              class="prof-chip-btn"
              :class="{ active: directionFilter === 'all' }"
              title="查看双方全部双向互回"
              @click="directionFilter = 'all'"
            >
              全部 {{ data?.total ?? items.length }}
            </button>
            <button
              type="button"
              class="prof-chip-btn prof-chip-avatar-btn"
              :class="{ active: directionFilter === 'a_to_b' }"
              :title="`只看 ${nameA} 回复 ${nameB}（${data?.a_to_b ?? 0} 条）`"
              @click="directionFilter = 'a_to_b'"
            >
              <ChatAvatar class="prof-chip-avatar" :identifier="memberA.id" :name="nameA" />
              <span>{{ data?.a_to_b ?? 0 }}</span>
            </button>
            <button
              type="button"
              class="prof-chip-btn prof-chip-avatar-btn"
              :class="{ active: directionFilter === 'b_to_a' }"
              :title="`只看 ${nameB} 回复 ${nameA}（${data?.b_to_a ?? 0} 条）`"
              @click="directionFilter = 'b_to_a'"
            >
              <ChatAvatar class="prof-chip-avatar" :identifier="memberB.id" :name="nameB" />
              <span>{{ data?.b_to_a ?? 0 }}</span>
            </button>
          </div>

          <div class="prof-pair-controls">
            <input
              v-model="keyword"
              type="search"
              class="prof-pair-search"
              placeholder="搜关键词…"
              aria-label="筛选互回原话关键词"
            />
            <button type="button" class="btn btn-ghost btn-sm prof-pair-order-btn" @click="toggleOrder">
              {{ order === "asc" ? "↑ 正序" : "↓ 倒序" }}
            </button>
          </div>
        </div>
      </header>

      <p v-if="error" class="small prof-switch-error prof-pair-empty" role="alert">{{ error }}</p>
      <div v-else-if="loading && !items.length" class="muted small prof-pair-empty">
        正在检索本地双向回复记录…
      </div>
      <div v-else-if="!timelineEntries.length" class="muted small prof-pair-empty">
        {{ items.length ? "当前筛选条件下没有匹配的回复原话。" : "暂未检索到两人之间的引用回复原话。" }}
      </div>

      <div v-else class="prof-pair-list prof-chat-stream">
        <template v-for="entry in timelineEntries" :key="entry.item.id">
          <div v-if="entry.showTimeDivider" class="prof-chat-time-divider">
            <span>{{ entry.timeDividerLabel }}</span>
          </div>

          <article
            class="prof-chat-row"
            :class="entry.side === 'right' ? 'is-right' : 'is-left'"
          >
            <button
              type="button"
              class="prof-chat-avatar-btn"
              :title="`${entry.item.from_name} · 点击在图谱中聚焦`"
              @click="$emit('focus-member', entry.item.from_id)"
            >
              <ChatAvatar
                class="prof-chat-avatar"
                :identifier="entry.item.from_id"
                :name="entry.item.from_name"
              />
            </button>

            <div class="prof-chat-bubble-col">
              <div
                class="prof-chat-bubble"
                :title="entry.displayContent !== entry.item.content ? `原文：${entry.item.content}` : undefined"
              >
                <button
                  v-if="entry.showQuote"
                  type="button"
                  class="prof-chat-quote"
                  :title="`回复 ${entry.item.to_name}：${entry.item.target_content || entry.item.reply_preview || ''}（点击查看上下文）`"
                  @click="
                    openContext(
                      entry.item.target_row_id,
                      entry.item.to_name,
                      entry.item.target_content || entry.item.reply_preview,
                      entry.item.target_timestamp
                    )
                  "
                >
                  <span class="prof-chat-quote-icon" aria-hidden="true">↪</span>
                  <span class="prof-chat-quote-text">{{ entry.displayQuote }}</span>
                </button>
                <MediaThumbGrid
                  v-if="entry.showQuote && entry.item.target_media?.length"
                  class="prof-chat-quote-media"
                  :media="entry.item.target_media"
                  :gallery="pairGallery"
                  :highlight="keyword.trim()"
                  compact
                  :sender-name="entry.item.to_name"
                  :timestamp="entry.item.target_timestamp"
                />

                <div
                  v-if="!(entry.item.media?.length && !keyword.trim() && isBareMediaPlaceholder(entry.displayContent))"
                  class="prof-chat-text"
                  v-html="formatSourceText(entry.displayContent, keyword.trim())"
                />
                <MediaThumbGrid
                  v-if="entry.item.media?.length"
                  :media="entry.item.media"
                  :gallery="pairGallery"
                  :highlight="keyword.trim()"
                  compact
                  :sender-name="entry.item.from_name"
                  :timestamp="entry.item.timestamp"
                />
              </div>

              <div class="prof-chat-meta-bar">
                <span class="prof-chat-clock">{{ formatClock(entry.item.timestamp, store.activeTimeZone) }}</span>
                <button
                  type="button"
                  class="prof-chat-act"
                  title="查看前后各 15 条群聊上下文"
                  @click="openContext(entry.item.id, entry.item.from_name, entry.item.content, entry.item.timestamp)"
                >
                  📍 上下文
                </button>
                <button
                  type="button"
                  class="prof-chat-act"
                  title="收藏原话到知识收藏"
                  @click="starReply(entry.item)"
                >
                  ☆ 收藏
                </button>
              </div>
            </div>
          </article>
        </template>

        <button
          v-if="hasMore"
          type="button"
          class="btn btn-secondary btn-sm prof-pair-more"
          :disabled="loadingMore"
          @click="fetchReplies({ append: true })"
        >
          {{ loadingMore ? "加载中…" : `加载更多（已显示 ${items.length}/${data?.total || 0}）` }}
        </button>
      </div>
    </section>
  </div>
</template>
