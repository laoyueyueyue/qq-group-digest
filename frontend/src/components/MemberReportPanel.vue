<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { api, apiJson } from "@/core/api";
import { renderMarkdown } from "@/core/markdown";
import { loadDashboard, store } from "@/core/store";
import { formatTime, getDateOffsetStr } from "@/core/time";

const props = defineProps({
  group: { type: Object, required: true },
  sender: { type: String, required: true },
  initialStart: String,
  initialEnd: String,
});

const root = `/api/groups/${encodeURIComponent(props.group.group_id)}/member-reports`;
const query = new URLSearchParams({ sender: props.sender }).toString();
const tz = store.activeTimeZone;
const start = ref(props.initialStart || props.initialEnd || getDateOffsetStr(-6, tz));
const end = ref(props.initialEnd || getDateOffsetStr(0, tz));
const discussion = ref(true);
const reports = ref([]);
const selectedId = ref("");
const selected = computed(() => reports.value.find((r) => r.id === selectedId.value));
const content = ref("");
const html = computed(() => renderMarkdown(content.value));
const error = ref("");
const task = ref(null);
const busy = ref(true);
const stopping = ref(false);
const invalid = computed(() => !start.value || !end.value || start.value > end.value);
const samePeriod = computed(() => reports.value.some(r =>
  r.start_date === start.value && r.end_date === end.value && r.discussion === discussion.value));
let closed = false;
let timer;
onBeforeUnmount(() => {
  closed = true;
  clearTimeout(timer);
});

function preset(days) {
  start.value = getDateOffsetStr(1 - days, tz);
  end.value = getDateOffsetStr(0, tz);
}

async function readReport(id) {
  selectedId.value = id;
  content.value = "";
  error.value = "";
  if (!id) return;
  try {
    const data = await api(`${root}/${id}?${query}`);
    if (selectedId.value === id) content.value = data.content;
  } catch (err) {
    if (selectedId.value === id) error.value = err.message;
  }
}

async function refresh(id) {
  busy.value = true;
  try {
    const data = await api(`${root}?${query}`);
    if (closed) return;
    reports.value = data.items;
    if (data.running) {
      start.value = data.running.start_date;
      end.value = data.running.end_date;
      discussion.value = data.running.discussion;
      task.value = data.running;
      poll(data.running.task_id);
    } else {
      await readReport(id || data.items[0]?.id);
    }
  } catch (err) {
    error.value = err.message;
  } finally {
    busy.value = false;
  }
}
onMounted(() => refresh());

async function poll(taskId) {
  try {
    const t = await api(`/api/tasks/${taskId}`);
    if (closed) return;
    if (t.status === "running") {
      task.value = t;
      timer = setTimeout(() => poll(taskId), 1200);
      return;
    }
    task.value = null;
    if (t.status === "done") {
      await refresh(t.result.report_id);
      loadDashboard();
    } else {
      error.value = t.error || t.message;
    }
  } catch (err) {
    task.value = null;
    error.value = `进度查询失败，请重新打开报告查看。 ${err.message}`;
  }
}

async function generate() {
  if (busy.value || task.value || invalid.value) return;
  if (samePeriod.value && !confirm("这个日期范围已有同类型报告，重新生成会消耗模型额度并另存一份。继续吗？")) return;
  busy.value = true;
  stopping.value = false;
  error.value = "";
  try {
    const data = await apiJson(root, "POST", {
      sender: props.sender, start_date: start.value, end_date: end.value, discussion: discussion.value,
    });
    if (closed) return;
    task.value = { task_id: data.task_id, message: "正在准备个人报告…" };
    poll(data.task_id);
  } catch (err) {
    error.value = err.message;
  } finally {
    busy.value = false;
  }
}

async function stop() {
  stopping.value = true;
  try {
    await apiJson(`/api/tasks/${task.value.task_id}/cancel`, "POST", {});
  } catch (err) {
    stopping.value = false;
    error.value = err.message;
  }
}
</script>

<template>
  <div class="report-panel">
    <form class="report-controls" @submit.prevent="generate">
      <fieldset :disabled="busy || !!task">
        <label>分析日期 <input v-model="start" type="date" aria-label="分析开始日期" required /></label>
        <label>至 <input v-model="end" type="date" aria-label="分析结束日期" required /></label>
        <button v-for="days in [7, 15, 30]" :key="days" type="button" class="btn btn-ghost btn-sm"
          @click="preset(days)">近 {{ days }} 天</button>
        <label class="checkbox-label"><input v-model="discussion" type="checkbox" /> 包含直接回复</label>
        <button type="submit" class="btn btn-primary" :disabled="invalid || group.blocked_senders?.includes(sender)">生成深度报告</button>
      </fieldset>
      <div v-if="invalid" class="report-error">请完整选择日期，结束日期不能早于开始日期。</div>
      <div v-else class="muted small">
        按完整自然日分析本地保留的本人发言，不受历史页搜索词或成员白名单限制，仍排除黑名单，不改变群聊总结进度。
        <template v-if="discussion">其他群友仅取白名单允许的直接回复。</template>
      </div>
    </form>
    <div v-if="error" role="alert" class="report-error">{{ error }}</div>
    <div v-if="task" class="report-progress" role="status">
      <span>{{ stopping ? "正在停止…" : task.message }} · 可关闭窗口，稍后回来查看</span>
      <button type="button" class="btn btn-danger btn-sm" :disabled="stopping" @click="stop">停止</button>
    </div>
    <div v-else-if="reports.length" class="report-list">
      <select aria-label="已保存的报告" :value="selectedId" @change="readReport($event.target.value)">
        <option v-for="r in reports" :value="r.id" :key="r.id">
          {{ r.start_date }} 至 {{ r.end_date }} · {{ r.discussion ? "含回复" : "仅本人" }} · 生成于 {{ formatTime(r.created_at, tz) }}
        </option>
      </select>
      <span v-if="selected" class="muted small">
        本人 {{ selected.message_count }} 条 · 相关回复 {{ selected.context_count }} 条 · {{ selected.total_tokens }} Token
      </span>
      <a v-if="selected" class="btn btn-secondary btn-sm" :href="`${root}/${selectedId}?${query}&download=true`">下载 Markdown</a>
    </div>
    <article v-if="!task && content" :key="selectedId" class="markdown-body report-article" v-html="html"></article>
    <div v-else-if="!task && !busy && !error && !reports.length" class="empty-state">
      <h3>个人深度分析</h3>
      <p>从发言原文梳理核心判断、预期条件、观点变化与讨论分歧。</p>
      <p class="small">每份报告独立保存，可在这里回看或下载。</p>
    </div>
  </div>
</template>

<style scoped>
.report-panel { min-height: 0; display: flex; flex-direction: column; overflow: auto; }
.report-controls { padding: 14px 20px; background: #f8fafc; border-bottom: 1px solid var(--border); }
.report-controls fieldset, .report-controls label, .report-list, .report-progress {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 13px;
}
.report-controls fieldset { border: 0; padding: 0; margin: 0 0 8px; min-width: 0; }
.report-controls input[type="date"] { width: auto; }
.report-list, .report-progress { padding: 12px 20px; justify-content: space-between; border-bottom: 1px solid var(--border); }
.report-progress { color: #1e40af; background: #eff6ff; }
.report-list select { max-width: min(430px, 100%); }
.report-error { padding: 8px 16px; color: #b91c1c; background: #fff1f2; font-size: 13px; }
.report-article { padding: 6px 28px 28px; overflow: auto; overflow-wrap: anywhere; }
.report-article :deep(h1) { font-size: 21px; color: #854d0e; }
.report-panel .empty-state { padding: 60px 18px; }
@media (max-width: 800px) {
  .report-controls, .report-list, .report-article { padding: 10px; }
  .report-article { overflow: visible; }
}
</style>
