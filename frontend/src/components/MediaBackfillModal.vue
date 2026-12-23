<script setup>
import { computed, ref, watch } from "vue";
import {
  closeMediaBackfillModal,
  startMediaBackfillTask,
  store,
} from "@/core/store";

const modal = computed(() => store.mediaBackfillModal);
const selectedGroupId = ref("all");
const selectedHours = ref(72);
const retryFailed = ref(true);
const submitting = ref(false);

const TIME_PRESETS = [
  { hours: 24, label: "近 24 小时", desc: "链接新鲜，补回率最高" },
  { hours: 72, label: "近 3 天", desc: "推荐 · 覆盖周末/近期讨论" },
  { hours: 168, label: "近 7 天", desc: "回溯一周，部分较旧链接可能已过期" },
];

const eligibleGroups = computed(() => {
  return (store.dashboard?.groups || []).filter(
    (g) =>
      g.enabled &&
      /^\d+$/.test(String(g.group_id || "")) &&
      (g.save_images !== false || g.save_audio !== false)
  );
});

watch(
  () => modal.value.open,
  (isOpen) => {
    if (isOpen) {
      selectedGroupId.value = modal.value.groupId || "all";
      selectedHours.value = modal.value.hours || 72;
      retryFailed.value = modal.value.retryFailed !== false;
      submitting.value = false;
    }
  }
);

async function onSubmit() {
  if (submitting.value) return;
  submitting.value = true;
  const onDone = modal.value.onDone;
  const payload = {
    group_id: selectedGroupId.value,
    hours: selectedHours.value,
    retry_failed: retryFailed.value,
  };
  closeMediaBackfillModal();
  await startMediaBackfillTask(payload, { onDone });
  submitting.value = false;
}
</script>

<template>
  <div v-if="modal.open" class="modal">
    <div class="modal-backdrop" @click="closeMediaBackfillModal"></div>
    <div class="modal-dialog" style="max-width: 520px;">
      <div class="modal-header">
        <h3>🖼️ 补拉近期缺失图片 / 语音</h3>
        <button type="button" class="btn btn-ghost btn-sm" @click="closeMediaBackfillModal">✕ 关闭</button>
      </div>

      <div class="modal-body" style="padding: 16px 20px; display: flex; flex-direction: column; gap: 14px;">
        <div class="safe-box" style="margin: 0;">
          <strong>0 Token · 严格只读：</strong>
          精准找出库里已有 <code>[图片]</code> / <code>[语音]</code> 文本但缺少本地文件的老消息，优先通过历史分页批量匹配新鲜链接，温和节流防风控。补回语音后若已开启自动转文字将自动衔接转写。
        </div>

        <div class="field-group" style="margin: 0;">
          <label class="field-label">补拉范围</label>
          <select v-model="selectedGroupId">
            <option value="all">
              全部已开启媒体收纳的白名单群（{{ eligibleGroups.length }} 个）
            </option>
            <option v-for="g in eligibleGroups" :key="g.group_id" :value="g.group_id">
              {{ g.name }} ({{ g.group_id }})
            </option>
          </select>
        </div>

        <div class="field-group" style="margin: 0;">
          <label class="field-label">回溯时间范围</label>
          <div class="media-backfill-ranges">
            <button
              v-for="opt in TIME_PRESETS"
              :key="opt.hours"
              type="button"
              class="media-backfill-range-btn"
              :class="{ active: selectedHours === opt.hours }"
              @click="selectedHours = opt.hours"
            >
              <strong>{{ opt.label }}</strong>
              <span class="small muted">{{ opt.desc }}</span>
            </button>
          </div>
        </div>

        <label class="media-backfill-check">
          <input v-model="retryFailed" type="checkbox" />
          <span>
            <strong>同时重试此前下载失败的媒体</strong>
            <span class="muted small">（包含历史断网或排队期间失败/未完成的图片与语音）</span>
          </span>
        </label>
      </div>

      <div class="modal-footer" style="padding: 12px 20px; display: flex; justify-content: flex-end; gap: 8px; border-top: 1px solid var(--border);">
        <button type="button" class="btn btn-ghost btn-sm" @click="closeMediaBackfillModal">取消</button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="submitting || !eligibleGroups.length"
          @click="onSubmit"
        >
          🖼️ 开始补拉
        </button>
      </div>
    </div>
  </div>
</template>
