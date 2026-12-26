import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { effectScope, reactive } from "vue";
import { normalizeMediaEntry } from "../src/core/lightbox.js";
import { useImageOcr } from "../src/core/useImageOcr.js";
import { splitSearchSnippet } from "../src/core/utils.js";

const tick = () => new Promise(resolve => setImmediate(resolve));
const image = (ocr_status, ocr_text = "") => ({ id: 7, ocr_status, ocr_text });
const status = (...items) => ({ items });
const response = data => new Response(JSON.stringify(data));

function panel(t, ...results) {
  const scope = effectScope();
  t.after(() => scope.stop());
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push({ url, ...options });
    const next = results.shift();
    return next instanceof Response || next instanceof Promise ? next : response(next);
  });
  const media = reactive(normalizeMediaEntry({ id: 7, keep_forever: true }));
  const ui = scope.run(() => useImageOcr(media));
  return { media, ui, requests, scope };
}

test("refresh, submit once, poll only active OCR, copy exact text and force re-run", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const text = "<img src=x onerror=alert(1)>\n[搜索]+";
  const { requests, media, ui } = panel(t,
    status(image("idle")),
    { ok: true, media: image("queued") },
    status(image("processing")),
    status(image("done", text)),
    { ok: true, media: image("empty") }
  );
  await tick();
  assert.equal(requests[0].url, "/api/media/ocr-status?ids=7");
  assert.equal(ui.action.value, "开始识别");
  t.mock.timers.tick(5000);
  assert.equal(requests.length, 1);
  await Promise.all([ui.run(), ui.run()]);
  assert.equal(requests[1].url, "/api/media/7/ocr");
  assert.equal(requests[1].method, "POST");
  assert.deepEqual(JSON.parse(requests[1].body), { force: false });
  assert.match(ui.message.value, /排队/);
  await ui.run();
  assert.equal(requests.length, 2);
  t.mock.timers.tick(1500);
  await tick();
  assert.match(ui.message.value, /正在本机识别/);
  t.mock.timers.tick(1500);
  await tick();
  assert.equal(media.ocr_text, text);
  assert.equal(media.keep_forever, true);
  assert.equal(ui.busy.value, false);
  t.mock.timers.tick(5000);
  assert.equal(requests.length, 4);
  let copied;
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: v => { copied = v; } } });
  t.after(() => delete navigator.clipboard);
  await ui.copy();
  assert.equal(copied, text);
  assert.equal(ui.copyHint.value, "已复制");
  await ui.run();
  assert.deepEqual(JSON.parse(requests[4].body), { force: true });
  assert.match(ui.message.value, /未识别到文字/);
  assert.equal(media.ocr_text, "");
});

test("HTTP failures retry the correct operation and do not expose engine paths", async t => {
  const path = "C:\\private\\image.png";
  const httpError = () => new Response(path, { status: 503 });
  const { requests, media, ui } = panel(t, httpError(),
    status({ ...image("failed"), ocr_error: path }),
    httpError(), { ok: true, media: image("done", "ok") });
  await tick();
  assert.match(ui.message.value, /读取识别状态失败/);
  await ui.run();
  assert.equal(requests[1].url, requests[0].url);
  assert.equal(media.ocr_error, path);
  assert.match(ui.message.value, /识别失败/);
  assert.ok(!ui.message.value.includes(path));
  await ui.run();
  assert.match(ui.message.value, /提交识别失败/);
  await ui.run();
  assert.deepEqual(JSON.parse(requests[3].body), { force: true });
  assert.equal(media.ocr_text, "ok");
});

test("retry after a rejected submission forces OCR and closing a queued panel stops polling", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { scope, requests, ui } = panel(t, status(image("idle")),
    new Response("", { status: 503 }), { ok: true, media: image("queued") });
  await tick();
  await ui.run();
  await ui.run();
  assert.deepEqual(requests.slice(1).map(r => JSON.parse(r.body).force), [false, true]);
  scope.stop();
  t.mock.timers.tick(5000);
  assert.equal(requests.length, 3);
});

test("panel disposal ignores even a late response after abort", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let finish;
  const late = new Promise(resolve => { finish = resolve; });
  const { scope, requests, media } = panel(t, status(image("queued")), late);
  await tick();
  t.mock.timers.tick(1500);
  assert.equal(requests.length, 2);
  scope.stop();
  assert.ok(requests[1].signal.aborted);
  finish(response(status(image("done", "stale"))));
  await tick();
  assert.equal(media.ocr_text, "");
  t.mock.timers.tick(5000);
  assert.equal(requests.length, 2);
});

test("image snippets use plain text and settings preserve independent flags", () => {
  const source = file => readFileSync(new URL("../src/" + file, import.meta.url), "utf8");
  assert.equal(normalizeMediaEntry({ id: 7, original_name: "C:\\private\\test.png" }).original_name, "test.png");
  assert.deepEqual(splitSearchSnippet("[图片] <b>+.</b>", "+."), ["[图片] <b>", "+.", "</b>"]);
  const terms = ["图", "图片", "a+b", "", "图", null];
  assert.deepEqual(splitSearchSnippet("<图片>A+B图", terms), ["<", "图片", ">", "A+B", "", "图", ""]);
  assert.deepEqual(splitSearchSnippet("原文", ["", " "]), ["原文"]);
  assert.match(source("views/QaView.vue"), /splitSearchSnippet\(m\.snippet, searchResult\.keywords\)/);
  assert.doesNotMatch(source("components/ImageOcrPanel.vue"), /v-html|ocr_error/);
  assert.match(source("components/ImageLightbox.vue"), /ImageOcrPanel v-if="ocrOpen && current.id" :key="current.id"/);
  const settings = source("views/SettingsView.vue");
  for (const flag of ["enabled", "include_in_summary"]) {
    assert.ok(settings.includes('v-model="form.ocr.' + flag + '"'));
    assert.ok(settings.includes("form.ocr." + flag + " = cfg.ocr?." + flag + " === true"));
  }
  assert.match(settings, /ocr: \{ \.\.\.form\.ocr \}/);
});
