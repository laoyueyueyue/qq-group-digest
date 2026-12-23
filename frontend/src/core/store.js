import { reactive } from "vue";
import { api, apiJson } from "./api";
import {
  buildMediaBackfillTaskView,
  buildPullTaskView,
  isPullTaskIncomplete,
  isPullTaskTerminal,
} from "./pullStatus";

const DEFAULT_META = {
  style_presets: [
    { key: "auto", label: "自动适配（推荐）" },
    { key: "general", label: "内参通用（多人群聊）" },
    { key: "investment", label: "投研财经（标的/逻辑/表格）" },
    { key: "tech", label: "技术 / AI 实战（工具/方案/踩坑）" },
    { key: "kol_qa", label: "大佬语录 / 单推 Q&A" },
  ],
  timezone_presets: [
    { key: "Asia/Shanghai", label: "北京时间 (Asia/Shanghai · UTC+8)" },
    { key: "local", label: "跟随电脑系统时区" },
    { key: "America/New_York", label: "美东时间 (America/New_York)" },
    { key: "America/Los_Angeles", label: "美西时间 (America/Los_Angeles)" },
    { key: "Europe/London", label: "伦敦时间 (Europe/London)" },
    { key: "Asia/Tokyo", label: "东京时间 (Asia/Tokyo · UTC+9)" },
    { key: "UTC", label: "协调世界时 (UTC)" },
  ],
  range_modes: [
    { key: "incremental", label: "增量（未读新消息）", short: "增量" },
    { key: "today", label: "今天全天", short: "今天全天" },
    { key: "yesterday", label: "昨天全天", short: "昨天全天" },
    { key: "this_week", label: "本周汇总（周一至今）", short: "本周汇总" },
    { key: "last_week", label: "上周周报（上周一~周日）", short: "上周周报" },
    { key: "3days", label: "近3天", short: "近3天" },
    { key: "7days", label: "近7天", short: "近7天" },
    { key: "custom", label: "自定义日期范围", short: "自定义" },
  ],
  retention_days: 15,
  timezone: "Asia/Shanghai",
  llm_model: "deepseek-chat",
  llm_map_model: "",
};

const QA_MODEL_STORAGE_KEY = "qq_digest_last_qa_model";

function loadSavedQaModel() {
  try {
    return localStorage.getItem(QA_MODEL_STORAGE_KEY) || "";
  } catch (_) {
    return "";
  }
}

const STYLE_SHORT_LABELS = {
  general: "内参通用",
  investment: "投研财经",
  tech: "技术AI",
  kol_qa: "大佬语录Q&A",
};

let toastSeq = 0;
const taskPollTimers = new Map();
let mediaQueuePollTimer = null;
let mediaQueueWasActive = false;
let asrQueueWasActive = false;

export const store = reactive({
  activeTab: "dashboard",
  zenMode: false,
  meta: { ...DEFAULT_META },
  dashboard: null,
  activeTimeZone: "Asia/Shanghai",
  pendingOpenArchiveId: null,
  pendingOpenQaSessionId: null,
  pendingOpenSynthesisId: null,
  pendingSynthesisBuilder: null,
  pendingOpenProfile: null,
  activeArchiveContext: null,
  availableModels: [],
  lastUsedQaModel: loadSavedQaModel(),
  qaChangeVersion: 0,
  toasts: [],
  // 独立任务列表（总结与补抓并存互不覆盖）
  activeTasks: [],

  // 后台媒体下载队列实时状态
  mediaQueue: {
    running: false,
    in_memory_queued: 0,
    in_flight: 0,
    overflow_pending: 0,
    db_pending: 0,
    pending_total: 0,
    ready_count: 0,
    pending_count: 0,
    failed_count: 0,
    image_count: 0,
    audio_count: 0,
    session_completed: 0,
    session_failed: 0,
    asr_queue_size: 0,
    asr_queued_count: 0,
    asr_active_count: 0,
    asr_completed_count: 0,
    asr_failed_count: 0,
  },

  // 近期缺失图片/语音补拉弹窗
  mediaBackfillModal: {
    open: false,
    groupId: "all",
    groupName: "全部已开启媒体收纳的白名单群",
    hours: 72,
    retryFailed: true,
    onDone: null,
  },

  // 全局右侧引用追问抽屉
  qaDrawer: {
    open: false,
    sessionId: null,
    draft: null,
  },

  // 全局弹窗状态
  messagesModal: {
    open: false,
    groupId: "",
    groupName: "",
    limit: 200,
    includeAll: false,
    loading: false,
    items: [],
    senderWhitelistActive: false,
    allowedSenders: [],
    blockedCount: 0,
    activePullBanner: "",
    activePullTaskId: null,
    activePullWarning: "",
  },
  memberPicker: {
    open: false,
    mode: "dashboard", // "dashboard" | "settings"
    featured: false,
    groupId: "",
    groupName: "",
    initialSelected: [],
    initialBlocked: [],
    blockTab: false,
    onConfirm: null,
  },
  overlapGuard: {
    open: false,
    checkData: null,
    pendingArgs: null,
  },
  memberHistoryModal: {
    open: false,
    groupId: "",
    sender: "",
    senderName: "",
    hasProfile: null,
    archive: null,
  },
});

export function showToast(msg, type = "info") {
  const id = ++toastSeq;
  store.toasts.push({ id, msg, type });
  const duration = type === "warning" || type === "error" ? 7200 : 4200;
  setTimeout(() => {
    const idx = store.toasts.findIndex((t) => t.id === id);
    if (idx >= 0) store.toasts.splice(idx, 1);
  }, duration);
}

export function getModeLabel(mode) {
  const found = (store.meta.range_modes || []).find((m) => m.key === mode);
  return found ? found.short : mode || "增量";
}

export function getStyleShortLabel(styleKey, hasWhitelist) {
  const key = styleKey || "auto";
  if (key === "auto") return hasWhitelist ? "自动·语录Q&A" : "";
  return STYLE_SHORT_LABELS[key] || key;
}

export function switchTab(tabName) {
  store.activeTab = tabName;
}

export function openArchiveInTab(summaryId) {
  store.qaDrawer.open = false;
  store.pendingOpenArchiveId = summaryId;
  store.activeTab = "archives";
}

export function openSynthesisInTab(synthesisId) {
  store.qaDrawer.open = false;
  store.pendingOpenSynthesisId = synthesisId;
  store.activeTab = "syntheses";
}

export function openSynthesisBuilder(preset = {}) {
  store.qaDrawer.open = false;
  store.pendingSynthesisBuilder = { ts: Date.now(), ...preset };
  store.activeTab = "syntheses";
}

export function openProfileInTab(groupId, senderId = "", { crossGroup = false, keyword = "" } = {}) {
  store.qaDrawer.open = false;
  store.pendingOpenProfile = {
    crossGroup,
    ts: Date.now(),
    groupId: String(groupId || ""),
    senderId: String(senderId || ""),
    keyword: String(keyword || ""),
  };
  store.activeTab = "profiles";
}

export function openMemberHistoryModal({
  groupId,
  sender,
  senderName = "",
  hasProfile = null,
  archive = null,
} = {}) {
  const gid = String(groupId || "").trim();
  const sid = String(sender || "").trim();
  if (!gid || !sid) return;
  const matchedArchive =
    archive ||
    (store.activeArchiveContext && String(store.activeArchiveContext.group_id || "") === gid
      ? store.activeArchiveContext
      : null);
  store.memberHistoryModal.groupId = gid;
  store.memberHistoryModal.sender = sid;
  store.memberHistoryModal.senderName = String(senderName || sid).trim();
  store.memberHistoryModal.hasProfile = hasProfile;
  store.memberHistoryModal.archive = matchedArchive;
  store.memberHistoryModal.open = true;
}

export function closeMemberHistoryModal() {
  store.memberHistoryModal.open = false;
}

export function openQaHistorySession(sessionId) {
  store.qaDrawer.open = false;
  store.pendingOpenQaSessionId = sessionId;
  store.activeTab = "qa_history";
}

export function setLastUsedQaModel(model) {
  store.lastUsedQaModel = model || "";
  try {
    if (model) localStorage.setItem(QA_MODEL_STORAGE_KEY, model);
  } catch (_) {}
}

export function notifyQaChanged() {
  store.qaChangeVersion += 1;
}

export function mergeKnownModels(models) {
  const seen = new Set(store.availableModels);
  const merged = [...store.availableModels];
  for (const m of models || []) {
    const val = String(m || "").trim();
    if (val && !seen.has(val)) {
      seen.add(val);
      merged.push(val);
    }
  }
  store.availableModels = merged;
}

export async function refreshAvailableModels(silent = false) {
  try {
    const res = await apiJson("/api/llm/models", "POST", {});
    mergeKnownModels(res.models || []);
    if (!silent) {
      showToast(`已刷新 ${res.models?.length || 0} 个可用模型`, "success");
    }
    return store.availableModels;
  } catch (err) {
    if (!silent) showToast(`拉取模型列表失败: ${err.message}`, "error");
    return store.availableModels;
  }
}

export function openQuoteAskDrawer({
  summaryId = null,
  summaryTitle = "",
  groupIds = [],
  quotedText = "",
  quoteSection = "",
  sourceType = "summary_quote",
  contextMode = "hybrid",
  initialQuestion = "",
} = {}) {
  store.qaDrawer.sessionId = null;
  store.qaDrawer.draft = {
    summaryId,
    summaryTitle,
    groupIds: [...(groupIds || [])],
    quotedText: quotedText || "",
    quoteSection: quoteSection || "",
    sourceType,
    contextMode,
    initialQuestion: initialQuestion || "",
  };
  store.qaDrawer.open = true;
}

export function openExistingQaDrawer(sessionId) {
  store.qaDrawer.draft = null;
  store.qaDrawer.sessionId = sessionId;
  store.qaDrawer.open = true;
}

export function closeQaDrawer() {
  store.qaDrawer.open = false;
}

export async function loadMeta() {
  try {
    const data = await api("/api/meta");
    store.meta = { ...DEFAULT_META, ...data };
    if (data.timezone) store.activeTimeZone = data.timezone;
    mergeKnownModels([data.llm_model, data.llm_map_model]);
  } catch (_) {}
}

export function syncAsrQueueStatus(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return;
  const nextAsrSize = Number(snapshot.asr_queue_size ?? snapshot.pending_total ?? 0);
  Object.assign(store.mediaQueue, {
    asr_queue_size: nextAsrSize,
    asr_queued_count: Number(snapshot.asr_queued_count ?? snapshot.queued_count ?? 0),
    asr_active_count: Number(snapshot.asr_active_count ?? snapshot.active_count ?? 0),
    asr_completed_count: Number(snapshot.asr_completed_count ?? snapshot.completed_count ?? 0),
    asr_failed_count: Number(snapshot.asr_failed_count ?? snapshot.failed_count ?? 0),
  });
  if (nextAsrSize > 0) {
    asrQueueWasActive = true;
  } else if (asrQueueWasActive) {
    asrQueueWasActive = false;
  }
}

export function syncMediaQueueStatus(snapshot, { fromPoll = false } = {}) {
  if (!snapshot || typeof snapshot !== "object") return;
  const prevPending = Number(store.mediaQueue.pending_total || 0);
  const next = {
    running: Boolean(snapshot.running),
    in_memory_queued: Number(snapshot.in_memory_queued || 0),
    in_flight: Number(snapshot.in_flight || 0),
    overflow_pending: Number(snapshot.overflow_pending || 0),
    db_pending: Number(snapshot.db_pending || 0),
    pending_total: Number(snapshot.pending_total || 0),
    ready_count: Number(snapshot.ready_count || 0),
    pending_count: Number(snapshot.pending_count || 0),
    failed_count: Number(snapshot.failed_count || 0),
    image_count: Number(snapshot.image_count || 0),
    audio_count: Number(snapshot.audio_count || 0),
    session_completed: Number(snapshot.session_completed || 0),
    session_failed: Number(snapshot.session_failed || 0),
  };
  if (snapshot.asr_queue_size !== undefined) {
    next.asr_queue_size = Number(snapshot.asr_queue_size || 0);
    next.asr_queued_count = Number(snapshot.asr_queued_count || 0);
    next.asr_active_count = Number(snapshot.asr_active_count || 0);
    next.asr_completed_count = Number(snapshot.asr_completed_count || 0);
    next.asr_failed_count = Number(snapshot.asr_failed_count || 0);
  }
  Object.assign(store.mediaQueue, next);

  const curPending = store.mediaQueue.pending_total;
  const curAsr = Number(store.mediaQueue.asr_queue_size || 0);
  if (curPending > 0) mediaQueueWasActive = true;
  if (curAsr > 0) asrQueueWasActive = true;

  if (curPending === 0 && fromPoll && (mediaQueueWasActive || prevPending > 0)) {
    mediaQueueWasActive = false;
    showToast("🖼️ 后台媒体下载队列已全部完成，刷新即可查看最新图片与语音", "success");
  }
  if (curAsr === 0 && asrQueueWasActive) {
    asrQueueWasActive = false;
  }

  if (curPending > 0 || curAsr > 0) {
    if (!mediaQueuePollTimer) {
      mediaQueuePollTimer = setInterval(() => {
        refreshMediaQueueStatus({ fromPoll: true });
      }, 2500);
    }
  } else if (mediaQueuePollTimer) {
    clearInterval(mediaQueuePollTimer);
    mediaQueuePollTimer = null;
  }
}

export async function refreshMediaQueueStatus({ fromPoll = false } = {}) {
  try {
    const data = await api("/api/media/status");
    syncMediaQueueStatus(data, { fromPoll });
    return data;
  } catch (_) {
    if (mediaQueuePollTimer && fromPoll) {
      clearInterval(mediaQueuePollTimer);
      mediaQueuePollTimer = null;
    }
    return null;
  }
}

export function openMediaBackfillModal({
  groupId = "all",
  groupName = "",
  hours = 72,
  retryFailed = true,
  onDone = null,
} = {}) {
  const gid = String(groupId || "all").trim() || "all";
  store.mediaBackfillModal.groupId = gid;
  store.mediaBackfillModal.groupName =
    groupName || (gid === "all" ? "全部已开启媒体收纳的白名单群" : `群 ${gid}`);
  store.mediaBackfillModal.hours = hours;
  store.mediaBackfillModal.retryFailed = Boolean(retryFailed);
  store.mediaBackfillModal.onDone = onDone;
  store.mediaBackfillModal.open = true;
}

export function closeMediaBackfillModal() {
  store.mediaBackfillModal.open = false;
  store.mediaBackfillModal.onDone = null;
}

let dashboardRequest = 0;
export async function loadDashboard() {
  const request = ++dashboardRequest;
  try {
    const data = await api("/api/dashboard");
    if (request !== dashboardRequest) return;
    store.dashboard = data;
    store.activeTimeZone = data.timezone || "Asia/Shanghai";
    if (data.retention_days) store.meta.retention_days = data.retention_days;
    if (data.media_queue) syncMediaQueueStatus(data.media_queue);
    mergeKnownModels([data.llm_model, data.llm_map_model]);
  } catch (err) {
    showToast(`加载控制台失败: ${err.message}`, "error");
  }
}

// ---------- 统一后台任务轮询与取消（总结 + 补抓并存互不干扰） ----------

function upsertTask(taskObj) {
  const idx = store.activeTasks.findIndex((t) => t.task_id === taskObj.task_id);
  if (idx >= 0) {
    store.activeTasks[idx] = { ...store.activeTasks[idx], ...taskObj };
  } else {
    store.activeTasks.unshift(taskObj);
  }
}

function scheduleRemoveTask(taskId, delayMs = 3500) {
  setTimeout(() => {
    const idx = store.activeTasks.findIndex((t) => t.task_id === taskId);
    if (idx >= 0 && store.activeTasks[idx].status !== "running") {
      store.activeTasks.splice(idx, 1);
    }
  }, delayMs);
}

export function dismissTask(taskId) {
  const idx = store.activeTasks.findIndex((t) => t.task_id === taskId);
  if (idx >= 0 && store.activeTasks[idx].status !== "running") {
    store.activeTasks.splice(idx, 1);
  }
}

export function trackSummaryTask(taskId) {
  if (taskPollTimers.has(taskId)) return;
  upsertTask({
    task_id: taskId,
    kind: "summary",
    title: "正在准备生成总结...",
    stepText: "准备中",
    message: "正在读取群聊消息...",
    pct: 15,
    status: "running",
  });

  const poll = async () => {
    try {
      const t = await api(`/api/tasks/${taskId}`);
      const pct =
        t.status === "done"
          ? 100
          : Math.min(92, Math.max(15, Math.round((t.current / Math.max(1, t.total)) * 100)));
      upsertTask({
        task_id: taskId,
        kind: "summary",
        title: `⚡ 正在总结「${t.group_name}」(${getModeLabel(t.range_mode)})`,
        stepText: `${t.current}/${t.total}`,
        message: t.message,
        pct,
        status: t.status,
      });

      if (t.status === "done") {
        clearInterval(taskPollTimers.get(taskId));
        taskPollTimers.delete(taskId);
        if (t.result && t.result.empty) {
          showToast(t.result.message, "info");
        } else {
          showToast(`「${t.group_name}」总结完成并已归档！`, "success");
          await loadDashboard();
          if (t.result && t.result.summary_id) {
            openArchiveInTab(t.result.summary_id);
          }
        }
        scheduleRemoveTask(taskId, 3500);
      } else if (t.status === "cancelled") {
        clearInterval(taskPollTimers.get(taskId));
        taskPollTimers.delete(taskId);
        showToast(t.message || "总结任务已取消", "info");
        scheduleRemoveTask(taskId, 2500);
      } else if (t.status === "failed") {
        clearInterval(taskPollTimers.get(taskId));
        taskPollTimers.delete(taskId);
        showToast(`总结失败: ${t.error || t.message}`, "error");
        scheduleRemoveTask(taskId, 6000);
      }
    } catch (err) {
      clearInterval(taskPollTimers.get(taskId));
      taskPollTimers.delete(taskId);
      showToast(`查询任务进度失败: ${err.message}`, "error");
      scheduleRemoveTask(taskId, 2000);
    }
  };
  poll();
  taskPollTimers.set(taskId, setInterval(poll, 1200));
}

export async function startPullTask(endpoint, body, { onDone = null, showInModal = false } = {}) {
  try {
    const res = await apiJson(endpoint, "POST", body || {});
    if (!res.ok) {
      showToast(res.message || "补抓失败", "error");
      return;
    }
    if (!res.task_id) {
      if (isPullTaskIncomplete(res)) {
        const msg = String(res.message || "").includes("未完全补齐")
          ? res.message
          : `⚠️ 未完全补齐（已保存已拉取部分）：${res.message || `新增 ${res.inserted || 0} 条`}`;
        showToast(msg, "warning");
      } else {
        showToast(res.message || `补抓完成：新增 ${res.inserted || 0} 条`, "success");
      }
      await loadDashboard();
      if (onDone) await onDone(res);
      return;
    }

    const taskId = res.task_id;
    if (res.already_running) {
      showToast("该群已有正在进行的补抓任务，已自动接入进度条", "info");
    }
    if (showInModal) {
      store.messagesModal.activePullTaskId = taskId;
      store.messagesModal.activePullBanner = "正在启动分页补抓断层消息...";
      store.messagesModal.activePullWarning = "";
    }
    if (taskPollTimers.has(taskId)) return;

    upsertTask({
      task_id: taskId,
      kind: "pull",
      tone: "running",
      badgeText: "",
      incomplete: false,
      title: "📥 正在准备补抓离线消息...",
      stepText: "第 0 页",
      message: "正在连接协议端...",
      pct: 10,
      status: "running",
    });

    const poll = async () => {
      try {
        const t = await api(`/api/onebot/pull-tasks/${taskId}`);
        const view = buildPullTaskView(t);

        upsertTask({
          task_id: taskId,
          kind: "pull",
          tone: view.tone,
          badgeText: view.badgeText,
          incomplete: view.incomplete,
          title: view.title,
          stepText: view.stepText,
          message: view.message,
          pct: view.pct,
          status: view.status,
        });

        if (showInModal && store.messagesModal.activePullTaskId === taskId) {
          store.messagesModal.activePullBanner = `📥 ${t.message || "正在补抓..."}`;
        }

        if (isPullTaskTerminal(t.status)) {
          clearInterval(taskPollTimers.get(taskId));
          taskPollTimers.delete(taskId);
          if (store.messagesModal.activePullTaskId === taskId) {
            store.messagesModal.activePullTaskId = null;
            store.messagesModal.activePullBanner = "";
            if (view.tone === "warning" || view.tone === "error") {
              store.messagesModal.activePullWarning = view.toastMessage;
            }
          }
          showToast(view.toastMessage, view.toastType);
          if (t.status !== "failed") {
            await loadDashboard();
            const mediaEnq = Number(t.media_enqueued || t.result?.media_enqueued || 0);
            if (mediaEnq > 0) {
              await refreshMediaQueueStatus();
            }
            if (onDone) await onDone(t);
          }
          scheduleRemoveTask(taskId, view.dismissDelayMs);
        }
      } catch (err) {
        clearInterval(taskPollTimers.get(taskId));
        taskPollTimers.delete(taskId);
        if (store.messagesModal.activePullTaskId === taskId) {
          store.messagesModal.activePullTaskId = null;
          store.messagesModal.activePullBanner = "";
        }
        showToast(`查询补抓进度失败: ${err.message}`, "error");
        scheduleRemoveTask(taskId, 2000);
      }
    };
    poll();
    taskPollTimers.set(taskId, setInterval(poll, 1000));
  } catch (err) {
    showToast(`触发补抓失败: ${err.message}`, "error");
  }
}

export async function startMediaBackfillTask(
  { group_id = "all", hours = 72, retry_failed = true } = {},
  { onDone = null } = {}
) {
  try {
    const payload = {
      group_id: group_id && group_id !== "all" ? String(group_id) : null,
      hours: Number(hours || 72),
      retry_failed: Boolean(retry_failed),
      async_mode: true,
    };
    const res = await apiJson("/api/media/backfill", "POST", payload);
    if (!res.ok) {
      showToast(res.message || "触发媒体补拉失败", "error");
      return;
    }
    const taskId = res.task_id;
    if (!taskId) {
      showToast(res.message || "媒体补拉完成", "success");
      await loadDashboard();
      if (onDone) await onDone(res);
      return;
    }
    if (res.already_running) {
      showToast("已有正在进行的媒体补拉任务，已自动接入进度条", "info");
    }
    if (taskPollTimers.has(taskId)) return;

    upsertTask({
      task_id: taskId,
      kind: "media_backfill",
      tone: "running",
      badgeText: "",
      incomplete: false,
      title: "🖼️ 正在准备补拉缺失图片/语音...",
      stepText: "扫描 0 页",
      message: "正在定位近期缺失媒体的老消息...",
      pct: 12,
      status: "running",
    });

    const poll = async () => {
      try {
        const t = await api(`/api/media/backfill-tasks/${encodeURIComponent(taskId)}`);
        const view = buildMediaBackfillTaskView(t);
        upsertTask({
          task_id: taskId,
          kind: "media_backfill",
          tone: view.tone,
          badgeText: view.badgeText,
          incomplete: view.incomplete,
          title: view.title,
          stepText: view.stepText,
          message: view.message,
          pct: view.pct,
          status: view.status,
        });

        if (isPullTaskTerminal(t.status)) {
          clearInterval(taskPollTimers.get(taskId));
          taskPollTimers.delete(taskId);
          showToast(view.toastMessage, view.toastType);
          await loadDashboard();
          await refreshMediaQueueStatus();
          if (onDone) await onDone(t);
          scheduleRemoveTask(taskId, view.dismissDelayMs);
        }
      } catch (err) {
        clearInterval(taskPollTimers.get(taskId));
        taskPollTimers.delete(taskId);
        showToast(`查询媒体补拉进度失败: ${err.message}`, "error");
        scheduleRemoveTask(taskId, 2000);
      }
    };
    poll();
    taskPollTimers.set(taskId, setInterval(poll, 1000));
  } catch (err) {
    showToast(`触发媒体补拉失败: ${err.message}`, "error");
  }
}

export async function cancelTask(taskId) {
  try {
    await apiJson(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, "POST", {});
    showToast("已发送停止指令，当前步骤完成后将自动保存已有进度", "info");
  } catch (err) {
    showToast(`停止失败: ${err.message}`, "error");
  }
}

// ---------- 总结预检与执行 ----------

export async function executeSummary(groupId, rangeMode, startDate = null, endDate = null) {
  try {
    const payload = { group_id: groupId, range_mode: rangeMode, async_mode: true };
    if (rangeMode === "custom") {
      payload.start_date = startDate;
      payload.end_date = endDate;
    }
    const res = await apiJson("/api/summarize", "POST", payload);
    if (res.already_running) {
      showToast("该群正在生成总结中，已自动接入当前进度", "info");
    }
    trackSummaryTask(res.task_id);
  } catch (err) {
    showToast(`触发总结失败: ${err.message}`, "error");
  }
}

export async function startSummaryWithGuard(groupId, rangeMode, startDate = null, endDate = null, skipCheck = false) {
  if (rangeMode === "custom" && !startDate) {
    showToast("请先选择自定义开始日期", "error");
    return;
  }
  if (skipCheck) {
    await executeSummary(groupId, rangeMode, startDate, endDate);
    return;
  }

  try {
    const chk = await apiJson("/api/summarize/check", "POST", {
      group_id: groupId,
      range_mode: rangeMode,
      start_date: startDate,
      end_date: endDate,
    });
    if (chk.message_count === 0) {
      showToast(`「${chk.group_name}」在【${chk.time_range}】范围内暂无新消息可总结`, "info");
      return;
    }
    if (chk.should_warn) {
      store.overlapGuard.checkData = chk;
      store.overlapGuard.pendingArgs = { groupId, rangeMode, startDate, endDate };
      store.overlapGuard.open = true;
      return;
    }
    await executeSummary(groupId, rangeMode, startDate, endDate);
  } catch (_) {
    await executeSummary(groupId, rangeMode, startDate, endDate);
  }
}

// ---------- 原消息预览弹窗控制 ----------

export async function openMessagesPreviewModal(groupId, groupName, includeAll = false, limitOverride = null) {
  const limit = limitOverride || store.messagesModal.limit || 200;
  if (store.messagesModal.groupId !== groupId) {
    store.messagesModal.activePullWarning = "";
  }
  store.messagesModal.groupId = groupId;
  store.messagesModal.groupName = groupName;
  store.messagesModal.limit = limit;
  store.messagesModal.includeAll = includeAll;
  store.messagesModal.loading = true;
  store.messagesModal.open = true;

  try {
    const res = await api(
      `/api/groups/${encodeURIComponent(groupId)}/messages?limit=${limit}&include_all=${includeAll ? "true" : "false"}`
    );
    store.messagesModal.items = (res.items || []).map((m, idx) => ({ ...m, floor: m.floor || idx + 1 }));
    store.messagesModal.senderWhitelistActive = Boolean(res.sender_whitelist_active);
    store.messagesModal.allowedSenders = res.allowed_senders || [];
    store.messagesModal.blockedCount = res.blocked_count || 0;
    store.messagesModal.includeAll = Boolean(res.include_all);
  } catch (err) {
    showToast(`读取消息失败: ${err.message}`, "error");
  } finally {
    store.messagesModal.loading = false;
  }
}

export function openMemberPicker({ mode, groupId, groupName, featured = false, initialSelected = [], initialBlocked = [], blockTab = false, onConfirm = null }) {
  store.memberPicker.mode = mode;
  store.memberPicker.featured = featured;
  store.memberPicker.groupId = groupId;
  store.memberPicker.groupName = groupName || `群${groupId}`;
  store.memberPicker.initialSelected = [...initialSelected];
  store.memberPicker.initialBlocked = [...initialBlocked];
  store.memberPicker.blockTab = blockTab;
  store.memberPicker.onConfirm = onConfirm;
  store.memberPicker.open = true;
}
