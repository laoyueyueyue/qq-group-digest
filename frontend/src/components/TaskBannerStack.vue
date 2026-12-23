<script setup>
import { store, cancelTask, dismissTask, loadDashboard, refreshMediaQueueStatus } from "@/core/store";

async function onRefreshMediaQueue() {
  await Promise.all([refreshMediaQueueStatus(), loadDashboard()]);
}
</script>

<template>
  <div
    v-if="store.activeTasks.length || store.mediaQueue.pending_total > 0 || store.mediaQueue.asr_queue_size > 0"
    class="task-banner-stack"
  >
    <div
      v-for="task in store.activeTasks"
      :key="task.task_id"
      class="task-banner"
      :class="{
        'task-pull': task.kind === 'pull' || task.kind === 'media_backfill',
        'task-warning': task.tone === 'warning' || task.status === 'partial' || task.incomplete,
        'task-error': task.tone === 'error' || task.status === 'failed',
        'task-done': task.tone === 'success' || (task.status === 'done' && !task.incomplete),
      }"
    >
      <div class="task-banner-top">
        <div class="task-banner-title-wrap">
          <strong>{{ task.title }}</strong>
          <span v-if="task.badgeText" class="task-status-badge">{{ task.badgeText }}</span>
        </div>
        <div class="task-banner-right">
          <span class="muted">{{ task.stepText }}</span>
          <button
            v-if="task.status === 'running'"
            type="button"
            class="btn btn-danger btn-sm"
            @click="cancelTask(task.task_id)"
          >
            {{
              task.kind === "pull"
                ? "⏹️ 停止补抓"
                : task.kind === "media_backfill"
                  ? "⏹️ 停止补拉"
                  : "⏹️ 停止总结"
            }}
          </button>
          <button
            v-else
            type="button"
            class="btn btn-ghost btn-sm"
            title="关闭提示"
            @click="dismissTask(task.task_id)"
          >
            ✕
          </button>
        </div>
      </div>
      <div class="progress-bar">
        <div class="progress-fill" :style="{ width: `${task.pct}%` }"></div>
      </div>
      <div class="task-banner-msg">{{ task.message }}</div>
    </div>

    <div
      v-if="store.mediaQueue.pending_total > 0 || store.mediaQueue.asr_queue_size > 0"
      class="media-queue-banner"
      role="status"
    >
      <div class="media-queue-banner-info">
        <span class="media-queue-dot"></span>
        <span>
          <strong v-if="store.mediaQueue.pending_total > 0">
            🖼️ 媒体后台收纳中：队列剩余 {{ store.mediaQueue.pending_total }} 项
          </strong>
          <strong v-if="store.mediaQueue.pending_total > 0 && store.mediaQueue.asr_queue_size > 0"> · </strong>
          <strong v-if="store.mediaQueue.asr_queue_size > 0">
            🎙️ 语音转写中：剩余 {{ store.mediaQueue.asr_queue_size }} 条
          </strong>
          <span class="muted small">
            <template v-if="store.mediaQueue.pending_total > 0">
              （本轮已就绪 {{ store.mediaQueue.session_completed }} 项<template v-if="store.mediaQueue.session_failed > 0"> · 失败 {{ store.mediaQueue.session_failed }} 项</template><template v-if="store.mediaQueue.asr_queue_size > 0">；语音转写完成后将自动更新文字</template><template v-else>，完成后刷新即可查看新图片与语音</template>）
            </template>
            <template v-else>
              （已完成 {{ store.mediaQueue.asr_completed_count }} 条<template v-if="store.mediaQueue.asr_failed_count > 0"> · 失败 {{ store.mediaQueue.asr_failed_count }} 条</template>，页面语音气泡将自动更新文字）
            </template>
          </span>
        </span>
      </div>
      <button type="button" class="btn btn-ghost btn-sm" @click="onRefreshMediaQueue">
        🔄 刷新状态
      </button>
    </div>
  </div>
</template>
