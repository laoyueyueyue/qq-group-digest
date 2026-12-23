<script setup>
import { store, cancelTask, dismissTask, loadDashboard, refreshMediaQueueStatus } from "@/core/store";

async function onRefreshMediaQueue() {
  await Promise.all([refreshMediaQueueStatus(), loadDashboard()]);
}
</script>

<template>
  <div v-if="store.activeTasks.length || store.mediaQueue.pending_total > 0" class="task-banner-stack">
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

    <div v-if="store.mediaQueue.pending_total > 0" class="media-queue-banner" role="status">
      <div class="media-queue-banner-info">
        <span class="media-queue-dot"></span>
        <span>
          <strong>🖼️ 媒体后台收纳中：队列剩余 {{ store.mediaQueue.pending_total }} 项</strong>
          <span class="muted small">
            （本轮已就绪 {{ store.mediaQueue.session_completed }} 项<template v-if="store.mediaQueue.session_failed > 0"> · 失败 {{ store.mediaQueue.session_failed }} 项</template>，完成后刷新即可查看新图片与语音）
          </span>
        </span>
      </div>
      <button type="button" class="btn btn-ghost btn-sm" @click="onRefreshMediaQueue">
        🔄 刷新状态
      </button>
    </div>
  </div>
</template>
