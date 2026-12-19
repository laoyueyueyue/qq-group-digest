<script setup>
import { onMounted, reactive, ref, watch } from "vue";
import { api } from "@/core/api";
import { buildDiagnosisCopyText, formatDurationMs } from "@/core/monitor";
import { showToast, store } from "@/core/store";
import { formatRelativeTime, formatShortTime } from "@/core/time";
import { copyToClipboard } from "@/core/utils";

const props = defineProps({
  facets: { type: Object, default: () => ({ models: [], task_types: [], error_types: [] }) },
  preset: { type: Object, default: null },
  refreshToken: { type: Number, default: 0 },
});

const emit = defineEmits(["api-error", "api-ok"]);

const loading = ref(false);
const logsData = ref({ total: 0, limit: 30, offset: 0, items: [] });
const expandedLogId = ref(null);
const filters = reactive({
  status: "all",
  model: "",
  task_type: "",
  error_type: "",
  date: "",
  days: 30,
  limit: 30,
  offset: 0,
});

async function loadLogs(resetOffset = false) {
  if (resetOffset) filters.offset = 0;
  loading.value = true;
  try {
    const params = new URLSearchParams();
    if (filters.status && filters.status !== "all") params.set("status", filters.status);
    if (filters.model) params.set("model", filters.model);
    if (filters.task_type) params.set("task_type", filters.task_type);
    if (filters.error_type) params.set("error_type", filters.error_type);
    if (filters.date) {
      params.set("date", filters.date);
    } else {
      params.set("days", String(filters.days));
    }
    params.set("limit", String(filters.limit));
    params.set("offset", String(filters.offset));
    logsData.value = await api(`/api/monitor/logs?${params.toString()}`);
    emit("api-ok");
  } catch (err) {
    emit("api-error", { prefix: "加载调用流水失败", err });
  } finally {
    loading.value = false;
  }
}

function applyPreset(p) {
  if (!p) return;
  filters.status = p.status ?? "all";
  filters.model = p.model ?? "";
  filters.task_type = p.task_type ?? "";
  filters.error_type = p.error_type ?? "";
  filters.date = p.date ?? "";
  filters.offset = 0;
  loadLogs(true);
}

function resetFilters() {
  filters.status = "all";
  filters.model = "";
  filters.task_type = "";
  filters.error_type = "";
  filters.date = "";
  filters.days = 30;
  filters.offset = 0;
  loadLogs(true);
}

function onlyErrors() {
  filters.status = "error";
  filters.model = "";
  filters.task_type = "";
  filters.error_type = "";
  filters.date = "";
  loadLogs(true);
}

function prevPage() {
  if (filters.offset <= 0) return;
  filters.offset = Math.max(0, filters.offset - filters.limit);
  loadLogs(false);
}

function nextPage() {
  if (filters.offset + filters.limit >= (logsData.value.total || 0)) return;
  filters.offset += filters.limit;
  loadLogs(false);
}

async function onCopyDiagnosis(log) {
  const ok = await copyToClipboard(buildDiagnosisCopyText(log));
  showToast(ok ? "已复制诊断摘要到剪贴板" : "复制失败", ok ? "success" : "error");
}

watch(
  () => props.preset,
  (val) => {
    if (val) applyPreset(val);
  }
);

watch(
  () => props.refreshToken,
  () => {
    loadLogs(false);
  }
);

onMounted(() => {
  if (props.preset) {
    applyPreset(props.preset);
  } else {
    loadLogs(false);
  }
});
</script>

<template>
  <div class="card">
    <div class="logs-filter-bar">
      <div class="field">
        <label>状态</label>
        <select v-model="filters.status" @change="loadLogs(true)">
          <option value="all">全部状态</option>
          <option value="ok">成功 (ok)</option>
          <option value="error">失败 (error)</option>
          <option value="cache_hit">缓存命中 (cache_hit)</option>
        </select>
      </div>
      <div class="field">
        <label>模型</label>
        <select v-model="filters.model" @change="loadLogs(true)">
          <option value="">全部模型</option>
          <option v-for="m in facets.models" :key="m" :value="m">{{ m }}</option>
        </select>
      </div>
      <div class="field">
        <label>业务类型</label>
        <select v-model="filters.task_type" @change="loadLogs(true)">
          <option value="">全部业务</option>
          <option value="summary*">日报总结（全部阶段）</option>
          <option value="synthesis*">知识整合（全部阶段）</option>
          <option value="member_profile*">群友画像（全部阶段）</option>
          <option value="qa*">智能问答</option>
          <option value="test">连通性测试</option>
          <option v-for="t in facets.task_types" :key="t" :value="t">{{ t }}</option>
        </select>
      </div>
      <div class="field">
        <label>错误分类</label>
        <select v-model="filters.error_type" @change="loadLogs(true)">
          <option value="">全部错误</option>
          <option v-for="e in facets.error_types" :key="e" :value="e">{{ e }}</option>
        </select>
      </div>
      <div class="field" style="min-width: 145px;">
        <label>指定日期（可选）</label>
        <input v-model="filters.date" type="date" @change="loadLogs(true)" />
      </div>
      <div class="field field-btn" style="min-width: auto;">
        <div style="display: flex; gap: 6px;">
          <button type="button" class="btn btn-danger btn-sm" @click="onlyErrors">仅看失败</button>
          <button type="button" class="btn btn-ghost btn-sm" @click="resetFilters">重置</button>
        </div>
      </div>
    </div>

    <div v-if="loading" class="muted small" style="padding: 20px 0;">正在加载调用流水...</div>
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
          共 {{ logsData.total }} 条 · 当前显示第 {{ filters.offset + 1 }} ~
          {{ Math.min(filters.offset + logsData.items.length, logsData.total) }} 条
        </span>
        <div style="display: flex; gap: 8px;">
          <button type="button" class="btn btn-ghost btn-sm" :disabled="filters.offset <= 0" @click="prevPage">
            上一页
          </button>
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            :disabled="filters.offset + filters.limit >= logsData.total"
            @click="nextPage"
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
