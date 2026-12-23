import { api } from "./api";
import { syncAsrQueueStatus } from "./store";

const MAX_BATCH_IDS = 150;

let pollIntervalMs = 2500;
let pollTimer = null;
let pollInFlight = false;
const subscribers = new Map(); // mediaId -> Set<(entry) => void>

function stopTimerIfIdle() {
  if (subscribers.size === 0 && pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function ensureTimerRunning() {
  if (subscribers.size > 0 && pollTimer === null) {
    pollTimer = setInterval(() => {
      pollAsrStatusesNow();
    }, pollIntervalMs);
  }
}

export function setAsrPollInterval(ms) {
  const next = Math.max(50, Number(ms) || 2500);
  pollIntervalMs = next;
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
    ensureTimerRunning();
  }
}

export function getSubscribedAsrIds() {
  return Array.from(subscribers.keys());
}

export function resetAsrPoller() {
  subscribers.clear();
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  pollInFlight = false;
  pollIntervalMs = 2500;
}

export function subscribeAsrStatus(mediaId, callback) {
  const id = Number(mediaId);
  if (!Number.isFinite(id) || id <= 0 || typeof callback !== "function") {
    return () => {};
  }
  let set = subscribers.get(id);
  if (!set) {
    set = new Set();
    subscribers.set(id, set);
  }
  set.add(callback);
  ensureTimerRunning();

  let active = true;
  return () => {
    if (!active) return;
    active = false;
    const cur = subscribers.get(id);
    if (cur) {
      cur.delete(callback);
      if (cur.size === 0) subscribers.delete(id);
    }
    stopTimerIfIdle();
  };
}

export async function pollAsrStatusesNow() {
  if (pollInFlight || subscribers.size === 0) return null;
  const ids = Array.from(subscribers.keys()).slice(0, MAX_BATCH_IDS);
  if (!ids.length) return null;

  pollInFlight = true;
  try {
    const data = await api(`/api/media/asr-status?ids=${ids.join(",")}`);
    if (!data || typeof data !== "object") return null;

    syncAsrQueueStatus(data);

    const byId = new Map();
    if (data.by_id && typeof data.by_id === "object") {
      for (const [k, v] of Object.entries(data.by_id)) {
        const num = Number(k);
        if (num > 0 && v) byId.set(num, v);
      }
    }
    if (Array.isArray(data.items)) {
      for (const entry of data.items) {
        const num = Number(entry?.id);
        if (num > 0) byId.set(num, entry);
      }
    }

    for (const id of ids) {
      const entry = byId.get(id);
      if (!entry) continue;
      const cbs = subscribers.get(id);
      if (!cbs || !cbs.size) continue;
      for (const fn of Array.from(cbs)) {
        try {
          fn(entry);
        } catch (_) {}
      }
    }
    return data;
  } catch (_) {
    return null;
  } finally {
    pollInFlight = false;
    stopTimerIfIdle();
  }
}
