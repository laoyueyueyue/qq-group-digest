<script setup>
import { computed } from "vue";
import ChatAvatar from "@/components/ChatAvatar.vue";
import { buildHourlyChart } from "@/core/profiles";
import { formatShortTime } from "@/core/time";
import { store } from "@/core/store";

const props = defineProps({
  stats: { type: Object, required: true },
});

const emit = defineEmits(["select-peer"]);

const chart = computed(() => buildHourlyChart(props.stats?.hourly_distribution || []));
const aliases = computed(() => props.stats?.aliases || []);
const interactions = computed(() => props.stats?.top_interactions || []);
</script>

<template>
  <section class="prof-section card prof-behavior-card">
    <div class="prof-section-head">
      <div>
        <h3>📊 客观行为面板</h3>
        <span class="small muted">
          点开即看 · 0 Token 统计
          <template v-if="stats.live_raw_available === false"> · 原始消息已过期清理（展示持久快照）</template>
        </span>
      </div>
      <span v-if="stats.peak_period" class="pill pill-info pill-compact">
        ⏰ {{ stats.peak_period }}
      </span>
    </div>

    <!-- 关键客观数字 -->
    <div class="prof-kpi-grid">
      <div class="prof-kpi-box">
        <div class="prof-kpi-val">{{ stats.total_msgs ?? 0 }}</div>
        <div class="prof-kpi-lbl">累计发言</div>
      </div>
      <div class="prof-kpi-box">
        <div class="prof-kpi-val">{{ stats.effective_msgs ?? 0 }}</div>
        <div class="prof-kpi-lbl">有效发言</div>
      </div>
      <div class="prof-kpi-box">
        <div class="prof-kpi-val">{{ stats.avg_chars ?? 0 }}</div>
        <div class="prof-kpi-lbl">有效平均字数</div>
      </div>
      <div class="prof-kpi-box">
        <div class="prof-kpi-val">{{ stats.active_days ?? 0 }}</div>
        <div class="prof-kpi-lbl">活跃天数</div>
      </div>
      <div class="prof-kpi-box">
        <div class="prof-kpi-val" :class="{ 'is-highlight': (stats.new_effective_since_profile || 0) > 0 }">
          {{ stats.new_effective_since_profile ?? 0 }}
        </div>
        <div class="prof-kpi-lbl">新增待分析</div>
      </div>
    </div>

    <div class="prof-behavior-cols">
      <!-- 24 小时活跃分布（离线 SVG） -->
      <div class="prof-behavior-block">
        <div class="prof-sub-title">24 小时活跃时段分布</div>
        <svg
          class="prof-hourly-svg"
          :viewBox="`0 0 ${chart.width} ${chart.height}`"
          role="img"
          aria-label="24 小时活跃时段分布柱状图"
        >
          <line
            x1="8"
            :x2="chart.width - 8"
            :y1="chart.baselineY"
            :y2="chart.baselineY"
            stroke="#e2e8f0"
            stroke-width="1"
          />
          <g v-for="bar in chart.bars" :key="bar.hour">
            <rect
              :x="bar.x"
              :y="bar.y"
              :width="bar.width"
              :height="bar.height"
              rx="2"
              :fill="bar.isPeak ? '#2563eb' : (bar.count > 0 ? '#93c5fd' : '#e2e8f0')"
            >
              <title>{{ bar.label }}:00 - {{ bar.count }} 条（{{ bar.pct }}%）</title>
            </rect>
            <text
              v-if="bar.showLabel"
              :x="bar.cx"
              :y="chart.height - 6"
              text-anchor="middle"
              font-size="10"
              fill="#64748b"
            >
              {{ bar.label }}
            </text>
          </g>
        </svg>
      </div>

      <!-- 高频互动对象 Top 5 -->
      <div class="prof-behavior-block">
        <div class="prof-sub-title">高频互动对象 Top 5（基于直接引用回复）</div>
        <div v-if="interactions.length" class="prof-inter-list">
          <button
            v-for="peer in interactions"
            :key="peer.sender_id"
            type="button"
            class="prof-inter-item"
            :title="`点击查看 ${peer.sender_name} 的画像`"
            @click="emit('select-peer', peer.sender_id)"
          >
            <ChatAvatar class="prof-mini-avatar" :identifier="peer.sender_id" :name="peer.sender_name" />
            <span class="prof-inter-name">{{ peer.sender_name }}</span>
            <span class="small muted">
              共 {{ peer.total_count }} 次（回TA {{ peer.replied_to_them }} / TA回 {{ peer.replied_by_them }}）
            </span>
          </button>
        </div>
        <div v-else class="small muted" style="padding: 12px 0">
          暂无可统计的直接引用互动记录
        </div>
      </div>
    </div>

    <!-- 曾用名 / 群名片变更记录 -->
    <div v-if="aliases.length" class="prof-aliases-row">
      <span class="small muted" style="font-weight: 600">曾用名 / 群名片：</span>
      <div class="prof-alias-pills">
        <span
          v-for="(a, idx) in aliases"
          :key="`${a.name}-${idx}`"
          class="prof-alias-pill"
          :title="a.last_ts ? `最近使用：${formatShortTime(a.last_ts, store.activeTimeZone)}` : ''"
        >
          {{ a.name }}
          <small class="muted">({{ a.count }}条)</small>
        </span>
      </div>
    </div>
  </section>
</template>
