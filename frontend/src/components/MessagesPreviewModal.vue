<script setup>
import { computed, ref, watch } from "vue";
import ChatTimeline from "./ChatTimeline.vue";
import {
  cancelTask,
  openMediaBackfillModal,
  openMessagesPreviewModal,
  refreshMediaQueueStatus,
  showToast,
  startPullTask,
  store,
} from "@/core/store";

const timelineRef = ref(null);
const modal = computed(() => store.messagesModal);
const onebotConnected = computed(() => Boolean(store.dashboard?.onebot?.connected));

const titleText = computed(() => {
  const m = modal.value;
  const suffix =
    m.senderWhitelistActive && !m.includeAll ? `（仅白名单 ${m.allowedSenders.length} 人）` : "";
  return `${m.groupName} · 最近 ${m.items.length} 条原消息${suffix}`;
});

watch(
  () => modal.value.loading,
  (loading) => {
    if (!loading && modal.value.open) {
      timelineRef.value?.scrollToBottomInstant();
    }
  }
);

function close() {
  store.messagesModal.open = false;
  store.messagesModal.activePullWarning = "";
}

function dismissPullWarning() {
  store.messagesModal.activePullWarning = "";
}

function onLimitChange(e) {
  const nextLimit = Number(e.target.value) || 200;
  openMessagesPreviewModal(modal.value.groupId, modal.value.groupName, modal.value.includeAll, nextLimit);
}

function onIncludeAllChange(val) {
  openMessagesPreviewModal(modal.value.groupId, modal.value.groupName, val, modal.value.limit);
}

function onRefreshPreview() {
  refreshMediaQueueStatus();
  openMessagesPreviewModal(modal.value.groupId, modal.value.groupName, modal.value.includeAll, modal.value.limit);
}

function onOpenBackfillForGroup() {
  const gid = modal.value.groupId;
  const gname = modal.value.groupName;
  openMediaBackfillModal({
    groupId: gid,
    groupName: gname,
    onDone: async () => {
      if (store.messagesModal.open && store.messagesModal.groupId === gid) {
        await openMessagesPreviewModal(
          store.messagesModal.groupId,
          store.messagesModal.groupName,
          store.messagesModal.includeAll,
          store.messagesModal.limit
        );
      }
    },
  });
}

async function onPullGap(gf) {
  const minutes = Math.max(1, Math.round((gf.gapEndTs - gf.gapStartTs) / 60));
  showToast(`开始回填约 ${minutes} 分钟断层（温和节流分页，最多 10000 条）...`, "info");
  await startPullTask(
    "/api/onebot/pull-history",
    {
      group_id: gf.groupId,
      anchor_message_id: gf.anchorMsgId || null,
      target_start_ts: gf.gapStartTs,
      target_end_ts: gf.gapEndTs,
      stop_on_overlap: false,
      async_mode: true,
    },
    {
      showInModal: true,
      onDone: async (task) => {
        if (store.messagesModal.open && store.messagesModal.groupId === gf.groupId) {
          let nextLimit = store.messagesModal.limit;
          if ((task.inserted || 0) > 150 && nextLimit < 1000) nextLimit = 1000;
          await openMessagesPreviewModal(
            store.messagesModal.groupId,
            store.messagesModal.groupName,
            store.messagesModal.includeAll,
            nextLimit
          );
        }
      },
    }
  );
}
</script>

<template>
  <div v-if="modal.open" class="modal">
    <div class="modal-backdrop" @click="close"></div>
    <div class="modal-dialog modal-dialog-wide">
      <div class="modal-header">
        <h3>{{ titleText }}</h3>
        <div class="reader-actions">
          <button
            v-if="onebotConnected && /^\d+$/.test(modal.groupId)"
            type="button"
            class="btn btn-secondary btn-sm"
            title="补拉本群近期缺失的图片/语音，或重试此前下载失败的媒体"
            @click="onOpenBackfillForGroup"
          >
            🖼️ 补拉缺失图片/语音
          </button>
          <select
            :value="modal.limit"
            style="width: auto; padding: 5px 10px; font-size: 12.5px;"
            @change="onLimitChange"
          >
            <option :value="100">最近 100 条</option>
            <option :value="200">最近 200 条</option>
            <option :value="500">最近 500 条</option>
            <option :value="1000">最近 1000 条</option>
            <option :value="2000">最近 2000 条</option>
            <option :value="5000">最近 5000 条</option>
            <option :value="10000">最近 10000 条</option>
          </select>
          <button type="button" class="btn btn-ghost btn-sm" @click="close">✕ 关闭</button>
        </div>
      </div>

      <ChatTimeline
        ref="timelineRef"
        :items="modal.items"
        :group-id="modal.groupId"
        id-prefix="mdl"
        :modal-mode="true"
        :loading="modal.loading"
        :sender-whitelist-active="modal.senderWhitelistActive"
        :allowed-senders="modal.allowedSenders"
        :blocked-count="modal.blockedCount"
        :include-all="modal.includeAll"
        :onebot-connected="onebotConnected"
        @update:include-all="onIncludeAllChange"
        @pull-gap="onPullGap"
      >
        <template #banner>
          <div v-if="modal.activePullBanner" class="modal-pull-banner">
            <span>{{ modal.activePullBanner }}</span>
            <button
              v-if="modal.activePullTaskId"
              type="button"
              class="btn btn-danger btn-sm"
              @click="cancelTask(modal.activePullTaskId)"
            >
              ⏹️ 停止
            </button>
          </div>
          <div v-else-if="modal.activePullWarning" class="modal-pull-banner is-warning" role="alert">
            <span>{{ modal.activePullWarning }}</span>
            <button type="button" class="btn btn-ghost btn-sm" @click="dismissPullWarning">✕ 知道了</button>
          </div>
          <div
            v-if="store.mediaQueue.pending_total > 0 || store.mediaQueue.asr_queue_size > 0"
            class="modal-pull-banner is-media-queue"
            role="status"
          >
            <span>
              <template v-if="store.mediaQueue.pending_total > 0">
                🖼️ 媒体后台收纳中：队列剩余 {{ store.mediaQueue.pending_total }} 项
              </template>
              <template v-if="store.mediaQueue.pending_total > 0 && store.mediaQueue.asr_queue_size > 0"> · </template>
              <template v-if="store.mediaQueue.asr_queue_size > 0">
                🎙️ 语音转写中：剩余 {{ store.mediaQueue.asr_queue_size }} 条（完成后自动更新文字）
              </template>
              <template v-else>
                （下载完成后刷新即可看到新图片/语音）
              </template>
            </span>
            <button type="button" class="btn btn-ghost btn-sm" @click="onRefreshPreview">🔄 刷新</button>
          </div>
        </template>
      </ChatTimeline>
    </div>
  </div>
</template>
