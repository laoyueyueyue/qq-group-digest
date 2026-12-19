import { onBeforeUnmount, ref } from "vue";
import { api, apiJson } from "./api";
import { invalidateMiniIndex } from "./profileMini";
import { showToast } from "./store";

export function useProfileTask(onComplete) {
  const task = ref(null);
  let timer, stopped = false;

  async function poll(tid) {
    if (stopped) return;
    try {
      const data = await api("/api/tasks/" + encodeURIComponent(tid));
      if (stopped) return;
      if (data.status === "running") {
        task.value = data;
        timer = setTimeout(() => poll(tid), 1300);
        return;
      }
      task.value = null;
      invalidateMiniIndex();
      showToast(data.error || data.message, data.error ? "error" : data.status === "done" ? "success" : "info");
      await onComplete?.(data);
    } catch (err) {
      task.value = null;
      showToast(err.message, "error");
    }
  }
  async function start(url, payload = {}) {
    if (task.value) return;
    task.value = { message: "正在启动…" };
    try {
      const result = await apiJson(url, "POST", payload);
      await poll(result.task_id);
    } catch (err) {
      task.value = null;
      showToast(err.message, "error");
    }
  }
  async function cancel() {
    if (!task.value?.task_id) return;
    try { await api("/api/tasks/" + task.value.task_id + "/cancel", { method: "POST" }); }
    catch (err) { showToast(err.message, "error"); }
  }
  onBeforeUnmount(() => { stopped = true; clearTimeout(timer); });
  return { task, start, cancel };
}
