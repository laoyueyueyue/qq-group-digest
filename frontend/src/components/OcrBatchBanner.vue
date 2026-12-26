<script setup>
import { computed, inject, ref } from "vue";
import { batchKey, statuses } from "@/core/ocrBatch";

const batch = inject(batchKey);
const job = computed(() => batch.job);
const dismissed = ref("");
</script>

<template>
  <section v-if="job && (batch.active || dismissed !== job.task_id)" class="card batch-banner" aria-label="历史图片识字进度">
    <div>
      <strong>历史图片识字 · {{ statuses[job.status] }}</strong>
      <div class="small muted">{{ job.group_name || "全部群" }} · {{ job.current }}/{{ job.total }} 张 · 失败 {{ job.failed }}</div>
      <div v-if="batch.syncError" role="alert">{{ batch.syncError }}</div>
    </div>
    <progress v-if="batch.active" aria-label="图片识别进度" :value="job.current" :max="job.total || 1" />
    <button type="button" class="btn btn-secondary btn-sm" @click="batch.open(null, true)">
      {{ batch.active ? "管理任务" : "查看结果" }}
    </button>
    <button v-if="!batch.active" type="button" class="btn btn-ghost btn-sm" @click="dismissed = job.task_id">收起</button>
  </section>
</template>

<style scoped>
.batch-banner { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 12px 16px; font-size: 14px; }
.batch-banner div { overflow-wrap: anywhere; margin-right: auto; }
progress { accent-color: var(--primary); max-width: 100%; }
</style>
