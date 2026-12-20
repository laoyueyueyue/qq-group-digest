<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ChatAvatar from "@/components/ChatAvatar.vue";
import { api } from "@/core/api";
import { collectMessage, editor, evidence } from "@/core/knowledge";
import { store } from "@/core/store";
import { formatTime } from "@/core/time";
import { formatSourceText } from "@/core/utils";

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

const nameA = computed(() => data.value?.member_a?.display_name || props.memberA?.display_name || props.memberA?.id || "");
const nameB = computed(() => data.value?.member_b?.display_name || props.memberB?.display_name || props.memberB?.id || "");

const filteredItems = computed(() => {
  const kw = keyword.value.trim().toLowerCase();
  return items.value.filter((item) => {
    if (directionFilter.value !== "all" && item.direction !== directionFilter.value) return false;
    if (kw) {
      const hay = `${item.from_name}\n${item.to_name}\n${item.content}\n${item.target_content || ""}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });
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
  // 若上层已打开上下文/收藏弹窗或追问抽屉，让上层优先处理 Esc
  if (evt.key === "Escape" && !evt.defaultPrevented && !evidence.value && !editor.value && !store.qaDrawer.open) {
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
              class="prof-pair-user"
              :title="`在图谱中聚焦 ${nameA}`"
              @click="$emit('focus-member', memberA.id)"
            >
              <ChatAvatar class="prof-pair-avatar" :identifier="memberA.id" :name="nameA" />
              <span class="prof-pair-name">{{ nameA }}</span>
            </button>
            <span class="prof-pair-arrow" aria-hidden="true">⇄</span>
            <button
              type="button"
              class="prof-pair-user"
              :title="`在图谱中聚焦 ${nameB}`"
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
          <div class="prof-pair-filters">
            <button
              type="button"
              class="prof-chip-btn"
              :class="{ active: directionFilter === 'all' }"
              @click="directionFilter = 'all'"
            >
              全部 {{ data?.total ?? items.length }}
            </button>
            <button
              type="button"
              class="prof-chip-btn"
              :class="{ active: directionFilter === 'a_to_b' }"
              @click="directionFilter = 'a_to_b'"
            >
              {{ nameA.slice(0, 5) }}→{{ nameB.slice(0, 5) }} {{ data?.a_to_b ?? 0 }}
            </button>
            <button
              type="button"
              class="prof-chip-btn"
              :class="{ active: directionFilter === 'b_to_a' }"
              @click="directionFilter = 'b_to_a'"
            >
              {{ nameB.slice(0, 5) }}→{{ nameA.slice(0, 5) }} {{ data?.b_to_a ?? 0 }}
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
      <div v-else-if="!filteredItems.length" class="muted small prof-pair-empty">
        {{ items.length ? "当前筛选条件下没有匹配的回复原话。" : "暂未检索到两人之间的引用回复原话。" }}
      </div>

      <div v-else class="prof-pair-list">
        <article
          v-for="item in filteredItems"
          :key="item.id"
          class="prof-reply-card"
          :class="item.direction === 'a_to_b' ? 'dir-ab' : 'dir-ba'"
        >
          <div class="prof-reply-meta">
            <span class="prof-reply-who">
              <strong>{{ item.from_name }}</strong>
              <span class="muted">↪ 回复</span>
              <strong>{{ item.to_name }}</strong>
            </span>
            <span class="prof-reply-right">
              <span class="muted prof-reply-time">{{ formatTime(item.timestamp, store.activeTimeZone) }}</span>
              <button
                type="button"
                class="kb-link"
                title="跳转到该条消息所在群聊上下文"
                @click="openContext(item.id, item.from_name, item.content, item.timestamp)"
              >
                📍 上下文
              </button>
              <button
                type="button"
                class="kb-link"
                title="收藏该条原话到知识收藏"
                @click="starReply(item)"
              >
                ☆ 收藏
              </button>
            </span>
          </div>

          <button
            v-if="item.target_content"
            type="button"
            class="prof-reply-quoted"
            title="点击查看被回复原话的群聊上下文"
            @click="openContext(item.target_row_id, item.to_name, item.target_content, item.target_timestamp)"
          >
            <span class="prof-reply-quoted-author">{{ item.to_name }}：</span>
            <span>{{ item.target_content }}</span>
          </button>

          <div
            class="prof-reply-body"
            v-html="formatSourceText(item.content, keyword.trim())"
          />
        </article>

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
