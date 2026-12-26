import { computed, onScopeDispose, ref } from "vue";
import { api } from "./api.js";
import { copyToClipboard } from "./utils.js";

const messages = {
  idle: "尚未识别，可在本机离线识别。",
  queued: "已排队，等待识别…",
  processing: "正在本机识别…",
  done: "识别完成",
  empty: "未识别到文字",
  failed: "识别失败，请检查本地 OCR 引擎或图片后重试。",
};

// Notify only mounted consumers. No image text is retained by the publisher.
const listeners = new Set();
export function onImageOcrResult(listener) {
  listeners.add(listener);
  onScopeDispose(() => listeners.delete(listener));
}

// Each keyed panel owns one image and at most one pending request or timer.
export function useImageOcr(media) {
  const controller = new AbortController();
  const { signal } = controller;
  let timer;
  const pending = ref("");
  const error = ref("");
  const copyHint = ref("");
  const active = computed(() => ["queued", "processing"].includes(media.ocr_status));
  const busy = computed(() => !!pending.value || active.value);
  const message = computed(() => {
    if (error.value === "submit") return "提交识别失败，请检查图片和设置中的本地 OCR 引擎。";
    if (error.value === "refresh") return "读取识别状态失败，请重试。";
    return pending.value || messages[media.ocr_status];
  });
  const action = computed(() => {
    if (error.value) return "重试";
    if (media.ocr_status === "idle") return "开始识别";
    return media.ocr_status === "failed" ? "重试识别" : "重新识别";
  });

  async function request(submit = false) {
    if (signal.aborted || pending.value || (submit && active.value)) return;
    clearTimeout(timer);
    const force = error.value === "submit" || media.ocr_status !== "idle";
    error.value = "";
    pending.value = submit ? "正在提交…" : active.value ? messages[media.ocr_status] : "正在读取状态…";
    if (submit) copyHint.value = "";
    const id = encodeURIComponent(media.id);
    try {
      const result = submit
        ? await api(`/api/media/${id}/ocr`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ force }),
            signal,
          })
        : await api(`/api/media/ocr-status?ids=${id}`, { signal, cache: "no-store" });
      if (signal.aborted) return;
      const sameImage = (item) => item && String(item.id) === String(media.id);
      const item = submit ? result?.media : result?.items?.find(sameImage);
      if (!sameImage(item) || !Object.hasOwn(messages, item.ocr_status) || (submit && !result.ok)) {
        throw new Error("Invalid OCR response");
      }
      media.ocr_text = item.ocr_status === "empty" ? "" : String(item.ocr_text || "");
      media.ocr_error = String(item.ocr_error || "");
      media.ocr_status = item.ocr_status;
      if (["done", "empty"].includes(media.ocr_status)) {
        for (const listener of listeners) listener(media);
      }
      if (active.value) timer = setTimeout(() => request(), 1500);
    } catch {
      // Backend exceptions may contain private file paths.
      if (!signal.aborted) error.value = submit ? "submit" : "refresh";
    } finally {
      if (!signal.aborted) pending.value = "";
    }
  }

  async function copy() {
    const text = media.ocr_text;
    if (!text) return;
    const ok = await copyToClipboard(text);
    if (!signal.aborted && text === media.ocr_text) copyHint.value = ok ? "已复制" : "复制失败，请手动选择文字";
  }

  onScopeDispose(() => {
    clearTimeout(timer);
    controller.abort();
  });
  request();
  return { message, action, busy, error, copy, copyHint, run: () => request(error.value !== "refresh") };
}
