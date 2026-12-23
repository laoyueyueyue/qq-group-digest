import { reactive } from "vue";

export const audioPlayerState = reactive({
  activeKey: "",
  url: "",
  playing: false,
  loading: false,
  currentTime: 0,
  duration: 0,
  error: "",
});

let audioEl = null;
let audioFactory = () => (typeof Audio !== "undefined" ? new Audio() : null);

export function setAudioFactory(fn) {
  stopAudio();
  audioEl = null;
  audioFactory = typeof fn === "function" ? fn : () => (typeof Audio !== "undefined" ? new Audio() : null);
}

export function getAudioKey(item) {
  if (!item) return "";
  if (item.id != null && item.id !== "") return `media:${item.id}`;
  return String(item.url || "").trim();
}

export function formatAudioDuration(sec) {
  const n = Number(sec || 0);
  if (!Number.isFinite(n) || n <= 0) return "语音";
  const total = Math.max(1, Math.round(n));
  if (total < 60) return `${total}"`;
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}'${String(s).padStart(2, "0")}"`;
}

export function formatAudioClock(sec) {
  const n = Number(sec || 0);
  if (!Number.isFinite(n) || n < 0) return "0:00";
  const total = Math.floor(n);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function ensureAudioElement() {
  if (audioEl) return audioEl;
  const el = audioFactory();
  if (!el) return null;
  el.preload = "metadata";

  const onLoaded = () => {
    if (Number.isFinite(el.duration) && el.duration > 0) {
      audioPlayerState.duration = el.duration;
    }
    audioPlayerState.loading = false;
  };
  const onTimeUpdate = () => {
    audioPlayerState.currentTime = Number(el.currentTime || 0);
    if (Number.isFinite(el.duration) && el.duration > 0) {
      audioPlayerState.duration = el.duration;
    }
  };
  const onPlay = () => {
    audioPlayerState.playing = true;
    audioPlayerState.loading = false;
    audioPlayerState.error = "";
  };
  const onPause = () => {
    audioPlayerState.playing = false;
    audioPlayerState.loading = false;
  };
  const onEnded = () => {
    audioPlayerState.playing = false;
    audioPlayerState.loading = false;
    audioPlayerState.currentTime = 0;
  };
  const onWaiting = () => {
    if (audioPlayerState.playing) audioPlayerState.loading = true;
  };
  const onError = () => {
    audioPlayerState.playing = false;
    audioPlayerState.loading = false;
    audioPlayerState.error = "音频加载或解码失败";
  };

  if (typeof el.addEventListener === "function") {
    el.addEventListener("loadedmetadata", onLoaded);
    el.addEventListener("durationchange", onLoaded);
    el.addEventListener("timeupdate", onTimeUpdate);
    el.addEventListener("play", onPlay);
    el.addEventListener("pause", onPause);
    el.addEventListener("ended", onEnded);
    el.addEventListener("waiting", onWaiting);
    el.addEventListener("error", onError);
  }
  audioEl = el;
  return audioEl;
}

export function stopAudio() {
  if (audioEl) {
    try {
      audioEl.pause();
      audioEl.currentTime = 0;
    } catch (_) {}
  }
  audioPlayerState.activeKey = "";
  audioPlayerState.url = "";
  audioPlayerState.playing = false;
  audioPlayerState.loading = false;
  audioPlayerState.currentTime = 0;
  audioPlayerState.duration = 0;
  audioPlayerState.error = "";
}

export async function toggleAudio(item) {
  const key = getAudioKey(item);
  const url = String(item?.url || "").trim();
  if (!key || !url) return false;

  const el = ensureAudioElement();
  if (!el) return false;

  // 点击正在播放的同一条语音 -> 暂停
  if (audioPlayerState.activeKey === key) {
    if (audioPlayerState.playing) {
      el.pause();
      audioPlayerState.playing = false;
      return true;
    }
    audioPlayerState.error = "";
    audioPlayerState.loading = true;
    try {
      const p = el.play();
      if (p && typeof p.then === "function") await p;
      audioPlayerState.playing = true;
      audioPlayerState.loading = false;
      return true;
    } catch (_) {
      audioPlayerState.playing = false;
      audioPlayerState.loading = false;
      audioPlayerState.error = "浏览器阻止了播放或音频无法解码";
      return false;
    }
  }

  // 切换到新语音 -> 立即暂停旧语音并加载新音轨
  try {
    el.pause();
  } catch (_) {}

  audioPlayerState.activeKey = key;
  audioPlayerState.url = url;
  audioPlayerState.currentTime = 0;
  audioPlayerState.duration = Number(item?.duration_sec || 0);
  audioPlayerState.error = "";
  audioPlayerState.loading = true;
  audioPlayerState.playing = false;

  el.src = url;
  if (typeof el.load === "function") el.load();

  try {
    const p = el.play();
    if (p && typeof p.then === "function") await p;
    audioPlayerState.playing = true;
    audioPlayerState.loading = false;
    return true;
  } catch (_) {
    audioPlayerState.playing = false;
    audioPlayerState.loading = false;
    audioPlayerState.error = "音频播放失败";
    return false;
  }
}

export function seekAudio(item, ratio) {
  const key = getAudioKey(item);
  const clamped = Math.max(0, Math.min(1, Number(ratio) || 0));
  if (!key) return false;

  const el = ensureAudioElement();
  if (!el) return false;

  if (audioPlayerState.activeKey !== key) {
    const url = String(item?.url || "").trim();
    if (!url) return false;
    try {
      el.pause();
    } catch (_) {}
    audioPlayerState.activeKey = key;
    audioPlayerState.url = url;
    audioPlayerState.duration = Number(item?.duration_sec || 0);
    audioPlayerState.error = "";
    el.src = url;
    if (typeof el.load === "function") el.load();
  }

  const total =
    Number.isFinite(el.duration) && el.duration > 0
      ? el.duration
      : Number(audioPlayerState.duration || item?.duration_sec || 0);
  if (total <= 0) return false;

  const nextTime = total * clamped;
  try {
    el.currentTime = nextTime;
  } catch (_) {}
  audioPlayerState.currentTime = nextTime;
  return true;
}
