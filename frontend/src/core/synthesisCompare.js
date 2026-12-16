import { api } from "@/core/api";
import { showCitation } from "@/core/knowledge";
import { renderMarkdown } from "@/core/markdown";
import { isComparePinned, pinCompareItem, unpinCompareItem, updateCompareItem } from "@/core/reading";
import { escapeHtml } from "@/core/utils";

export const SYNTHESIS_KIND_LABELS = {
  summary: "日报",
  favorite: "收藏",
  qa: "问答",
};

export function cleanExcerptText(text) {
  return String(text || "")
    .replace(/(^|\s)#{1,6}\s+/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

export function renderFallbackSnapshotHtml(src) {
  const clean = cleanExcerptText(src?.source_excerpt || "");
  const note =
    src?.exists === false
      ? '<p class="small muted">（原记录已删除，以下为生成整合时保留的摘要快照）</p>'
      : "";
  return `${note}<p>${escapeHtml(clean || "（无摘要快照）")}</p>`;
}

export function synthesisSourceCompareKey(synthesisId, refKey) {
  return `synthesis:${synthesisId}:src-${refKey}`;
}

/**
 * 将知识整合的引用来源（日报/问答/收藏或已删快照）加载完整原文并钉入右侧对照栏。
 */
export async function pinSynthesisSourceToCompare(rec, src) {
  if (!rec || !src) return;
  const key = synthesisSourceCompareKey(rec.id, src.ref_key);
  if (isComparePinned(key)) {
    unpinCompareItem(key);
    return;
  }

  const baseAction =
    src.exists && src.source_kind === "summary"
      ? { type: "archive", id: src.source_id }
      : src.exists && src.source_kind === "qa"
        ? { type: "qa", id: src.source_id }
        : { type: "synthesis", id: rec.id, anchorId: `syn-src-${src.ref_key}` };

  const baseMeta = `${SYNTHESIS_KIND_LABELS[src.source_kind] || src.source_kind} · ${src.source_date || ""}`;

  // 先立即展开占位，避免用户点击后等待卡顿
  pinCompareItem({
    key,
    kind: "source",
    badge: `[${src.ref_key}]`,
    title: src.source_title || src.ref_key,
    meta: baseMeta,
    html: src.exists
      ? '<p class="small muted">⏳ 正在加载完整原文内容…</p>'
      : renderFallbackSnapshotHtml(src),
    plainText: cleanExcerptText(src.source_excerpt || ""),
    sourceAction: baseAction,
  });

  if (!src.exists) return;

  try {
    if (src.source_kind === "summary") {
      const archive = await api(`/api/archives/${src.source_id}`);
      const byQuote = new Map(
        (archive.citations || []).map((c) => [
          c.anchor.replace(/^>\s*/, "").replace(/\t/g, "  ").trim(),
          c,
        ])
      );
      updateCompareItem(key, {
        title: `${archive.group_name} · ${archive.summary_date}`,
        meta: `原日报 · ${archive.message_count || 0} 条消息`,
        html: renderMarkdown(archive.content || "", byQuote),
        plainText: archive.content || "",
        onContentClick(ev) {
          const cite = ev.target?.closest?.("[data-citation]");
          if (!cite) return;
          const refItem = (archive.citations || []).find(
            (c) => c.id === Number(cite.dataset.citation)
          );
          if (refItem) showCitation(archive, refItem);
        },
      });
    } else if (src.source_kind === "qa") {
      const qa = await api(`/api/qa/sessions/${src.source_id}`);
      const turnsHtml = (qa.messages || [])
        .map((m) =>
          m.role === "user"
            ? `<blockquote><p><strong>🙋 提问：</strong>${escapeHtml(m.content || "").replace(/\n/g, "<br>")}</p></blockquote>`
            : renderMarkdown(m.content || "")
        )
        .join("\n");
      const plain = (qa.messages || [])
        .map((m) => `${m.role === "user" ? "提问" : "回答"}：\n${m.content || ""}`)
        .join("\n\n");
      updateCompareItem(key, {
        title: qa.title || src.source_title || src.ref_key,
        meta: `原问答 · ${(qa.messages || []).length} 条消息`,
        html: turnsHtml || renderFallbackSnapshotHtml(src),
        plainText: plain || cleanExcerptText(src.source_excerpt || ""),
      });
    } else if (src.source_kind === "favorite") {
      const listRes = await api("/api/favorites?limit=100");
      const fav = (listRes?.items || []).find((f) => f.id === src.source_id);
      if (fav) {
        const noteHtml = fav.note
          ? `<blockquote><p><strong>📝 备注：</strong>${escapeHtml(fav.note).replace(/\n/g, "<br>")}</p></blockquote>`
          : "";
        updateCompareItem(key, {
          title: fav.title || src.source_title || src.ref_key,
          meta: `知识收藏 · ${fav.category || src.source_date || ""}`,
          html: `${noteHtml}${renderMarkdown(fav.content || "")}`,
          plainText: [fav.note ? `备注：${fav.note}` : "", fav.content || ""].filter(Boolean).join("\n\n"),
        });
      } else {
        updateCompareItem(key, { html: renderFallbackSnapshotHtml(src) });
      }
    }
  } catch (err) {
    updateCompareItem(key, {
      html: `<p class="small kb-error">加载完整原文失败（${escapeHtml(err.message || "未知错误")}），已回退摘要：</p>${renderFallbackSnapshotHtml(src)}`,
    });
  }
}
