import { escapeHtml } from "./utils";

export function inlineFormat(line, isQuote = false) {
  let s = escapeHtml(line);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/(^|[^"'>])(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  if (isQuote) {
    s = s.replace(/(\s*[—\-]{2}\s*)(.+)$/, ' <span class="quote-author">— $2</span>');
  }
  return s;
}

export function renderMarkdown(md, citationMap = null) {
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
      return `<p>${inlineFormat(q, true)}${link}</p>`;
    }).join("");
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
      out.push(`<h${lvl}>${inlineFormat(hMatch[2])}</h${lvl}>`);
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

export function renderDigestCards(md, citations = []) {
  const byQuote = new Map(citations.map(c => [c.anchor.replace(/^>\s*/, "").replace(/\t/g, "  ").trim(), c]));
  const render = (body) => renderMarkdown(body, byQuote);
  const src = String(md || "").replace(/\r\n/g, "\n").trim();
  if (!src) return { html: "", toc: [] };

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
    return {
      html: `<section class="digest-section"><div class="digest-body">${render(src)}</div></section>`,
      toc: [],
    };
  }

  const classifySection = (title) => {
    if (/精选群友|观点与预期/.test(title)) return "sec-featured";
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
        htmlParts.push(`<section class="digest-section"><div class="digest-body">${render(bodyMd)}</div></section>`);
      }
      return;
    }

    const secId = `digest-sec-${sIdx}`;
    const secClass = classifySection(sec.title);
    if (secClass === "sec-featured" && !bodyMd) return;
    toc.push({ id: secId, label: sec.title });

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
      const topicCardsHtml = subParts
        .map((tp, tIdx) => {
          const tpMd = tp.lines.join("\n").trim();
          if (!tp.title) {
            return tpMd ? `<div class="topic-card"><div class="digest-body">${render(tpMd)}</div></div>` : "";
          }
          const tpId = `digest-topic-${sIdx}-${tIdx}`;
          const numMatch = tp.title.match(/^(\d+)[\.、\s]+(.+)$/);
          const badge = numMatch ? numMatch[1] : String(tIdx + 1);
          const cleanTitle = numMatch ? numMatch[2] : tp.title;
          toc.push({
            id: tpId,
            label: `${badge}. ${cleanTitle.slice(0, 16)}${cleanTitle.length > 16 ? "…" : ""}`,
          });

          return `
            <details open id="${tpId}" class="topic-card" data-section-title="${escapeHtml(sec.title)}" data-topic-title="${escapeHtml(cleanTitle)}">
              <summary><h3 class="topic-card-title">
                <span class="topic-num-badge">${escapeHtml(badge)}</span>
                <span>${inlineFormat(cleanTitle)}</span>
                <button type="button" class="inline-ask-btn" data-quick-ask="topic" title="引用此话题向 AI 追问">💬 追问</button>
              </h3></summary>
              <div class="digest-body">${render(tpMd)}</div>
            </details>
          `;
        })
        .join("\n");

      htmlParts.push(`
        <details open id="${secId}" class="digest-section ${secClass}" data-section-title="${escapeHtml(sec.title)}">
          <summary><h2 class="digest-section-title">${inlineFormat(sec.title)}</h2></summary>
          <div class="topics-stack">${topicCardsHtml}</div>
        </details>
      `);
    } else {
      let bodyHtml = render(bodyMd);
      if (secClass === "sec-questions") {
        // 在「❓ 待跟进的好问题」每条列表项末尾自动挂上「💬 追问」快捷按钮
        bodyHtml = bodyHtml.replace(
          /<li>([\s\S]*?)<\/li>/g,
          '<li><span class="question-item-text">$1</span><button type="button" class="inline-ask-btn" data-quick-ask="question" title="直接引用此问题向 AI 提问">💬 追问</button></li>'
        );
      }
      const foldable = secClass === "sec-featured" || secClass === "sec-insights";
      const tag = foldable ? "details" : "section";
      const heading = `<h2 class="digest-section-title">${inlineFormat(sec.title)}</h2>`;
      htmlParts.push(`
        <${tag} ${foldable ? "open " : ""}id="${secId}" class="digest-section ${secClass}" data-section-title="${escapeHtml(sec.title)}">
          ${foldable ? `<summary>${heading}</summary>` : heading}
          <div class="digest-body">${bodyHtml}</div>
        </${tag}>
      `);
    }
  });

  return { html: htmlParts.join("\n"), toc };
}
