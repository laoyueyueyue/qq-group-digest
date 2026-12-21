<script setup>
import { store, cancelTask, dismissTask } from "@/core/store";
</script>

<template>
  <div v-if="store.activeTasks.length" class="task-banner-stack">
    <div
      v-for="task in store.activeTasks"
      :key="task.task_id"
      class="task-banner"
      :class="{
        'task-pull': task.kind === 'pull',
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
            {{ task.kind === "pull" ? "⏹️ 停止补抓" : "⏹️ 停止总结" }}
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
  </div>
</template>
