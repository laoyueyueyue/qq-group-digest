<script setup>
import { computed } from "vue";
import { executeSummary, getModeLabel, openArchiveInTab, store } from "@/core/store";

const og = computed(() => store.overlapGuard);
const chk = computed(() => og.value.checkData || {});
const pending = computed(() => og.value.pendingArgs || {});

function close() {
  store.overlapGuard.open = false;
  store.overlapGuard.checkData = null;
  store.overlapGuard.pendingArgs = null;
}

function jumpToArchive(summaryId) {
  close();
  openArchiveInTab(summaryId);
}

async function proceedOriginal() {
  const p = pending.value;
  close();
  if (p.groupId) {
    await executeSummary(p.groupId, p.rangeMode, p.startDate, p.endDate);
  }
}

async function switchToIncremental() {
  const p = pending.value;
  close();
  if (p.groupId) {
    await executeSummary(p.groupId, "incremental");
  }
}
</script>

<template>
  <div v-if="og.open" class="modal">
    <div class="modal-backdrop" @click="close"></div>
    <div class="modal-dialog modal-dialog-og">
      <div class="modal-header">
        <h3>⚠️ 检测到重叠归档 · 防重复消耗 Token</h3>
        <button type="button" class="btn btn-ghost btn-sm" @click="close">✕ 关闭</button>
      </div>
      <div class="modal-body og-body">
        <div class="og-reason">{{ chk.warning_reason }}</div>
        <div class="og-list">
          <div v-for="o in chk.overlap_items || []" :key="o.id" class="og-item">
            <span>
              📅 <strong>{{ o.summary_date }}</strong> · {{ getModeLabel(o.range_mode) }} ·
              {{ o.message_count }} 条消息
            </span>
            <span class="og-item-link" @click="jumpToArchive(o.id)">直接阅读 →</span>
          </div>
        </div>
      </div>
      <div class="mp-footer">
        <button type="button" class="btn btn-ghost btn-sm" @click="close">取消</button>
        <div class="reader-actions">
          <button type="button" class="btn btn-secondary btn-sm" @click="proceedOriginal">
            🔄 仍按原范围总结 ({{ chk.message_count || 0 }} 条)
          </button>
          <button
            v-if="(chk.pending_messages || 0) > 0 && pending.rangeMode !== 'incremental'"
            type="button"
            class="btn btn-primary btn-sm"
            @click="switchToIncremental"
          >
            ⚡ 改用增量（只总结未读 {{ chk.pending_messages }} 条）
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
