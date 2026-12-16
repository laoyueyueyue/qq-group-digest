<script setup>
import { computed, onMounted, ref } from "vue";
import MonitorHealthTab from "@/components/monitor/MonitorHealthTab.vue";
import MonitorLogsTab from "@/components/monitor/MonitorLogsTab.vue";
import MonitorModelsTab from "@/components/monitor/MonitorModelsTab.vue";
import MonitorOverviewTab from "@/components/monitor/MonitorOverviewTab.vue";
import { api } from "@/core/api";
import { formatDurationMs, formatTokensCompact } from "@/core/monitor";
import { showToast } from "@/core/store";

const windowDays = ref(7);
const activeSubTab = ref("overview"); // overview | models | logs | health

const loadingOverview = ref(false);
const overview = ref(null);
const backendOutdated = ref(false);
const healthOverall = ref("");
const logPreset = ref(null);
const refreshToken = ref(0);

const kpi = computed(
  () =>
    overview.value?.kpi || {
      total_tokens: 0,
      prompt_tokens: 0,
      completion_tokens: 0,
      total_calls: 0,
      ok_calls: 0,
      error_calls: 0,
      cache_hits: 0,
      success_rate: 100,
      retry_calls: 0,
      retry_rate: 0,
      cache_hit_rate: 0,
      avg_ttft_ms: 0,
      avg_duration_ms: 0,
      avg_tokens_per_sec: 0,
      cache_files: 0,
      cache_mb: 0,
    }
);

const facets = computed(
  () => overview.value?.facets || { models: [], task_types: [], error_types: [] }
);

function handleMonitorApiError(prefix, err) {
  const msg = String(err?.message || "");
  if (msg === "Not Found" || /\b404\b/.test(msg)) {
    if (!backendOutdated.value) {
      backendOutdated.value = true;
      showToast(
        "后端似乎仍在运行旧版本（缺少监控接口），请双击 start.bat / start_all.bat 重启后再刷新",
        "error"
      );
    }
    return;
  }
  showToast(`${prefix}: ${msg}`, "error");
}

async function loadOverview() {
  loadingOverview.value = true;
  try {
    overview.value = await api(`/api/monitor/overview?days=${windowDays.value}`);
    backendOutdated.value = false;
  } catch (err) {
    handleMonitorApiError("加载监控总览失败", err);
  } finally {
    loadingOverview.value = false;
  }
}

async function onChangeWindow(days) {
  if (windowDays.value === days) return;
  windowDays.value = days;
  await loadOverview();
}

async function refreshAll() {
  await loadOverview();
  if (activeSubTab.value === "logs" || activeSubTab.value === "health") {
    refreshToken.value += 1;
  }
}

function jumpToLogs(preset = {}) {
  logPreset.value = { ts: Date.now(), ...preset };
  activeSubTab.value = "logs";
}

onMounted(loadOverview);
</script>

<template>
  <section class="monitor-page">
    <!-- 顶部标题栏 -->
    <div class="page-header">
      <div>
        <h1>📈 模型监控与调用诊断</h1>
        <p class="muted">
          离线追踪 Token 消耗趋势、模型首字延迟（TTFT）与吞吐、失败排障建议、系统健康体检及断点缓存
        </p>
      </div>
      <div class="header-actions">
        <div class="monitor-window-pills" role="group" aria-label="监控时间范围">
          <button
            v-for="d in [7, 14, 30]"
            :key="d"
            type="button"
            class="monitor-window-btn"
            :class="{ active: windowDays === d }"
            @click="onChangeWindow(d)"
          >
            近 {{ d }} 天
          </button>
        </div>
        <button type="button" class="btn btn-secondary" @click="activeSubTab = 'health'">
          🩺 一键系统体检
        </button>
        <button
          type="button"
          class="btn btn-ghost"
          :disabled="loadingOverview"
          @click="refreshAll"
        >
          🔄 {{ loadingOverview ? "刷新中..." : "刷新" }}
        </button>
      </div>
    </div>

    <!-- 旧版后端防呆横幅 -->
    <div v-if="backendOutdated" class="health-banner warn" style="margin-bottom: 0;">
      <div>
        <strong>⚠️ 检测到后端仍在运行旧版本（缺少 /api/monitor 接口）</strong>
        <div class="small muted">
          前端页面已是最新版本，但后台 Python 进程尚未重启。请双击 <code>start.bat</code> 或
          <code>start_all.bat</code>（新版启动器会自动停止旧后端并重启）后刷新页面。
        </div>
      </div>
      <button type="button" class="btn btn-secondary btn-sm" @click="refreshAll">🔄 重试连接</button>
    </div>

    <!-- 顶部 4 张核心 KPI 卡片 -->
    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">近 {{ windowDays }} 天 Token 消耗</div>
          <span class="stat-icon stat-icon-blue">⚡</span>
        </div>
        <div class="stat-value">{{ formatTokensCompact(kpi.total_tokens) }}</div>
        <div class="stat-sub">
          输入 {{ formatTokensCompact(kpi.prompt_tokens) }} · 输出 {{ formatTokensCompact(kpi.completion_tokens) }}
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">调用成功率 & 重试率</div>
          <span class="stat-icon stat-icon-green">🛡️</span>
        </div>
        <div
          class="stat-value"
          :style="{
            color:
              kpi.error_calls === 0
                ? '#059669'
                : kpi.success_rate >= 90
                  ? '#b45309'
                  : '#dc2626',
          }"
        >
          {{ kpi.total_calls > 0 ? `${kpi.success_rate}%` : "—" }}
        </div>
        <div class="stat-sub">
          成功 {{ kpi.ok_calls }} / 失败 {{ kpi.error_calls }} · 重试率 {{ kpi.retry_rate }}%
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">平均首字延迟 (TTFT)</div>
          <span class="stat-icon stat-icon-amber">⏱️</span>
        </div>
        <div class="stat-value">
          {{ kpi.avg_ttft_ms > 0 ? formatDurationMs(kpi.avg_ttft_ms) : "—" }}
        </div>
        <div class="stat-sub">
          平均总耗时 {{ formatDurationMs(kpi.avg_duration_ms) }} · 吞吐
          {{ kpi.avg_tokens_per_sec > 0 ? `${kpi.avg_tokens_per_sec} tok/s` : "—" }}
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">分段断点缓存</div>
          <span class="stat-icon stat-icon-violet">💾</span>
        </div>
        <div class="stat-value">{{ kpi.cache_hits }} 次命中</div>
        <div class="stat-sub">
          Map 命中率 {{ kpi.cache_hit_rate }}% · 磁盘 {{ kpi.cache_files }} 片 ({{ kpi.cache_mb }} MB)
        </div>
      </div>
    </div>

    <!-- 4 个子标签页 -->
    <div class="monitor-subtabs">
      <button
        type="button"
        class="monitor-subtab"
        :class="{ active: activeSubTab === 'overview' }"
        @click="activeSubTab = 'overview'"
      >
        📊 趋势与消耗分布
      </button>
      <button
        type="button"
        class="monitor-subtab"
        :class="{ active: activeSubTab === 'models' }"
        @click="activeSubTab = 'models'"
      >
        🏆 模型性能榜单
        <span v-if="(overview?.models || []).length" class="pill pill-muted pill-compact">
          {{ overview.models.length }}
        </span>
      </button>
      <button
        type="button"
        class="monitor-subtab"
        :class="{ active: activeSubTab === 'logs' }"
        @click="activeSubTab = 'logs'"
      >
        🧾 调用流水 & 排障日志
        <span v-if="kpi.error_calls > 0" class="monitor-badge-danger">
          {{ kpi.error_calls }} 失败
        </span>
      </button>
      <button
        type="button"
        class="monitor-subtab"
        :class="{ active: activeSubTab === 'health' }"
        @click="activeSubTab = 'health'"
      >
        🩺 系统体检 & 分段缓存
        <span
          v-if="healthOverall && healthOverall !== 'healthy'"
          :class="healthOverall === 'error' ? 'monitor-badge-danger' : 'monitor-badge-warn'"
        >
          {{ healthOverall === "error" ? "需处理" : "有提醒" }}
        </span>
      </button>
    </div>

    <MonitorOverviewTab
      v-if="activeSubTab === 'overview'"
      :window-days="windowDays"
      :overview="overview"
      @jump-logs="jumpToLogs"
    />

    <MonitorModelsTab
      v-else-if="activeSubTab === 'models'"
      :window-days="windowDays"
      :models="overview?.models || []"
      @jump-logs="jumpToLogs"
    />

    <MonitorLogsTab
      v-else-if="activeSubTab === 'logs'"
      :facets="facets"
      :preset="logPreset"
      :refresh-token="refreshToken"
      @api-ok="backendOutdated = false"
      @api-error="({ prefix, err }) => handleMonitorApiError(prefix, err)"
    />

    <MonitorHealthTab
      v-else-if="activeSubTab === 'health'"
      :refresh-token="refreshToken"
      @jump-logs="jumpToLogs"
      @overview-dirty="loadOverview"
      @health-change="(h) => (healthOverall = h?.overall || '')"
      @api-ok="backendOutdated = false"
      @api-error="({ prefix, err }) => handleMonitorApiError(prefix, err)"
    />
  </section>
</template>
