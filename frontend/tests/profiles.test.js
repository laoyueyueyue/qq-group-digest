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
