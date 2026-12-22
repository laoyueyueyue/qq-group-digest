import { escapeHtml } from "./utils";

function escapeRegExp(str) {
  return String(str || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function parseFilterTerms(keyword) {
  const seen = new Set();
  const terms = [];
  for (const part of String(keyword || "").trim().split(/\s+/)) {
    const clean = part.trim();
    const low = clean.toLowerCase();
    if (clean && !seen.has(low)) {
      seen.add(low);
      terms.push(clean);
    }
  }
  return terms;
}

export function matchesAllTerms(text, terms) {
  if (!terms || !terms.length) return true;
  const hay = String(text || "").toLowerCase();
  return terms.every((t) => hay.includes(t.toLowerCase()));
}

export function highlightHtmlKeywords(html, terms) {
  if (!html || !terms || !terms.length) return html;
  const pattern = terms
    .slice()
    .sort((a, b) => b.length - a.length)
    .map(escapeRegExp)
    .join("|");
  if (!pattern) return html;
  const regex = new RegExp(`(${pattern})`, "gi");
  let inButton = 0;
  return String(html)
    .split(/(<[^>]+>)/g)
    .map((seg) => {
      if (seg.startsWith("<")) {
        if (/^<button\b/i.test(seg)) inButton++;
        else if (/^<\/button>/i.test(seg)) inButton = Math.max(0, inButton - 1);
        return seg;
      }
      if (inButton > 0) return seg;
      return seg.replace(regex, '<mark class="reader-hl">$1</mark>');
    })
    .join("");
}

function injectSourceBadges(html, sourceMap) {
  if (!sourceMap || !sourceMap.size) return html;
  let inCode = 0;
  let inAnchor = 0;
  return html
    .split(/(<[^>]+>)/g)
    .map((seg) => {
      if (seg.startsWith("<")) {
        if (/^<code\b/i.test(seg)) inCode++;
        else if (/^<\/code>/i.test(seg)) inCode = Math.max(0, inCode - 1);
        else if (/^<a\b/i.test(seg)) inAnchor++;
        else if (/^<\/a>/i.test(seg)) inAnchor = Math.max(0, inAnchor - 1);
        return seg;
      }
      if (inCode > 0 || inAnchor > 0) return seg;
      return seg.replace(/\[([DFQ]\d+)\]/g, (full, refKey) => {
        const src = sourceMap.get(refKey);
        if (!src) return full;
        const kindMap = { summary: "日报", favorite: "收藏", qa: "问答" };
        const tipParts = [
          kindMap[src.source_kind] || src.source_kind,
          src.source_group_name,
          src.source_date,
          src.source_title,
          src.exists === false ? "（原记录已删除）" : "",
        ].filter(Boolean);
        const cls = src.exists === false ? "syn-ref-badge is-missing" : "syn-ref-badge";
        return `<button type="button" class="${cls}" data-syn-ref="${escapeHtml(refKey)}" title="${escapeHtml(tipParts.join(" · "))}">[${escapeHtml(refKey)}]</button>`;
      });
    })
    .join("");
}

export function inlineFormat(line, isQuote = false, sourceMap = null) {
  let s = escapeHtml(line);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/(^|[^"'>])(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  if (isQuote) {
    s = s.replace(/\s*[—-]{2}\s*(.+)$/, (full, signature) => {
      if (/<\/?code\b|<a\b|<\/a>/.test(signature)) return full;
      const name = signature.replace(/<\/?(?:em|strong)>/g, "")
        .replace(/\s*[(（\[]\s*(?:\d{4}-\d\d-\d\d\s+)?\d{1,2}:\d\d(?::\d\d)?\s*[)）\]]\s*$/, "").trim();
      if (!name || name.includes("<") || name.length > 120) return full;
      return ' <span class="quote-author" data-profile-name="' + name + '" tabindex="0">— ' + signature + '</span>';
    });
  }
  if (sourceMap && sourceMap.size) {
    s = injectSourceBadges(s, sourceMap);
  }
  return s;
}

export function renderMarkdown(md, citationMap = null, sourceMap = null) {
  const fmt = (text, isQuote = false) => inlineFormat(text, isQuote, sourceMap);
  const src = String(md || "").replace(/\r\n/g, "\n");
  const codeBlocks = [];
  const withPlaceholders = src.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push(`<pre><code>${escapeHtml(code.trimEnd())}</code></pre>`);
    return `@@CODEBLOCK_${idx}@@`;
  });

  const lines = withPlaceholders.split("\n");
  const out = [];
  const listStack = [];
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
    const body = quoteBuf.map((q) => {
      const ref = citationMap?.get(q.trim());
      let link = "";
      if (ref && Number.isSafeInteger(ref.id)) {
        const label = !ref.message_row ? "查看保留摘录" : ref.legacy ? "查看历史匹配" : "查看原话";
        link = `<button type="button" class="kb-cite" data-citation="${ref.id}">${label} ↗</button>`;
      } else if (citationMap && /^[「“"]/.test(q)) {
        link = '<small class="muted kb-unverified"> · 未核对</small>';
      }
      return `<p>${fmt(q, true)}${link}</p>`;
    }).join("");
    out.push(`<blockquote>${body}</blockquote>`);
    quoteBuf = [];
  };

  const flushTable = () => {
    if (tableBuf.length < 2) {
      for (const r of tableBuf) out.push(`<p>${fmt(r)}</p>`);
      tableBuf = [];
      return;
    }
    const splitRow = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
    const headers = splitRow(tableBuf[0]);
    const bodyRows = tableBuf.slice(2).map(splitRow);
    const thead = `<thead><tr>${headers.map((h) => `<th>${fmt(h)}</th>`).join("")}</tr></thead>`;
    const tbody = `<tbody>${bodyRows.map((row) => `<tr>${row.map((c) => `<td>${fmt(c)}</td>`).join("")}</tr>`).join("")}</tbody>`;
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

    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      closeListsTo(-1);
      flushQuote();
      tableBuf.push(trimmed);
      continue;
    } else if (tableBuf.length) {
      flushTable();
    }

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
      out.push(`<h${lvl}>${fmt(hMatch[2])}</h${lvl}>`);
      continue;
    }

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
      out.push(`<li>${fmt(content)}</li>`);
      continue;
    }

    closeListsTo(-1);
    out.push(`<p>${fmt(trimmed)}</p>`);
  }

  closeListsTo(-1);
  flushQuote();
  flushTable();
  return out.join("\n");
}

const PROFILE_MENTION_STOPWORDS = new Set([
  "群友",
  "群主",
  "管理员",
  "系统",
  "今日",
  "昨天",
  "明天",
  "大家",
  "各位",
  "问题",
  "总结",
  "结论",
  "观点",
  "分析",
  "风险",
  "工具",
  "链接",
  "资源",
  "文件",
  "闲聊",
  "核心",
  "背景",
  "讨论",
  "建议",
  "方案",
  "市场",
  "数据",
]);

function isEligibleInlineProfileName(name) {
  const clean = String(name || "").trim();
  if (!clean || clean.length > 48) return false;
  if (/^\d+$/.test(clean)) return false;
  if (Array.from(clean).length < 2) return false;
  if (/^[A-Za-z0-9_.-]+$/.test(clean) && clean.length < 3) return false;
  if (PROFILE_MENTION_STOPWORDS.has(clean)) return false;
  return true;
}

export function injectProfileMentions(html, profileNameMap) {
  if (!html || !profileNameMap) return html;
  const rawEntries = profileNameMap instanceof Map
    ? [...profileNameMap.entries()]
    : Object.entries(profileNameMap);
  if (!rawEntries.length) return html;

  const escapedToMeta = new Map();
  const candidates = [];
  for (const [rawName, rawSid] of rawEntries) {
    const name = String(rawName || "").trim();
    if (!isEligibleInlineProfileName(name)) continue;
    const esc = escapeHtml(name);
    if (escapedToMeta.has(esc)) continue;
    escapedToMeta.set(esc, {
      name,
      senderId: String(rawSid || "").trim(),
      isAscii: /^[A-Za-z0-9_.-]+$/.test(name),
    });
    candidates.push(esc);
    if (candidates.length >= 400) break;
  }
  if (!candidates.length) return html;

  candidates.sort((a, b) => b.length - a.length);
  const regex = new RegExp(`(${candidates.map(escapeRegExp).join("|")})`, "g");

  let inCode = 0;
  let inPre = 0;
  let inAnchor = 0;
  let inButton = 0;
  let inH2 = 0;
  let inProfileSpan = 0;

  return String(html)
    .split(/(<[^>]+>)/g)
    .map((seg) => {
      if (seg.startsWith("<")) {
        if (/^<code\b/i.test(seg)) inCode++;
        else if (/^<\/code>/i.test(seg)) inCode = Math.max(0, inCode - 1);
        else if (/^<pre\b/i.test(seg)) inPre++;
        else if (/^<\/pre>/i.test(seg)) inPre = Math.max(0, inPre - 1);
        else if (/^<a\b/i.test(seg)) inAnchor++;
        else if (/^<\/a>/i.test(seg)) inAnchor = Math.max(0, inAnchor - 1);
        else if (/^<button\b/i.test(seg)) inButton++;
        else if (/^<\/button>/i.test(seg)) inButton = Math.max(0, inButton - 1);
        else if (/^<h2\b/i.test(seg)) inH2++;
        else if (/^<\/h2>/i.test(seg)) inH2 = Math.max(0, inH2 - 1);
        else if (/^<span\b/i.test(seg)) {
          if (inProfileSpan > 0 || /\bdata-profile-name=/i.test(seg)) inProfileSpan++;
        } else if (/^<\/span>/i.test(seg)) {
          if (inProfileSpan > 0) inProfileSpan--;
        }
        return seg;
      }
      if (inCode > 0 || inPre > 0 || inAnchor > 0 || inButton > 0 || inH2 > 0 || inProfileSpan > 0) {
        return seg;
      }
      return seg.replace(regex, (match, _g1, offset, full) => {
        const meta = escapedToMeta.get(match);
        if (!meta) return match;
        if (meta.isAscii) {
          const prev = offset > 0 ? full[offset - 1] : "";
          const next = offset + match.length < full.length ? full[offset + match.length] : "";
          if (/[A-Za-z0-9_]/.test(prev) || /[A-Za-z0-9_]/.test(next)) return match;
        }
        const senderAttr = meta.senderId ? ` data-profile-sender="${escapeHtml(meta.senderId)}"` : "";
        return `<span class="profile-mention" data-profile-name="${escapeHtml(meta.name)}"${senderAttr} tabindex="0">${match}</span>`;
      });
    })
    .join("");
}

export function renderDigestCards(md, citations = [], sources = [], options = {}) {
  const byQuote = sources.length && !citations.length
    ? null
    : new Map(citations.map(c => [c.anchor.replace(/^>\s*/, "").replace(/\t/g, "  ").trim(), c]));
  const byRef = sources.length
    ? new Map(sources.map(s => [String(s.ref_key || ""), s]))
    : null;
  const terms = parseFilterTerms(options?.filterKeyword || "");
  const profileNameMap = options?.profileNameMap || null;
  const mention = (html) => (profileNameMap ? injectProfileMentions(html, profileNameMap) : html);
  const render = (body) => mention(renderMarkdown(body, byQuote, byRef));
  const hl = (html) => (terms.length ? highlightHtmlKeywords(html, terms) : html);
  const src = String(md || "").replace(/\r\n/g, "\n").trim();
  if (!src) {
    return {
      html: "",
      toc: [],
      items: {},
      filterStats: { active: terms.length > 0, matchedCount: 0, totalCount: 0 },
    };
  }

  const lines = src.split("\n");
  const sections = [];
  let current = { title: "", lines: [] };
  let inCode = false;

  for (const line of lines) {
    if (line.trim().startsWith("```")) inCode = !inCode;
    if (!inCode && /^##\s+(.+)$/.test(line.trim())) {
      if (current.title || current.lines.some((l) => l.trim())) sections.push(current);
      current = { title: line.trim().replace(/^##\s+/, ""), lines: [] };
    } else {
      current.lines.push(line);
    }
  }
  if (current.title || current.lines.some((l) => l.trim())) sections.push(current);

  if (sections.length === 1 && !sections[0].title) {
    const cleanBody = render(src);
    const matched = matchesAllTerms(src, terms);
    return {
      html: `<section class="digest-section${matched ? "" : " is-filtered-out"}"><div class="digest-body">${hl(cleanBody)}</div></section>`,
      toc: [],
      items: {
        "digest-sec-0": {
          id: "digest-sec-0",
          kind: "section",
          badge: "全文",
          title: "正文内容",
          sectionTitle: "",
          html: cleanBody,
          plainText: src,
        },
      },
      filterStats: { active: terms.length > 0, matchedCount: matched ? 1 : 0, totalCount: 1 },
    };
  }

  const classifySection = (title) => {
    if (/精选群友|观点与预期|精选观点/.test(title)) return "sec-featured";
    if (/概览|速览|摘要|总览|主线|核心结论/.test(title)) return "sec-overview";
    if (/干货|深度|讨论|核心|主题|要点|议题|演化|时间线|共识|分歧|依据/.test(title)) return "sec-insights";
    if (/资源|工具|文件|链接|推荐/.test(title)) return "sec-resources";
    if (/闲聊|水群|热梗|日常/.test(title)) return "sec-chatter";
    if (/问题|跟进|待解|思考|延伸关注|待答/.test(title)) return "sec-questions";
    return "sec-default";
  };

  const toc = [];
  const items = {};
  const htmlParts = [];
  let matchedCount = 0;
  let totalCount = 0;

  sections.forEach((sec, sIdx) => {
    const bodyMd = sec.lines.join("\n").trim();
    if (!sec.title) {
      if (bodyMd) {
        totalCount++;
        const matched = matchesAllTerms(bodyMd, terms);
        if (matched) matchedCount++;
        const cleanBody = render(bodyMd);
        htmlParts.push(`<section class="digest-section${matched ? "" : " is-filtered-out"}"><div class="digest-body">${hl(cleanBody)}</div></section>`);
      }
      return;
    }

    const secId = `digest-sec-${sIdx}`;
    const secClass = classifySection(sec.title);
    if (secClass === "sec-featured" && !bodyMd) return;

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
    if (hasTopics && (secClass === "sec-insights" || secClass === "sec-featured")) {
      const secTocIdx = toc.length;
      toc.push({
        id: secId,
        label: sec.title,
        level: "section",
        badge: "",
        sectionTitle: sec.title,
        matched: true,
      });

      let secMatchedAny = false;
      const secCleanBlocks = [];

      const topicCardsHtml = subParts
        .map((tp, tIdx) => {
          const tpMd = tp.lines.join("\n").trim();
          if (!tp.title) {
            if (!tpMd) return "";
            const cleanLead = render(tpMd);
            secCleanBlocks.push(cleanLead);
            const leadMatched = matchesAllTerms(`${sec.title}\n${tpMd}`, terms);
            if (leadMatched) secMatchedAny = true;
            return `<div class="topic-card${leadMatched ? "" : " is-filtered-out"}"><div class="digest-body">${hl(cleanLead)}</div></div>`;
          }
          totalCount++;
          const tpId = `digest-topic-${sIdx}-${tIdx}`;
          const numMatch = tp.title.match(/^(\d+)[\.、\s]+(.+)$/);
          const badge = numMatch ? numMatch[1] : String(tIdx + 1);
          const cleanTitle = numMatch ? numMatch[2] : tp.title;
          const matched = matchesAllTerms(`${sec.title}\n${tp.title}\n${tpMd}`, terms);
          if (matched) {
            matchedCount++;
            secMatchedAny = true;
          }

          const cleanTpBody = render(tpMd);
          secCleanBlocks.push(`<h4>${escapeHtml(badge)}. ${inlineFormat(cleanTitle)}</h4>${cleanTpBody}`);

          items[tpId] = {
            id: tpId,
            kind: "topic",
            badge: `第 ${badge} 条`,
            title: cleanTitle,
            sectionTitle: sec.title,
            html: cleanTpBody,
            plainText: `${cleanTitle}\n\n${tpMd}`,
          };

          toc.push({
            id: tpId,
            label: `${badge}. ${cleanTitle.slice(0, 18)}${cleanTitle.length > 18 ? "…" : ""}`,
            fullTitle: `${badge}. ${cleanTitle}`,
            level: "topic",
            badge,
            sectionTitle: sec.title,
            matched,
          });

          const cardClass = matched ? "topic-card" : "topic-card is-filtered-out";
          return `
            <details open id="${tpId}" class="${cardClass}" data-section-title="${escapeHtml(sec.title)}" data-topic-title="${escapeHtml(cleanTitle)}">
              <summary><h3 class="topic-card-title">
                <span class="topic-num-badge">${escapeHtml(badge)}</span>
                <span class="topic-title-text">${hl(mention(inlineFormat(cleanTitle)))}</span>
                <span class="topic-head-actions">
                  <button type="button" class="inline-pin-btn" data-pin-item="${tpId}" title="钉住此条到右侧分屏对照">📌 对照</button>
                  <button type="button" class="inline-ask-btn" data-quick-ask="topic" title="引用此话题向 AI 追问">💬 追问</button>
                </span>
              </h3></summary>
              <div class="digest-body">${hl(cleanTpBody)}</div>
            </details>
          `;
        })
        .join("\n");

      const secVisible = !terms.length || secMatchedAny;
      toc[secTocIdx].matched = secVisible;
      items[secId] = {
        id: secId,
        kind: "section",
        badge: "章节",
        title: sec.title,
        sectionTitle: sec.title,
        html: secCleanBlocks.join("\n"),
        plainText: `${sec.title}\n\n${bodyMd}`,
      };

      const secFullClass = secVisible
        ? `digest-section ${secClass}`
        : `digest-section ${secClass} is-filtered-out`;
      htmlParts.push(`
        <details open id="${secId}" class="${secFullClass}" data-section-title="${escapeHtml(sec.title)}">
          <summary><h2 class="digest-section-title">${hl(inlineFormat(sec.title))}</h2></summary>
          <div class="topics-stack">${topicCardsHtml}</div>
        </details>
      `);
    } else {
      totalCount++;
      const matched = matchesAllTerms(`${sec.title}\n${bodyMd}`, terms);
      if (matched) matchedCount++;

      let cleanBodyHtml = render(bodyMd);
      if (secClass === "sec-questions") {
        // 在「❓ 待跟进的好问题」每条列表项末尾自动挂上「💬 追问」快捷按钮
        cleanBodyHtml = cleanBodyHtml.replace(
          /<li>([\s\S]*?)<\/li>/g,
          '<li><span class="question-item-text">$1</span><button type="button" class="inline-ask-btn" data-quick-ask="question" title="直接引用此问题向 AI 提问">💬 追问</button></li>'
        );
      }

      items[secId] = {
        id: secId,
        kind: "section",
        badge: "章节",
        title: sec.title,
        sectionTitle: sec.title,
        html: cleanBodyHtml,
        plainText: `${sec.title}\n\n${bodyMd}`,
      };
      toc.push({
        id: secId,
        label: sec.title,
        fullTitle: sec.title,
        level: "section",
        badge: "",
        sectionTitle: sec.title,
        matched,
      });

      const foldable = secClass === "sec-featured" || secClass === "sec-insights";
      const tag = foldable ? "details" : "section";
      const pinBtn = `<button type="button" class="inline-pin-btn" data-pin-item="${secId}" title="钉住本节到右侧分屏对照">📌 对照</button>`;
      const heading = `<h2 class="digest-section-title"><span>${hl(inlineFormat(sec.title))}</span>${pinBtn}</h2>`;
      const secFullClass = matched
        ? `digest-section ${secClass}`
        : `digest-section ${secClass} is-filtered-out`;
      htmlParts.push(`
        <${tag} ${foldable ? "open " : ""}id="${secId}" class="${secFullClass}" data-section-title="${escapeHtml(sec.title)}">
          ${foldable ? `<summary>${heading}</summary>` : heading}
          <div class="digest-body">${hl(cleanBodyHtml)}</div>
        </${tag}>
      `);
    }
  });

  return {
    html: htmlParts.join("\n"),
    toc,
    items,
    filterStats: {
      active: terms.length > 0,
      matchedCount,
      totalCount,
    },
  };
}
