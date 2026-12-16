/**
 * 模型监控与诊断前端纯逻辑与离线 SVG 图表布局计算（零外部图表依赖，适配纯离线内网）。
 */

export function formatTokensCompact(value) {
  const n = Number(value || 0);
  if (!Number.isFinite(n) || n <= 0) return "0";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 10_000) return `${(n / 1000).toFixed(1)}k`;
  return Math.round(n).toLocaleString();
}

export function formatDurationMs(ms) {
  const n = Number(ms || 0);
  if (!Number.isFinite(n) || n <= 0) return "-";
  if (n < 1000) return `${Math.round(n)} ms`;
  if (n < 60_000) return `${(n / 1000).toFixed(2)} s`;
  const mins = Math.floor(n / 60_000);
  const secs = Math.round((n % 60_000) / 1000);
  return `${mins}m ${secs}s`;
}

export function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export function getLatencyLevel(ttftMs) {
  const n = Number(ttftMs || 0);
  if (!Number.isFinite(n) || n <= 0) return { level: "none", label: "无样本" };
  if (n <= 1800) return { level: "fast", label: "极速" };
  if (n <= 5000) return { level: "normal", label: "正常" };
  return { level: "slow", label: "偏慢" };
}

export function sortModelMetrics(models, sortKey = "total_tokens", sortDir = "desc") {
  const dir = sortDir === "asc" ? 1 : -1;
  return [...(models || [])].sort((a, b) => {
    if (sortKey === "model") {
      return dir * String(a.model || "").localeCompare(String(b.model || ""));
    }
    const va = Number(a?.[sortKey] || 0);
    const vb = Number(b?.[sortKey] || 0);
    if (va !== vb) return dir * (va - vb);
    return Number(b?.total_tokens || 0) - Number(a?.total_tokens || 0);
  });
}

/**
 * 计算优雅的 Y 轴上限刻度（1 / 2 / 5 * 10^n）。
 */
export function computeNiceMax(rawMax) {
  const v = Number(rawMax || 0);
  if (!Number.isFinite(v) || v <= 0) return 100;
  const exp = Math.floor(Math.log10(v));
  const base = 10 ** exp;
  const frac = v / base;
  let niceFrac = 1;
  if (frac <= 1) niceFrac = 1;
  else if (frac <= 2) niceFrac = 2;
  else if (frac <= 5) niceFrac = 5;
  else niceFrac = 10;
  return niceFrac * base;
}

/**
 * 构建每日 Token 消耗堆叠柱状图（Prompt + Completion + 失败红点标记）的离线 SVG 几何数据。
 */
export function buildDailyTrendChart(dailyTrend, options = {}) {
  const items = Array.isArray(dailyTrend) ? dailyTrend : [];
  const width = Number(options.width || 720);
  const height = Number(options.height || 236);
  const pad = { top: 20, right: 16, bottom: 32, left: 54 };
  const plotW = Math.max(120, width - pad.left - pad.right);
  const plotH = Math.max(80, height - pad.top - pad.bottom);

  const rawMax = items.reduce((mx, d) => {
    const t = Number(d?.total_tokens || 0);
    const sum = Number(d?.prompt_tokens || 0) + Number(d?.completion_tokens || 0);
    return Math.max(mx, t, sum);
  }, 0);
  const yMax = computeNiceMax(rawMax);
  const tickCount = 4;
  const yTicks = [];
  for (let i = 0; i <= tickCount; i++) {
    const val = (yMax / tickCount) * i;
    const y = pad.top + plotH - (val / yMax) * plotH;
    yTicks.push({
      value: Math.round(val),
      label: formatTokensCompact(val),
      y: Number(y.toFixed(1)),
    });
  }

  const count = items.length;
  const step = count > 0 ? plotW / count : plotW;
  const barWidth = Math.max(6, Math.min(34, Math.floor(step * 0.56)));
  const labelInterval = count > 18 ? 4 : count > 10 ? 2 : 1;

  const bars = items.map((item, idx) => {
    const prompt = Math.max(0, Number(item?.prompt_tokens || 0));
    const completion = Math.max(0, Number(item?.completion_tokens || 0));
    const total = Math.max(prompt + completion, Number(item?.total_tokens || 0));
    const extraPrompt = Math.max(0, total - prompt - completion);
    const effectivePrompt = prompt + extraPrompt;

    const totalH = total > 0 ? Math.max(2, (total / yMax) * plotH) : 0;
    const compH = total > 0 && completion > 0 ? (completion / total) * totalH : 0;
    const promptH = Math.max(0, totalH - compH);

    const centerX = pad.left + step * idx + step / 2;
    const x = centerX - barWidth / 2;
    const baseY = pad.top + plotH;
    const promptY = baseY - promptH;
    const compY = promptY - compH;
    const topY = baseY - totalH;

    const showLabel = idx === 0 || idx === count - 1 || idx % labelInterval === 0;
    return {
      index: idx,
      date: item?.date || "",
      label: item?.label || "",
      showLabel,
      prompt_tokens: effectivePrompt,
      completion_tokens: completion,
      total_tokens: total,
      ok_calls: Number(item?.ok_calls || 0),
      error_calls: Number(item?.error_calls || 0),
      cache_hits: Number(item?.cache_hits || 0),
      x: Number(x.toFixed(1)),
      centerX: Number(centerX.toFixed(1)),
      width: barWidth,
      promptY: Number(promptY.toFixed(1)),
      promptH: Number(promptH.toFixed(1)),
      compY: Number(compY.toFixed(1)),
      compH: Number(compH.toFixed(1)),
      topY: Number(topY.toFixed(1)),
      hitX: Number((pad.left + step * idx).toFixed(1)),
      hitW: Number(step.toFixed(1)),
    };
  });

  return {
    width,
    height,
    pad,
    plotW,
    plotH,
    baselineY: pad.top + plotH,
    yMax,
    hasData: rawMax > 0 || items.some((d) => Number(d?.error_calls || 0) > 0 || Number(d?.cache_hits || 0) > 0),
    yTicks,
    bars,
  };
}

export function buildDiagnosisCopyText(log) {
  if (!log) return "";
  const lines = [
    `[LLM 调用诊断 #${log.id}]`,
    `模型: ${log.model}`,
    `业务: ${log.task_label || log.task_type} (${log.group_name || "跨群"})`,
    `状态: ${log.status} | 耗时: ${formatDurationMs(log.duration_ms)} | 首字延迟: ${formatDurationMs(log.ttft_ms)} | 重试: ${log.retries || 0} 次`,
  ];
  if (log.error_type) {
    lines.push(`错误分类: ${log.error_label || log.error_type}`);
  }
  if (log.error_message) {
    lines.push(`错误详情: ${log.error_message}`);
  }
  if (log.suggestion) {
    lines.push(`排查建议: ${log.suggestion}`);
  }
  return lines.join("\n");
}
