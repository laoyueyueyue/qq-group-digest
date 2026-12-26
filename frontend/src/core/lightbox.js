import { reactive } from "vue";

export const lightboxState = reactive({
  open: false,
  items: [],
  index: 0,
});

export function normalizeMediaEntry(m, meta = {}) {
  if (!m) return null;
  const id = m.id ?? null;
  const url = String(m.url || (id != null ? `/api/media/files/${id}` : "")).trim();
  if (!url) return null;
  return {
    id,
    url,
    group_id: m.group_id ?? meta.group_id ?? "",
    message_id: m.message_id ?? meta.message_id ?? "",
    media_index: Number(m.media_index || 0),
    media_type: m.media_type || "image",
    mime_type: m.mime_type || "",
    file_size: Number(m.file_size || 0),
    width: Number(m.width || 0),
    height: Number(m.height || 0),
    duration_sec: Number(m.duration_sec || 0),
    original_name: String(m.original_name || "").split(/[\\/]/).pop(),
    keep_forever: Boolean(m.keep_forever),
    created_at: Number(m.created_at || 0),
    transcript_text: String(m.transcript_text || ""),
    analysis_model: String(m.analysis_model || ""),
    analyzed_at: Number(m.analyzed_at || 0),
    playable: m.playable !== false,
    asr_status: String(m.asr_status || (m.transcript_text ? "done" : "idle")),
    asr_error: String(m.asr_error || ""),
    ocr_text: String(m.ocr_text || ""),
    ocr_status: String(m.ocr_status || (m.ocr_text ? "done" : "idle")),
    ocr_error: String(m.ocr_error || ""),
    sender_name: m.sender_name || meta.sender_name || "",
    timestamp: Number(m.timestamp || meta.timestamp || m.created_at || 0),
  };
}

export function openLightbox(items, startIndex = 0) {
  const list = (items || [])
    .map((x) => normalizeMediaEntry(x))
    .filter((x) => x && x.media_type !== "audio");
  if (!list.length) return false;
  const clamped = Math.max(0, Math.min(list.length - 1, Number(startIndex) || 0));
  lightboxState.items = list;
  lightboxState.index = clamped;
  lightboxState.open = true;
  return true;
}

export function closeLightbox() {
  lightboxState.open = false;
}

export function stepLightbox(delta) {
  if (!lightboxState.open || lightboxState.items.length <= 1) return lightboxState.index;
  const next = Math.max(0, Math.min(lightboxState.items.length - 1, lightboxState.index + Number(delta || 0)));
  lightboxState.index = next;
  return next;
}

export function markMediaKept(mediaId) {
  const idNum = Number(mediaId);
  if (!idNum) return;
  for (const item of lightboxState.items) {
    if (Number(item.id) === idNum) {
      item.keep_forever = true;
    }
  }
}
