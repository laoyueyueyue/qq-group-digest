import { api } from "./api";

const indexes = new Map();
const pending = new Map();

export function invalidateMiniIndex() {
  indexes.clear();
  pending.clear();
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
        expires: Date.now() + 60000,
      });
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
