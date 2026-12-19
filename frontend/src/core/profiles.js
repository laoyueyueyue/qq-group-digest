/**
 * 群友画像前端纯逻辑与离线 SVG 24h 活跃分布计算（零外部依赖，适配纯离线内网）。
 */

export const PROFILE_DIMENSIONS = [
  {
    key: "basic_info",
    label: "基础信息",
    icon: "🪪",
    fields: [
      { key: "age_range", label: "年龄段" },
      { key: "gender_clue", label: "性别线索" },
      { key: "city", label: "所在城市 / 地区" },
      { key: "family_life", label: "家庭与生活状态" },
    ],
  },
  {
    key: "career",
    label: "职业与工作经历",
    icon: "💼",
    fields: [
      { key: "industry", label: "所属行业" },
      { key: "role", label: "岗位 / 角色" },
      { key: "level", label: "职级 / 资历" },
      { key: "trajectory", label: "经历轨迹" },
    ],
  },
  {
    key: "finance",
    label: "财务与消费线索",
    icon: "💰",
    fields: [
      { key: "income", label: "收入 / 薪酬线索" },
      { key: "investment", label: "投资与理财偏好" },
      { key: "consumption", label: "消费观与习惯" },
    ],
  },
  {
    key: "personality",
    label: "性格与表达风格",
    icon: "🧭",
    fields: [
      { key: "traits", label: "性格特征" },
      { key: "speaking_style", label: "表达风格 / 口头禅" },
      { key: "social_role", label: "群内角色定位" },
    ],
  },
  {
    key: "expertise",
    label: "专长与常聊话题",
    icon: "🎯",
    fields: [
      { key: "domains", label: "擅长领域" },
      { key: "frequent_topics", label: "高频关注话题" },
      { key: "resources_style", label: "分享与互动风格" },
    ],
  },
];

export const CONFIDENCE_META = {
  fact: { key: "fact", dot: "🟢", label: "自述事实", cls: "conf-fact" },
  inferred: { key: "inferred", dot: "🟡", label: "线索推断", cls: "conf-inferred" },
  unknown: { key: "unknown", dot: "⚪", label: "暂无依据", cls: "conf-unknown" },
};

export function getConfidenceMeta(confidence) {
  const k = String(confidence || "unknown").trim().toLowerCase();
  return CONFIDENCE_META[k] || CONFIDENCE_META.unknown;
}

export function normalizeFieldEntry(card, dimKey, fieldKey) {
  const entry = card?.[dimKey]?.[fieldKey];
  if (!entry || typeof entry !== "object") {
    return { value: "", confidence: "unknown", evidence: "", basis: "" };
  }
  const conf = getConfidenceMeta(entry.confidence).key;
  const val = String(entry.value || "").trim();
  if (!val || conf === "unknown") {
    return { value: "", confidence: "unknown", evidence: "", basis: "" };
  }
  return {
    value: val,
    confidence: conf,
    evidence: String(entry.evidence || "").trim(),
    basis: String(entry.basis || "").trim(),
  };
}

export function buildHourlyChart(hourlyDistribution, options = {}) {
  const raw = Array.isArray(hourlyDistribution) ? hourlyDistribution : [];
  const values = Array.from({ length: 24 }, (_, i) => Math.max(0, Number(raw[i] || 0)));
  const width = Number(options.width || 480);
  const height = Number(options.height || 110);
  const pad = { top: 10, right: 8, bottom: 22, left: 8 };
  const plotW = Math.max(120, width - pad.left - pad.right);
  const plotH = Math.max(40, height - pad.top - pad.bottom);
  const maxVal = Math.max(1, ...values);
  const total = values.reduce((a, b) => a + b, 0);
  const step = plotW / 24;
  const barW = Math.max(6, Math.floor(step * 0.68));

  const bars = values.map((count, hour) => {
    const h = count > 0 ? Math.max(3, (count / maxVal) * plotH) : 1.5;
    const cx = pad.left + step * hour + step / 2;
    const x = cx - barW / 2;
    const y = pad.top + plotH - h;
    return {
      hour,
      label: `${String(hour).padStart(2, "0")}`,
      showLabel: hour % 4 === 0 || hour === 23,
      count,
      pct: total > 0 ? Math.round((count / total) * 100) : 0,
      x: Number(x.toFixed(1)),
      cx: Number(cx.toFixed(1)),
      y: Number(y.toFixed(1)),
      width: barW,
      height: Number(h.toFixed(1)),
      isPeak: count > 0 && count === maxVal,
    };
  });

  return {
    width,
    height,
    baselineY: pad.top + plotH,
    maxVal,
    total,
    bars,
  };
}

export function parseCustomTagsInput(text) {
  const parts = String(text || "")
    .split(/[,，、;\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  return [...new Set(parts)].slice(0, 24);
}
