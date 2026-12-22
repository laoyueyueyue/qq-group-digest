const INCOMPLETE_STOP_REASONS = new Set(["api_error", "reached_cap", "cancelled"]);
const TERMINAL_PULL_STATUSES = new Set(["done", "partial", "failed", "cancelled"]);

export function getPullModeLabel(mode) {
  if (mode === "gap") return "断层回填";
  if (mode === "all") return "全部群离线补抓";
  return "智能分页补抓";
}

export function isPullTaskTerminal(status) {
  return TERMINAL_PULL_STATUSES.has(String(status || ""));
}

export function isPullTaskIncomplete(payload) {
  if (!payload || typeof payload !== "object") return false;
  if (payload.status === "partial") return true;
  if (payload.incomplete || payload.result?.incomplete) return true;
  const reason = String(payload.stop_reason || payload.result?.stop_reason || "");
  return INCOMPLETE_STOP_REASONS.has(reason);
}

export function buildPullTaskView(task) {
  const status = String(task?.status || "running");
  const modeLabel = getPullModeLabel(task?.mode);
  const groupName = task?.group_name || "群聊";
  const stopReason = String(task?.stop_reason || task?.result?.stop_reason || "");
  const incomplete = status === "partial" || isPullTaskIncomplete(task);
  const isCancelled = status === "cancelled" || stopReason === "cancelled";
  const isFailed = status === "failed";
  const isComplete = status === "done" && !incomplete;

  const cap = Math.max(1, Number(task?.max_count || 10000));
  const rawPct = Math.round((Number(task?.fetched || 0) / cap) * 100);
  const pct = isComplete
    ? 100
    : isPullTaskTerminal(status)
      ? Math.min(92, Math.max(18, rawPct))
      : Math.min(94, Math.max(10, rawPct));

  let tone = "running";
  let title = `📥 正在${modeLabel}「${groupName}」`;
  let badgeText = "";
  let toastType = "info";
  let toastMessage = task?.message || "";
  let dismissDelayMs = 4000;

  if (isFailed) {
    tone = "error";
    title = `❌ ${modeLabel}失败「${groupName}」`;
    badgeText = "补抓失败";
    toastType = "error";
    toastMessage = `补抓失败: ${task?.error || task?.message || "协议端接口异常"}`;
    dismissDelayMs = 10000;
  } else if (isCancelled && status !== "partial") {
    tone = "warning";
    title = `⏹️ ${modeLabel}已停止「${groupName}」`;
    badgeText = "已停止（已保存已拉取部分）";
    toastType = "warning";
    toastMessage = task?.message || "补抓已手动停止（已保存已拉取部分）";
    dismissDelayMs = 7000;
  } else if (incomplete) {
    tone = "warning";
    title = `⚠️ ${modeLabel}未完全补齐「${groupName}」`;
    badgeText = "未完全补齐（已保存已拉取部分）";
    toastType = "warning";
    const baseMsg = String(task?.message || task?.warning || task?.result?.warning || "").trim();
    toastMessage = baseMsg.includes("未完全补齐（已保存已拉取部分）")
      ? baseMsg
      : `⚠️ 未完全补齐（已保存已拉取部分）${baseMsg ? `：${baseMsg}` : "，请稍后重试继续补抓"}`;
    dismissDelayMs = 15000;
  } else if (isComplete) {
    tone = "success";
    title = `✅ ${modeLabel}完成「${groupName}」`;
    badgeText = "已完成";
    toastType = "success";
    toastMessage = task?.message || `补抓完成：新增 ${task?.inserted || 0} 条`;
    dismissDelayMs = 4000;
  }

  return {
    status,
    tone,
    incomplete,
    title,
    badgeText,
    stepText: `第 ${task?.pages || 0} 页 · 新增 ${task?.inserted || 0} 条`,
    message: task?.message || "",
    pct,
    toastType,
    toastMessage,
    dismissDelayMs,
  };
}
