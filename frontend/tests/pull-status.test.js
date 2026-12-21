import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { createSSRApp } from "vue";
import { renderToString } from "vue/server-renderer";
import { buildPullTaskView, isPullTaskIncomplete, isPullTaskTerminal } from "../src/core/pullStatus.js";

const root = fileURLToPath(new URL("../", import.meta.url));

test("补抓任务状态判定：api_error 与 reached_cap 必须提示未完全补齐警告而非绿色成功", () => {
  assert.equal(isPullTaskTerminal("running"), false);
  assert.equal(isPullTaskTerminal("done"), true);
  assert.equal(isPullTaskTerminal("partial"), true);
  assert.equal(isPullTaskTerminal("cancelled"), true);
  assert.equal(isPullTaskTerminal("failed"), true);

  const partialApi = buildPullTaskView({
    status: "partial",
    mode: "gap",
    group_name: "高活跃技术群",
    pages: 3,
    fetched: 240,
    inserted: 180,
    max_count: 5000,
    stop_reason: "api_error",
    incomplete: true,
    message: "⚠️ 补抓未完全补齐（已保存已拉取部分）· 共 3 页：拉取 240 条，新增入库 180 条",
  });
  assert.equal(partialApi.tone, "warning");
  assert.equal(partialApi.incomplete, true);
  assert.equal(partialApi.toastType, "warning");
  assert.match(partialApi.title, /未完全补齐/);
  assert.match(partialApi.badgeText, /未完全补齐（已保存已拉取部分）/);
  assert.match(partialApi.toastMessage, /未完全补齐（已保存已拉取部分）/);
  assert.ok(partialApi.pct < 100);

  const partialCap = buildPullTaskView({
    status: "done",
    mode: "catchup",
    group_name: "上限群",
    pages: 63,
    fetched: 5000,
    inserted: 4950,
    max_count: 5000,
    result: { stop_reason: "reached_cap", incomplete: true },
    message: "已达到单次上限 5000 条",
  });
  assert.equal(isPullTaskIncomplete(partialCap), true);
  assert.equal(partialCap.tone, "warning");
  assert.equal(partialCap.toastType, "warning");
  assert.match(partialCap.toastMessage, /未完全补齐（已保存已拉取部分）/);

  const doneOk = buildPullTaskView({
    status: "done",
    mode: "all",
    group_name: "全部监听群",
    pages: 4,
    fetched: 200,
    inserted: 65,
    max_count: 5000,
    incomplete: false,
    message: "全部群补抓完成（共 2 个群）：累计拉取 200 条，新增入库 65 条",
  });
  assert.equal(doneOk.tone, "success");
  assert.equal(doneOk.toastType, "success");
  assert.equal(doneOk.pct, 100);
});

test("TaskBannerStack 与 ToastContainer 能正确渲染未完全补齐的警告样式", async (t) => {
  const server = await createServer({
    root,
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  const load = (p) => server.ssrLoadModule("/src/" + p);

  const { store } = await load("core/store.js");
  const { default: TaskBannerStack } = await load("components/TaskBannerStack.vue");
  const { default: ToastContainer } = await load("components/ToastContainer.vue");

  store.activeTasks.splice(0, store.activeTasks.length, {
    task_id: "pull_warn_1",
    kind: "pull",
    status: "partial",
    tone: "warning",
    incomplete: true,
    title: "⚠️ 断层回填未完全补齐「测试群」",
    badgeText: "未完全补齐（已保存已拉取部分）",
    stepText: "第 2 页 · 新增 80 条",
    message: "⚠️ 补抓未完全补齐（已保存已拉取部分）：后续翻页接口返回异常",
    pct: 32,
  });
  store.toasts.splice(0, store.toasts.length, {
    id: 1,
    type: "warning",
    msg: "⚠️ 未完全补齐（已保存已拉取部分）",
  });

  const bannerHtml = await renderToString(createSSRApp(TaskBannerStack));
  assert.match(bannerHtml, /task-warning/);
  assert.match(bannerHtml, /未完全补齐（已保存已拉取部分）/);

  const toastHtml = await renderToString(createSSRApp(ToastContainer));
  assert.match(toastHtml, /toast-warning/);
  assert.match(toastHtml, /未完全补齐（已保存已拉取部分）/);
});
