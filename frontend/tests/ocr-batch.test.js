import { test } from "node:test";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import { effectScope, ref } from "vue";
import { useOcrBatch, reason } from "../src/core/ocrBatch.js";

const url = "/api/ocr/batch";
const tick = () => new Promise(resolve => setImmediate(resolve));
const idle = { job: null };
const scope = { group_id: "42", hours: 168, start_date: null, end_date: null, mode: "missing" };
const preview = { total: 10, done: 1, empty: 2, failed: 2, queued: 1, missing: 4,
  selected: 4, unique_images: 3, available: true, error: "" };
const job = (status, extra = {}) => ({ job: {
  ...scope, task_id: "a/b", group_name: "测试", status, total: 4, current: 2, done: 1,
  empty: 1, failed: 0, skipped: 0, cached: 1, message: "", error: "", errors: [],
  created_at: "2026-11-21", updated_at: "2026-11-22", eta_seconds: null, ...extra,
} });

function setup(t, ...responses) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const requests = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    requests.push([path, options.method || "GET", options.body && JSON.parse(options.body)]);
    const next = await responses.shift();
    if (next instanceof Error) throw next;
    return next instanceof Response ? next : new Response(JSON.stringify(next));
  });
  const groups = ref([{ group_id: 42, enabled: true }, { group_id: "2", enabled: false },
    { group_id: "3", enabled: true, save_images: false }]);
  const effects = effectScope();
  t.after(() => effects.stop());
  const batch = effects.run(() => useOcrBatch(() => groups.value));
  return { batch, requests, groups, effects, advance: async ms => { t.mock.timers.tick(ms); await tick(); } };
}

test("default preview, stale results, date boundaries and disabled groups", async t => {
  const old = Promise.withResolvers();
  const { batch, requests, groups, advance } = setup(t, idle, old.promise, preview,
    { ...preview, selected: 0 }, { ...preview, available: false });
  await batch.open();
  assert.deepEqual(requests[1], [url + "/preview", "POST", { ...scope, group_id: null }]);
  assert.equal(batch.groups.length, 1);
  batch.form.group_id = "42";
  await tick();
  assert.equal(batch.canStart, true);
  old.resolve({ ...preview, selected: 0 });
  await tick();
  assert.equal(batch.preview.selected, 4);
  batch.form.hours = "custom";
  assert.equal(batch.canStart, false);
  batch.form.start_date = "2026-11-10";
  batch.form.end_date = "2026-11-09";
  await batch.submit("start");
  assert.equal(requests.length, 3);
  batch.form.end_date = "2026-11-10";
  await tick();
  assert.deepEqual(requests[3][2], { ...scope, hours: 0, start_date: "2026-11-10", end_date: "2026-11-10" });
  assert.equal(batch.canStart, false);
  batch.form.hours = 0;
  await tick();
  assert.deepEqual(requests[4][2], { ...scope, hours: 0 });
  assert.equal(batch.canStart, false);
  groups.value = [];
  assert.match(batch.validation, /暂无/);
  await advance(60000);
  assert.equal(requests.length, 5);
});

test("one start, no body for commands, stale poll cannot overwrite pause, closed modal keeps polling", async t => {
  const old = Promise.withResolvers();
  const { batch, requests, advance } = setup(t, idle, preview, job("running"), old.promise,
    job("pausing"), job("paused"), job("paused"), job("running"), job("cancelling"), job("cancelled"));
  await batch.open(42);
  await tick();
  await Promise.all([batch.submit("start"), batch.submit("start")]);
  assert.deepEqual(requests[2], [url, "POST", scope]);
  await advance(2000);
  await batch.submit("pause");
  old.resolve(job("running"));
  await tick();
  assert.equal(batch.job.status, "pausing");
  batch.visible = false;
  await advance(2000);
  assert.equal(batch.job.status, "paused");
  await advance(10000);
  assert.equal(requests.length, 7);
  await batch.submit("resume");
  await batch.submit("cancel");
  await advance(2000);
  assert.equal(batch.job.status, "cancelled");
  await advance(60000);
  assert.equal(requests.length, 10);
  assert.deepEqual(requests.filter(r => r[1] === "POST").slice(2),
    ["pause", "resume", "cancel"].map(action => [url + "/a%2Fb/" + action, "POST", undefined]));
});

test("409 refreshes current job and failed-only retry preserves its custom scope", async t => {
  const dates = { hours: 0, start_date: "2026-10-10", end_date: "2026-11-10" };
  const { batch, requests, advance } = setup(t, idle, preview,
    new Response(JSON.stringify({ detail: "已有任务运行" }), { status: 409 }),
    job("running", dates), job("partial", { ...dates, current: 4, failed: 2 }), preview);
  await batch.open();
  await tick();
  await batch.submit("start");
  assert.equal(batch.active, true);
  assert.equal(batch.pending, "");
  assert.equal(requests[3][1], "GET");
  await advance(2000);
  assert.equal(batch.job.status, "partial");
  batch.retry();
  await tick();
  assert.deepEqual(requests.at(-1), [url + "/preview", "POST", { ...scope, ...dates, mode: "failed" }]);
  assert.equal(batch.canStart, true);
});

test("restore paused job on mount, reconnect after outage and clean up timer", async t => {
  const { batch, requests, advance, effects } = setup(t, job("paused"), new Error("http://private"), job("running"));
  await batch.sync();
  assert.equal(batch.active, true);
  await advance(10000);
  assert.match(batch.syncError, /无法同步/);
  await batch.submit("resume");
  assert.equal(requests.length, 2);
  await advance(5000);
  assert.equal(batch.job.status, "running");
  effects.stop();
  await advance(60000);
  assert.equal(requests.length, 3);
});

test("latest open wins and network or preview errors block start without leaking diagnostics", async t => {
  const old = Promise.withResolvers();
  const { batch, requests } = setup(t, old.promise, new Error("http://private"), idle, new Error("secret/path"), preview);
  const initial = batch.sync();
  await batch.open();
  old.resolve(job("running"));
  await initial;
  assert.equal(batch.job, null);
  assert.equal(batch.canStart, false);
  await batch.sync();
  await tick();
  assert.match(batch.previewError, /预检失败/);
  assert.doesNotMatch(batch.previewError, /secret/);
  await batch.submit("start");
  assert.equal(requests.length, 4);
  await batch.previewAgain();
  assert.equal(batch.canStart, true);
  assert.equal(reason("文件缺失 http://private"), "本地图片缺失或无法读取");
  assert.match(reason("批次进度已丢失或被替换，请重新预检。"), /新建批次/);
  assert.match(reason("无法读写识字进度，secret"), /磁盘空间/);
  assert.match(reason("图片文件过大"), /过大/);
});

test("render preview, progress, safe failures and retry from the shared batch state", async t => {
  const { createServer } = await import("vite");
  const { createSSRApp } = await import("vue");
  const { renderToString } = await import("vue/server-renderer");
  const server = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  const { batchKey } = await server.ssrLoadModule("/src/core/ocrBatch.js");
  const { default: modal } = await server.ssrLoadModule("/src/components/OcrBatchModal.vue");
  const { default: banner } = await server.ssrLoadModule("/src/components/OcrBatchBanner.vue");
  const { batch, advance } = setup(t, idle, preview, job("running"), job("partial", {
    failed: 2, current: 4, errors: [{ media_id: 1, reason: "文件缺失 /private/secret.png" }],
  }));
  const render = component => renderToString(createSSRApp(component).provide(batchKey, batch));
  await batch.open();
  await tick();
  assert.match(await render(modal), /按内容去重 3 张/);
  await batch.submit("start");
  assert.match(await render(banner), /管理任务/);
  assert.match(await render(modal), /暂停/);
  await advance(2000);
  const html = await render(modal);
  assert.match(html, /同范围重试失败/);
  assert.match(html, /本地图片缺失/);
  assert.doesNotMatch(html, /secret/);
  batch.dismissed = batch.job.task_id;
  assert.doesNotMatch(await render(banner), /查看结果/);
  batch.details = false;
  batch.preview = { ...preview, selected: 0, missing: 0 };
  assert.match(await render(modal), /只剩 2 张失败图片/);
});
