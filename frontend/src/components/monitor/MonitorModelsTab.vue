<script setup>
import { computed, ref } from "vue";
import {
  formatDurationMs,
  formatTokensCompact,
  getLatencyLevel,
  sortModelMetrics,
} from "@/core/monitor";
import { formatRelativeTime } from "@/core/time";

const props = defineProps({
  windowDays: { type: Number, required: true },
  models: { type: Array, default: () => [] },
});

const emit = defineEmits(["jump-logs"]);

const sortKey = ref("total_tokens");
const sortDir = ref("desc");

const sortedModels = computed(() => sortModelMetrics(props.models, sortKey.value, sortDir.value));

function toggleSort(key) {
  if (sortKey.value === key) {
    sortDir.value = sortDir.value === "desc" ? "asc" : "desc";
  } else {
    sortKey.value = key;
    sortDir.value = key === "model" ? "asc" : "desc";
  }
}

function sortArrow(key) {
  if (sortKey.value !== key) return "";
  return sortDir.value === "desc" ? " ↓" : " ↑";
}

function rateBarClass(rate) {
  if (rate >= 95) return "rate-fill-ok";
  if (rate >= 80) return "rate-fill-warn";
  return "rate-fill-bad";
}
</script>

<template>
  <div class="card">
    <div class="trend-card-header">
      <h3 style="margin: 0;">模型性能与稳定性榜单（近 {{ windowDays }} 天，点击表头排序）</h3>
      <span class="muted small">TTFT 仅统计升级 v7 后流式首字到达耗时；吞吐 = 输出 Token / 成功耗时</span>
    </div>

    <div v-if="sortedModels.length" class="monitor-table-wrap">
      <table class="monitor-table">
        <thead>
          <tr>
            <th class="sortable" @click="toggleSort('model')">模型名称{{ sortArrow("model") }}</th>
            <th class="sortable" @click="toggleSort('total_calls')">调用次数{{ sortArrow("total_calls") }}</th>
            <th class="sortable" @click="toggleSort('success_rate')">成功率{{ sortArrow("success_rate") }}</th>
            <th class="sortable" @click="toggleSort('retry_rate')">重试率{{ sortArrow("retry_rate") }}</th>
            <th class="sortable" @click="toggleSort('avg_ttft_ms')">平均 TTFT{{ sortArrow("avg_ttft_ms") }}</th>
            <th class="sortable" @click="toggleSort('avg_duration_ms')">平均耗时{{ sortArrow("avg_duration_ms") }}</th>
            <th class="sortable" @click="toggleSort('tokens_per_sec')">吞吐{{ sortArrow("tokens_per_sec") }}</th>
            <th class="sortable" @click="toggleSort('total_tokens')">消耗 Token{{ sortArrow("total_tokens") }}</th>
            <th>最近使用</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in sortedModels" :key="m.model">
            <td>
              <strong>{{ m.model }}</strong>
              <span v-if="m.cache_hits > 0" class="pill pill-violet pill-compact" style="margin-left: 6px;">
                缓存 {{ m.cache_hits }}
              </span>
            </td>
            <td class="mono-num">
              {{ m.total_calls }}
              <span class="muted small">({{ m.ok_calls }}/{{ m.error_calls }})</span>
            </td>
            <td>
              <div class="rate-bar-inline">
                <div class="rate-track">
                  <div :class="rateBarClass(m.success_rate)" :style="{ width: `${m.success_rate}%` }"></div>
                </div>
                <span class="mono-num">{{ m.success_rate }}%</span>
              </div>
            </td>
            <td class="mono-num">
              <span :style="{ color: m.retry_rate > 15 ? '#b45309' : 'inherit' }">
                {{ m.retry_rate }}%
              </span>
            </td>
            <td class="mono-num">
              {{ formatDurationMs(m.avg_ttft_ms) }}
              <span
                v-if="m.avg_ttft_ms > 0"
                class="latency-chip"
                :class="`latency-${getLatencyLevel(m.avg_ttft_ms).level}`"
              >
                {{ getLatencyLevel(m.avg_ttft_ms).label }}
              </span>
            </td>
            <td class="mono-num">{{ formatDurationMs(m.avg_duration_ms) }}</td>
            <td class="mono-num">{{ m.tokens_per_sec > 0 ? `${m.tokens_per_sec} tok/s` : "—" }}</td>
            <td
              class="mono-num"
              :title="`输入 ${m.prompt_tokens.toLocaleString()} / 输出 ${m.completion_tokens.toLocaleString()}`"
            >
              <b>{{ formatTokensCompact(m.total_tokens) }}</b>
            </td>
            <td class="small muted">
              {{ m.last_used_at ? formatRelativeTime(m.last_used_at) : "-" }}
            </td>
            <td>
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                @click="emit('jump-logs', { model: m.model })"
              >
                流水
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="empty-state" style="padding: 46px 16px;">
      <div class="empty-icon">🏆</div>
      <p>近 {{ windowDays }} 天内暂无模型性能数据，发起一次总结或问答后即可自动采集。</p>
    </div>
  </div>
</template>
