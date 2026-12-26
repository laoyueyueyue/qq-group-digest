import { computed, onScopeDispose, reactive, watch } from "vue";
import { api, apiJson } from "./api.js";

const endpoint = "/api/ocr/batch";
export const batchKey = Symbol("ocrBatch");
export const periods = [[24, "近 24 小时"], [72, "近 3 天"], [168, "近 7 天"], [720, "近 30 天"], [0, "全部已保留历史"], ["custom", "自定义日期"]];
export const modes = { missing: "仅未识别", failed: "仅重试失败", all: "未识别 + 失败" };
export const statuses = {
  running: "识别中", pausing: "正在暂停", paused: "已暂停", cancelling: "正在取消",
  cancelled: "已取消", done: "已完成", partial: "部分失败", failed: "任务失败",
};
export const eligible = g => g.enabled && g.save_images !== false && Boolean(g.group_id);
const defaults = group_id => ({ group_id, hours: 168, mode: "missing", start_date: "", end_date: "" });

// Never present raw fetch exceptions, server paths or diagnostic output.
export function reason(value, fallback = "识别失败，请稍后重试") {
  const msg = String(value || "");
  if (/进度已丢失|快照缺失|快照不完整/.test(msg)) return "找不到原批次进度，请新建批次重新预检。已保存的文字仍可搜索。";
  if (/读写识字进度|进度保存异常/.test(msg)) return "无法保存识字进度，请检查数据目录权限和磁盘空间后重试。";
  if (/日期/.test(msg)) return "请检查起止日期是否有效";
  if (/过大/.test(msg)) return "图片文件或尺寸过大";
  if (/文件|路径|不存在.*图片/.test(msg)) return "本地图片缺失或无法读取";
  if (/依赖|引擎|安装|不可用/.test(msg)) return "本地识字引擎不可用，请在设置页检查依赖";
  if (/群/.test(msg)) return "请检查群是否已开启采集和图片收纳";
  if (/没有|无可|为空/.test(msg)) return "没有可处理的图片，请刷新预检";
  if (/已有|正在运行|冲突/.test(msg)) return "已有识字任务，已请求最新进度";
  if (/损坏|解码|格式/.test(msg)) return "图片损坏或格式不支持";
  if (/超时/.test(msg)) return "识别超时";
  return fallback;
}

export function useOcrBatch(getGroups) {
  const state = reactive({
    visible: false, details: false, form: defaults(null), job: null, preview: null,
    ready: false, pending: "", syncError: "", actionError: "", previewError: "", dismissed: "",
    groups: computed(() => getGroups()?.filter(eligible)),
    active: computed(() => ["running", "pausing", "paused", "cancelling"].includes(state.job?.status)),
    validation: computed(() => {
      const { group_id, hours, start_date, end_date } = state.form;
      if (!state.groups) return "未获取群列表，请刷新控制台";
      if (!state.groups.length) return "暂无可选群，请先在设置中开启群采集和图片收纳";
      if (group_id !== null && !state.groups.some(g => String(g.group_id) === group_id)) return "该群已不可选，请重新选择";
      if (hours === "custom") {
        if (!start_date || !end_date) return "请填写起止日期";
        if (start_date > end_date) return "结束日期不能早于开始日期";
      }
      return "";
    }),
    canStart: computed(() => Boolean(request.value && !state.pending && state.preview?.available && state.preview.selected > 0)),
  });
  const request = computed(() => {
    if (!state.visible || !state.ready || state.details || state.active || state.validation) return null;
    const { group_id, hours, mode, start_date, end_date } = state.form;
    const custom = hours === "custom";
    return { group_id, hours: custom ? 0 : hours, mode,
      start_date: custom ? start_date : null, end_date: custom ? end_date : null };
  });

  // A filter change must disable start immediately, even before Vue renders.
  let previewVersion = 0;
  async function preview() {
    const id = ++previewVersion;
    state.preview = null;
    state.previewError = "";
    const body = request.value;
    if (!body) return;
    try {
      const result = await apiJson(endpoint + "/preview", "POST", body);
      if (id !== previewVersion) return;
      if (typeof result?.available !== "boolean" || !Number.isInteger(result.selected)) throw new Error();
      if (result.available && result.error) throw new Error(result.error);
      state.preview = result;
    } catch (err) {
      if (id === previewVersion) state.previewError = reason(err.message, "预检失败，请检查本机服务并重试");
    }
  }
  watch(request, preview, { flush: "sync" });

  let version = 0;
  let timer;
  function accept(job) {
    if (job !== null && (!job?.task_id || !Object.hasOwn(statuses, job.status))) throw new Error();
    state.job = job;
    if (!job || state.active) state.details = !!job;
    state.syncError = "";
    state.ready = true;
    if (state.active) timer = setTimeout(sync, job.status === "paused" ? 10000 : 2000);
  }

  async function sync() {
    if (state.pending) return;
    clearTimeout(timer);
    const id = ++version;
    try {
      const data = await api(endpoint, { cache: "no-store", signal: AbortSignal.timeout?.(15000) });
      if (id === version) accept(data.job);
    } catch {
      if (id !== version) return;
      state.ready = false;
      state.syncError = "无法同步任务，请检查本机服务或网络连接";
      if (state.active) timer = setTimeout(sync, 5000);
    }
  }

  function open(groupId = null, details = false) {
    state.ready = false;
    state.actionError = "";
    state.form = defaults(groupId === null ? null : String(groupId));
    state.details = details || state.active;
    state.visible = true;
    return sync();
  }

  function retry() {
    const { group_id, hours, start_date, end_date } = state.job;
    state.form = { group_id, hours: start_date ? "custom" : hours, start_date, end_date, mode: "failed" };
    state.actionError = "";
    state.details = false;
  }

  async function submit(action) {
    const job = state.job;
    if (state.pending || !state.ready) return;
    if (action === "start" ? !state.canStart : !({
      pause: ["running"], resume: ["paused"], cancel: ["running", "paused", "pausing"],
    })[action]?.includes(job?.status)) return;

    clearTimeout(timer);
    const id = ++version;
    state.pending = action;
    state.actionError = "";
    try {
      const data = action === "start"
        ? await apiJson(endpoint, "POST", request.value)
        : await api(endpoint + "/" + encodeURIComponent(job.task_id) + "/" + action, { method: "POST" });
      if (id !== version) return;
      if (!data?.job) throw new Error();
      state.details = true;
      accept(data.job);
    } catch (err) {
      if (id !== version) return;
      state.actionError = reason(err.message, "操作未确认，请核对最新任务状态后重试");
      state.ready = false;
      state.pending = "";
      return sync();
    } finally {
      if (id === version) state.pending = "";
    }
  }

  onScopeDispose(() => {
    ++version;
    ++previewVersion;
    clearTimeout(timer);
    state.visible = false;
  });
  return Object.assign(state, { open, sync, submit, retry, previewAgain: preview });
}
