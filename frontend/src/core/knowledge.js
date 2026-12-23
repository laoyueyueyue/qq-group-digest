import { ref } from "vue";
import { openQuoteAskDrawer } from "./store";

export const kinds = {
  message: "聊天消息",
  summary: "日报",
  citation: "原话摘录",
  qa: "问答",
  synthesis: "知识整合",
  media: "图片",
};
export const editor = ref(null);
export const evidence = ref(null);
export const favoritesVersion = ref(0);

export function collect(kind, id, title, preview, extra = {}) {
  editor.value = {
    kind, source_id: id, title: (title || preview || "").trim().slice(0, 100),
    preview, category: "", tags: [], note: "", ...extra,
  };
}

export function collectMessage(m) {
  collect("message", m.id, m.content.split("\n")[0], m.content);
}

export function collectMedia(media) {
  if (!media?.id) return;
  const title = media.original_name || (media.sender_name ? `${media.sender_name} 的聊天图片` : "聊天图片");
  const preview = media.sender_name ? `${media.sender_name} 发送的图片（收藏后永久免疫过期清理）` : "聊天图片（收藏后永久免疫过期清理）";
  collect("media", media.id, title, preview, { mediaUrl: media.url });
}

export function showCitation(archive, citation) {
  evidence.value = {
    ...citation, group_id: archive.group_id, group_name: archive.group_name,
    summary_id: archive.id, citation_id: citation.id,
  };
}

export function showContext(item) {
  evidence.value = {
    message_row: item.message_row, group_id: item.group_ids[0], summary_id: item.summary_id,
    group_name: item.source_label, excerpt: item.content, sent_at: item.source_ts,
  };
}

export function askAbout(item) {
  evidence.value = null;
  openQuoteAskDrawer({
    groupIds: item.group_ids,
    summaryId: item.summary_id || null,
    quotedText: item.content.length > 4000 ? item.content.slice(0, 4000) + "…（仅引用前 4000 字）" : item.content,
    quoteSection: item.source_label,
    sourceType: item.summary_id ? "summary_quote" : item.group_ids.length === 1 ? "group_qa" : "cross_group_qa",
    contextMode: item.group_ids.length === 1 ? "hybrid" : "cross_group",
  });
}
