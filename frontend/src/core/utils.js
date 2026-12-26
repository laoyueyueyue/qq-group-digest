export function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function parseNumberOr(raw, fallback) {
  if (raw === "" || raw === null || raw === undefined) return fallback;
  const num = Number(raw);
  return Number.isFinite(num) ? num : fallback;
}

export function parseSenderList(raw) {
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

export function getAvatarStyle(name) {
  let h = 0;
  const s = String(name || "群");
  for (let i = 0; i < s.length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
  return AVATAR_PALETTE[Math.abs(h) % AVATAR_PALETTE.length];
}

export function splitSearchSnippet(text, keywords) {
  const terms = Array.isArray(keywords) ? keywords : [keywords];
  const pattern = [...new Set(terms.filter(term => typeof term === "string" && term.trim()))]
    .sort((a, b) => b.length - a.length)
    .map(term => term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .join("|");
  return pattern ? text.split(new RegExp(`(${pattern})`, "gi")) : [text];
}

export function formatSourceText(text, keyword) {
  let s = escapeHtml(text);
  s = s.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/(\[[^\]<>]{1,8}\])/g, '<span class="qq-face-tag">$1</span>');
  if (keyword) {
    const escapedKw = keyword.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp(`(${escapedKw})`, "gi");
    s = s
      .split(/(<[^>]+>)/g)
      .map((part) => (part.startsWith("<") ? part : part.replace(re, "<mark>$1</mark>")))
      .join("");
  }
  return s;
}

export function isBareImagePlaceholder(text) {
  const c = String(text || "").trim();
  if (!c) return true;
  return /^(?:\s|\[图片[^\]]*\])+$/.test(c);
}

export function isBareAudioPlaceholder(text) {
  const c = String(text || "").trim();
  if (!c) return true;
  return /^(?:\s|\[语音\])+$/.test(c);
}

export function isBareMediaPlaceholder(text) {
  const c = String(text || "").trim();
  if (!c) return true;
  return /^(?:\s|\[图片[^\]]*\]|\[语音\])+$/.test(c);
}

export function isNoiseMessage(m) {
  if (Array.isArray(m?.media) && m.media.length > 0) return false;
  if (typeof m.is_noise === "boolean") return m.is_noise;
  const c = String(m.content || "").trim();
  if (!c) return true;
  if (m.reply_preview || m.extracted_links) return false;
  return /^(?:\s|\[表情\]|\[图片\]|[^\x00-\x7f\u4e00-\u9fff]{0,4}\[[^\]]{1,8}\])+$/.test(c);
}

export function buildSenderCounts(items) {
  const map = new Map();
  for (const m of items || []) {
    const name = String(m.sender_name || "群友");
    map.set(name, (map.get(name) || 0) + 1);
  }
  return Array.from(map.entries())
    .map(([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

export async function copyToClipboard(txt) {
  try {
    await navigator.clipboard.writeText(txt);
    return true;
  } catch (_) {
    return false;
  }
}
