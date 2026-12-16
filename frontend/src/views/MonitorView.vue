<script setup>
import { computed, onMounted, reactive, ref } from "vue";
import { api, apiJson } from "@/core/api";
import {
  buildDailyTrendChart,
  buildDiagnosisCopyText,
  formatBytes,
  formatDurationMs,
  formatTokensCompact,
  getLatencyLevel,
  sortModelMetrics,
} from "@/core/monitor";
import { showToast, store, switchTab } from "@/core/store";
import { formatRelativeTime, formatShortTime } from "@/core/time";
import { copyToClipboard } from "@/core/utils";

const windowDays = ref(7);
const activeSubTab = ref("overview"); // overview | models | logs | health

const loadingOverview = ref(false);
const overview = ref(null);
const hoveredBarIndex = ref(null);
const selectedDate = ref("");
const backendOutdated = ref(false);

function handleMonitorApiError(prefix, err) {
  const msg = String(err?.message || "");
  if (msg === "Not Found" || /\b404\b/.test(msg)) {
    if (!backendOutdated.value) {
      backendOutdated.value = true;
      showToast("后端似乎仍在运行旧版本（缺少监控接口），请双击 start.bat / start_all.bat 重启后再刷新", "error");
    }
    return;
  }
  showToast(`${prefix}: ${msg}`, "error");
}

// 模型榜单排序
const modelSortKey = ref("total_tokens");
const modelSortDir = ref("desc");

// 调用流水
const loadingLogs = ref(false);
const logsData = ref({ total: 0, limit: 50, offset: 0, items: [] });
const expandedLogId = ref(null);
const logFilters = reactive({
  status: "all",
  model: "",
  task_type: "",
  error_type: "",
  date: "",
  days: 30,
  limit: 30,
  offset: 0,
});

// 健康体检与分段缓存
const loadingHealth = ref(false);
const probingLlm = ref(false);
const repairingArchives = ref(false);
const healthData = ref(null);

const loadingCache = ref(false);
const cleaningCache = ref(false);
const cacheData = ref(null);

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

const trendChart = computed(() =>
  buildDailyTrendChart(overview.value?.daily_trend || [], { width: 760, height: 232 })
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

const sortedModels = computed(() =>
  sortModelMetrics(overview.value?.models || [], modelSortKey.value, modelSortDir.value)
);

const facets = computed(
  () => overview.value?.facets || { models: [], task_types: [], error_types: [] }
);

const storageSegments = computed(() => {
  const st = healthData.value?.storage;
  if (!st || !st.total_bytes) {
    return { db: 0, arch: 0, cache: 0, avatar: 0 };
  }
  const t = st.total_bytes;
  return {
    db: Math.max(st.db_bytes > 0 ? 2 : 0, (st.db_bytes / t) * 100),
    arch: Math.max(st.archive_bytes > 0 ? 2 : 0, (st.archive_bytes / t) * 100),
    cache: Math.max(st.cache_bytes > 0 ? 2 : 0, (st.cache_bytes / t) * 100),
    avatar: Math.max(st.avatar_bytes > 0 ? 2 : 0, (st.avatar_bytes / t) * 100),
  };
});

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

async function loadLogs(resetOffset = false) {
  if (resetOffset) logFilters.offset = 0;
  loadingLogs.value = true;
  try {
    const params = new URLSearchParams();
    if (logFilters.status && logFilters.status !== "all") params.set("status", logFilters.status);
    if (logFilters.model) params.set("model", logFilters.model);
    if (logFilters.task_type) params.set("task_type", logFilters.task_type);
    if (logFilters.error_type) params.set("error_type", logFilters.error_type);
    if (logFilters.date) {
      params.set("date", logFilters.date);
    } else {
      params.set("days", String(logFilters.days));
    }
    params.set("limit", String(logFilters.limit));
    params.set("offset", String(logFilters.offset));
    logsData.value = await api(`/api/monitor/logs?${params.toString()}`);
    backendOutdated.value = false;
  } catch (err) {
    handleMonitorApiError("加载调用流水失败", err);
  } finally {
    loadingLogs.value = false;
  }
}

async function loadHealth(probeLlm = false) {
  loadingHealth.value = true;
  probingLlm.value = probeLlm;
  try {
    healthData.value = await api(`/api/monitor/health?probe_llm=${probeLlm ? "true" : "false"}`);
    backendOutdated.value = false;
    if (probeLlm) {
      const ok = healthData.value?.probe_llm?.ok;
      showToast(
        ok
          ? `模型网关探测成功（${healthData.value.probe_llm.latency_ms} ms）`
          : "模型网关探测失败，请查看体检详情",
        ok ? "success" : "error"
      );
    }
  } catch (err) {
    handleMonitorApiError("执行健康体检失败", err);
  } finally {
    loadingHealth.value = false;
    probingLlm.value = false;
  }
}

async function loadCache() {
  loadingCache.value = true;
  try {
    cacheData.value = await api("/api/monitor/cache?limit=120");
    backendOutdated.value = false;
  } catch (err) {
    handleMonitorApiError("读取分段缓存失败", err);
  } finally {
    loadingCache.value = false;
  }
}

async function onChangeWindow(days) {
  if (windowDays.value === days) return;
  windowDays.value = days;
  selectedDate.value = "";
  await loadOverview();
}

async function onSwitchSubTab(tab) {
  activeSubTab.value = tab;
  if (tab === "logs") {
    await loadLogs(false);
  } else if (tab === "health") {
    await Promise.all([loadHealth(false), loadCache()]);
  }
}

async function refreshAll() {
  const tasks = [loadOverview()];
  if (activeSubTab.value === "logs") tasks.push(loadLogs(false));
  if (activeSubTab.value === "health") tasks.push(loadHealth(false), loadCache());
  await Promise.all(tasks);
}

function toggleModelSort(key) {
  if (modelSortKey.value === key) {
    modelSortDir.value = modelSortDir.value === "desc" ? "asc" : "desc";
  } else {
    modelSortKey.value = key;
    modelSortDir.value = key === "model" ? "asc" : "desc";
  }
}

function sortArrow(key) {
  if (modelSortKey.value !== key) return "";
  return modelSortDir.value === "desc" ? " ↓" : " ↑";
}

function jumpToLogs({ status = "all", model = "", error_type = "", date = "" } = {}) {
  logFilters.status = status;
  logFilters.model = model;
  logFilters.task_type = "";
  logFilters.error_type = error_type;
  logFilters.date = date;
  logFilters.offset = 0;
  activeSubTab.value = "logs";
  loadLogs(true);
}

function resetLogFilters() {
  logFilters.status = "all";
  logFilters.model = "";
  logFilters.task_type = "";
  logFilters.error_type = "";
  logFilters.date = "";
  logFilters.days = 30;
  logFilters.offset = 0;
  loadLogs(true);
}

function prevLogPage() {
  if (logFilters.offset <= 0) return;
  logFilters.offset = Math.max(0, logFilters.offset - logFilters.limit);
  loadLogs(false);
}

function nextLogPage() {
  if (logFilters.offset + logFilters.limit >= (logsData.value.total || 0)) return;
  logFilters.offset += logFilters.limit;
  loadLogs(false);
}

async function onCopyDiagnosis(log) {
  const ok = await copyToClipboard(buildDiagnosisCopyText(log));
  showToast(ok ? "已复制诊断摘要到剪贴板" : "复制失败", ok ? "success" : "error");
}

async function onRepairArchives() {
  repairingArchives.value = true;
  try {
    const res = await apiJson("/api/monitor/health/repair", "POST", {});
    showToast(
      `归档无损修复完成：修复 ${res.repaired_count} 处，剩余异常 ${res.remaining_count} 处`,
      res.ok ? "success" : "info"
    );
    await loadHealth(false);
  } catch (err) {
    showToast(`修复归档失败: ${err.message}`, "error");
  } finally {
    repairingArchives.value = false;
  }
}

async function onCleanupCache(mode) {
  if (mode === "all") {
    const ok = confirm(
      "确定要清空全部 Map-Reduce 分段缓存吗？\n清理后仅释放临时磁盘空间，不会影响已归档的日报与知识整合；未完成的长任务重跑时将重新提炼。"
    );
    if (!ok) return;
  }
  cleaningCache.value = true;
  try {
    const res = await apiJson("/api/monitor/cache/cleanup", "POST", { mode, days: 3 });
    cacheData.value = res.cache;
    showToast(
      mode === "all"
        ? `已清空全部分段缓存（共删除 ${res.removed} 个文件）`
        : `已清理 3 天前过期缓存 ${res.removed} 个文件`,
      "success"
    );
    await Promise.all([loadOverview(), loadHealth(false)]);
  } catch (err) {
    showToast(`清理缓存失败: ${err.message}`, "error");
  } finally {
    cleaningCache.value = false;
  }
}

async function onDeleteCacheEntry(key) {
  try {
    await api(`/api/monitor/cache/${encodeURIComponent(key)}`, { method: "DELETE" });
    showToast("已删除该条分段缓存", "success");
    await Promise.all([loadCache(), loadOverview()]);
  } catch (err) {
    showToast(`删除缓存失败: ${err.message}`, "error");
  }
}

function handleHealthAction(action) {
  if (action === "repair_archives") {
    onRepairArchives();
  } else if (action === "view_errors") {
    jumpToLogs({ status: "error" });
  } else if (action === "open_settings") {
    switchTab("settings");
  } else if (action === "cleanup_cache") {
    onCleanupCache("expired");
  }
}

function rateBarClass(rate) {
  if (rate >= 95) return "rate-fill-ok";
  if (rate >= 80) return "rate-fill-warn";
  return "rate-fill-bad";
}

onMounted(async () => {
  await loadOverview();
});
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
        <button
          type="button"
          class="btn btn-secondary"
          @click="onSwitchSubTab('health')"
        >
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

    <!-- 顶部 4 张核心 KPI 卡片 -->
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
        @click="onSwitchSubTab('overview')"
      >
        📊 趋势与消耗分布
      </button>
      <button
        type="button"
        class="monitor-subtab"
        :class="{ active: activeSubTab === 'models' }"
        @click="onSwitchSubTab('models')"
      >
        🏆 模型性能榜单
        <span v-if="sortedModels.length" class="pill pill-muted pill-compact">{{ sortedModels.length }}</span>
      </button>
      <button
        type="button"
        class="monitor-subtab"
        :class="{ active: activeSubTab === 'logs' }"
        @click="onSwitchSubTab('logs')"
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
        @click="onSwitchSubTab('health')"
      >
        🩺 系统体检 & 分段缓存
        <span
          v-if="healthData && healthData.overall !== 'healthy'"
          :class="healthData.overall === 'error' ? 'monitor-badge-danger' : 'monitor-badge-warn'"
        >
          {{ healthData.overall === "error" ? "需处理" : "有提醒" }}
        </span>
      </button>
    </div>

    <!-- ==================== Tab 1: 趋势与消耗分布 ==================== -->
    <template v-if="activeSubTab === 'overview'">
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
            <!-- Y 轴网格线与刻度 -->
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

            <!-- 每日堆叠柱 -->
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
            @click="jumpToLogs({ date: activeBar.date })"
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
                <div class="dist-bar-fill" :style="{ width: `${Math.max(item.total_tokens > 0 ? 3 : 0, item.share_pct)}%` }"></div>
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
            @click="jumpToLogs({ status: 'error' })"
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
                @click="jumpToLogs({ status: 'error', error_type: err.error_type })"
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

    <!-- ==================== Tab 2: 模型性能榜单 ==================== -->
    <template v-else-if="activeSubTab === 'models'">
      <div class="card">
        <div class="trend-card-header">
          <h3 style="margin: 0;">模型性能与稳定性榜单（近 {{ windowDays }} 天，点击表头排序）</h3>
          <span class="muted small">TTFT 仅统计升级 v7 后流式首字到达耗时；吞吐 = 输出 Token / 成功耗时</span>
        </div>

        <div v-if="sortedModels.length" class="monitor-table-wrap">
          <table class="monitor-table">
            <thead>
              <tr>
                <th class="sortable" @click="toggleModelSort('model')">模型名称{{ sortArrow("model") }}</th>
                <th class="sortable" @click="toggleModelSort('total_calls')">调用次数{{ sortArrow("total_calls") }}</th>
                <th class="sortable" @click="toggleModelSort('success_rate')">成功率{{ sortArrow("success_rate") }}</th>
                <th class="sortable" @click="toggleModelSort('retry_rate')">重试率{{ sortArrow("retry_rate") }}</th>
                <th class="sortable" @click="toggleModelSort('avg_ttft_ms')">平均 TTFT{{ sortArrow("avg_ttft_ms") }}</th>
                <th class="sortable" @click="toggleModelSort('avg_duration_ms')">平均耗时{{ sortArrow("avg_duration_ms") }}</th>
                <th class="sortable" @click="toggleModelSort('tokens_per_sec')">吞吐{{ sortArrow("tokens_per_sec") }}</th>
                <th class="sortable" @click="toggleModelSort('total_tokens')">消耗 Token{{ sortArrow("total_tokens") }}</th>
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
                <td class="mono-num" :title="`输入 ${m.prompt_tokens.toLocaleString()} / 输出 ${m.completion_tokens.toLocaleString()}`">
                  <b>{{ formatTokensCompact(m.total_tokens) }}</b>
                </td>
                <td class="small muted">
                  {{ m.last_used_at ? formatRelativeTime(m.last_used_at) : "-" }}
                </td>
                <td>
                  <button
                    type="button"
                    class="btn btn-ghost btn-sm"
                    @click="jumpToLogs({ model: m.model })"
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

    <!-- ==================== Tab 3: 调用流水 & 排障日志 ==================== -->
    <template v-else-if="activeSubTab === 'logs'">
      <div class="card">
        <div class="logs-filter-bar">
          <div class="field">
            <label>状态</label>
            <select v-model="logFilters.status" @change="loadLogs(true)">
              <option value="all">全部状态</option>
              <option value="ok">成功 (ok)</option>
              <option value="error">失败 (error)</option>
              <option value="cache_hit">缓存命中 (cache_hit)</option>
            </select>
          </div>
          <div class="field">
            <label>模型</label>
            <select v-model="logFilters.model" @change="loadLogs(true)">
              <option value="">全部模型</option>
              <option v-for="m in facets.models" :key="m" :value="m">{{ m }}</option>
            </select>
          </div>
          <div class="field">
            <label>业务类型</label>
            <select v-model="logFilters.task_type" @change="loadLogs(true)">
              <option value="">全部业务</option>
              <option value="summary*">日报总结（全部阶段）</option>
              <option value="synthesis*">知识整合（全部阶段）</option>
              <option value="qa*">智能问答</option>
              <option value="test">连通性测试</option>
              <option v-for="t in facets.task_types" :key="t" :value="t">{{ t }}</option>
            </select>
          </div>
          <div class="field">
            <label>错误分类</label>
            <select v-model="logFilters.error_type" @change="loadLogs(true)">
              <option value="">全部错误</option>
              <option v-for="e in facets.error_types" :key="e" :value="e">{{ e }}</option>
            </select>
          </div>
          <div class="field" style="min-width: 145px;">
            <label>指定日期（可选）</label>
            <input v-model="logFilters.date" type="date" @change="loadLogs(true)" />
          </div>
          <div class="field field-btn" style="min-width: auto;">
            <div style="display: flex; gap: 6px;">
              <button
                type="button"
                class="btn btn-danger btn-sm"
                @click="jumpToLogs({ status: 'error' })"
              >
                仅看失败
              </button>
              <button type="button" class="btn btn-ghost btn-sm" @click="resetLogFilters">重置</button>
            </div>
          </div>
        </div>

        <div v-if="loadingLogs" class="muted small" style="padding: 20px 0;">正在加载调用流水...</div>
        <div v-else-if="logsData.items.length" class="monitor-table-wrap">
          <table class="monitor-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>状态</th>
                <th>业务 & 群聊</th>
                <th>模型</th>
                <th>Token (入/出)</th>
                <th>TTFT / 耗时</th>
                <th>重试</th>
                <th>诊断</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="log in logsData.items" :key="log.id">
                <tr :class="{ 'row-error': log.status === 'error' }">
                  <td class="small mono-num" :title="formatRelativeTime(log.created_at)">
                    {{ formatShortTime(log.created_at, store.activeTimeZone) }}
                  </td>
                  <td>
                    <span
                      class="status-tag"
                      :class="
                        log.status === 'error'
                          ? 'status-error'
                          : log.status === 'cache_hit'
                            ? 'status-cache'
                            : 'status-ok'
                      "
                    >
                      {{
                        log.status === "error"
                          ? `❌ ${log.error_label || "失败"}`
                          : log.status === "cache_hit"
                            ? "⚡ 缓存命中"
                            : "✅ 成功"
                      }}
                    </span>
                  </td>
                  <td>
                    <div><b>{{ log.task_label }}</b></div>
                    <div class="small muted">{{ log.group_name }}</div>
                  </td>
                  <td class="mono-num small">{{ log.model }}</td>
                  <td class="mono-num small">
                    <template v-if="log.status === 'cache_hit'">0（免消耗）</template>
                    <template v-else>
                      <b>{{ log.total_tokens.toLocaleString() }}</b>
                      <div class="muted">{{ log.prompt_tokens }} / {{ log.completion_tokens }}</div>
                    </template>
                  </td>
                  <td class="mono-num small">
                    <div>TTFT: {{ formatDurationMs(log.ttft_ms) }}</div>
                    <div class="muted">
                      总计: {{ formatDurationMs(log.duration_ms) }}
                      <template v-if="log.tokens_per_sec > 0">· {{ log.tokens_per_sec }} t/s</template>
                    </div>
                  </td>
                  <td class="mono-num small">
                    <span v-if="log.retries > 0" class="monitor-badge-warn">{{ log.retries }} 次</span>
                    <span v-else class="muted">0</span>
                  </td>
                  <td>
                    <button
                      v-if="log.status === 'error'"
                      type="button"
                      class="btn btn-danger btn-sm"
                      @click="expandedLogId = expandedLogId === log.id ? null : log.id"
                    >
                      {{ expandedLogId === log.id ? "收起" : "排障详情" }}
                    </button>
                    <span v-else class="muted small">—</span>
                  </td>
                </tr>
                <tr v-if="expandedLogId === log.id && log.status === 'error'">
                  <td colspan="8" style="background: #fff;">
                    <div class="log-detail-box">
                      <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px;">
                        <strong>🔍 失败诊断 #{{ log.id }} · {{ log.error_label || log.error_type }}</strong>
                        <button type="button" class="btn btn-ghost btn-sm" @click="onCopyDiagnosis(log)">
                          📋 复制诊断信息
                        </button>
                      </div>
                      <div class="log-detail-err">{{ log.error_message || "无详细错误信息" }}</div>
                      <div v-if="log.suggestion" class="log-detail-tip">
                        💡 <strong>排障建议：</strong>{{ log.suggestion }}
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>

          <div class="logs-pager">
            <span>
              共 {{ logsData.total }} 条 · 当前显示第 {{ logFilters.offset + 1 }} ~
              {{ Math.min(logFilters.offset + logsData.items.length, logsData.total) }} 条
            </span>
            <div style="display: flex; gap: 8px;">
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                :disabled="logFilters.offset <= 0"
                @click="prevLogPage"
              >
                上一页
              </button>
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                :disabled="logFilters.offset + logFilters.limit >= logsData.total"
                @click="nextLogPage"
              >
                下一页
              </button>
            </div>
          </div>
        </div>
        <div v-else class="empty-state" style="padding: 46px 16px;">
          <div class="empty-icon">🧾</div>
          <p>当前筛选条件下没有匹配的调用日志。</p>
        </div>
      </div>
    </template>

    <!-- ==================== Tab 4: 系统体检 & 分段缓存 ==================== -->
    <template v-else-if="activeSubTab === 'health'">
      <!-- 一键系统健康体检 -->
      <div class="card">
        <div class="trend-card-header">
          <h3 style="margin: 0;">🩺 一键系统健康体检</h3>
          <div style="display: flex; gap: 8px; flex-wrap: wrap;">
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              :disabled="loadingHealth"
              @click="loadHealth(false)"
            >
              ⚡ 本地快速体检
            </button>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="loadingHealth"
              @click="loadHealth(true)"
            >
              🌐 {{ probingLlm ? "探测网关中..." : "含模型网关实时探测" }}
            </button>
            <button
              v-if="(healthData?.archive_issue_count || 0) > 0"
              type="button"
              class="btn btn-danger btn-sm"
              :disabled="repairingArchives"
              @click="onRepairArchives"
            >
              🛠️ {{ repairingArchives ? "修复中..." : `一键无损修复 ${healthData.archive_issue_count} 处归档` }}
            </button>
          </div>
        </div>

        <div v-if="healthData" :class="['health-banner', healthData.overall]">
          <div>
            <strong style="font-size: 14.5px;">
              {{
                healthData.overall === "healthy"
                  ? "✅ 系统整体健康，数据与归档均状态正常"
                  : healthData.overall === "warn"
                    ? "⚠️ 系统可用，存在若干建议优化或可修复项"
                    : "❌ 发现需要处理的异常项，请查看下方明细"
              }}
            </strong>
            <div class="small muted">
              Schema v{{ healthData.schema_version }} · 体检时间：{{
                formatShortTime(healthData.checked_at, store.activeTimeZone)
              }}
            </div>
          </div>
          <span class="pill pill-info">本地数据总占用 {{ healthData.storage?.total_mb ?? 0 }} MB</span>
        </div>

        <div v-if="healthData?.checks?.length" class="health-checks-grid">
          <div
            v-for="chk in healthData.checks"
            :key="chk.key"
            class="health-check-card"
            :class="`status-${chk.status}`"
          >
            <div class="health-check-top">
              <span class="health-check-title">{{ chk.title }}</span>
              <span
                class="status-tag"
                :class="
                  chk.status === 'error'
                    ? 'status-error'
                    : chk.status === 'warn'
                      ? 'pill-warn'
                      : chk.status === 'info'
                        ? 'pill-info'
                        : 'status-ok'
                "
              >
                {{
                  chk.status === "error"
                    ? "异常"
                    : chk.status === "warn"
                      ? "需关注"
                      : chk.status === "info"
                        ? "提示"
                        : "正常"
                }}
              </span>
            </div>
            <div class="small"><b>{{ chk.summary }}</b></div>
            <div class="small muted">{{ chk.detail }}</div>
            <div v-if="chk.action" style="margin-top: 4px;">
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                @click="handleHealthAction(chk.action)"
              >
                {{
                  chk.action === "repair_archives"
                    ? "🛠️ 无损修复归档"
                    : chk.action === "view_errors"
                      ? "🧾 查看失败流水"
                      : chk.action === "cleanup_cache"
                        ? "🧹 清理过期缓存"
                        : "⚙️ 前往设置核对"
                }}
              </button>
            </div>
          </div>
        </div>

        <!-- 本地存储明细条 -->
        <div v-if="healthData?.storage" style="margin-top: 16px;">
          <div class="small"><strong>本地存储构成（共 {{ healthData.storage.total_mb }} MB）</strong></div>
          <div class="storage-bar">
            <div class="storage-seg-db" :style="{ width: `${storageSegments.db}%` }" title="SQLite 数据库"></div>
            <div class="storage-seg-arch" :style="{ width: `${storageSegments.arch}%` }" title="Markdown 归档"></div>
            <div class="storage-seg-cache" :style="{ width: `${storageSegments.cache}%` }" title="分段断点缓存"></div>
            <div class="storage-seg-avatar" :style="{ width: `${storageSegments.avatar}%` }" title="头像缓存"></div>
          </div>
          <div class="storage-legend">
            <span><i class="legend-dot storage-seg-db"></i> 数据库: {{ healthData.storage.db_mb }} MB</span>
            <span>
              <i class="legend-dot storage-seg-arch"></i>
              归档: {{ healthData.storage.archive_mb }} MB ({{ healthData.storage.archive_files }} 份)
            </span>
            <span>
              <i class="legend-dot storage-seg-cache"></i>
              分段缓存: {{ healthData.storage.cache_mb }} MB ({{ healthData.storage.cache_files }} 片)
            </span>
            <span>
              <i class="legend-dot storage-seg-avatar"></i>
              头像缓存: {{ healthData.storage.avatar_mb }} MB ({{ healthData.storage.avatar_files }} 个)
            </span>
          </div>
        </div>
      </div>

      <!-- 分段缓存可视化管理 -->
      <div class="card">
        <div class="trend-card-header">
          <div>
            <h3 style="margin: 0;">💾 分段断点缓存管理 (ChunkCache)</h3>
            <p class="muted small" style="margin: 4px 0 0;">
              Map-Reduce 提炼片段的本地缓存：长群聊中途失败或取消后重跑可直接复用，零重复 Token 消耗。
            </p>
          </div>
          <div style="display: flex; gap: 8px; flex-wrap: wrap;">
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              :disabled="cleaningCache || !(cacheData?.expired_files > 0)"
              @click="onCleanupCache('expired')"
            >
              🧹 清理 3 天前过期 ({{ cacheData?.expired_files ?? 0 }})
            </button>
            <button
              type="button"
              class="btn btn-danger btn-sm"
              :disabled="cleaningCache || !(cacheData?.total_files > 0)"
              @click="onCleanupCache('all')"
            >
              🗑️ 清空全部缓存
            </button>
          </div>
        </div>

        <div v-if="loadingCache" class="muted small">正在扫描分段缓存...</div>
        <div v-else-if="cacheData?.items?.length" class="monitor-table-wrap">
          <table class="monitor-table">
            <thead>
              <tr>
                <th>缓存键 (SHA1)</th>
                <th>写入时间</th>
                <th>大小</th>
                <th>状态</th>
                <th>提炼片段预览</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="c in cacheData.items" :key="c.key">
                <td class="mono-num small" :title="c.key">{{ c.key.slice(0, 12) }}…</td>
                <td class="small mono-num">
                  {{ formatShortTime(c.mtime, store.activeTimeZone) }}
                  <span class="muted">({{ c.age_hours }}h 前)</span>
                </td>
                <td class="mono-num small">{{ formatBytes(c.size_bytes) }}</td>
                <td>
                  <span class="status-tag" :class="c.expired ? 'pill-warn' : 'status-ok'">
                    {{ c.expired ? "已过期 (>3天)" : "有效缓存" }}
                  </span>
                </td>
                <td class="cache-preview-cell" :title="c.preview">{{ c.preview || "(空)" }}</td>
                <td>
                  <button
                    type="button"
                    class="btn btn-ghost btn-sm"
                    @click="onDeleteCacheEntry(c.key)"
                  >
                    删除
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-else class="safe-box">
          ✨ 当前暂无分段缓存文件（单段直出总结不产生缓存，多段 Map-Reduce 提炼时会自动落盘）。
        </div>
      </div>
    </template>
  </section>
</template>
