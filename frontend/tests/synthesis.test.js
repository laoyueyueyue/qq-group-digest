import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { createSSRApp, effectScope } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

const root = fileURLToPath(new URL("../", import.meta.url));

async function load(t) {
  const server = await createServer({
    root,
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  return (name) => server.ssrLoadModule("/src/" + name);
}

test("知识整合只为已登记来源渲染角标，跳过代码与未登记编号，并安全转义来源标题", async (t) => {
  const get = await load(t);
  const { renderDigestCards } = await get("core/markdown.js");
  const sources = [
    {
      ref_key: "D1",
      source_kind: "summary",
      source_id: 11,
      source_title: '投研日报 "<script>alert(1)</script>"',
      source_group_name: "投研一群",
      source_date: "2026-12-10",
      exists: true,
    },
    {
      ref_key: "F1",
      source_kind: "favorite",
      source_id: 22,
      source_title: "已删收藏快照",
      source_group_name: "知识收藏",
      source_date: "2026-12-11",
      exists: false,
    },
  ];
  const md = [
    "## 专题核心结论",
    "核心判断来自 [D1] 与 [F1]，未登记 [D99] 和代码 `[D1]` 不应生成按钮。",
    "",
    "```text",
    "代码块里的 [D1] 也不应生成按钮",
    "```",
    "",
    "## 延伸关注与待答问题",
    "- 下月合约价是否继续上涨？[D1]",
  ].join("\n");

  const { html, toc } = renderDigestCards(md, [], sources);
  // 正文里 1 处 + 待答问题里 1 处 = 共 2 处 D1 按钮（不含行内代码和代码块）
  assert.equal((html.match(/data-syn-ref="D1"/g) || []).length, 2);
  assert.equal((html.match(/data-syn-ref="F1"/g) || []).length, 1);
  assert.doesNotMatch(html, /data-syn-ref="D99"/);
  assert.match(html, /\[D99\]/);
  assert.match(html, /<code>\[D1\]<\/code>/);
  assert.match(html, /is-missing/);
  assert.match(html, /原记录已删除/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /data-quick-ask="question"/);
  assert.equal(toc.length, 2);
});

test("知识整合导航辅助正确切换视图并携带预填筛选条件", async (t) => {
  const get = await load(t);
  const { store, openSynthesisInTab, openSynthesisBuilder } = await get("core/store.js");
  openSynthesisInTab(42);
  assert.equal(store.activeTab, "syntheses");
  assert.equal(store.pendingOpenSynthesisId, 42);

  openSynthesisBuilder({ groupIds: ["1001"], mode: "topic" });
  assert.equal(store.activeTab, "syntheses");
  assert.deepEqual(store.pendingSynthesisBuilder.groupIds, ["1001"]);
  assert.equal(store.pendingSynthesisBuilder.mode, "topic");
});

test("新建知识整合向导与详情操作使用正确的 HTTP 方法且弹窗结构完整", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options = {}) => {
    calls.push({ url, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : null });
    if (url === "/api/syntheses/candidates") {
      return Response.json({
        mode: "period",
        period_label: "近7天",
        start_date: "2026-12-08",
        end_date: "2026-12-15",
        suggested_title: "全群 · 近7天",
        summaries: [{ id: 101, group_name: "测试群", summary_date: "2026-12-14", range_mode: "today", char_count: 800, recommended: true, snippet: "摘要" }],
        favorites: [],
        qa_sessions: [],
        chunk_max_chars: 12000,
      });
    }
    if (url === "/api/syntheses/generate") {
      return Response.json({ ok: true, task_id: "syn-1", already_running: false, task: { task_id: "syn-1", status: "running" } });
    }
    if (url.startsWith("/api/syntheses/7") && options.method === "PATCH") {
      const payload = JSON.parse(options.body);
      return Response.json({ id: 7, title: payload.title || "原标题", pinned: Boolean(payload.pinned), sources: [], content: "" });
    }
    if (url.startsWith("/api/syntheses?")) {
      return Response.json({ items: [{ id: 7, title: "原标题", pinned: false }], total: 1 });
    }
    if (url === "/api/syntheses/7") {
      return Response.json({ id: 7, title: "原标题", pinned: false, sources: [], content: "" });
    }
    return Response.json({});
  });

  // 1) 验证组件脚本中的 apiJson 调用方法与参数
  const scriptServer = await createServer({
    root,
    configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    plugins: [
      {
        name: "sfc-script-only",
        transform(source, id) {
          if (id.endsWith(".vue")) {
            return compileScript(parse(source).descriptor, { id }).content;
          }
        },
      },
    ],
  });
  const scope = effectScope();
  t.after(async () => {
    scope.stop();
    await scriptServer.close();
  });

  const { default: BuilderComp } = await scriptServer.ssrLoadModule("/src/components/SynthesisBuilderModal.vue");
  const emitted = [];
  const builderVm = scope.run(() =>
    BuilderComp.setup({ initialPreset: {} }, { expose() {}, emit: (name, payload) => emitted.push([name, payload]) })
  );
  await builderVm.fetchCandidates();
  assert.equal(builderVm.errorMsg.value, "");
  assert.equal(builderVm.pickedSummaryIds.value.has(101), true);
  await builderVm.submitGenerate();
  assert.equal(builderVm.errorMsg.value, "");
  assert.equal(emitted.some(([ev]) => ev === "started"), true);

  const { default: ViewComp } = await scriptServer.ssrLoadModule("/src/views/SynthesesView.vue");
  const viewVm = scope.run(() => ViewComp.setup({}, { expose() {} }));
  viewVm.current.value = { id: 7, title: "原标题", pinned: false, sources: [], content: "" };
  viewVm.renameInput.value = "新标题";
  await viewVm.saveRename();
  await viewVm.togglePin();

  const candCall = calls.find((c) => c.url === "/api/syntheses/candidates");
  const genCall = calls.find((c) => c.url === "/api/syntheses/generate");
  const patchCalls = calls.filter((c) => c.url === "/api/syntheses/7" && c.method === "PATCH");
  assert.equal(candCall?.method, "POST");
  assert.equal(genCall?.method, "POST");
  assert.deepEqual(genCall?.body?.summary_ids, [101]);
  assert.equal(patchCalls.length, 2);
  assert.equal(patchCalls[0].body.title, "新标题");
  assert.equal(patchCalls[1].body.pinned, true);

  // 2) 验证弹窗使用标准 .modal + .modal-backdrop + .modal-dialog 结构
  const get = await load(t);
  const { default: BuilderSfc } = await get("components/SynthesisBuilderModal.vue");
  const html = await renderToString(createSSRApp(BuilderSfc, { initialPreset: {} }));
  assert.match(html, /class="modal"/);
  assert.match(html, /class="modal-backdrop"/);
  assert.match(html, /class="modal-dialog syn-builder-dialog"/);
  assert.doesNotMatch(html, /modal-card/);
});

test("知识整合引用来源点对照全文时加载完整原日报，已删来源不把单行摘录渲染成大标题", async (t) => {
  t.mock.method(globalThis, "fetch", async (url) => {
    if (url === "/api/archives/42") {
      return Response.json({
        id: 42,
        group_name: "投研交流群",
        summary_date: "2026-12-10",
        message_count: 100,
        content: "## 📊 今日概览\n\n完整正文第一段。\n\n### 1. 核心话题\n详细内容在这里。",
        citations: [],
      });
    }
    return Response.json({});
  });

  const scriptServer = await createServer({
    root,
    configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    plugins: [
      {
        name: "sfc-script-only-2",
        transform(source, id) {
          if (id.endsWith(".vue")) {
            return compileScript(parse(source).descriptor, { id }).content;
          }
        },
      },
    ],
  });
  const scope = effectScope();
  t.after(async () => {
    scope.stop();
    await scriptServer.close();
  });

  const { compareStore, clearCompareItems } = await scriptServer.ssrLoadModule("/src/core/reading.js");
  const { default: ViewComp } = await scriptServer.ssrLoadModule("/src/views/SynthesesView.vue");
  clearCompareItems();
  const vm = scope.run(() => ViewComp.setup({}, { expose() {} }));
  vm.current.value = { id: 9, title: "AI agent · 专题整合", sources: [] };

  // 存活的原日报：异步加载完整日报正文
  await vm.pinSourceSnapshot({
    ref_key: "D4",
    source_kind: "summary",
    source_id: 42,
    source_title: "投研交流群 · 2026-12-10",
    source_date: "2026-12-10",
    source_excerpt: "## 📊 今日概览 - **规模**：粗略摘录...",
    exists: true,
  });
  const fullCard = compareStore.items.find((x) => x.key === "synthesis:9:src-D4");
  assert.ok(fullCard);
  assert.match(fullCard.html, /完整正文第一段/);
  assert.match(fullCard.html, /详细内容在这里/);
  assert.match(fullCard.meta, /100 条消息/);

  // 已删除的原日报：安全渲染为普通段落，不能出现巨大 <h1>/<h2>
  await vm.pinSourceSnapshot({
    ref_key: "D7",
    source_kind: "summary",
    source_id: 99,
    source_title: "已删日报",
    source_date: "2026-12-11",
    source_excerpt: "# 投研交流群 ## 今日概览 - **记录范围**：扁平单行摘录",
    exists: false,
  });
  const deletedCard = compareStore.items.find((x) => x.key === "synthesis:9:src-D7");
  assert.ok(deletedCard);
  assert.doesNotMatch(deletedCard.html, /<h[12]>/);
  assert.match(deletedCard.html, /扁平单行摘录/);
  clearCompareItems();
});
