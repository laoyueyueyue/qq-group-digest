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

export function parseFieldEvidenceItems(entry) {
  const items = [];
  const rawEvidence = String(entry?.evidence || "").trim();
  const rawBasis = String(entry?.basis || "").trim();

  if (rawEvidence) {
    const parts = rawEvidence
      .split(/\n+|(?:\s*[;；]\s*(?=\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|[「“"]))/g)
      .map((s) => s.trim())
      .filter(Boolean);
    const list = parts.length ? parts : [rawEvidence];
    for (const part of list) {
      const m = part.match(/^(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:\s+\d{1,2}:\d{2})?)\s*[：:·-]?\s*(.+)$/);
      if (m) {
        items.push({ kind: "evidence", date: m[1].trim(), text: m[2].trim() });
      } else {
        items.push({ kind: "evidence", date: "", text: part });
      }
    }
  }

  if (rawBasis && rawBasis !== rawEvidence) {
    items.push({ kind: "basis", date: "", text: rawBasis });
  }

  return items;
}

export function renderBiographyWithOutline(md, renderMarkdownFn) {
  const rawHtml = md ? renderMarkdownFn(md) : "";
  if (!rawHtml) return { html: "", toc: [] };

  const toc = [];
  let idx = 0;
  const html = rawHtml.replace(/<h2>([\s\S]*?)<\/h2>/g, (_, inner) => {
    idx += 1;
    const id = `prof-bio-sec-${idx}`;
    const num = String(idx).padStart(2, "0");
    const plainTitle = inner.replace(/<[^>]+>/g, "").trim();
    toc.push({ id, num, title: plainTitle || `第 ${idx} 节` });
    return `<h2 id="${id}" class="prof-bio-h2"><span class="prof-bio-h2-num">${num}</span><span class="prof-bio-h2-text">${inner}</span></h2>`;
  });

  return { html, toc };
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

export const NEW_MSG_THRESHOLD_PRESETS = [10, 30, 50, 100];

export function selectMembersByNewThreshold(items, minNewMsgs = 30) {
  const threshold = Math.max(1, Number(minNewMsgs) || 1);
  const list = Array.isArray(items) ? items : [];
  return list
    .filter((m) => Boolean(m?.has_profile) && Number(m?.new_effective_since_profile || 0) >= threshold)
    .map((m) => m.sender_id);
}

export function formatProfileTaskSummary(task) {
  if (!task) {
    return {
      headline: "",
      detail: "",
      percent: 0,
      completedCount: 0,
      skippedCount: 0,
      failedCount: 0,
      activeMembers: [],
      concurrency: 1,
    };
  }
  const completedCount = Array.isArray(task.completed_members) ? task.completed_members.length : 0;
  const skippedCount = Array.isArray(task.skipped_no_change) ? task.skipped_no_change.length : 0;
  const failedCount = Array.isArray(task.failed_members) ? task.failed_members.length : 0;
  const activeMembers = Array.isArray(task.active_members) ? task.active_members : [];
  const total = Math.max(1, Number(task.total || task.total_members || 1));
  const doneRaw = task.current !== undefined && task.current !== null
    ? Number(task.current)
    : completedCount + skippedCount + failedCount;
  const done = Math.min(total, Math.max(0, Number.isFinite(doneRaw) ? doneRaw : 0));
  const percent = Math.round((done / total) * 100);
  const concurrency = Math.max(1, Number(task.concurrency || 1));

  const headline =
    total > 1 && concurrency > 1
      ? `👤 画像生成中 (${done}/${total}) · ${concurrency} 并发`
      : `👤 画像生成中 (${done}/${total})`;

  let detail = String(task.message || "").trim();
  if (total > 1 && (activeMembers.length > 0 || completedCount + skippedCount + failedCount > 0)) {
    const countsPart = `已完成 ${completedCount} / 跳过 ${skippedCount} / 失败 ${failedCount}`;
    if (activeMembers.length > 0) {
      const names = activeMembers
        .map((m) => String(m?.display_name || m?.sender_id || "").trim())
        .filter(Boolean);
      const preview = names.slice(0, 4).join("、") + (names.length > 4 ? " 等" : "");
      detail =
        activeMembers.length > 1 || concurrency > 1
          ? `${countsPart} · 正在并行处理 ${activeMembers.length} 人：${preview}`
          : `${countsPart} · 正在处理：${preview}`;
    } else {
      detail = countsPart;
    }
  }

  return {
    headline,
    detail: detail || "任务进行中...",
    percent,
    completedCount,
    skippedCount,
    failedCount,
    activeMembers,
    concurrency,
  };
}

/**
 * 前端本地即时筛选、门槛重算与排序（与后端 list_group_members_status 语义完全一致）。
 * 切换「全部 / 已建档 / 达标待建 / 有新发言」、搜索与排序均 0 网络请求、0 延迟。
 */
export function computeMemberRosterView(
  rawMembers,
  {
    minEffectiveMsgs = 20,
    minChars = 300,
    filterMode = "all",
    sortBy = "effective",
    keyword = "",
  } = {}
) {
  const list = Array.isArray(rawMembers) ? rawMembers : [];
  const minEff = Math.max(1, Number(minEffectiveMsgs) || 20);
  const minCh = Math.max(1, Number(minChars) || 300);
  const kw = String(keyword || "").trim().toLowerCase();

  let qualifiedTotal = 0;
  let profiledTotal = 0;
  let unprofiledQualifiedTotal = 0;
  let hasNewTotal = 0;
  const items = [];

  for (const raw of list) {
    const liveAvail = Boolean(raw.live_raw_available);
    const effMsgs = Number(raw.effective_msgs || 0);
    const totalChars = Number(raw.total_chars || 0);
    const qualified = liveAvail && (effMsgs >= minEff || totalChars >= minCh);
    const hasProfile = Boolean(raw.has_profile);
    const hasNew = hasProfile && Number(raw.new_effective_since_profile || 0) > 0;

    if (qualified) qualifiedTotal += 1;
    if (hasProfile) profiledTotal += 1;
    if (qualified && !hasProfile) unprofiledQualifiedTotal += 1;
    if (hasNew) hasNewTotal += 1;

    const item = raw.qualified === qualified ? raw : { ...raw, qualified };

    if (kw) {
      const haystack = [
        item.display_name || "",
        item.sender_id || "",
        item.one_liner || "",
        ...(Array.isArray(item.tags) ? item.tags : []),
        ...(Array.isArray(item.user_tags) ? item.user_tags : []),
        item.user_note || "",
        ...(Array.isArray(item.aliases) ? item.aliases : []),
      ]
        .join(" ")
        .toLowerCase();
      if (!haystack.includes(kw)) continue;
    }

    if (filterMode === "profiled" && !hasProfile) continue;
    if (filterMode === "qualified_unprofiled" && !(qualified && !hasProfile)) continue;
    if (filterMode === "has_new" && !(hasProfile && Number(item.new_effective_since_profile || 0) > 0)) continue;

    items.push(item);
  }

  const cmpName = (a, b) => {
    const na = String(a.display_name || "");
    const nb = String(b.display_name || "");
    return na < nb ? -1 : na > nb ? 1 : 0;
  };

  items.sort((a, b) => {
    const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0);
    if (pinDiff) return pinDiff;

    if (sortBy === "new_msgs") {
      return (
        Number(b.new_effective_since_profile || 0) - Number(a.new_effective_since_profile || 0) ||
        Number(b.effective_msgs || 0) - Number(a.effective_msgs || 0) ||
        cmpName(a, b)
      );
    }
    if (sortBy === "recent") {
      return (
        Number(b.last_msg_ts || 0) - Number(a.last_msg_ts || 0) ||
        Number(b.effective_msgs || 0) - Number(a.effective_msgs || 0) ||
        cmpName(a, b)
      );
    }
    if (sortBy === "updated") {
      return (
        Number(b.profile_updated_at || 0) - Number(a.profile_updated_at || 0) ||
        Number(b.effective_msgs || 0) - Number(a.effective_msgs || 0) ||
        cmpName(a, b)
      );
    }
    return (
      (b.has_profile ? 1 : 0) - (a.has_profile ? 1 : 0) ||
      Number(b.effective_msgs || 0) - Number(a.effective_msgs || 0) ||
      Number(b.total_chars || 0) - Number(a.total_chars || 0) ||
      cmpName(a, b)
    );
  });

  return {
    items,
    summary: {
      total_members: list.length,
      qualified_members: qualifiedTotal,
      profiled_members: profiledTotal,
      unprofiled_qualified_members: unprofiledQualifiedTotal,
      has_new_members: hasNewTotal,
    },
  };
}
