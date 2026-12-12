let currentConfig = null;
let currentDashboard = null;
let currentArchive = null;
let currentArchiveSource = null;
let currentModalGroup = null; // { groupId, groupName, items, senderWhitelistActive, allowedSenders, includeAll }
let memberPickerState = null; // { mode, groupId, groupName, members, selected: Set, targetInputEl }
let sourceSortOrder = "asc"; // "asc" | "desc"
let modalSortOrder = "asc"; // "asc" | "desc"
let readerViewMode = "summary"; // "summary" | "source"
let activePollTimer = null;
let activePullTaskId = null;
let activePullPollTimer = null;
let groupSortMode = "custom"; // "custom" | "pending" | "active"
let draggedGroupId = null;
let pendingSummaryCheck = null; // { groupId, rangeMode, startDate, endDate }
let activeTimeZone = "Asia/Shanghai";

// ---------- 工具函数 ----------

async function api(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (_) {}
  if (!res.ok) {
    const detail = (data && (data.detail || data.message)) || text || `HTTP ${res.status}`;
    throw new Error(detail);
  }
  return data;
}

function showToast(msg, type = "info") {
  const el = document.createElement("div");
  el.className = `toast ${type === "error" ? "toast-error" : type === "success" ? "toast-success" : ""}`;
  el.textContent = msg;
  document.getElementById("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

const STYLE_PRESET_OPTIONS = [
  { key: "auto", label: "✨ 自动适配（白名单自动切语录Q&A）", short: "自动适配" },
  { key: "general", label: "📰 内参通用（多人群聊）", short: "内参通用" },
  { key: "investment", label: "📈 投研财经（标的/逻辑/表格）", short: "投研财经" },
  { key: "tech", label: "💻 技术 / AI 实战（工具/方案/踩坑）", short: "技术AI" },
  { key: "kol_qa", label: "🎯 大佬语录 / 单推 Q&A", short: "大佬语录Q&A" },
];

function getStyleShortLabel(styleKey, hasWhitelist) {
  const key = styleKey || "auto";
  if (key === "auto") return hasWhitelist ? "自动·语录Q&A" : "";
  const found = STYLE_PRESET_OPTIONS.find((o) => o.key === key);
  return found ? found.short : "";
}

function escapeJsArg(str) {
  return escapeHtml(String(str || "").replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
}

function parseSenderList(raw) {
  const seen = new Set();
  const out = [];
  for (const part of String(raw || "").split(/[,，\n\r]+/)) {
    const val = part.trim();
    if (val && !seen.has(val)) {
      seen.add(val);
      out.push(val);
    }
  }
  return out;
}

const TIMEZONE_BADGE_LABELS = {
  "Asia/Shanghai": "🕒 北京时间 (UTC+8)",
  local: "🕒 跟随系统时区",
  "America/New_York": "🕒 美东时间",
  "America/Los_Angeles": "🕒 美西时间",
  "Europe/London": "🕒 伦敦时间",
  "Asia/Tokyo": "🕒 东京时间 (UTC+9)",
  UTC: "🕒 UTC 时间",
};

function updateSideTimezoneBadge(tz) {
  activeTimeZone = tz || "Asia/Shanghai";
  const el = document.getElementById("side-tz-badge");
  if (el) {
    el.textContent = TIMEZONE_BADGE_LABELS[activeTimeZone] || `🕒 ${activeTimeZone}`;
  }
}

function getDatePartsInTz(tsSec, tz = activeTimeZone) {
  const d = new Date(Number(tsSec) * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  if (tz && tz !== "local") {
    try {
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: tz,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).formatToParts(d);
      const map = {};
      for (const p of parts) {
        if (p.type !== "literal") map[p.type] = p.value;
      }
      const hr = map.hour === "24" ? "00" : map.hour;
      return {
        year: map.year,
        month: map.month,
        day: map.day,
        hour: hr,
        minute: map.minute,
        second: map.second,
      };
    } catch (_) {}
  }
  return {
    year: String(d.getFullYear()),
    month: pad(d.getMonth() + 1),
    day: pad(d.getDate()),
    hour: pad(d.getHours()),
    minute: pad(d.getMinutes()),
    second: pad(d.getSeconds()),
  };
}

function formatTime(ts) {
  if (!ts) return "暂无";
  const p = getDatePartsInTz(ts);
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

function formatShortTime(ts) {
  if (!ts) return "暂无";
  const p = getDatePartsInTz(ts);
  return `${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

function getDateOffsetStr(daysOffset = 0) {
  const targetSec = Math.floor(Date.now() / 1000) + daysOffset * 86400;
  const p = getDatePartsInTz(targetSec);
  return `${p.year}-${p.month}-${p.day}`;
}

function formatRelativeTime(ts) {
  if (!ts) return "暂无消息";
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - Number(ts));
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return formatShortTime(ts);
}

async function copyText(txt) {
  try {
    await navigator.clipboard.writeText(txt);
    showToast("已复制到剪贴板", "success");
  } catch (_) {
    showToast("复制失败，请手动选中复制", "error");
  }
}

// 强健离线 Markdown 渲染器（支持多级缩进嵌套列表、合并引用卡、表格、防 XSS，零外部依赖）
function inlineFormat(line, isQuote = false) {
  let s = escapeHtml(line);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/(^|[^"'>])(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  if (isQuote) {
    // 把引用末尾的 —— 昵称 (HH:MM) 美化为胶囊署名
    s = s.replace(/(\s*[—\-]{2}\s*)(.+)$/, ' <span class="quote-author">— $2</span>');
  }
  return s;
}

function renderMarkdown(md) {
  const src = String(md || "").replace(/\r\n/g, "\n");
  const codeBlocks = [];
  const withPlaceholders = src.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push(`<pre><code>${escapeHtml(code.trimEnd())}</code></pre>`);
    return `@@CODEBLOCK_${idx}@@`;
  });

  const lines = withPlaceholders.split("\n");
  const out = [];
  const listStack = []; // [{ tag: 'ul'|'ol', indent: number }]
  let quoteBuf = [];
  let tableBuf = [];

  const closeListsTo = (targetIndent = -1) => {
    while (listStack.length && listStack[listStack.length - 1].indent > targetIndent) {
      const top = listStack.pop();
      out.push(`</${top.tag}>`);
    }
  };

  const flushQuote = () => {
    if (!quoteBuf.length) return;
    const body = quoteBuf.map((q) => `<p>${inlineFormat(q, true)}</p>`).join("");
    out.push(`<blockquote>${body}</blockquote>`);
    quoteBuf = [];
  };

  const flushTable = () => {
    if (tableBuf.length < 2) {
      for (const r of tableBuf) out.push(`<p>${inlineFormat(r)}</p>`);
      tableBuf = [];
      return;
    }
    const splitRow = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
    const headers = splitRow(tableBuf[0]);
    const bodyRows = tableBuf.slice(2).map(splitRow);
    const thead = `<thead><tr>${headers.map((h) => `<th>${inlineFormat(h)}</th>`).join("")}</tr></thead>`;
    const tbody = `<tbody>${bodyRows.map((row) => `<tr>${row.map((c) => `<td>${inlineFormat(c)}</td>`).join("")}</tr>`).join("")}</tbody>`;
    out.push(`<table>${thead}${tbody}</table>`);
    tableBuf = [];
  };

  for (const rawLine of lines) {
    const expanded = rawLine.replace(/\t/g, "  ").trimEnd();
    const trimmed = expanded.trim();

    if (/^@@CODEBLOCK_(\d+)@@$/.test(trimmed)) {
      closeListsTo(-1);
      flushQuote();
      flushTable();
      const idx = Number(trimmed.match(/^@@CODEBLOCK_(\d+)@@$/)[1]);
      out.push(codeBlocks[idx]);
      continue;
    }

    // 表格行检测
    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      closeListsTo(-1);
      flushQuote();
      tableBuf.push(trimmed);
      continue;
    } else if (tableBuf.length) {
      flushTable();
    }

    // 引用块合并
    if (trimmed.startsWith(">")) {
      closeListsTo(-1);
      const qText = trimmed.replace(/^>\s?/, "");
      if (qText) quoteBuf.push(qText);
      continue;
    } else if (quoteBuf.length) {
      flushQuote();
    }

    if (!trimmed) {
      closeListsTo(-1);
      continue;
    }

    if (/^---+$/.test(trimmed)) {
      closeListsTo(-1);
      out.push("<hr />");
      continue;
    }

    const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      closeListsTo(-1);
      const lvl = hMatch[1].length;
      out.push(`<h${lvl}>${inlineFormat(hMatch[2])}</h${lvl}>`);
      continue;
    }

    // 支持任意缩进的无序列表 (- / * / •) 与有序列表 (1.)
    const ulMatch = expanded.match(/^(\s*)[-•*]\s+(.+)$/);
    const olMatch = expanded.match(/^(\s*)\d+\.\s+(.+)$/);
    if (ulMatch || olMatch) {
      const tag = ulMatch ? "ul" : "ol";
      const indent = (ulMatch ? ulMatch[1] : olMatch[1]).length;
      const content = ulMatch ? ulMatch[2] : olMatch[2];

      if (!listStack.length || indent > listStack[listStack.length - 1].indent) {
        listStack.push({ tag, indent });
        out.push(`<${tag}>`);
      } else {
        closeListsTo(indent);
        if (!listStack.length || listStack[listStack.length - 1].tag !== tag) {
          if (listStack.length && listStack[listStack.length - 1].indent === indent) {
            out.push(`</${listStack.pop().tag}>`);
          }
          listStack.push({ tag, indent });
          out.push(`<${tag}>`);
        }
      }
      out.push(`<li>${inlineFormat(content)}</li>`);
      continue;
    }

    closeListsTo(-1);
    out.push(`<p>${inlineFormat(trimmed)}</p>`);
  }

  closeListsTo(-1);
  flushQuote();
  flushTable();
  return out.join("\n");
}

// 杂志风分块日报渲染器：把 ## 章节和 ### 话题渲染为独立精排视觉卡片，并返回目录项
function renderDigestCards(md) {
  const src = String(md || "").replace(/\r\n/g, "\n").trim();
  if (!src) return { html: "", toc: [] };

  // 按 ## 拆分为大章节（忽略代码块内部的 ##）
  const lines = src.split("\n");
  const sections = [];
  let current = { title: "", lines: [] };
  let inCode = false;

  for (const line of lines) {
    if (line.trim().startsWith("```")) inCode = !inCode;
    if (!inCode && /^##\s+(.+)$/.test(line.trim())) {
      if (current.title || current.lines.some((l) => l.trim())) {
        sections.push(current);
      }
      current = { title: line.trim().replace(/^##\s+/, ""), lines: [] };
    } else {
      current.lines.push(line);
    }
  }
  if (current.title || current.lines.some((l) => l.trim())) {
    sections.push(current);
  }

  // 如果全文没有 ## 结构，直接作为一张卡片优雅展示
  if (sections.length === 1 && !sections[0].title) {
    return {
      html: `<section class="digest-section"><div class="digest-body">${renderMarkdown(src)}</div></section>`,
      toc: [],
    };
  }

  const classifySection = (title) => {
    if (/概览|速览|摘要|总览/.test(title)) return "sec-overview";
    if (/干货|深度|讨论|核心|主题|要点/.test(title)) return "sec-insights";
    if (/资源|工具|文件|链接|推荐/.test(title)) return "sec-resources";
    if (/闲聊|水群|热梗|日常/.test(title)) return "sec-chatter";
    if (/问题|跟进|待解|思考/.test(title)) return "sec-questions";
    return "sec-default";
  };

  const toc = [];
  const htmlParts = [];

  sections.forEach((sec, sIdx) => {
    const bodyMd = sec.lines.join("\n").trim();
    if (!sec.title) {
      if (bodyMd) {
        htmlParts.push(`<section class="digest-section"><div class="digest-body">${renderMarkdown(bodyMd)}</div></section>`);
      }
      return;
    }

    const secId = `digest-sec-${sIdx}`;
    const secClass = classifySection(sec.title);
    const shortTitle = sec.title.replace(/^[^\u4e00-\u9fa5A-Za-z0-9]+/, "").trim() || sec.title;
    toc.push({ id: secId, label: sec.title });

    // 检查本节内是否包含多个 ### 子话题
    const subParts = [];
    let subCur = { title: "", lines: [] };
    let subCode = false;
    for (const l of sec.lines) {
      if (l.trim().startsWith("```")) subCode = !subCode;
      if (!subCode && /^###\s+(.+)$/.test(l.trim())) {
        if (subCur.title || subCur.lines.some((x) => x.trim())) subParts.push(subCur);
        subCur = { title: l.trim().replace(/^###\s+/, ""), lines: [] };
      } else {
        subCur.lines.push(l);
      }
    }
    if (subCur.title || subCur.lines.some((x) => x.trim())) subParts.push(subCur);

    const hasTopics = subParts.some((p) => p.title);
    if (hasTopics && secClass === "sec-insights") {
      const topicCardsHtml = subParts.map((tp, tIdx) => {
        const tpMd = tp.lines.join("\n").trim();
        if (!tp.title) {
          return tpMd ? `<div class="topic-card"><div class="digest-body">${renderMarkdown(tpMd)}</div></div>` : "";
        }
        const tpId = `digest-topic-${sIdx}-${tIdx}`;
        const numMatch = tp.title.match(/^(\d+)[\.、\s]+(.+)$/);
        const badge = numMatch ? numMatch[1] : String(tIdx + 1);
        const cleanTitle = numMatch ? numMatch[2] : tp.title;
        toc.push({ id: tpId, label: `${badge}. ${cleanTitle.slice(0, 16)}${cleanTitle.length > 16 ? "…" : ""}` });

        return `
          <div id="${tpId}" class="topic-card">
            <h3 class="topic-card-title">
              <span class="topic-num-badge">${escapeHtml(badge)}</span>
              <span>${inlineFormat(cleanTitle)}</span>
            </h3>
            <div class="digest-body">${renderMarkdown(tpMd)}</div>
          </div>
        `;
      }).join("\n");

      htmlParts.push(`
        <section id="${secId}" class="digest-section sec-insights">
          <h2 class="digest-section-title">${inlineFormat(sec.title)}</h2>
          <div class="topics-stack">${topicCardsHtml}</div>
        </section>
      `);
    } else {
      htmlParts.push(`
        <section id="${secId}" class="digest-section ${secClass}">
          <h2 class="digest-section-title">${inlineFormat(sec.title)}</h2>
          <div class="digest-body">${renderMarkdown(bodyMd)}</div>
        </section>
      `);
    }
  });

  return { html: htmlParts.join("\n"), toc };
}

// ---------- 导航切换 ----------

function switchTab(tabName) {
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "dashboard") loadDashboard();
  if (tabName === "archives") loadArchives();
  if (tabName === "qa") syncGroupSelectors();
  if (tabName === "settings") loadSettings();
}

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// ---------- 1. 控制台 ----------

async function loadDashboard() {
  try {
    const data = await api("/api/dashboard");
    currentDashboard = data;
    updateSideTimezoneBadge(data.timezone || "Asia/Shanghai");

    const ob = data.onebot;
    const obEl = document.getElementById("stat-onebot");
    obEl.textContent = ob.connected ? "已连接" : "未连接";
    obEl.style.color = ob.connected ? "#059669" : "#64748b";
    document.getElementById("stat-onebot-sub").textContent = ob.connected
      ? `模式: ${ob.mode} | 账号: ${ob.bot_self_id || "在线"} | 已收 ${ob.received_group_events} 条`
      : `当前模式: ${ob.configured_mode}（可直接手动导入或配置 NapCatQQ）`;

    const sideOb = document.getElementById("side-onebot-badge");
    sideOb.textContent = ob.connected ? "🟢 OneBot: 已连接" : "⚪ OneBot: 未连接";
    sideOb.className = `pill ${ob.connected ? "pill-safe" : "pill-muted"}`;

    const pullAllBtn = document.getElementById("btn-pull-all");
    if (pullAllBtn) pullAllBtn.classList.toggle("hidden", !ob.connected);

    const sideRo = document.getElementById("side-readonly-badge");
    sideRo.textContent = ob.safe_readonly_mode ? "🛡️ 大号只读保护: 开启" : "💬 私聊自动回复: 开启";
    sideRo.className = `pill ${ob.safe_readonly_mode ? "pill-safe" : "pill-warn"}`;

    document.getElementById("stat-groups").textContent = data.groups.length;
    const bk = data.backup || null;
    if (bk) {
      const backupNote = bk.enabled
        ? (bk.due ? "📦 已到期请备份网盘" : `网盘备份倒计时 ${bk.days_remaining} 天`)
        : "网盘提醒已关闭";
      document.getElementById("stat-retention-sub").textContent =
        `本地占 ${bk.storage_mb}MB · 留 ${data.retention_days} 天 · ${backupNote}`;

      const banner = document.getElementById("backup-banner");
      if (bk.due) {
        document.getElementById("backup-days-num").textContent = bk.reminder_days;
        document.getElementById("backup-banner-desc").textContent =
          `距上次备份已过 ${bk.days_since} 天 · 当前本地有 ${bk.archive_count} 份总结归档 + ${bk.raw_message_count} 条原始消息（共占 ${bk.storage_mb} MB），点击打包即可直接上传网盘保存。`;
        banner.classList.remove("hidden");
      } else {
        banner.classList.add("hidden");
      }
    } else {
      document.getElementById("stat-retention-sub").textContent = `原始记录保留 ${data.retention_days} 天自动删除`;
    }
    document.getElementById("stat-tokens-today").textContent = data.tokens.today_tokens.toLocaleString();
    document.getElementById("stat-tokens-week").textContent = `近 7 天累计: ${data.tokens.week_tokens.toLocaleString()} (${data.tokens.week_calls} 次)`;

    const modelsBox = document.getElementById("stat-tokens-models");
    const todayModels = data.tokens.today_by_model || [];
    if (modelsBox) {
      if (todayModels.length > 0) {
        modelsBox.classList.remove("hidden");
        const fmtTok = (n) => (n >= 10000 ? `${(n / 1000).toFixed(1)}k` : n.toLocaleString());
        modelsBox.innerHTML = todayModels.slice(0, 4).map(
          (m) => `<span class="model-usage-pill" title="今日调用 ${m.calls} 次，共 ${m.tokens.toLocaleString()} Token">${escapeHtml(m.model)}: ${fmtTok(m.tokens)}</span>`
        ).join("");
      } else {
        modelsBox.classList.add("hidden");
        modelsBox.innerHTML = "";
      }
    }

    document.getElementById("stat-model").textContent = data.llm_model;
    const mapModelEl = document.getElementById("stat-map-model");
    if (mapModelEl) {
      if (data.llm_map_model) {
        mapModelEl.textContent = data.llm_map_model;
        mapModelEl.title = `长群聊分段提炼模型：${data.llm_map_model}`;
      } else {
        mapModelEl.innerHTML = `<span class="model-dual-link" onclick="switchTab('settings')">未设 · 点此配双模型省 80% 额度</span>`;
      }
    }
    document.getElementById("stat-base-url").textContent = data.llm_base_url;

    renderGroupCards(data.groups, ob.connected, data.retention_days);
    renderRecentArchives(data.recent_archives || []);
    syncGroupSelectors();
  } catch (err) {
    showToast(`加载控制台失败: ${err.message}`, "error");
  }
}

function renderGroupCards(groups, onebotConnected, retentionDays = 15) {
  const container = document.getElementById("group-cards");
  const dragTip = document.getElementById("group-drag-tip");
  const isCustomSort = groupSortMode === "custom";
  if (dragTip) {
    dragTip.textContent = isCustomSort ? "可按住卡片拖动自定义排序" : "切换回「自定义」可拖动排序";
  }

  if (!groups.length) {
    container.innerHTML = `
      <div class="card" style="grid-column: 1 / -1; text-align:center; padding: 38px;">
        <div style="font-size: 36px; margin-bottom: 8px;">📭</div>
        <div style="font-weight:600; margin-bottom:6px;">还没有配置白名单群聊</div>
        <div class="muted small" style="margin-bottom:14px;">请前往「系统与白名单设置」添加你的 QQ 群号，或在「零风控手动导入」中导入聊天记录。</div>
        <button class="btn btn-primary btn-sm" onclick="switchTab('settings')">去添加白名单群</button>
      </div>
    `;
    return;
  }

  const ordered = [...groups];
  if (groupSortMode === "pending") {
    ordered.sort((a, b) => (b.pending_messages - a.pending_messages) || (b.today_messages - a.today_messages));
  } else if (groupSortMode === "active") {
    ordered.sort((a, b) => (b.last_message_ts - a.last_message_ts) || (b.today_messages - a.today_messages));
  }

  container.innerHTML = ordered.map((g) => {
    const allowed = g.allowed_senders || [];
    const hasWl = allowed.length > 0;
    const gidArg = escapeJsArg(g.group_id);
    const gnameArg = escapeJsArg(g.name);
    const filteredDiff = Math.max(0, (g.total_messages_unfiltered || 0) - (g.total_messages_7d || 0));
    const metricTitle = hasWl
      ? `成员白名单生效中（仅看 ${allowed.length} 人），已自动屏蔽 ${filteredDiff} 条非白名单消息`
      : "当前接收群内全员消息";
    const styleShort = getStyleShortLabel(g.summary_style, hasWl);
    const cardStateCls = !g.enabled ? "card-paused" : hasWl ? "card-whitelist" : "";
    const pendingCls = g.pending_messages > 0 ? "metric-num-highlight" : "metric-num-muted";
    const latestBtnHtml = g.latest_summary_id
      ? `<button type="button" class="btn btn-secondary btn-sm" onclick="switchTabAndOpenArchive(${g.latest_summary_id})" title="直达该群最新日报 (${escapeHtml(g.latest_summary_date)})">📄 最新日报</button>`
      : `<button type="button" class="btn btn-ghost btn-sm" disabled title="该群还没有生成过总结归档">📄 暂无日报</button>`;

    return `
    <div class="group-card ${cardStateCls}" data-group-id="${escapeHtml(g.group_id)}" draggable="${isCustomSort ? "true" : "false"}">
      <div class="group-card-head">
        <div class="group-title-wrap">
          ${isCustomSort ? `<span class="drag-handle" title="按住拖动调整群顺序">⋮⋮</span>` : ""}
          <div style="min-width: 0;">
            <div class="group-name">${escapeHtml(g.name)}</div>
            <div class="group-id">群号 <code>${escapeHtml(g.group_id)}</code> · 最近活跃 ${escapeHtml(formatRelativeTime(g.last_message_ts))}</div>
          </div>
        </div>
        <div class="group-head-badges">
          ${styleShort ? `<span class="pill pill-compact ${hasWl ? "pill-violet" : "pill-info"}">🎨 ${escapeHtml(styleShort)}</span>` : ""}
          <span class="pill pill-compact ${g.enabled ? "pill-safe" : "pill-muted"}">${g.enabled ? "● 监听中" : "○ 已暂停"}</span>
        </div>
      </div>

      <div class="group-metrics" title="${escapeHtml(metricTitle)}">
        <div>
          <div class="metric-num ${pendingCls}">${g.pending_messages.toLocaleString()}</div>
          <div class="metric-lbl">待总结新消息</div>
        </div>
        <div>
          <div class="metric-num">${g.today_messages.toLocaleString()}</div>
          <div class="metric-lbl">今日消息</div>
        </div>
        <div>
          <div class="metric-num">${g.total_messages_7d.toLocaleString()}</div>
          <div class="metric-lbl">${hasWl ? `白名单库存` : `${retentionDays}天库存`} / ${g.archive_count}存档</div>
        </div>
      </div>

      <div class="group-actions-primary">
        <select id="range-${escapeHtml(g.group_id)}" onchange="onGroupRangeChange('${gidArg}')">
          <option value="incremental">增量（未读新消息）</option>
          <option value="today">今天全天</option>
          <option value="yesterday">昨天全天</option>
          <option value="this_week">本周汇总（周一至今）</option>
          <option value="last_week">上周周报（上周一~周日）</option>
          <option value="custom">自定义日期范围...</option>
        </select>
        <button type="button" class="btn btn-primary btn-sm" onclick="startSummary('${gidArg}')">⚡ 生成总结</button>
        ${latestBtnHtml}
      </div>

      <div id="custom-range-${escapeHtml(g.group_id)}" class="group-custom-date-row hidden">
        <span>📅 日期：</span>
        <input type="date" id="start-${escapeHtml(g.group_id)}" value="${getDateOffsetStr(-2)}" />
        <span>至</span>
        <input type="date" id="end-${escapeHtml(g.group_id)}" value="${getDateOffsetStr(0)}" />
      </div>

      <div class="group-actions-tools">
        <div class="group-tool-btns">
          <button type="button" class="tool-link-btn" onclick="previewGroupMessages('${gidArg}', '${gnameArg}')">👀 原消息</button>
          <button type="button" class="tool-link-btn ${hasWl ? "tool-wl-active" : ""}" onclick="openMemberPickerForDashboard('${gidArg}', '${gnameArg}')" title="${hasWl ? `已屏蔽非白名单成员，当前仅看 ${allowed.length} 人（点击修改）` : "点击设置只看指定成员，屏蔽其他人"}">👤 ${hasWl ? `仅看 ${allowed.length} 人` : "成员白名单"}</button>
          ${onebotConnected && /^\d+$/.test(g.group_id) ? `<button type="button" class="tool-link-btn" onclick="pullHistory('${gidArg}')">📥 补抓离线</button>` : ""}
        </div>
        <span class="group-last-sum" title="上次总结时间">上次总结: ${escapeHtml(formatShortTime(g.last_summary_ts))}</span>
      </div>
    </div>
  `;
  }).join("");

  if (isCustomSort) {
    bindGroupCardDragEvents();
  }
}

function bindGroupCardDragEvents() {
  const container = document.getElementById("group-cards");
  const cards = container.querySelectorAll(".group-card[draggable='true']");

  cards.forEach((card) => {
    card.addEventListener("dragstart", (e) => {
      if (e.target && e.target.closest && e.target.closest("button, select, input, a")) {
        e.preventDefault();
        return;
      }
      draggedGroupId = card.dataset.groupId;
      card.classList.add("is-dragging");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", draggedGroupId);
    });

    card.addEventListener("dragover", (e) => {
      if (!draggedGroupId || card.dataset.groupId === draggedGroupId) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      card.classList.add("drag-over");
    });

    card.addEventListener("dragleave", () => {
      card.classList.remove("drag-over");
    });

    card.addEventListener("drop", async (e) => {
      e.preventDefault();
      card.classList.remove("drag-over");
      const targetId = card.dataset.groupId;
      if (!draggedGroupId || !targetId || draggedGroupId === targetId || !currentDashboard) return;

      const list = [...(currentDashboard.groups || [])];
      const fromIdx = list.findIndex((g) => g.group_id === draggedGroupId);
      const toIdx = list.findIndex((g) => g.group_id === targetId);
      if (fromIdx < 0 || toIdx < 0) return;

      const [moved] = list.splice(fromIdx, 1);
      list.splice(toIdx, 0, moved);
      currentDashboard.groups = list;
      renderGroupCards(list, currentDashboard.onebot.connected, currentDashboard.retention_days);
      syncGroupSelectors();

      try {
        await api("/api/groups/reorder", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ group_ids: list.map((g) => g.group_id) }),
        });
        showToast("已保存新的群聊顺序", "success");
      } catch (err) {
        showToast(`保存排序失败: ${err.message}`, "error");
        loadDashboard();
      }
    });

    card.addEventListener("dragend", () => {
      draggedGroupId = null;
      container.querySelectorAll(".group-card").forEach((c) => {
        c.classList.remove("is-dragging", "drag-over");
      });
    });
  });
}

function renderRecentArchives(items) {
  const sec = document.getElementById("recent-archives-section");
  const grid = document.getElementById("recent-archives-grid");
  if (!sec || !grid) return;

  if (!items || !items.length) {
    sec.classList.add("hidden");
    grid.innerHTML = "";
    return;
  }

  sec.classList.remove("hidden");
  grid.innerHTML = items.map((item) => {
    const m = item.range_mode || "incremental";
    const mCls = m === "today" ? "mode-today" : m === "incremental" ? "mode-incremental" : "";
    return `
      <div class="recent-arc-card" onclick="switchTabAndOpenArchive(${item.id})" title="点击阅读完整精读日报">
        <div class="recent-arc-top">
          <div class="recent-arc-group">${escapeHtml(item.group_name)}</div>
          <span class="mode-badge ${mCls}">${escapeHtml(getModeLabel(m))}</span>
        </div>
        <div class="recent-arc-date">📅 ${escapeHtml(item.summary_date)}</div>
        <div class="recent-arc-meta">${item.message_count} 条消息 · ${item.total_tokens.toLocaleString()} Token · ${escapeHtml(formatShortTime(item.created_at))}</div>
      </div>
    `;
  }).join("");
}

document.querySelectorAll("#group-sort-tabs .sort-seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    groupSortMode = btn.dataset.sort || "custom";
    document.querySelectorAll("#group-sort-tabs .sort-seg-btn").forEach((b) => {
      b.classList.toggle("active", b === btn);
    });
    if (currentDashboard) {
      renderGroupCards(
        currentDashboard.groups || [],
        Boolean(currentDashboard.onebot && currentDashboard.onebot.connected),
        currentDashboard.retention_days
      );
    }
  });
});

function onGroupRangeChange(groupId) {
  const sel = document.getElementById(`range-${groupId}`);
  const row = document.getElementById(`custom-range-${groupId}`);
  if (!sel || !row) return;
  row.classList.toggle("hidden", sel.value !== "custom");
}

async function executeSummary(groupId, rangeMode, startDate = null, endDate = null) {
  try {
    const payload = { group_id: groupId, range_mode: rangeMode, async_mode: true };
    if (rangeMode === "custom") {
      payload.start_date = startDate;
      payload.end_date = endDate;
    }
    const res = await api("/api/summarize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showTaskBanner(res.task_id);
  } catch (err) {
    showToast(`触发总结失败: ${err.message}`, "error");
  }
}

function closeOverlapGuard() {
  document.getElementById("modal-overlap-guard").classList.add("hidden");
  pendingSummaryCheck = null;
}

function openArchiveFromGuard(summaryId) {
  closeOverlapGuard();
  switchTabAndOpenArchive(summaryId);
}

async function startSummary(groupId, overrideRange = null, skipCheck = false) {
  const sel = document.getElementById(`range-${groupId}`);
  const rangeMode = overrideRange || (sel ? sel.value : "incremental");
  let startDate = null;
  let endDate = null;
  if (rangeMode === "custom") {
    startDate = document.getElementById(`start-${groupId}`)?.value || "";
    endDate = document.getElementById(`end-${groupId}`)?.value || startDate;
    if (!startDate) {
      showToast("请先选择自定义开始日期", "error");
      return;
    }
  }

  if (skipCheck) {
    await executeSummary(groupId, rangeMode, startDate, endDate);
    return;
  }

  try {
    const chk = await api("/api/summarize/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        group_id: groupId,
        range_mode: rangeMode,
        start_date: startDate,
        end_date: endDate,
      }),
    });

    if (chk.message_count === 0) {
      showToast(`「${chk.group_name}」在【${chk.time_range}】范围内暂无新消息可总结`, "info");
      return;
    }

    if (chk.should_warn) {
      pendingSummaryCheck = { groupId, rangeMode, startDate, endDate };
      document.getElementById("og-reason").textContent = chk.warning_reason;
      const listEl = document.getElementById("og-list");
      listEl.innerHTML = (chk.overlap_items || []).map((o) => `
        <div class="og-item">
          <span>📅 <strong>${escapeHtml(o.summary_date)}</strong> · ${escapeHtml(getModeLabel(o.range_mode))} · ${o.message_count} 条消息</span>
          <span class="og-item-link" onclick="openArchiveFromGuard(${o.id})">直接阅读 →</span>
        </div>
      `).join("");

      const incBtn = document.getElementById("og-btn-incremental");
      const proceedBtn = document.getElementById("og-btn-proceed");
      proceedBtn.textContent = `🔄 仍按原范围总结 (${chk.message_count} 条)`;
      if (chk.pending_messages > 0 && rangeMode !== "incremental") {
        incBtn.classList.remove("hidden");
        incBtn.textContent = `⚡ 改用增量（只总结未读 ${chk.pending_messages} 条）`;
      } else {
        incBtn.classList.add("hidden");
      }
      document.getElementById("modal-overlap-guard").classList.remove("hidden");
      return;
    }

    await executeSummary(groupId, rangeMode, startDate, endDate);
  } catch (err) {
    // 预检接口异常时降级直接触发总结，不阻断核心流程
    await executeSummary(groupId, rangeMode, startDate, endDate);
  }
}

document.getElementById("og-btn-proceed").addEventListener("click", async () => {
  if (!pendingSummaryCheck) return;
  const p = pendingSummaryCheck;
  closeOverlapGuard();
  await executeSummary(p.groupId, p.rangeMode, p.startDate, p.endDate);
});

document.getElementById("og-btn-incremental").addEventListener("click", async () => {
  if (!pendingSummaryCheck) return;
  const p = pendingSummaryCheck;
  closeOverlapGuard();
  await executeSummary(p.groupId, "incremental");
});

function showTaskBanner(taskId) {
  const banner = document.getElementById("task-banner");
  const cancelBtn = document.getElementById("btn-cancel-pull");
  if (cancelBtn) cancelBtn.classList.add("hidden");
  banner.classList.remove("hidden");
  if (activePollTimer) clearInterval(activePollTimer);

  const poll = async () => {
    try {
      const t = await api(`/api/tasks/${taskId}`);
      document.getElementById("task-banner-title").textContent = `正在总结「${t.group_name}」(${t.range_mode})`;
      document.getElementById("task-banner-step").textContent = `${t.current}/${t.total}`;
      document.getElementById("task-banner-msg").textContent = t.message;
      const pct = t.status === "done" ? 100 : Math.min(92, Math.max(15, Math.round((t.current / Math.max(1, t.total)) * 100)));
      document.getElementById("task-progress-fill").style.width = `${pct}%`;

      if (t.status === "done") {
        clearInterval(activePollTimer);
        if (t.result && t.result.empty) {
          showToast(t.result.message, "info");
        } else {
          showToast(`「${t.group_name}」总结完成并已归档！`, "success");
          loadDashboard();
          if (t.result && t.result.summary_id) {
            await switchTabAndOpenArchive(t.result.summary_id);
          }
        }
        setTimeout(() => banner.classList.add("hidden"), 3500);
      } else if (t.status === "failed") {
        clearInterval(activePollTimer);
        showToast(`总结失败: ${t.error || t.message}`, "error");
      }
    } catch (err) {
      clearInterval(activePollTimer);
      showToast(`查询任务进度失败: ${err.message}`, "error");
    }
  };
  poll();
  activePollTimer = setInterval(poll, 1200);
}

async function startPullTask(endpoint, body, { onDone = null, showInModal = false } = {}) {
  try {
    const res = await api(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    if (!res.ok) {
      showToast(res.message || "补抓失败", "error");
      return;
    }
    if (!res.task_id) {
      showToast(res.message || `补抓完成：新增 ${res.inserted || 0} 条`, "success");
      await loadDashboard();
      if (onDone) await onDone(res);
      return;
    }

    activePullTaskId = res.task_id;
    const banner = document.getElementById("task-banner");
    const cancelBtn = document.getElementById("btn-cancel-pull");
    const modalBanner = document.getElementById("modal-pull-banner");
    const modalMsg = document.getElementById("modal-pull-msg");

    banner.classList.remove("hidden");
    if (cancelBtn) cancelBtn.classList.remove("hidden");
    if (showInModal && modalBanner) {
      modalBanner.classList.remove("hidden");
      modalMsg.textContent = "正在启动分页补抓断层消息...";
    }

    if (activePullPollTimer) clearInterval(activePullPollTimer);
    const poll = async () => {
      try {
        const t = await api(`/api/onebot/pull-tasks/${res.task_id}`);
        const modeLabel = t.mode === "gap" ? "断层回填" : t.mode === "all" ? "全部群离线补抓" : "智能分页补抓";
        document.getElementById("task-banner-title").textContent = `📥 正在${modeLabel}「${t.group_name}」`;
        document.getElementById("task-banner-step").textContent = `第 ${t.pages || 0} 页 · 新增 ${t.inserted || 0} 条`;
        document.getElementById("task-banner-msg").textContent = t.message || "";
        const cap = Math.max(1, Number(t.max_count || 5000));
        const pct = t.status === "done" ? 100 : Math.min(94, Math.max(10, Math.round(((t.fetched || 0) / cap) * 100)));
        document.getElementById("task-progress-fill").style.width = `${pct}%`;

        if (showInModal && modalMsg) {
          modalMsg.textContent = `📥 ${t.message || "正在补抓..."}`;
        }

        if (t.status === "done") {
          clearInterval(activePullPollTimer);
          activePullPollTimer = null;
          activePullTaskId = null;
          if (cancelBtn) cancelBtn.classList.add("hidden");
          if (modalBanner) modalBanner.classList.add("hidden");
          showToast(t.message || `补抓完成：新增 ${t.inserted} 条`, "success");
          await loadDashboard();
          if (onDone) await onDone(t);
          setTimeout(() => {
            if (!activePullTaskId) banner.classList.add("hidden");
          }, 4000);
        } else if (t.status === "failed") {
          clearInterval(activePullPollTimer);
          activePullPollTimer = null;
          activePullTaskId = null;
          if (cancelBtn) cancelBtn.classList.add("hidden");
          if (modalBanner) modalBanner.classList.add("hidden");
          showToast(`补抓失败: ${t.error || t.message}`, "error");
        }
      } catch (err) {
        clearInterval(activePullPollTimer);
        activePullPollTimer = null;
        activePullTaskId = null;
        if (cancelBtn) cancelBtn.classList.add("hidden");
        if (modalBanner) modalBanner.classList.add("hidden");
        showToast(`查询补抓进度失败: ${err.message}`, "error");
      }
    };
    poll();
    activePullPollTimer = setInterval(poll, 1000);
  } catch (err) {
    showToast(`触发补抓失败: ${err.message}`, "error");
  }
}

async function cancelActivePullTask() {
  if (!activePullTaskId) return;
  try {
    await api(`/api/onebot/pull-tasks/${activePullTaskId}/cancel`, { method: "POST" });
    showToast("已发送停止指令，当前页完成后将保存全部已抓取消息", "info");
  } catch (err) {
    showToast(`停止失败: ${err.message}`, "error");
  }
}

async function pullHistory(groupId) {
  await startPullTask("/api/onebot/pull-history", {
    group_id: groupId,
    stop_on_overlap: true,
    async_mode: true,
  });
}

async function pullGapFromTimeline(groupId, anchorMessageId, gapStartTs, gapEndTs, sourceContext = "modal") {
  const minutes = Math.max(1, Math.round((gapEndTs - gapStartTs) / 60));
  showToast(`开始回填约 ${minutes} 分钟断层（温和节流分页，最多 5000 条）...`, "info");
  await startPullTask(
    "/api/onebot/pull-history",
    {
      group_id: groupId,
      anchor_message_id: anchorMessageId || null,
      target_start_ts: gapStartTs,
      target_end_ts: gapEndTs,
      stop_on_overlap: false,
      async_mode: true,
    },
    {
      showInModal: sourceContext === "modal",
      onDone: async (task) => {
        if (sourceContext === "modal" && currentModalGroup && currentModalGroup.groupId === groupId) {
          // 若新增了很多消息，自动拉大预览上限以便立刻看到补回的断层
          const limitSel = document.getElementById("modal-msg-limit");
          if ((task.inserted || 0) > 150 && Number(limitSel.value) < 1000) {
            limitSel.value = "1000";
          }
          await previewGroupMessages(
            currentModalGroup.groupId,
            currentModalGroup.groupName,
            document.getElementById("modal-include-all").checked
          );
        } else if (sourceContext === "archive" && currentArchive) {
          await ensureAndRenderSource(true);
        }
      },
    }
  );
}

function isClientNoiseFallback(m) {
  if (typeof m.is_noise === "boolean") return m.is_noise;
  const c = String(m.content || "").trim();
  if (!c) return true;
  if (m.reply_preview || m.extracted_links) return false;
  return /^(?:\s|\[表情\]|\[图片\]|[^\x00-\x7f\u4e00-\u9fff]{0,4}\[[^\]]{1,8}\])+$/.test(c);
}

function buildSenderCounts(items) {
  const map = new Map();
  for (const m of items) {
    const name = String(m.sender_name || "群友");
    map.set(name, (map.get(name) || 0) + 1);
  }
  return Array.from(map.entries())
    .map(([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

function buildChatTimelineHtml(items, { keyword, senderFilter, hideNoise, senderClickFn, sortOrder = "asc", idPrefix = "src", groupId = "", gapContext = "" }) {
  const filtered = (items || []).filter((m) => {
    if (hideNoise && isClientNoiseFallback(m)) return false;
    if (senderFilter && m.sender_name !== senderFilter) return false;
    if (keyword) {
      const hay = `${m.sender_name}\n${m.content}\n${m.reply_preview || ""}`.toLowerCase();
      if (!hay.includes(keyword.toLowerCase())) return false;
    }
    return true;
  });

  if (!filtered.length) {
    return {
      count: 0,
      hours: [],
      html: `<div class="empty-state" style="padding: 44px 16px;">没有匹配当前筛选条件的聊天消息，试试清空搜索词或取消“隐藏噪音”。</div>`,
    };
  }

  const ordered = sortOrder === "desc" ? [...filtered].reverse() : filtered;

  // 统计每小时消息数，并在该小时首次出现时挂载跳转锚点
  const daySet = new Set();
  const hourCounts = new Map();
  const hourKeyOf = (ts) => {
    const p = getDatePartsInTz(ts);
    const day = `${p.year}-${p.month}-${p.day}`;
    daySet.add(day);
    return { key: `${day}_${p.hour}`, day, md: `${p.month}-${p.day}`, hour: p.hour };
  };
  for (const m of ordered) {
    const info = hourKeyOf(m.timestamp);
    if (!hourCounts.has(info.key)) {
      hourCounts.set(info.key, { ...info, count: 0 });
    }
    hourCounts.get(info.key).count += 1;
  }
  const multiDay = daySet.size > 1;
  const hours = Array.from(hourCounts.values()).map((h) => ({
    anchorId: `${idPrefix}-hour-${h.key}`,
    label: multiDay ? `${h.md} ${h.hour}时 (${h.count})` : `${h.hour}时 (${h.count})`,
  }));

  const blocks = [];
  let prevTs = 0;
  let prevMsg = null;
  let currentGroup = null;
  const canFillGap = Boolean(
    groupId && /^\d+$/.test(String(groupId)) && currentDashboard && currentDashboard.onebot && currentDashboard.onebot.connected
  );

  for (const m of ordered) {
    const gap = prevTs ? Math.abs(m.timestamp - prevTs) : 999999;
    if (gap >= 600) {
      if (currentGroup) {
        blocks.push({ kind: "group", data: currentGroup });
        currentGroup = null;
      }
      const label = prevTs
        ? `${formatTime(m.timestamp)} · 间隔 ${Math.round(gap / 60)} 分钟`
        : `${formatTime(m.timestamp)} · ${sortOrder === "desc" ? "最新消息" : "讨论开始"}`;
      let gapFill = null;
      if (canFillGap && prevMsg && gap >= 1800) {
        const gapStartTs = Math.min(prevMsg.timestamp, m.timestamp);
        const gapEndTs = Math.max(prevMsg.timestamp, m.timestamp);
        const anchorMsgId = m.timestamp >= prevMsg.timestamp ? (m.message_id || "") : (prevMsg.message_id || "");
        gapFill = { groupId: String(groupId), anchorMsgId: String(anchorMsgId), gapStartTs, gapEndTs, gapContext };
      }
      blocks.push({ kind: "divider", label, gapFill });
    }

    const canMerge =
      currentGroup &&
      currentGroup.sender_name === m.sender_name &&
      Math.abs(m.timestamp - currentGroup.last_ts) <= 180 &&
      currentGroup.messages.length < 8;

    if (canMerge) {
      currentGroup.messages.push(m);
      currentGroup.last_ts = m.timestamp;
    } else {
      if (currentGroup) blocks.push({ kind: "group", data: currentGroup });
      currentGroup = {
        sender_id: String(m.sender_id || "").trim(),
        sender_name: m.sender_name,
        first_ts: m.timestamp,
        last_ts: m.timestamp,
        messages: [m],
      };
    }
    prevTs = m.timestamp;
    prevMsg = m;
  }
  if (currentGroup) blocks.push({ kind: "group", data: currentGroup });

  const placedHourAnchors = new Set();

  const html = blocks.map((blk) => {
    if (blk.kind === "divider") {
      let gapBtnHtml = "";
      if (blk.gapFill) {
        const gf = blk.gapFill;
        gapBtnHtml = `<button type="button" class="gap-fill-btn" onclick="pullGapFromTimeline('${escapeJsArg(gf.groupId)}', '${escapeJsArg(gf.anchorMsgId)}', ${gf.gapStartTs}, ${gf.gapEndTs}, '${escapeJsArg(gf.gapContext)}')" title="从该断层处向前分页补抓离线期间漏掉的消息（最多 5000 条）">📥 补抓此断层</button>`;
      }
      return `<div class="chat-time-divider"><span class="chat-time-pill">${escapeHtml(blk.label)}</span>${gapBtnHtml}</div>`;
    }
    const g = blk.data;
    const pal = getAvatarStyle(g.sender_name);
    const initial = Array.from(String(g.sender_name || "群"))[0];
    const hasRealQQ = /^\d{5,13}$/.test(g.sender_id || "");
    const avatarImgHtml = hasRealQQ
      ? `<img class="chat-avatar-img" src="/api/avatar/${g.sender_id}" loading="lazy" alt="" onerror="this.remove()" />`
      : "";

    const bubblesHtml = g.messages.map((m) => {
      const typeCls = m.msg_type === "card" ? "type-card" : m.msg_type === "file" ? "type-file" : "";
      const noiseCls = isClientNoiseFallback(m) ? "is-noise" : "";
      const replyHtml = m.reply_preview
        ? `<div class="chat-reply-box">↪ 回复 ${escapeHtml(m.reply_preview)}</div>`
        : "";
      const floorNum = m.floor != null ? m.floor : "";
      const floorText = floorNum ? `#${floorNum} · ${formatClock(m.timestamp)}` : formatClock(m.timestamp);
      const hKey = hourKeyOf(m.timestamp).key;
      let anchorAttr = "";
      if (!placedHourAnchors.has(hKey)) {
        placedHourAnchors.add(hKey);
        anchorAttr = ` id="${idPrefix}-hour-${hKey}"`;
      }
      return `<div${anchorAttr} data-floor="${floorNum}" class="chat-bubble ${typeCls} ${noiseCls}">${replyHtml}<div class="chat-bubble-row"><div class="chat-bubble-text">${formatSourceText(m.content, keyword)}</div><span class="chat-floor-tag">${floorText}</span></div></div>`;
    }).join("");

    const escapedArg = escapeHtml(g.sender_name).replace(/'/g, "\\'");
    return `
      <div class="chat-group">
        <div class="chat-avatar" style="background:${pal.bg}; color:${pal.fg};">${escapeHtml(initial)}${avatarImgHtml}</div>
        <div class="chat-group-body">
          <div class="chat-group-header">
            <span class="chat-sender-name" onclick="${senderClickFn}('${escapedArg}')" title="点击只看 TA 的发言">${escapeHtml(g.sender_name)}</span>
            <span class="chat-time">${formatClock(g.first_ts)}</span>
          </div>
          ${bubblesHtml}
        </div>
      </div>
    `;
  }).join("");

  return { count: filtered.length, hours, html };
}

function renderHourBar(barEl, hours, containerEl) {
  if (!hours || hours.length < 2) {
    barEl.classList.add("hidden");
    barEl.innerHTML = "";
    return;
  }
  barEl.classList.remove("hidden");
  barEl.innerHTML = `<span class="hour-jump-label">🕒 按时段直达：</span>` + hours.map(
    (h) => `<button type="button" class="hour-chip" data-anchor="${h.anchorId}">${escapeHtml(h.label)}</button>`
  ).join("");
  barEl.querySelectorAll(".hour-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.dataset.anchor);
      if (target) scrollAndFlashElement(target, containerEl);
    });
  });
}

function scrollAndFlashElement(el, scrollContainer = null) {
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("flash-highlight");
  void el.offsetWidth; // 强制重排以重新触发动画
  el.classList.add("flash-highlight");
}

function jumpToFloorInContainer(containerEl, floorInputEl) {
  const num = Number(floorInputEl.value);
  if (!num || num < 1) {
    showToast("请输入要跳转的楼层号（如 120）", "info");
    return;
  }
  const target = containerEl.querySelector(`.chat-bubble[data-floor="${num}"]`);
  if (!target) {
    showToast(`未找到 #${num} 楼（可能被“隐藏噪音”或搜索条件过滤了）`, "info");
    return;
  }
  scrollAndFlashElement(target, containerEl);
}

async function previewGroupMessages(groupId, groupName, includeAll = false) {
  const limit = Number(document.getElementById("modal-msg-limit").value) || 200;
  try {
    const res = await api(`/api/groups/${encodeURIComponent(groupId)}/messages?limit=${limit}&include_all=${includeAll ? "true" : "false"}`);
    const items = (res.items || []).map((m, idx) => ({ ...m, floor: m.floor || idx + 1 }));
    const wlActive = Boolean(res.sender_whitelist_active);
    const allowedSenders = res.allowed_senders || [];
    currentModalGroup = {
      groupId,
      groupName,
      items,
      senderWhitelistActive: wlActive,
      allowedSenders,
      includeAll: Boolean(res.include_all),
    };

    const suffix = wlActive && !includeAll ? `（仅白名单 ${allowedSenders.length} 人）` : "";
    document.getElementById("modal-messages-title").textContent = `${groupName} · 最近 ${items.length} 条原消息${suffix}`;
    document.getElementById("modal-search-input").value = "";
    document.getElementById("modal-jump-floor").value = "";

    const wlBadge = document.getElementById("modal-wl-badge");
    const incWrap = document.getElementById("modal-include-all-wrap");
    const incCb = document.getElementById("modal-include-all");
    if (wlActive) {
      wlBadge.textContent = includeAll ? `已临时展开全员` : `🛡️ 仅看白名单 ${allowedSenders.length} 人 · 含引用摘要`;
      wlBadge.classList.remove("hidden");
      incWrap.classList.remove("hidden");
      incCb.checked = includeAll;
    } else {
      wlBadge.classList.add("hidden");
      incWrap.classList.add("hidden");
      incCb.checked = false;
    }

    const senders = buildSenderCounts(items);
    const sel = document.getElementById("modal-sender-filter");
    sel.innerHTML = `<option value="">全部群友 (${items.length} 条)</option>` + senders.map(
      (s) => `<option value="${escapeHtml(s.name)}">${escapeHtml(s.name)} (${s.count} 条)</option>`
    ).join("");

    renderModalTimeline();
    const modal = document.getElementById("modal-messages");
    modal.classList.remove("hidden");
    const body = document.getElementById("modal-messages-body");
    body.scrollTop = modalSortOrder === "desc" ? 0 : body.scrollHeight;
  } catch (err) {
    showToast(`读取消息失败: ${err.message}`, "error");
  }
}

function renderModalTimeline() {
  if (!currentModalGroup) return;
  const body = document.getElementById("modal-messages-body");
  const statEl = document.getElementById("modal-match-stat");
  const hourBar = document.getElementById("modal-hour-bar");
  const items = currentModalGroup.items;

  if (!items.length) {
    statEl.textContent = "0 条";
    hourBar.classList.add("hidden");
    body.innerHTML = `<div class="empty-state" style="padding: 40px 0;">暂无消息记录</div>`;
    return;
  }

  const kw = document.getElementById("modal-search-input").value.trim();
  const senderFilter = document.getElementById("modal-sender-filter").value;
  const hideNoise = document.getElementById("modal-hide-noise").checked;

  const rendered = buildChatTimelineHtml(items, {
    keyword: kw,
    senderFilter,
    hideNoise,
    senderClickFn: "filterModalBySender",
    sortOrder: modalSortOrder,
    idPrefix: "mdl",
    groupId: currentModalGroup.groupId,
    gapContext: "modal",
  });
  statEl.textContent = `显示 ${rendered.count} / ${items.length} 条`;
  body.innerHTML = rendered.html;
  renderHourBar(hourBar, rendered.hours, body);
}

function filterModalBySender(senderName) {
  const sel = document.getElementById("modal-sender-filter");
  sel.value = sel.value === senderName ? "" : senderName;
  renderModalTimeline();
}

function closeMessagesModal() {
  document.getElementById("modal-messages").classList.add("hidden");
}

document.getElementById("modal-search-input").addEventListener("input", renderModalTimeline);
document.getElementById("modal-sender-filter").addEventListener("change", renderModalTimeline);
document.getElementById("modal-hide-noise").addEventListener("change", renderModalTimeline);
document.getElementById("modal-sort-btn").addEventListener("click", () => {
  modalSortOrder = modalSortOrder === "asc" ? "desc" : "asc";
  document.getElementById("modal-sort-btn").textContent = modalSortOrder === "desc" ? "⇅ 最新在前" : "⇅ 最早在前";
  renderModalTimeline();
  document.getElementById("modal-messages-body").scrollTop = 0;
});
document.getElementById("modal-jump-btn").addEventListener("click", () => {
  jumpToFloorInContainer(document.getElementById("modal-messages-body"), document.getElementById("modal-jump-floor"));
});
document.getElementById("modal-jump-floor").addEventListener("keydown", (e) => {
  if (e.key === "Enter") jumpToFloorInContainer(document.getElementById("modal-messages-body"), e.target);
});
document.getElementById("modal-scroll-top").addEventListener("click", () => {
  document.getElementById("modal-messages-body").scrollTo({ top: 0, behavior: "smooth" });
});
document.getElementById("modal-scroll-bottom").addEventListener("click", () => {
  const el = document.getElementById("modal-messages-body");
  el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
});
document.getElementById("modal-msg-limit").addEventListener("change", () => {
  if (currentModalGroup) {
    previewGroupMessages(
      currentModalGroup.groupId,
      currentModalGroup.groupName,
      document.getElementById("modal-include-all").checked
    );
  }
});
document.getElementById("modal-include-all").addEventListener("change", (e) => {
  if (currentModalGroup) {
    previewGroupMessages(currentModalGroup.groupId, currentModalGroup.groupName, e.target.checked);
  }
});

document.getElementById("btn-cleanup-now").addEventListener("click", async () => {
  try {
    const res = await api("/api/maintenance/cleanup", { method: "POST" });
    showToast(`清理完成：删除超过 ${res.retention_days} 天的原始消息 ${res.deleted_messages} 条`, "success");
    loadDashboard();
  } catch (err) {
    showToast(`清理失败: ${err.message}`, "error");
  }
});

document.getElementById("btn-refresh-dashboard").addEventListener("click", loadDashboard);
document.getElementById("btn-pull-all").addEventListener("click", () => {
  startPullTask("/api/onebot/pull-all", {});
});

document.getElementById("btn-backup-mark-done").addEventListener("click", async () => {
  try {
    const alsoClean = confirm("是否顺手清理超过保留期的旧原始聊天记录以释放本地空间？\n（点击「确定」= 标记已备份并清理过期记录；点击「取消」= 仅标记已备份并重置 15 天倒计时）");
    const res = await api("/api/backup/mark-done", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cleanup_after: alsoClean }),
    });
    const extra = alsoClean ? `，同时清理了 ${res.deleted_messages} 条过期消息` : "";
    showToast(`已记录上传网盘，${res.backup.reminder_days} 天后再提醒你${extra}！`, "success");
    loadDashboard();
  } catch (err) {
    showToast(`更新备份状态失败: ${err.message}`, "error");
  }
});

document.getElementById("btn-backup-snooze").addEventListener("click", async () => {
  try {
    await api("/api/backup/snooze", { method: "POST" });
    document.getElementById("backup-banner").classList.add("hidden");
    showToast("好的，明天再提醒你打包上传网盘", "info");
  } catch (err) {
    showToast(`操作失败: ${err.message}`, "error");
  }
});

// ---------- 2. 归档阅读 ----------

function syncGroupSelectors() {
  const groups = (currentDashboard && currentDashboard.groups) || [];
  const archSel = document.getElementById("archive-filter-group");
  const qaSel = document.getElementById("qa-group-select");
  const curArch = archSel.value;
  const curQa = qaSel.value;

  archSel.innerHTML = `<option value="">全部群聊</option>` + groups.map(
    (g) => `<option value="${escapeHtml(g.group_id)}">${escapeHtml(g.name)}</option>`
  ).join("");
  if (curArch) archSel.value = curArch;

  qaSel.innerHTML = groups.length
    ? groups.map((g) => `<option value="${escapeHtml(g.group_id)}">${escapeHtml(g.name)}</option>`).join("")
    : `<option value="">请先添加白名单群聊</option>`;
  if (curQa) qaSel.value = curQa;
}

const MODE_LABELS = {
  today: "今天全天",
  incremental: "增量",
  yesterday: "昨天全天",
  this_week: "本周汇总",
  last_week: "上周周报",
  "3days": "近3天",
  "7days": "近7天",
  custom: "自定义",
};

function getModeLabel(mode) {
  return MODE_LABELS[mode] || mode || "增量";
}

async function loadArchives(selectId = null) {
  try {
    const gid = document.getElementById("archive-filter-group").value;
    const rmode = document.getElementById("archive-filter-mode").value;
    const kw = document.getElementById("archive-filter-keyword").value.trim();
    const qs = new URLSearchParams();
    if (gid) qs.set("group_id", gid);
    if (rmode) qs.set("range_mode", rmode);
    if (kw) qs.set("keyword", kw);
    const data = await api(`/api/archives?${qs.toString()}`);

    const listEl = document.getElementById("archive-list");
    const countEl = document.getElementById("archive-count-badge");
    if (countEl) countEl.textContent = `共 ${data.items.length} 份归档`;
    if (!data.items.length) {
      listEl.innerHTML = `<div class="muted small" style="padding:12px; grid-column: 1 / -1; text-align:center;">暂无符合条件的归档日报</div>`;
      return;
    }

    listEl.innerHTML = data.items.map((item) => {
      const m = item.range_mode || "incremental";
      const mCls = m === "today" ? "mode-today" : m === "incremental" ? "mode-incremental" : "";
      return `
        <div class="archive-item ${currentArchive && currentArchive.id === item.id ? "active" : ""}" onclick="openArchive(${item.id})">
          <div class="archive-item-head">
            <div class="archive-item-title">${escapeHtml(item.group_name)} · ${escapeHtml(item.summary_date)}</div>
            <span class="mode-badge ${mCls}">${escapeHtml(getModeLabel(m))}</span>
          </div>
          <div class="archive-item-meta">${item.message_count} 条消息 · ${item.total_tokens} Token · ${formatTime(item.created_at)}</div>
        </div>
      `;
    }).join("");

    if (selectId) {
      await openArchive(selectId);
    } else if ((!currentArchive || !data.items.some((x) => x.id === currentArchive.id)) && data.items.length) {
      await openArchive(data.items[0].id);
    }
  } catch (err) {
    showToast(`加载归档列表失败: ${err.message}`, "error");
  }
}

async function switchTabAndOpenArchive(summaryId) {
  switchTab("archives");
  await loadArchives(summaryId);
}

async function openArchive(id) {
  try {
    const rec = await api(`/api/archives/${id}`);
    currentArchive = rec;
    currentArchiveSource = null;
    document.getElementById("archive-empty-hint").classList.add("hidden");
    document.getElementById("archive-viewer").classList.remove("hidden");
    document.getElementById("reader-title").textContent = `${rec.group_name} · ${rec.summary_date}`;
    document.getElementById("reader-meta").innerHTML = `
      <span class="meta-chip">🏷️ ${escapeHtml(getModeLabel(rec.range_mode || "incremental"))}</span>
      <span class="meta-chip">🕒 ${formatTime(rec.start_ts)} ~ ${formatTime(rec.end_ts)}</span>
      <span class="meta-chip clickable" onclick="switchReaderMode('source')" title="点击阅读这 ${rec.message_count} 条聊天原文">💬 原始 ${rec.message_count} 条（清洗后 ${rec.cleaned_count} 行）→ 看原文</span>
      <span class="meta-chip">🤖 ${escapeHtml(rec.model)}</span>
      <span class="meta-chip">⚡ ${rec.total_tokens.toLocaleString()} Token</span>
    `;
    document.getElementById("mode-tab-source").textContent = `💬 聊天原文 (${rec.message_count}条)`;

    const rendered = renderDigestCards(rec.content);
    document.getElementById("reader-content").innerHTML = rendered.html;

    const tocEl = document.getElementById("reader-toc");
    if (rendered.toc.length >= 2) {
      tocEl.classList.remove("hidden");
      tocEl.innerHTML = rendered.toc.map((item) =>
        `<a class="toc-pill" href="#${item.id}" onclick="event.preventDefault(); document.getElementById('${item.id}')?.scrollIntoView({behavior:'smooth', block:'start'});">${escapeHtml(item.label)}</a>`
      ).join("");
    } else {
      tocEl.classList.add("hidden");
      tocEl.innerHTML = "";
    }

    document.getElementById("btn-download-md").href = `/api/archives/${rec.id}/download`;
    await switchReaderMode("summary");

    document.querySelectorAll(".archive-item").forEach((el) => {
      el.classList.toggle("active", el.getAttribute("onclick") === `openArchive(${id})`);
    });
  } catch (err) {
    showToast(`打开归档失败: ${err.message}`, "error");
  }
}

// ---------- 总结 / 聊天原文 视图切换与时间轴渲染 ----------

const AVATAR_PALETTE = [
  { bg: "#dbeafe", fg: "#1d4ed8" },
  { bg: "#dcfce7", fg: "#15803d" },
  { bg: "#fef3c7", fg: "#b45309" },
  { bg: "#f3e8ff", fg: "#7e22ce" },
  { bg: "#ffe4e6", fg: "#be123c" },
  { bg: "#e0f2fe", fg: "#0369a1" },
  { bg: "#ffedd5", fg: "#c2410c" },
  { bg: "#e0e7ff", fg: "#4338ca" },
  { bg: "#ccfbf1", fg: "#0f766e" },
  { bg: "#fae8ff", fg: "#a21caf" },
];

function getAvatarStyle(name) {
  let h = 0;
  const s = String(name || "群");
  for (let i = 0; i < s.length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
  return AVATAR_PALETTE[Math.abs(h) % AVATAR_PALETTE.length];
}

function formatClock(ts) {
  if (!ts) return "";
  const p = getDatePartsInTz(ts);
  return `${p.hour}:${p.minute}:${p.second}`;
}

function formatSourceText(text, keyword) {
  let s = escapeHtml(text);
  s = s.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener">$1</a>');
  // 美化 QQ 小黄脸标签，如 🐶[狗头] -> 🐶<span class="qq-face-tag">[狗头]</span>
  s = s.replace(/(\[[^\]<>]{1,8}\])/g, '<span class="qq-face-tag">$1</span>');
  if (keyword) {
    const escapedKw = keyword.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp(`(${escapedKw})`, "gi");
    // 仅高亮标签外的文本片段，避免破坏 HTML 标签属性
    s = s.split(/(<[^>]+>)/g).map((part) => (part.startsWith("<") ? part : part.replace(re, "<mark>$1</mark>"))).join("");
  }
  return s;
}

async function switchReaderMode(mode) {
  readerViewMode = mode;
  const isSource = mode === "source";

  document.getElementById("mode-tab-summary").classList.toggle("active", !isSource);
  document.getElementById("mode-tab-source").classList.toggle("active", isSource);
  document.getElementById("btn-toggle-source").textContent = isSource ? "📰 返回总结" : "💬 阅读原文";

  document.getElementById("reader-content").classList.toggle("hidden", isSource);
  document.getElementById("reader-source-pane").classList.toggle("hidden", !isSource);

  const tocEl = document.getElementById("reader-toc");
  if (isSource) {
    tocEl.classList.add("hidden");
    await ensureAndRenderSource();
  } else if (tocEl.innerHTML.trim()) {
    tocEl.classList.remove("hidden");
  }
}

async function ensureAndRenderSource(forceReload = false) {
  if (!currentArchive) return;
  const timeline = document.getElementById("source-timeline");
  const incCb = document.getElementById("source-include-all");
  const includeAll = forceReload ? incCb.checked : false;

  if (forceReload || !currentArchiveSource || currentArchiveSource.summary_id !== currentArchive.id) {
    if (!forceReload) incCb.checked = false;
    timeline.innerHTML = `<div class="empty-state" style="padding: 40px 0;">⏳ 正在加载原始聊天记录...</div>`;
    try {
      const data = await api(`/api/archives/${currentArchive.id}/messages?include_all=${includeAll ? "true" : "false"}`);
      currentArchiveSource = data;

      const wlBadge = document.getElementById("source-wl-badge");
      const incWrap = document.getElementById("source-include-all-wrap");
      if (data.sender_whitelist_active) {
        wlBadge.textContent = data.include_all
          ? `已临时展开全员`
          : `🛡️ 仅看白名单 ${(data.allowed_senders || []).length} 人 · 含引用摘要`;
        wlBadge.classList.remove("hidden");
        incWrap.classList.remove("hidden");
        incCb.checked = Boolean(data.include_all);
      } else {
        wlBadge.classList.add("hidden");
        incWrap.classList.add("hidden");
        incCb.checked = false;
      }

      // 填充按群友筛选下拉框
      const sel = document.getElementById("source-sender-filter");
      sel.innerHTML = `<option value="">全部群友 (${data.actual_count} 条)</option>` + (data.senders || []).map(
        (s) => `<option value="${escapeHtml(s.name)}">${escapeHtml(s.name)} (${s.count} 条)</option>`
      ).join("");
      document.getElementById("source-search-input").value = "";
    } catch (err) {
      timeline.innerHTML = `<div class="empty-state" style="padding: 40px 0;">❌ 加载原文失败：${escapeHtml(err.message)}</div>`;
      return;
    }
  }
  renderSourceTimeline();
}

function renderSourceTimeline() {
  const data = currentArchiveSource;
  const timeline = document.getElementById("source-timeline");
  const statEl = document.getElementById("source-match-stat");
  if (!data) return;

  if (data.expired) {
    statEl.textContent = "已过期清理";
    timeline.innerHTML = `
      <div class="empty-state" style="padding: 50px 20px;">
        <div class="empty-icon">🧹</div>
        <div style="font-weight: 600; margin-bottom: 6px;">原始聊天记录已超过 ${data.retention_days} 天自动清理期</div>
        <div class="muted small">当初汇总时的 ${data.expected_count} 条原始消息已按隐私/省空间策略删除，当前永久保留的是上方的 Markdown 精读总结。</div>
      </div>
    `;
    return;
  }

  const kw = document.getElementById("source-search-input").value.trim();
  const senderFilter = document.getElementById("source-sender-filter").value;
  const hideNoise = document.getElementById("source-hide-noise").checked;
  const hourBar = document.getElementById("source-hour-bar");

  const rendered = buildChatTimelineHtml(data.items || [], {
    keyword: kw,
    senderFilter,
    hideNoise,
    senderClickFn: "filterBySender",
    sortOrder: sourceSortOrder,
    idPrefix: "src",
    groupId: data.group_id || "",
    gapContext: "archive",
  });
  statEl.textContent = `显示 ${rendered.count} / ${data.actual_count} 条`;
  timeline.innerHTML = rendered.html;
  renderHourBar(hourBar, rendered.hours, timeline);
}

function filterBySender(senderName) {
  const sel = document.getElementById("source-sender-filter");
  sel.value = sel.value === senderName ? "" : senderName;
  renderSourceTimeline();
}

document.getElementById("btn-toggle-source").addEventListener("click", () => {
  switchReaderMode(readerViewMode === "source" ? "summary" : "source");
});
document.getElementById("mode-tab-summary").addEventListener("click", () => switchReaderMode("summary"));
document.getElementById("mode-tab-source").addEventListener("click", () => switchReaderMode("source"));
document.getElementById("source-search-input").addEventListener("input", renderSourceTimeline);
document.getElementById("source-sender-filter").addEventListener("change", renderSourceTimeline);
document.getElementById("source-hide-noise").addEventListener("change", renderSourceTimeline);
document.getElementById("source-include-all").addEventListener("change", () => ensureAndRenderSource(true));
document.getElementById("source-sort-btn").addEventListener("click", () => {
  sourceSortOrder = sourceSortOrder === "asc" ? "desc" : "asc";
  document.getElementById("source-sort-btn").textContent = sourceSortOrder === "desc" ? "⇅ 最新在前" : "⇅ 最早在前";
  renderSourceTimeline();
});
document.getElementById("source-jump-btn").addEventListener("click", () => {
  jumpToFloorInContainer(document.getElementById("source-timeline"), document.getElementById("source-jump-floor"));
});
document.getElementById("source-jump-floor").addEventListener("keydown", (e) => {
  if (e.key === "Enter") jumpToFloorInContainer(document.getElementById("source-timeline"), e.target);
});

// 页面右下角悬浮直达顶部 / 底部
document.getElementById("btn-float-top").addEventListener("click", () => {
  window.scrollTo({ top: 0, behavior: "smooth" });
});
document.getElementById("btn-float-bottom").addEventListener("click", () => {
  window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" });
});

document.getElementById("btn-toggle-zen").addEventListener("click", () => {
  const active = document.body.classList.toggle("zen-mode");
  document.getElementById("btn-toggle-zen").textContent = active ? "↩️ 退出沉浸阅读" : "🖥️ 沉浸宽屏阅读";
});

document.getElementById("btn-toggle-archive-strip").addEventListener("click", () => {
  const listEl = document.getElementById("archive-list");
  const collapsed = listEl.classList.toggle("hidden");
  document.getElementById("btn-toggle-archive-strip").textContent = collapsed ? "展开列表 ▼" : "收起列表 ▲";
});

document.getElementById("btn-font-toggle").addEventListener("click", () => {
  const art = document.getElementById("reader-content");
  const pane = document.getElementById("reader-source-pane");
  const large = art.classList.toggle("font-lg");
  pane.classList.toggle("digest-article-lg", large);
  document.getElementById("btn-font-toggle").textContent = large ? "Aa 标准字号" : "Aa 放大字号";
});

document.getElementById("btn-reset-prompt").addEventListener("click", async () => {
  try {
    const res = await api("/api/config/default-prompt");
    document.getElementById("cfg-summary-prompt").value = res.summary_prompt;
    if (currentConfig && res.map_prompt) {
      currentConfig.map_prompt = res.map_prompt;
    }
    showToast("已填入最新推荐内参模板（含分段提炼 Prompt），记得点击右上角「保存全部设置」生效！", "success");
  } catch (err) {
    showToast(`获取默认模板失败: ${err.message}`, "error");
  }
});

document.getElementById("btn-search-archives").addEventListener("click", () => loadArchives());
document.getElementById("archive-filter-group").addEventListener("change", () => loadArchives());
document.getElementById("archive-filter-mode").addEventListener("change", () => loadArchives());
document.getElementById("btn-copy-md").addEventListener("click", () => {
  if (currentArchive) copyText(currentArchive.content);
});
document.getElementById("btn-delete-archive").addEventListener("click", async () => {
  if (!currentArchive) return;
  if (!confirm(`确定删除「${currentArchive.group_name} · ${currentArchive.summary_date}」这份归档吗？`)) return;
  try {
    await api(`/api/archives/${currentArchive.id}`, { method: "DELETE" });
    currentArchive = null;
    document.getElementById("archive-viewer").classList.add("hidden");
    document.getElementById("archive-empty-hint").classList.remove("hidden");
    showToast("归档已删除", "success");
    loadArchives();
  } catch (err) {
    showToast(`删除失败: ${err.message}`, "error");
  }
});

// ---------- 3. 7天问答 ----------

document.getElementById("btn-ask-qa").addEventListener("click", async () => {
  const gid = document.getElementById("qa-group-select").value;
  const q = document.getElementById("qa-question-input").value.trim();
  if (!gid) return showToast("请先选择一个群聊", "error");
  if (!q) return showToast("请输入你的问题", "error");

  const btn = document.getElementById("btn-ask-qa");
  btn.disabled = true;
  btn.textContent = "⏳ 正在检索并思考...";
  try {
    const res = await api("/api/qa", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ group_id: gid, question: q }),
    });
    document.getElementById("qa-result-card").classList.remove("hidden");
    document.getElementById("qa-meta").textContent =
      `检索相关消息 ${res.matched_count} 条 | 模型: ${res.model} | 消耗: ${res.total_tokens} Token`;
    document.getElementById("qa-answer").innerHTML = renderMarkdown(res.answer);
  } catch (err) {
    showToast(`问答失败: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "🚀 检索并回答";
  }
});

// ---------- 4. 零风控手动导入 ----------

document.getElementById("imp-date").value = getDateOffsetStr(0);

async function doManualImport(autoSummarize) {
  const gid = document.getElementById("imp-group-id").value.trim() || "manual_group";
  const gname = document.getElementById("imp-group-name").value.trim() || `手动导入群_${gid}`;
  const defaultDate = document.getElementById("imp-date").value;
  const fileInput = document.getElementById("imp-file");
  const rawText = document.getElementById("imp-text").value.trim();

  try {
    let res;
    if (fileInput.files && fileInput.files.length > 0) {
      const fd = new FormData();
      fd.append("group_id", gid);
      fd.append("group_name", gname);
      if (defaultDate) fd.append("default_date", defaultDate);
      fd.append("file", fileInput.files[0]);
      res = await api("/api/import/file", { method: "POST", body: fd });
    } else if (rawText) {
      res = await api("/api/import/text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ group_id: gid, group_name: gname, raw_text: rawText, default_date: defaultDate }),
      });
    } else {
      return showToast("请选择 .txt 文件或粘贴聊天记录内容", "error");
    }

    showToast(`导入成功：解析 ${res.parsed_count} 条，新增入库 ${res.inserted_count} 条（跳过重复 ${res.skipped_duplicate} 条）`, "success");
    await loadDashboard();
    if (autoSummarize) {
      switchTab("dashboard");
      await startSummary(res.group_id, "7days");
    }
  } catch (err) {
    showToast(`导入失败: ${err.message}`, "error");
  }
}

document.getElementById("btn-import-only").addEventListener("click", () => doManualImport(false));
document.getElementById("btn-import-and-summarize").addEventListener("click", () => doManualImport(true));

// ---------- 5. 系统设置 ----------

async function loadSettings() {
  try {
    const cfg = await api("/api/config");
    currentConfig = cfg;
    updateSideTimezoneBadge(cfg.timezone || "Asia/Shanghai");
    const tzSel = document.getElementById("cfg-timezone");
    if (tzSel) tzSel.value = cfg.timezone || "Asia/Shanghai";

    document.getElementById("cfg-llm-base-url").value = cfg.llm.base_url;
    document.getElementById("cfg-llm-api-key").value = cfg.llm.api_key;
    document.getElementById("cfg-llm-model").value = cfg.llm.model;
    document.getElementById("cfg-llm-map-model").value = cfg.llm.map_model || "";
    document.getElementById("cfg-llm-chunk-chars").value = cfg.llm.chunk_max_chars;
    document.getElementById("cfg-llm-silence").value = cfg.llm.silence_split_minutes;
    document.getElementById("cfg-llm-temp").value = cfg.llm.temperature;
    document.getElementById("cfg-llm-timeout").value = cfg.llm.timeout_seconds ?? 300;
    document.getElementById("cfg-llm-retries").value = cfg.llm.max_retries;

    document.getElementById("cfg-ob-readonly").checked = cfg.onebot.safe_readonly_mode;
    document.getElementById("cfg-ob-mode").value = cfg.onebot.mode;
    document.getElementById("cfg-ob-forward-url").value = cfg.onebot.forward_ws_url;
    document.getElementById("cfg-ob-token").value = cfg.onebot.access_token;
    document.getElementById("cfg-ob-admins").value = (cfg.onebot.admin_qqs || []).join(",");
    document.getElementById("cfg-ob-pull-count").value = cfg.onebot.pull_history_count;
    document.getElementById("cfg-ob-pull-max").value = cfg.onebot.pull_max_count ?? 5000;
    document.getElementById("cfg-ob-pull-delay").value = cfg.onebot.pull_page_delay_sec ?? 1.2;
    document.getElementById("cfg-ob-auto-pull").checked = cfg.onebot.auto_pull_history_on_connect;

    document.getElementById("cfg-sched-retention").value = cfg.schedule.retention_days;
    document.getElementById("cfg-sched-backup-days").value = cfg.schedule.backup_reminder_days ?? 15;
    document.getElementById("cfg-sched-backup-enabled").checked = cfg.schedule.backup_reminder_enabled ?? true;
    document.getElementById("cfg-sched-cleanup-hour").value = cfg.schedule.cleanup_hour;
    document.getElementById("cfg-sched-auto-sum").checked = cfg.schedule.auto_summary_enabled;
    document.getElementById("cfg-sched-sum-hour").value = cfg.schedule.auto_summary_hour;
    document.getElementById("cfg-sched-sum-min").value = cfg.schedule.auto_summary_minute;

    document.getElementById("cfg-summary-prompt").value = cfg.summary_prompt;

    renderWhitelistEditor(cfg.whitelist_groups || []);
  } catch (err) {
    showToast(`加载配置失败: ${err.message}`, "error");
  }
}

function buildWhitelistRowHtml(g = {}) {
  const sendersVal = (g.allowed_senders || []).join(", ");
  const curStyle = g.summary_style || "auto";
  const styleOptionsHtml = STYLE_PRESET_OPTIONS.map(
    (opt) => `<option value="${opt.key}" ${opt.key === curStyle ? "selected" : ""}>${escapeHtml(opt.label)}</option>`
  ).join("");
  return `
    <div class="wl-row">
      <div class="wl-row-main">
        <input type="text" class="wl-gid" placeholder="QQ 群号" value="${escapeHtml(g.group_id || "")}" />
        <input type="text" class="wl-name" placeholder="群聊显示名称" value="${escapeHtml(g.name || "")}" />
        <input type="text" class="wl-focus" placeholder="专属关注点（可选，如：AI工具、股市干货）" value="${escapeHtml(g.custom_focus || "")}" />
        <label class="checkbox-label"><input type="checkbox" class="wl-enabled" ${g.enabled !== false ? "checked" : ""} /> 采集</label>
        <label class="checkbox-label"><input type="checkbox" class="wl-auto" ${g.auto_summary !== false ? "checked" : ""} /> 定时</label>
        <button type="button" class="btn btn-danger btn-sm" onclick="this.closest('.wl-row').remove()">删除</button>
      </div>
      <div class="wl-row-senders">
        <span class="wl-senders-label">🎨 风格：</span>
        <select class="wl-style">${styleOptionsHtml}</select>
        <span class="wl-senders-label">👤 成员白名单：</span>
        <input type="text" class="wl-senders" placeholder="留空 = 接收全员；填 QQ 号或昵称（逗号隔开），屏蔽其他人但保留被引用摘要" value="${escapeHtml(sendersVal)}" />
        <button type="button" class="btn btn-secondary btn-sm" onclick="openMemberPickerForSettingsRow(this)">👥 从群成员勾选</button>
      </div>
    </div>
  `;
}

function renderWhitelistEditor(groups) {
  const wrap = document.getElementById("whitelist-editor");
  if (!groups.length) {
    wrap.innerHTML = `<div class="muted small">当前白名单为空，点击右上角「+ 添加白名单群」填入 QQ 群号和名称。</div>`;
    return;
  }
  wrap.innerHTML = groups.map((g) => buildWhitelistRowHtml(g)).join("");
}

document.getElementById("btn-add-group-row").addEventListener("click", () => {
  const wrap = document.getElementById("whitelist-editor");
  if (wrap.querySelector(".muted")) wrap.innerHTML = "";
  const tpl = document.createElement("div");
  tpl.innerHTML = buildWhitelistRowHtml({ enabled: true, auto_summary: true, allowed_senders: [] }).trim();
  wrap.appendChild(tpl.firstElementChild);
});

// ---------- 成员白名单勾选弹窗 ----------

async function openMemberPickerModal({ mode, groupId, groupName, initialSelected, targetInputEl }) {
  const modal = document.getElementById("modal-member-picker");
  const listEl = document.getElementById("mp-member-list");
  document.getElementById("mp-title").textContent = `👤 成员白名单 · ${groupName || `群${groupId}`}`;
  document.getElementById("mp-search-input").value = "";
  document.getElementById("mp-manual-input").value = "";
  document.getElementById("mp-confirm-btn").textContent =
    mode === "dashboard" ? "💾 保存并立即生效" : "✅ 确认填入设置";

  memberPickerState = {
    mode,
    groupId,
    groupName: groupName || `群${groupId}`,
    members: [],
    selected: new Set(initialSelected || []),
    targetInputEl: targetInputEl || null,
  };

  listEl.innerHTML = `<div class="empty-state" style="padding: 36px 0;">⏳ 正在读取该群历史发言成员...</div>`;
  modal.classList.remove("hidden");

  try {
    const res = await api(`/api/groups/${encodeURIComponent(groupId)}/members`);
    memberPickerState.members = res.members || [];
    if (mode === "dashboard" && (!initialSelected || initialSelected.length === 0) && res.allowed_senders) {
      memberPickerState.selected = new Set(res.allowed_senders);
    }
    renderMemberPicker();
  } catch (err) {
    listEl.innerHTML = `<div class="empty-state" style="padding: 36px 0;">❌ 读取成员列表失败：${escapeHtml(err.message)}</div>`;
  }
}

function openMemberPickerForDashboard(groupId, groupName) {
  const grp = ((currentDashboard && currentDashboard.groups) || []).find((g) => g.group_id === groupId);
  openMemberPickerModal({
    mode: "dashboard",
    groupId,
    groupName,
    initialSelected: (grp && grp.allowed_senders) || [],
    targetInputEl: null,
  });
}

function openMemberPickerForSettingsRow(btnEl) {
  const row = btnEl.closest(".wl-row");
  const gid = row.querySelector(".wl-gid").value.trim();
  const gname = row.querySelector(".wl-name").value.trim();
  const sendersInput = row.querySelector(".wl-senders");
  if (!gid) {
    showToast("请先填写 QQ 群号再勾选成员", "error");
    return;
  }
  openMemberPickerModal({
    mode: "settings",
    groupId: gid,
    groupName: gname || `群${gid}`,
    initialSelected: parseSenderList(sendersInput.value),
    targetInputEl: sendersInput,
  });
}

function isMemberChecked(member, selectedSet) {
  if (member.sender_id && selectedSet.has(member.sender_id)) return true;
  if (member.sender_name && selectedSet.has(member.sender_name)) return true;
  return false;
}

function renderMemberPicker() {
  if (!memberPickerState) return;
  const kw = document.getElementById("mp-search-input").value.trim().toLowerCase();
  const { members, selected } = memberPickerState;

  // 渲染已选成员胶囊
  const chipsWrap = document.getElementById("mp-selected-chips");
  const nameById = new Map();
  for (const m of members) {
    if (m.sender_id) nameById.set(m.sender_id, m.sender_name);
  }
  if (selected.size > 0) {
    chipsWrap.classList.remove("hidden");
    chipsWrap.innerHTML =
      `<span class="muted small" style="margin-right:4px;">已选 (${selected.size})：</span>` +
      Array.from(selected).map((val) => {
        const displayName = nameById.get(val) ? `${nameById.get(val)} (${val})` : val;
        return `<span class="mp-chip">${escapeHtml(displayName)}<button type="button" onclick="removeSelectedMember('${escapeJsArg(val)}')" title="移除">×</button></span>`;
      }).join("");
  } else {
    chipsWrap.classList.add("hidden");
    chipsWrap.innerHTML = "";
  }

  // 渲染成员勾选列表
  const listEl = document.getElementById("mp-member-list");
  const filtered = members.filter((m) => {
    if (!kw) return true;
    return (
      String(m.sender_name || "").toLowerCase().includes(kw) ||
      String(m.sender_id || "").toLowerCase().includes(kw)
    );
  });

  if (!filtered.length) {
    listEl.innerHTML = `
      <div class="empty-state" style="padding: 36px 16px;">
        <div style="font-size: 28px; margin-bottom: 6px;">👥</div>
        <div>${members.length ? "没有匹配该关键词的群友" : "该群暂无已采集的发言记录，你可以先在上方手动添加 QQ 号或昵称"}</div>
      </div>
    `;
  } else {
    listEl.innerHTML = filtered.map((m) => {
      const checked = isMemberChecked(m, selected);
      const pal = getAvatarStyle(m.sender_name);
      const initial = Array.from(String(m.sender_name || "群"))[0];
      const hasRealQQ = /^\d{5,13}$/.test(m.sender_id || "");
      const avatarImg = hasRealQQ
        ? `<img class="chat-avatar-img" src="/api/avatar/${m.sender_id}" loading="lazy" alt="" onerror="this.remove()" />`
        : "";
      const idArg = escapeJsArg(m.sender_id || "");
      const nameArg = escapeJsArg(m.sender_name || "");
      return `
        <label class="mp-member-item ${checked ? "selected" : ""}">
          <input type="checkbox" ${checked ? "checked" : ""} onchange="toggleMemberSelection('${idArg}', '${nameArg}', this.checked)" />
          <div class="chat-avatar" style="background:${pal.bg}; color:${pal.fg}; width:34px; height:34px; font-size:13px;">${escapeHtml(initial)}${avatarImg}</div>
          <div class="mp-member-info">
            <div class="mp-member-name">${escapeHtml(m.sender_name)}</div>
            <div class="mp-member-sub">${m.sender_id ? `QQ: ${escapeHtml(m.sender_id)}` : "无 QQ 号（按昵称匹配）"}</div>
          </div>
          <div class="mp-member-stats">
            <div><strong>${m.msg_count}</strong> 条消息</div>
            <div class="muted" style="font-size:11px;">最近 ${formatTime(m.last_ts)}</div>
          </div>
        </label>
      `;
    }).join("");
  }

  document.getElementById("mp-count-stat").textContent = selected.size
    ? `已选 ${selected.size} 位白名单成员（其余人将自动屏蔽，引用摘要保留）`
    : "当前未选任何人（将接收群内所有人的消息）";
}

function toggleMemberSelection(senderId, senderName, checked) {
  if (!memberPickerState) return;
  const { selected } = memberPickerState;
  const primary = senderId || senderName;
  if (checked) {
    // 优先用 QQ 号存储，若之前手填过昵称则替换成更稳的 QQ 号
    if (senderId && selected.has(senderName)) selected.delete(senderName);
    selected.add(primary);
  } else {
    if (senderId) selected.delete(senderId);
    if (senderName) selected.delete(senderName);
  }
  renderMemberPicker();
}

function removeSelectedMember(val) {
  if (!memberPickerState) return;
  memberPickerState.selected.delete(val);
  renderMemberPicker();
}

function addManualMember() {
  if (!memberPickerState) return;
  const input = document.getElementById("mp-manual-input");
  const vals = parseSenderList(input.value);
  if (!vals.length) return;
  for (const v of vals) memberPickerState.selected.add(v);
  input.value = "";
  renderMemberPicker();
}

function closeMemberPicker() {
  document.getElementById("modal-member-picker").classList.add("hidden");
  memberPickerState = null;
}

document.getElementById("mp-search-input").addEventListener("input", renderMemberPicker);
document.getElementById("mp-manual-add-btn").addEventListener("click", addManualMember);
document.getElementById("mp-manual-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    addManualMember();
  }
});
document.getElementById("mp-clear-btn").addEventListener("click", () => {
  if (!memberPickerState) return;
  memberPickerState.selected.clear();
  renderMemberPicker();
});
document.getElementById("mp-confirm-btn").addEventListener("click", async () => {
  if (!memberPickerState) return;
  const list = Array.from(memberPickerState.selected);

  if (memberPickerState.mode === "settings") {
    if (memberPickerState.targetInputEl) {
      memberPickerState.targetInputEl.value = list.join(", ");
    }
    closeMemberPicker();
    showToast(
      list.length
        ? `已填入 ${list.length} 位白名单成员，记得点击右上角「保存全部设置」生效`
        : "已清空成员白名单（接收全员），记得点击右上角「保存全部设置」生效",
      "info"
    );
    return;
  }

  // Dashboard 快捷保存模式：直接调用 API 立即生效
  const btn = document.getElementById("mp-confirm-btn");
  btn.disabled = true;
  try {
    const res = await api(`/api/groups/${encodeURIComponent(memberPickerState.groupId)}/allowed-senders`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ allowed_senders: list }),
    });
    const gname = memberPickerState.groupName;
    closeMemberPicker();
    showToast(
      res.allowed_senders.length
        ? `「${gname}」已启用成员白名单（仅看 ${res.allowed_senders.length} 人，含引用摘要）`
        : `「${gname}」已恢复接收全员消息`,
      "success"
    );
    await loadDashboard();
  } catch (err) {
    showToast(`保存成员白名单失败: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btn-fetch-models").addEventListener("click", async () => {
  const btn = document.getElementById("btn-fetch-models");
  btn.disabled = true;
  btn.textContent = "拉取中...";
  try {
    const res = await api("/api/llm/models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        base_url: document.getElementById("cfg-llm-base-url").value.trim(),
        api_key: document.getElementById("cfg-llm-api-key").value,
      }),
    });
    const list = res.models || [];
    document.getElementById("fetched-models-datalist").innerHTML = list.map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
    const chips = document.getElementById("fetched-models-chips");
    chips.innerHTML = list.slice(0, 24).map((m) =>
      `<span class="model-chip" onclick="document.getElementById('cfg-llm-model').value='${escapeJsArg(m)}'">${escapeHtml(m)}</span>`
    ).join("");
    const mapChips = document.getElementById("fetched-map-models-chips");
    if (mapChips) {
      mapChips.innerHTML = list.slice(0, 24).map((m) =>
        `<span class="model-chip" onclick="document.getElementById('cfg-llm-map-model').value='${escapeJsArg(m)}'">${escapeHtml(m)}</span>`
      ).join("");
    }
    showToast(`成功拉取 ${list.length} 个可用模型，点击下方标签可分别选用主模型与 Map 提炼模型`, "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 拉取模型";
  }
});

document.getElementById("btn-test-llm").addEventListener("click", async () => {
  const btn = document.getElementById("btn-test-llm");
  btn.disabled = true;
  btn.textContent = "测试中...";
  try {
    const res = await api("/api/llm/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        base_url: document.getElementById("cfg-llm-base-url").value.trim(),
        api_key: document.getElementById("cfg-llm-api-key").value,
        model: document.getElementById("cfg-llm-model").value.trim(),
      }),
    });
    showToast(`连接成功！模型 ${res.model} 回复「${res.reply}」，耗时 ${res.duration_ms}ms`, "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "⚡ 测试连接";
  }
});

document.getElementById("btn-save-config").addEventListener("click", async () => {
  if (!currentConfig) return;
  const rows = Array.from(document.querySelectorAll("#whitelist-editor .wl-row"));
  const groups = [];
  for (const r of rows) {
    const gid = r.querySelector(".wl-gid").value.trim();
    const name = r.querySelector(".wl-name").value.trim();
    if (!gid) continue;
    const sendersEl = r.querySelector(".wl-senders");
    const styleEl = r.querySelector(".wl-style");
    groups.push({
      group_id: gid,
      name: name || `群${gid}`,
      custom_focus: r.querySelector(".wl-focus").value.trim(),
      summary_style: styleEl ? styleEl.value : "auto",
      enabled: r.querySelector(".wl-enabled").checked,
      auto_summary: r.querySelector(".wl-auto").checked,
      allowed_senders: sendersEl ? parseSenderList(sendersEl.value) : [],
    });
  }

  const adminsRaw = document.getElementById("cfg-ob-admins").value;
  const adminList = adminsRaw.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);

  const payload = {
    ...currentConfig,
    timezone: document.getElementById("cfg-timezone")?.value || "Asia/Shanghai",
    llm: {
      ...currentConfig.llm,
      base_url: document.getElementById("cfg-llm-base-url").value.trim(),
      api_key: document.getElementById("cfg-llm-api-key").value,
      model: document.getElementById("cfg-llm-model").value.trim(),
      map_model: document.getElementById("cfg-llm-map-model").value.trim(),
      chunk_max_chars: Number(document.getElementById("cfg-llm-chunk-chars").value) || 12000,
      silence_split_minutes: Number(document.getElementById("cfg-llm-silence").value) || 20,
      temperature: Number(document.getElementById("cfg-llm-temp").value) || 0.3,
      timeout_seconds: Number(document.getElementById("cfg-llm-timeout").value) || 300,
      max_retries: Number(document.getElementById("cfg-llm-retries").value) || 3,
    },
    onebot: {
      ...currentConfig.onebot,
      safe_readonly_mode: document.getElementById("cfg-ob-readonly").checked,
      mode: document.getElementById("cfg-ob-mode").value,
      forward_ws_url: document.getElementById("cfg-ob-forward-url").value.trim(),
      access_token: document.getElementById("cfg-ob-token").value.trim(),
      admin_qqs: adminList,
      pull_history_count: Number(document.getElementById("cfg-ob-pull-count").value) || 80,
      pull_max_count: Number(document.getElementById("cfg-ob-pull-max").value) || 5000,
      pull_page_delay_sec: Number(document.getElementById("cfg-ob-pull-delay").value) || 1.2,
      auto_pull_history_on_connect: document.getElementById("cfg-ob-auto-pull").checked,
    },
    schedule: {
      ...currentConfig.schedule,
      retention_days: Number(document.getElementById("cfg-sched-retention").value) || 15,
      backup_reminder_days: Number(document.getElementById("cfg-sched-backup-days").value) || 15,
      backup_reminder_enabled: document.getElementById("cfg-sched-backup-enabled").checked,
      cleanup_hour: Number(document.getElementById("cfg-sched-cleanup-hour").value) || 3,
      auto_summary_enabled: document.getElementById("cfg-sched-auto-sum").checked,
      auto_summary_hour: Number(document.getElementById("cfg-sched-sum-hour").value) || 23,
      auto_summary_minute: Number(document.getElementById("cfg-sched-sum-min").value) || 0,
    },
    whitelist_groups: groups,
    summary_prompt: document.getElementById("cfg-summary-prompt").value,
  };

  try {
    await api("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showToast("设置已保存并立即生效！", "success");
    await loadSettings();
    await loadDashboard();
  } catch (err) {
    showToast(`保存失败: ${err.message}`, "error");
  }
});

// 初始加载
loadDashboard();
