import { ref } from "vue";
import { api } from "./api";

const indexes = new Map();
const pending = new Map();

export const miniIndexVersion = ref(0);

export function invalidateMiniIndex() {
  indexes.clear();
  pending.clear();
  miniIndexVersion.value += 1;
}

export function ensureMiniIndex(groupId) {
  const gid = String(groupId || "");
  if (!gid || Date.now() < (indexes.get(gid)?.expires || 0)) return Promise.resolve();
  if (pending.has(gid)) return pending.get(gid);
  const promise = api("/api/profiles/mini-index?group_id=" + encodeURIComponent(gid))
    .then((data) => {
      if (pending.get(gid) !== promise) return;
      indexes.set(gid, {
        members: new Map(Object.entries(data.by_sender_id?.[gid] || {})),
        names: new Map(Object.entries(data.by_name?.[gid] || {})),
        ambiguous: new Set(data.ambiguous_names?.[gid] || []),
        expires: Date.now() + 60000,
      });
      miniIndexVersion.value += 1;
    })
    .catch(() => {}) // 迷你卡加载失败不影响阅读
    .finally(() => {
      if (pending.get(gid) === promise) pending.delete(gid);
    });
  pending.set(gid, promise);
  return promise;
}

export function lookupMiniProfile(groupId, { senderId, name }) {
  const index = indexes.get(String(groupId));
  if (!index || Date.now() >= index.expires) return null;
  const sid = String(senderId || "").trim() || index.names.get(String(name || "").trim());
  return index.members.get(sid) || null;
}

export function getMiniNameMap(groupId) {
  const index = indexes.get(String(groupId || ""));
  if (!index || Date.now() >= index.expires || !index.names.size) return null;
  // 已建档成员优先，其次按发言数降序，最后按名称长度降序，保证长昵称与核心群友优先匹配
  const entries = [...index.names.entries()].sort(([nameA, sidA], [nameB, sidB]) => {
    const mA = index.members.get(sidA);
    const mB = index.members.get(sidB);
    const profDiff = Number(Boolean(mB?.has_profile ?? mB?.id)) - Number(Boolean(mA?.has_profile ?? mA?.id));
    if (profDiff !== 0) return profDiff;
    const cntDiff = Number(mB?.msg_count || 0) - Number(mA?.msg_count || 0);
    if (cntDiff !== 0) return cntDiff;
    return nameB.length - nameA.length;
  });
  return new Map(entries);
}

export function isAmbiguousMiniName(groupId, name) {
  const index = indexes.get(String(groupId || ""));
  if (!index || Date.now() >= index.expires) return false;
  return Boolean(index.ambiguous?.has(String(name || "").trim()));
}

function isMemberBlocked(blockedSenders, senderId, name) {
  if (!blockedSenders?.length) return false;
  const set = new Set(blockedSenders.map((x) => String(x || "").trim()).filter(Boolean));
  if (senderId && set.has(senderId)) return true;
  if (name && !/^\d+$/.test(name) && set.has(name)) return true;
  return false;
}

export function resolveMiniCardItem(groupId, { senderId = "", name = "", blockedSenders = [] } = {}) {
  const gid = String(groupId || "").trim();
  const cleanSid = String(senderId || "").trim();
  const cleanName = String(name || "").trim();
  if (!gid || (!cleanSid && !cleanName)) return null;

  const found = lookupMiniProfile(gid, { senderId: cleanSid, name: cleanName });
  if (found) {
    const hasProfile =
      typeof found.has_profile === "boolean"
        ? found.has_profile
        : Boolean(
            found.id != null ||
              found.one_liner ||
              (found.tags && found.tags.length) ||
              (found.facts && found.facts.length)
          );
    return {
      ...found,
      group_id: String(found.group_id || gid),
      sender_id: String(found.sender_id || cleanSid || "").trim(),
      display_name: String(found.display_name || cleanName || found.sender_id || "群友").trim(),
      has_profile: hasProfile,
      tags: Array.isArray(found.tags) ? found.tags : [],
      user_tags: Array.isArray(found.user_tags) ? found.user_tags : [],
      facts: Array.isArray(found.facts) ? found.facts : [],
      user_note: String(found.user_note || "").trim(),
      effective_msgs: Number(found.effective_msgs || 0),
      msg_count: Number(found.msg_count || 0),
      ambiguous: false,
      fallback: false,
    };
  }

  if (isMemberBlocked(blockedSenders, cleanSid, cleanName)) return null;

  const ambiguous = !cleanSid && isAmbiguousMiniName(gid, cleanName);
  return {
    id: null,
    has_profile: false,
    group_id: gid,
    sender_id: cleanSid || (ambiguous ? "" : cleanName),
    display_name: cleanName || cleanSid,
    one_liner: "",
    tags: [],
    user_tags: [],
    user_note: "",
    has_cross_group: false,
    effective_msgs: 0,
    msg_count: 0,
    facts: [],
    ambiguous,
    fallback: true,
  };
}

/**
 * 计算悬浮画像卡在视口内的最优坐标：
 * - 优先贴近触发词下方左对齐弹出；
 * - 靠近底边缘时自动向上翻转；
 * - 靠近右边缘时自动向左翻转对齐触发词右缘；
 * - 始终保证卡片完整留在可视窗口内不被裁切。
 */
export function computeMiniCardPosition(anchorRect, cardSize, viewport, { gap = 8, margin = 10 } = {}) {
  const vw = Math.max(200, Number(viewport?.width) || 1280);
  const vh = Math.max(200, Number(viewport?.height) || 800);
  const cw = Math.max(1, Number(cardSize?.width) || 336);
  const ch = Math.max(1, Number(cardSize?.height) || 220);

  const aLeft = Number(anchorRect?.left) || 0;
  const aRight = Number(anchorRect?.right ?? aLeft + (Number(anchorRect?.width) || 0));
  const aTop = Number(anchorRect?.top) || 0;
  const aBottom = Number(anchorRect?.bottom ?? aTop + (Number(anchorRect?.height) || 0));

  const spaceBelow = vh - aBottom - margin;
  const spaceAbove = aTop - margin;
  let placementY = "bottom";
  let rawTop = aBottom + gap;
  if (ch + gap > spaceBelow && (ch + gap <= spaceAbove || spaceAbove > spaceBelow)) {
    placementY = "top";
    rawTop = aTop - ch - gap;
  }
  const maxTop = Math.max(margin, vh - ch - margin);
  const top = Math.round(Math.max(margin, Math.min(maxTop, rawTop)));

  let placementX = "right";
  let rawLeft = aLeft;
  if (aLeft + cw + margin > vw) {
    placementX = "left";
    rawLeft = aRight - cw;
  }
  const maxLeft = Math.max(margin, vw - cw - margin);
  const left = Math.round(Math.max(margin, Math.min(maxLeft, rawLeft)));

  return { top, left, placementY, placementX };
}
