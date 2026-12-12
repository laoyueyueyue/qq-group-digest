<script setup>
import { store, cancelTask } from "@/core/store";
</script>

<template>
  <div v-if="store.activeTasks.length" class="task-banner-stack">
    <div
      v-for="task in store.activeTasks"
      :key="task.task_id"
      class="task-banner"
      :class="{ 'task-pull': task.kind === 'pull' }"
    >
      <div class="task-banner-top">
        <strong>{{ task.title }}</strong>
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
        </div>
      </div>
      <div class="progress-bar">
        <div class="progress-fill" :style="{ width: `${task.pct}%` }"></div>
      </div>
      <div class="task-banner-msg">{{ task.message }}</div>
    </div>
  </div>
</template>
