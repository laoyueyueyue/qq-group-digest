<script setup>
import { computed, ref, watch } from "vue";
import { buildDailyTrendChart, formatTokensCompact } from "@/core/monitor";

const props = defineProps({
  windowDays: { type: Number, required: true },
  overview: { type: Object, default: null },
});

const emit = defineEmits(["jump-logs"]);

const hoveredBarIndex = ref(null);
const selectedDate = ref("");

watch(
  () => props.windowDays,
  () => {
    selectedDate.value = "";
    hoveredBarIndex.value = null;
  }
);

const trendChart = computed(() =>
  buildDailyTrendChart(props.overview?.daily_trend || [], { width: 760, height: 232 })
);

const activeBar = computed(() => {
  const bars = trendChart.value.bars || [];
  if (!bars.length) return null;
  if (hoveredBarIndex.value !== null && bars[hoveredBarIndex.value]) {
    return bars[hoveredBarIndex.value];
  }
  if (selectedDate.value) {
    const found = bars.find((b) => b.date === selectedDate.value);
    if (found) return found;
  }
  for (let i = bars.length - 1; i >= 0; i--) {
    if (bars[i].total_tokens > 0 || bars[i].error_calls > 0 || bars[i].cache_hits > 0) {
      return bars[i];
    }
  }
  return bars[bars.length - 1];
});
</script>

<template>
  <div class="card">
    <div class="trend-card-header">
      <h3 style="margin: 0;">每日 Token 消耗趋势（近 {{ windowDays }} 天 · 离线矢量图）</h3>
      <div class="trend-legend">
        <span class="legend-item"><i class="legend-dot legend-prompt"></i>输入 (Prompt)</span>
        <span class="legend-item"><i class="legend-dot legend-completion"></i>输出 (Completion)</span>
        <span class="legend-item"><i class="legend-dot legend-error"></i>当日有失败</span>
      </div>
    </div>

    <div class="trend-svg-wrap">
      <svg
        :viewBox="`0 0 ${trendChart.width} ${trendChart.height}`"
        class="trend-svg"
        role="img"
        aria-label="每日 Token 消耗堆叠柱状图"
      >
        <g v-for="tick in trendChart.yTicks" :key="tick.value">
          <line
            :x1="trendChart.pad.left"
            :x2="trendChart.width - trendChart.pad.right"
            :y1="tick.y"
            :y2="tick.y"
            class="trend-grid-line"
          />
          <text
            :x="trendChart.pad.left - 8"
            :y="tick.y + 4"
            text-anchor="end"
            class="trend-axis-label"
          >
            {{ tick.label }}
          </text>
        </g>

        <g
          v-for="bar in trendChart.bars"
          :key="bar.date"
          class="trend-bar-group"
          :class="{ selected: selectedDate === bar.date }"
          @mouseenter="hoveredBarIndex = bar.index"
          @mouseleave="hoveredBarIndex = null"
          @click="selectedDate = bar.date"
        >
          <rect
            :x="bar.hitX"
            :y="trendChart.pad.top"
            :width="bar.hitW"
            :height="trendChart.plotH"
            class="trend-bar-hover-bg"
            rx="4"
          />
          <rect
            v-if="bar.promptH > 0"
            :x="bar.x"
            :y="bar.promptY"
            :width="bar.width"
            :height="bar.promptH"
            fill="#3b82f6"
            rx="2"
          />
          <rect
            v-if="bar.compH > 0"
            :x="bar.x"
            :y="bar.compY"
            :width="bar.width"
            :height="bar.compH"
            fill="#8b5cf6"
            rx="2"
          />
          <circle
            v-if="bar.error_calls > 0"
            :cx="bar.centerX"
            :cy="Math.max(trendChart.pad.top + 5, bar.topY - 7)"
            r="4"
            fill="#ef4444"
          />
          <text
            v-if="bar.showLabel"
            :x="bar.centerX"
            :y="trendChart.height - 9"
            text-anchor="middle"
            class="trend-axis-label"
          >
            {{ bar.label }}
          </text>
        </g>
      </svg>
    </div>

    <div v-if="activeBar" class="trend-tooltip">
      <div class="trend-tooltip-metrics">
        <strong>📅 {{ activeBar.date }}</strong>
        <span>总计 <b>{{ activeBar.total_tokens.toLocaleString() }}</b> tok</span>
        <span>输入 {{ activeBar.prompt_tokens.toLocaleString() }}</span>
        <span>输出 {{ activeBar.completion_tokens.toLocaleString() }}</span>
        <span>成功 {{ activeBar.ok_calls }} 次</span>
        <span v-if="activeBar.error_calls > 0" style="color: #dc2626; font-weight: 600;">
          失败 {{ activeBar.error_calls }} 次
        </span>
        <span v-if="activeBar.cache_hits > 0" style="color: #6d28d9;">
          缓存命中 {{ activeBar.cache_hits }} 次
        </span>
      </div>
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        @click="emit('jump-logs', { date: activeBar.date })"
      >
        查看当日流水 →
      </button>
    </div>
  </div>

  <!-- 双栏分布：业务类型 & 群聊排行 -->
  <div class="monitor-split-grid">
    <div class="card" style="margin-bottom: 0;">
      <h3>按业务类型消耗分布</h3>
      <div v-if="(overview?.by_task_type || []).length" class="dist-list">
        <div v-for="item in overview.by_task_type" :key="item.category" class="dist-item">
          <div class="dist-item-head">
            <span class="dist-item-name">{{ item.label }}</span>
            <span class="dist-item-meta">
              {{ formatTokensCompact(item.total_tokens) }} ({{ item.share_pct }}%) · {{ item.calls }} 次
              <template v-if="item.error_calls > 0">
                · <span style="color: #dc2626;">{{ item.error_calls }} 失败</span>
              </template>
            </span>
          </div>
          <div class="dist-bar-track">
            <div
              class="dist-bar-fill"
              :style="{ width: `${Math.max(item.total_tokens > 0 ? 3 : 0, item.share_pct)}%` }"
            ></div>
          </div>
        </div>
      </div>
      <p v-else class="muted small">当前时间窗口内暂无模型消耗记录。</p>
    </div>

    <div class="card" style="margin-bottom: 0;">
      <h3>按群聊消耗排行 (Top 12)</h3>
      <div v-if="(overview?.by_group || []).length" class="dist-list">
        <div v-for="item in overview.by_group" :key="item.group_id || '__global__'" class="dist-item">
          <div class="dist-item-head">
            <span class="dist-item-name" :title="item.group_name">{{ item.group_name }}</span>
            <span class="dist-item-meta">
              {{ formatTokensCompact(item.total_tokens) }} ({{ item.share_pct }}%) · {{ item.calls }} 次
            </span>
          </div>
          <div class="dist-bar-track">
            <div
              class="dist-bar-fill group-fill"
              :style="{ width: `${Math.max(item.total_tokens > 0 ? 3 : 0, item.share_pct)}%` }"
            ></div>
          </div>
        </div>
      </div>
      <p v-else class="muted small">当前时间窗口内暂无群聊消耗记录。</p>
    </div>
  </div>

  <!-- 错误分类速览 -->
  <div class="card">
    <div class="trend-card-header" style="margin-bottom: 12px;">
      <h3 style="margin: 0;">异常与失败诊断速览（近 {{ windowDays }} 天）</h3>
      <button
        v-if="(overview?.error_breakdown || []).length"
        type="button"
        class="btn btn-danger btn-sm"
        @click="emit('jump-logs', { status: 'error' })"
      >
        查看全部失败日志 →
      </button>
    </div>
    <div v-if="(overview?.error_breakdown || []).length" class="error-summary-grid">
      <div v-for="err in overview.error_breakdown" :key="err.error_type" class="error-summary-card">
        <div class="error-summary-top">
          <span class="error-summary-title">⚠️ {{ err.label }}</span>
          <span class="monitor-badge-danger">{{ err.count }} 次</span>
        </div>
        <div class="error-summary-tip">{{ err.suggestion }}</div>
        <div style="margin-top: 4px;">
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            @click="emit('jump-logs', { status: 'error', error_type: err.error_type })"
          >
            筛选此类日志
          </button>
        </div>
      </div>
    </div>
    <div v-else class="safe-box">
      ✅ <strong>运行稳健：</strong>近 {{ windowDays }} 天内未发生模型调用失败记录。
    </div>
  </div>
</template>
