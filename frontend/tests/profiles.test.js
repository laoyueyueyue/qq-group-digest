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

test("群友画像核心辅助：置信度归一化、自定义标签解析与离线 24h SVG 柱状图计算", async (t) => {
  const get = await load(t);
  const {
    PROFILE_DIMENSIONS,
    getConfidenceMeta,
    normalizeFieldEntry,
    buildHourlyChart,
    parseCustomTagsInput,
  } = await get("core/profiles.js");

  assert.equal(PROFILE_DIMENSIONS.length, 5);
  assert.equal(getConfidenceMeta("fact").dot, "🟢");
  assert.equal(getConfidenceMeta("inferred").dot, "🟡");
  assert.equal(getConfidenceMeta("unknown").dot, "⚪");
  assert.equal(getConfidenceMeta("invalid").key, "unknown");

  const card = {
    basic_info: {
      city: { value: "杭州", confidence: "fact", evidence: "2026-12-10 原话", basis: "" },
      age_range: { value: "编造值", confidence: "unknown", evidence: "不应保留" },
    },
  };
  assert.equal(normalizeFieldEntry(card, "basic_info", "city").value, "杭州");
  assert.equal(normalizeFieldEntry(card, "basic_info", "age_range").value, "");
  assert.equal(normalizeFieldEntry(card, "career", "role").confidence, "unknown");

  const dist = Array(24).fill(0);
  dist[22] = 10;
  dist[10] = 5;
  const chart = buildHourlyChart(dist);
  assert.equal(chart.bars.length, 24);
  assert.equal(chart.total, 15);
  assert.equal(chart.bars[22].isPeak, true);
  assert.equal(chart.bars[10].isPeak, false);

  assert.deepEqual(parseCustomTagsInput("核心大佬，后端专家, 核心大佬、线下见过"), [
    "核心大佬",
    "后端专家",
    "线下见过",
  ]);
});

test("群友画像导航辅助：从精选群友快捷直达指定群友画像页", async (t) => {
  const get = await load(t);
  const { store, openProfileInTab } = await get("core/store.js");
  openProfileInTab("80001", "10086");
  assert.equal(store.activeTab, "profiles");
  assert.equal(store.pendingOpenProfile.groupId, "80001");
  assert.equal(store.pendingOpenProfile.senderId, "10086");
});

test("群友画像预检弹窗与手动备注保存使用正确 HTTP 方法，弹窗结构符合标准 .modal 规范", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options = {}) => {
    calls.push({
      url,
      method: options.method || "GET",
      body: options.body ? JSON.parse(options.body) : null,
    });
    if (url === "/api/profiles/preflight") {
      return Response.json({
        group_id: "80001",
        group_name: "测试群",
        mode: "incremental",
        force: false,
        selected_count: 1,
        runnable_count: 1,
        skipped_count: 0,
        total_messages: 25,
        total_effective_messages: 22,
        total_chars: 1200,
        estimated_chunks: 1,
        model: "deepseek-chat",
        map_model: "deepseek-chat",
        items: [
          {
            sender_id: "u1",
            display_name: "老王",
            has_profile: false,
            effective_mode: "initial",
            status: "ready",
            reason: "首次建档",
            effective_msg_count: 22,
            char_count: 1200,
            estimated_chunks: 1,
          },
        ],
      });
    }
    if (url === "/api/profiles/generate") {
      return Response.json({
        ok: true,
        task_id: "prof_123",
        already_running: false,
        task: { task_id: "prof_123", status: "running" },
      });
    }
    if (url === "/api/profiles/9" && options.method === "PATCH") {
      const p = JSON.parse(options.body);
      return Response.json({
        id: 9,
        sender_id: "u1",
        display_name: "老王",
        user_note: p.user_note ?? "",
        user_tags: p.user_tags ?? [],
        pinned: Boolean(p.pinned),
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
        name: "sfc-script-only-profiles",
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

  const { default: PreflightComp } = await scriptServer.ssrLoadModule(
    "/src/components/profiles/ProfilePreflightModal.vue"
  );
  const emitted = [];
  const pfVm = scope.run(() =>
    PreflightComp.setup(
      { groupId: "80001", senderIds: ["u1"], topN: 0, initialMode: "incremental", initialForce: false, minEffectiveMsgs: 20, minChars: 300 },
      { expose() {}, emit: (name, payload) => emitted.push([name, payload]) }
    )
  );
  await pfVm.runPreflight();
  assert.equal(pfVm.errorMsg.value, "");
  assert.equal(pfVm.preflight.value.runnable_count, 1);
  await pfVm.confirmGenerate();
  assert.equal(emitted.some(([ev]) => ev === "started"), true);

  const { default: ProfilesViewComp } = await scriptServer.ssrLoadModule("/src/views/ProfilesView.vue");
  const viewVm = scope.run(() => ProfilesViewComp.setup({}, { expose() {} }));
  viewVm.workspace.value = {
    group_id: "80001",
    sender_id: "u1",
    display_name: "老王",
    stats: {},
    profile: { id: 9, sender_id: "u1", user_note: "", user_tags: [], pinned: false },
  };
  viewVm.noteDraft.value = "手动核实过的靠谱群友";
  viewVm.userTagsDraft.value = "后端, 杭州";
  await viewVm.saveUserAnnotations();

  const pfCall = calls.find((c) => c.url === "/api/profiles/preflight");
  const genCall = calls.find((c) => c.url === "/api/profiles/generate");
  const patchCall = calls.find((c) => c.url === "/api/profiles/9" && c.method === "PATCH");
  assert.equal(pfCall?.method, "POST");
  assert.equal(genCall?.method, "POST");
  assert.deepEqual(patchCall?.body?.user_tags, ["后端", "杭州"]);
  assert.equal(patchCall?.body?.user_note, "手动核实过的靠谱群友");

  // 验证标准弹窗 DOM 结构与 FeaturedHistoryModal 新增快捷入口按钮
  const get = await load(t);
  const { default: PreflightSfc } = await get("components/profiles/ProfilePreflightModal.vue");
  const pfHtml = await renderToString(
    createSSRApp(PreflightSfc, { groupId: "80001", senderIds: ["u1"] })
  );
  assert.match(pfHtml, /class="modal"/);
  assert.match(pfHtml, /class="modal-backdrop"/);
  assert.match(pfHtml, /class="modal-dialog prof-preflight-dialog"/);

  const { default: FeaturedSfc } = await get("components/FeaturedHistoryModal.vue");
  const featuredHtml = await renderToString(
    createSSRApp(FeaturedSfc, {
      group: { group_id: "80001", name: "测试群", featured_members: [{ identifier: "u1", name: "老王" }], featured_senders: ["u1"] },
      sender: "u1",
    })
  );
  assert.match(featuredHtml, /查看\/生成画像/);
});


test("二期 · SVG 布局可重复，连线绑定到对应节点且不改变原数据", async (t) => {
  const get = await load(t);
  const { layoutProfileGraph } = await get("core/profileGraph.js");
  const raw = {
    nodes: Array.from({ length: 24 }, (_, i) => ({ id: String(i), weight: 24 - i })),
    edges: [{ source: "0", target: "1", weight: 13 }, { source: "1", target: "2", weight: 2 }],
  };
  const graph = layoutProfileGraph(raw);
  assert.deepEqual(graph, layoutProfileGraph(raw));
  assert.ok(graph.nodes.every(n => n.x >= n.r && n.y >= n.r && n.x < graph.width && n.y < graph.height));
  assert.equal(graph.edges[0].a, graph.nodes[0]);
  assert.ok(graph.edges[0].thickness > graph.edges[1].thickness);
  assert.equal(raw.nodes[0].x, undefined);
  assert.equal(layoutProfileGraph({}).nodes.length, 0);
});

test("二期 · 迷你卡缓存按群隔离，优先账号，旧请求不能覆盖失效后的数据", async (t) => {
  const get = await load(t);
  const { ensureMiniIndex, lookupMiniProfile, invalidateMiniIndex } = await get("core/profileMini.js");
  let calls = 0;
  const member = { display_name: "阿澈", sender_id: "11000" };
  t.mock.method(globalThis, "fetch", async url => {
    calls++;
    assert.equal(url, "/api/profiles/mini-index?group_id=1");
    return Response.json({ by_sender_id: { 1: { 11000: member } }, by_name: { 1: { 旧名: "11000" } } });
  });
  await Promise.all([ensureMiniIndex("1"), ensureMiniIndex("1")]);
  assert.equal(calls, 1);
  assert.deepEqual(lookupMiniProfile("1", { name: "旧名" }), member);
  assert.equal(lookupMiniProfile("1", { senderId: "99999", name: "旧名" }), null);
  assert.equal(lookupMiniProfile("2", { senderId: "11000" }), null);
  invalidateMiniIndex();
  const old = ensureMiniIndex("1");
  invalidateMiniIndex();
  await old;
  assert.equal(lookupMiniProfile("1", { name: "旧名" }), null);
});

test("二期 · 仅标注引用署名，剔除时刻并保留属性转义", async (t) => {
  const get = await load(t);
  const { renderMarkdown } = await get("core/markdown.js");
  assert.match(renderMarkdown("> 「有原话」 —— **阿澈** (12:30)"), /data-profile-name="阿澈"/);
  assert.match(renderMarkdown("> 「有原话」 —— 甲\"乙（08:00）"), /data-profile-name="甲&quot;乙"/);
  assert.doesNotMatch(renderMarkdown("正文 —— 阿澈\n\n~~~\n普通段落\n~~~"), /data-profile-name/);
  const tick = String.fromCharCode(96);
  const fence = tick.repeat(3);
  assert.doesNotMatch(renderMarkdown(fence + "\n> 原话 —— 人\n" + fence), /data-profile-name/);
  assert.doesNotMatch(renderMarkdown("> " + tick + "示例 —— 甲" + tick), /data-profile-name/);
});

test("二期 · 四模式、来源检索、专用模型与跨群跳转", async (t) => {
  const get = await load(t);
  const { store, openProfileInTab } = await get("core/store.js");
  store.dashboard = { groups: [] };
  const render = async (name, props = {}) => renderToString(createSSRApp((await get(name)).default, props));
  const modes = await render("views/ProfilesView.vue");
  for (const label of ["成员画像", "跨群总档案", "群友对比", "互动关系图谱"]) assert.ok(modes.includes(label));
  assert.match(await render("views/QaView.vue"), /仅群友画像/);
  assert.match(await render("components/profiles/ProfileCrossGroupPanel.vue"), /同一 QQ/);
  assert.match(await render("components/profiles/ProfileComparePanel.vue", { ids: [] }), /添加已建档成员/);
  const settings = await render("views/SettingsView.vue");
  assert.match(settings, /workbuddy\/deepseek-v4\.1-flash/);
  assert.match(settings, /整轮 Token 不限额/);
  assert.doesNotMatch(settings, /60000 Token|60,000 Token/);
  openProfileInTab("1", "10001", { crossGroup: true });
  assert.equal(store.pendingOpenProfile.crossGroup, true);
  assert.equal(store.activeTab, "profiles");
});
