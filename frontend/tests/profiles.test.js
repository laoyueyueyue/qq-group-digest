import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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

test("群友画像优化：368人本地筛选排序0网络请求、快速切换防竞态覆盖与侧栏增量渲染", async (t) => {
  const get = await load(t);
  const { computeMemberRosterView } = await get("core/profiles.js");

  // 1) 构造 368 人数据集：226 达标、10 已建档、其中 1 人有新发言与历史曾用名
  const sample368 = Array.from({ length: 368 }, (_, i) => ({
    sender_id: String(100000000 + i),
    display_name: i === 0 ? "精分酱拜托了" : i === 1 ? "旧串子" : `群友_${i}`,
    aliases: i === 1 ? ["旧串子", "老马甲"] : [i === 0 ? "精分酱拜托了" : `群友_${i}`],
    live_raw_available: true,
    effective_msgs: i < 226 ? 25 + (368 - i) : 5,
    total_chars: i < 226 ? 800 : 80,
    has_profile: i < 10,
    profile_id: i < 10 ? i + 1 : null,
    profile_version: i < 10 ? 1 : 0,
    one_liner: i === 1 ? "高频复盘达人" : "",
    tags: i === 1 ? ["资深"] : [],
    user_tags: [],
    user_note: "",
    pinned: false,
    profile_updated_at: i < 10 ? 1000 + i : 0,
    last_msg_ts: 2000 + i,
    new_effective_since_profile: i === 0 ? 7 : 0,
  }));

  const allView = computeMemberRosterView(sample368, { filterMode: "all", sortBy: "effective" });
  assert.equal(allView.summary.total_members, 368);
  assert.equal(allView.summary.qualified_members, 226);
  assert.equal(allView.summary.profiled_members, 10);
  assert.equal(allView.items.length, 368);

  const profiledView = computeMemberRosterView(sample368, { filterMode: "profiled" });
  assert.equal(profiledView.items.length, 10);

  const readyUnprofiled = computeMemberRosterView(sample368, { filterMode: "qualified_unprofiled" });
  assert.equal(readyUnprofiled.items.length, 216);

  const hasNew = computeMemberRosterView(sample368, { filterMode: "has_new" });
  assert.deepEqual(hasNew.items.map((x) => x.sender_id), ["100000000"]);

  const byAlias = computeMemberRosterView(sample368, { keyword: "老马甲" });
  assert.deepEqual(byAlias.items.map((x) => x.display_name), ["旧串子"]);

  // 2) 验证侧栏初次仅渲染 40 条并展示「加载更多」按钮，避免 368 个头像并发打满连接池
  const { default: SidebarSfc } = await get("components/profiles/ProfileMemberSidebar.vue");
  const sidebarHtml = await renderToString(
    createSSRApp(SidebarSfc, {
      loading: false,
      items: allView.items,
      summary: allView.summary,
      activeSenderId: "100000000",
      selectedIds: new Set(),
      filterMode: "all",
      sortBy: "effective",
      keyword: "",
    })
  );
  const renderedCards = (sidebarHtml.match(/data-sender-id="/g) || []).length;
  assert.equal(renderedCards, 40);
  assert.match(sidebarHtml, /加载更多（还有 328 人 \/ 共 368 人）/);

  // 3) 验证 ProfilesView 本地切 Tab/搜索不重拉 /members，且快速切成员 Abort 前序慢请求、后点必覆盖先点
  let rosterFetches = 0;
  const abortedSenders = [];
  const resolvers = new Map();

  t.mock.method(globalThis, "fetch", (url, options = {}) => {
    const u = String(url);
    if (u.includes("/api/profiles/groups/") && u.includes("/members")) {
      rosterFetches += 1;
      return Promise.resolve(
        Response.json({
          group_id: "80001",
          group_name: "测试群",
          summary: allView.summary,
          items: sample368.slice(0, 5),
        })
      );
    }
    if (u.startsWith("/api/profiles/by-member")) {
      const sid = new URL("http://local" + u).searchParams.get("sender_id");
      const signal = options.signal;
      return new Promise((resolve, reject) => {
        if (signal) {
          signal.addEventListener("abort", () => {
            abortedSenders.push(sid);
            const err = new Error("Aborted");
            err.name = "AbortError";
            reject(err);
          });
        }
        resolvers.set(sid, () =>
          resolve(
            Response.json({
              group_id: "80001",
              group_name: "测试群",
              sender_id: sid,
              display_name: sid === "100000000" ? "精分酱拜托了" : "旧串子",
              stats: { sender_id: sid, total_msgs: 25, effective_msgs: 25, hourly_distribution: Array(24).fill(0) },
              profile: null,
            })
          )
        );
      });
    }
    return Promise.resolve(Response.json({}));
  });

  const scriptServer = await createServer({
    root,
    configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    plugins: [
      {
        name: "sfc-script-only-profiles-switch",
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

  const { default: ProfilesViewComp } = await scriptServer.ssrLoadModule("/src/views/ProfilesView.vue");
  const vm = scope.run(() => ProfilesViewComp.setup({}, { expose() {} }));
  vm.activeGroupId.value = "80001";

  // watch(activeGroupId) 自动触发单次 loadRoster，解析首个成员
  await new Promise((r) => setTimeout(r, 20));
  resolvers.get("100000000")?.();
  await new Promise((r) => setTimeout(r, 20));

  assert.equal(rosterFetches, 1);
  assert.equal(vm.workspace.value.sender_id, "100000000");
  assert.equal(vm.workspaceMatchesActive.value, true);

  // 切换 Tab、排序、搜索词、门槛 -> 均不触发新的 /members 请求
  vm.filterMode.value = "profiled";
  vm.filterMode.value = "all";
  vm.sortBy.value = "recent";
  vm.keyword.value = "旧串子";
  vm.minEffectiveMsgs.value = 30;
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(rosterFetches, 1);
  assert.equal(vm.members.value.length, 1);
  assert.equal(vm.members.value[0].display_name, "旧串子");

  // 快速连续点击：先点 100000002（慢请求），再立刻点 100000001（旧串子）
  const slowP = vm.openMember("100000002");
  assert.equal(vm.activeSenderId.value, "100000002");
  assert.equal(vm.workspaceMatchesActive.value, false); // 切换中不再错误展示旧成员

  const fastP = vm.openMember("100000001");
  assert.equal(vm.activeSenderId.value, "100000001");
  assert.ok(abortedSenders.includes("100000002")); // 前序请求已被 AbortController 取消

  resolvers.get("100000001")?.();
  await Promise.allSettled([slowP, fastP]);
  assert.equal(vm.workspace.value.sender_id, "100000001");
  assert.equal(vm.workspace.value.display_name, "旧串子");
  assert.equal(vm.workspaceMatchesActive.value, true);
  assert.equal(vm.workspaceLoading.value, false);
});

test("群友画像三块 UI 精修：侧栏浏览/批量模式、结构化 Infobox/折叠证据与杂志风人物志大纲", async (t) => {
  const get = await load(t);
  const {
    computeMemberRosterView,
    parseFieldEvidenceItems,
    renderBiographyWithOutline,
  } = await get("core/profiles.js");
  const { renderMarkdown } = await get("core/markdown.js");

  // 1) 左侧成员列表：胶囊内嵌计数 + 默认隐藏复选框 + 批量模式展示操作栏 + 弱化版本号突出语义状态
  const roster = computeMemberRosterView([
    {
      sender_id: "u1",
      display_name: "老王",
      live_raw_available: true,
      effective_msgs: 80,
      total_chars: 3200,
      has_profile: true,
      profile_version: 3,
      new_effective_since_profile: 5,
      one_liner: "后端架构师",
    },
    {
      sender_id: "u2",
      display_name: "小李",
      live_raw_available: true,
      effective_msgs: 45,
      total_chars: 1800,
      has_profile: true,
      profile_version: 2,
      new_effective_since_profile: 0,
    },
    {
      sender_id: "u3",
      display_name: "阿泽",
      live_raw_available: true,
      effective_msgs: 30,
      total_chars: 900,
      has_profile: false,
      profile_version: 0,
      new_effective_since_profile: 0,
    },
  ]);
  assert.equal(roster.summary.total_members, 3);
  assert.equal(roster.summary.profiled_members, 2);
  assert.equal(roster.summary.unprofiled_qualified_members, 1);
  assert.equal(roster.summary.has_new_members, 1);

  const { default: SidebarSfc } = await get("components/profiles/ProfileMemberSidebar.vue");
  const browseHtml = await renderToString(
    createSSRApp(SidebarSfc, {
      loading: false,
      items: roster.items,
      summary: roster.summary,
      activeSenderId: "u1",
      selectedIds: new Set(),
      filterMode: "all",
      sortBy: "effective",
      keyword: "",
      batchMode: false,
    })
  );
  assert.doesNotMatch(browseHtml, /prof-summary-strip/);
  assert.match(browseHtml, /prof-filter-pill/);
  assert.match(browseHtml, /\+5 新/);
  assert.match(browseHtml, /prof-status-done/);
  assert.doesNotMatch(browseHtml, />v3</);
  assert.doesNotMatch(browseHtml, />v2</);
  assert.doesNotMatch(browseHtml, /type="checkbox"/);
  assert.doesNotMatch(browseHtml, /prof-batch-bar/);

  const batchHtml = await renderToString(
    createSSRApp(SidebarSfc, {
      loading: false,
      items: roster.items,
      summary: roster.summary,
      activeSenderId: "u1",
      selectedIds: new Set(["u1"]),
      filterMode: "all",
      sortBy: "effective",
      keyword: "",
      batchMode: true,
    })
  );
  assert.match(batchHtml, /type="checkbox"/);
  assert.match(batchHtml, /prof-batch-bar/);
  assert.match(batchHtml, /批量生成/);

  // 2) 结构化档案卡片：基础信息横向 Infobox + 证据默认折叠 + 暂无依据统一收纳为底部小字
  const parsedEv = parseFieldEvidenceItems({
    evidence: "2026-12-10 「我刚搬来杭州」；2026-12-12 「住西湖边」",
    basis: "多处地点细节吻合",
  });
  assert.equal(parsedEv.length, 3);
  assert.equal(parsedEv[0].date, "2026-12-10");
  assert.equal(parsedEv[1].date, "2026-12-12");
  assert.equal(parsedEv[2].kind, "basis");

  const sampleProfile = {
    id: 1,
    sender_id: "u1",
    updated_at: 1700000000,
    one_liner: "杭州后端架构师，克制务实",
    tags: ["后端架构", "长期主义"],
    user_tags: ["靠谱"],
    card: {
      basic_info: {
        age_range: { value: "", confidence: "unknown", evidence: "", basis: "" },
        gender_clue: { value: "", confidence: "unknown", evidence: "", basis: "" },
        city: {
          value: "杭州",
          confidence: "fact",
          evidence: "2026-12-10 「我刚搬来杭州」；2026-12-12 「西湖边骑行」",
          basis: "",
        },
        family_life: { value: "", confidence: "unknown", evidence: "", basis: "" },
      },
      career: {
        industry: { value: "互联网软件", confidence: "fact", evidence: "2026-12-10 「做后端架构」", basis: "" },
        role: { value: "后端架构师", confidence: "fact", evidence: "", basis: "多次实战复盘" },
        level: { value: "", confidence: "unknown", evidence: "", basis: "" },
        trajectory: { value: "", confidence: "unknown", evidence: "", basis: "" },
      },
      finance: {},
      personality: {
        traits: { value: "冷静克制", confidence: "inferred", evidence: "", basis: "发言逻辑清晰" },
      },
      expertise: {},
    },
  };

  const { default: CardSfc } = await get("components/profiles/ProfileStructuredCard.vue");
  const cardHtml = await renderToString(createSSRApp(CardSfc, { profile: sampleProfile }));
  assert.match(cardHtml, /class="[^"]*\bprof-infobox\b[^"]*"/);
  assert.match(cardHtml, /class="prof-dim-grid"/);
  assert.equal((cardHtml.match(/\bprof-dim-card\b/g) || []).length, 4);
  assert.match(cardHtml, /展开全部依据 ▾/);
  assert.match(cardHtml, /📎 2 条依据 ▾/);
  assert.doesNotMatch(cardHtml, /class="prof-field-evidence"/);
  assert.match(cardHtml, /未提及：年龄段、性别线索、家庭与生活状态/);
  assert.match(cardHtml, /未提及：职级 \/ 资历、经历轨迹/);

  // 3) 深度人物志：杂志排版 + 章节编号与目录大纲 + 原话引用块兼容
  const bioMd = [
    "## 人物速写与整体印象",
    "老王是一位**冷静务实**的后端架构师。",
    "> 「我刚从上海搬来杭州做后端」 —— 2026-12-10",
    "## 职业背景与现实轨迹",
    "长期关注分布式系统与数据库调优。",
  ].join("\n\n");
  const bioParsed = renderBiographyWithOutline(bioMd, renderMarkdown);
  assert.equal(bioParsed.toc.length, 2);
  assert.equal(bioParsed.toc[0].num, "01");
  assert.equal(bioParsed.toc[0].title, "人物速写与整体印象");
  assert.match(bioParsed.html, /id="prof-bio-sec-1"/);
  assert.match(bioParsed.html, /<blockquote>/);
  assert.match(bioParsed.html, /quote-author/);

  const { default: BioSfc } = await get("components/profiles/ProfileBiographyPanel.vue");
  const bioHtml = await renderToString(createSSRApp(BioSfc, { markdown: bioMd }));
  assert.match(bioHtml, /class="[^"]*\bprof-bio-shell\b[^"]*\bhas-toc\b|class="[^"]*\bhas-toc\b[^"]*\bprof-bio-shell\b/);
  assert.match(bioHtml, /prof-bio-toc/);
  assert.match(bioHtml, /人物速写与整体印象/);
  assert.match(bioHtml, /大字号/);
});

test("互动关系图谱 A+B 双模式：2D 弹性物理、3D 星空投影、标签避让与双人互回原话下钻", async (t) => {
  const get = await load(t);
  const {
    createForceGraph2D,
    createStarfieldGraph3D,
    defaultCamera3D,
    projectGraph3D,
    computeFocusCamera3D,
    panCamera3D,
    hitTest3DNode,
    hitTest3DEdge,
    selectVisibleLabels,
    edgeKey,
  } = await get("core/profileGraph.js");

  const sample = {
    nodes: Array.from({ length: 24 }, (_, i) => ({
      id: String(10001 + i),
      sender_id: String(10001 + i),
      display_name: `群友${i}`,
      total_msgs: 120 - i * 3,
      weight: 30 - i,
      has_profile: i < 5,
      profile_id: i < 5 ? i + 1 : null,
      one_liner: i === 0 ? "核心话题发起人" : "",
    })),
    edges: [
      { source: "10001", target: "10002", weight: 18, a_to_b: 10, b_to_a: 8 },
      { source: "10001", target: "10003", weight: 11, a_to_b: 4, b_to_a: 7 },
      { source: "10002", target: "10004", weight: 6, a_to_b: 3, b_to_a: 3 },
      { source: "10003", target: "10005", weight: 4, a_to_b: 2, b_to_a: 2 },
    ],
  };

  // 1) 2D 弹性力导向：预热后防重叠、拖拽拉扯牵动邻居、节点/连线命中检测、智能标签避让
  const sim2d = createForceGraph2D(sample, 840, 560);
  assert.equal(sim2d.nodes.length, 24);
  assert.equal(sim2d.edges.length, 4);

  const n0 = sim2d.byId.get("10001");
  const n1 = sim2d.byId.get("10002");
  assert.ok(Math.hypot(n0.x - n1.x, n0.y - n1.y) > n0.r + n1.r);
  assert.equal(sim2d.hitTestNode(n0.x, n0.y)?.id, "10001");

  const edge0 = sim2d.edges[0];
  const ctrl0 = sim2d.getEdgeCurve(edge0);
  const midX = 0.25 * edge0.a.x + 0.5 * ctrl0.cx + 0.25 * edge0.b.x;
  const midY = 0.25 * edge0.a.y + 0.5 * ctrl0.cy + 0.25 * edge0.b.y;
  assert.equal(sim2d.hitTestEdge(midX, midY, 12)?.key, edgeKey("10001", "10002"));

  // 弹性拉扯节点 10001 后继续迭代，相连节点 10002 会向其偏移
  const oldN1X = n1.x;
  sim2d.pinNode("10001", n0.x + 260, n0.y);
  sim2d.step(18);
  assert.ok(n1.x > oldN1X, "拖拽 10001 应通过弹性连线拉动 10002");
  sim2d.unpinNode("10001");

  const fitted = sim2d.fitTransform(840, 560);
  assert.ok(fitted.scale >= 0.45 && fitted.scale <= 1.35);

  const kept = selectVisibleLabels([
    { id: "a", x: 100, y: 100, width: 60, height: 20, priority: 100, force: true },
    { id: "b", x: 110, y: 102, width: 60, height: 20, priority: 50, force: false },
    { id: "c", x: 240, y: 100, width: 60, height: 20, priority: 40, force: false },
  ]);
  assert.deepEqual(kept.map((x) => x.id), ["a", "c"]);

  // 2) 3D 星空关系网：真三维分布、深度排序投影、平移与聚焦相机、3D 节点/连线命中
  const g3d = createStarfieldGraph3D(sample);
  assert.equal(g3d.nodes.length, 24);
  assert.ok(g3d.stars.length >= 100);
  const zSpread = Math.max(...g3d.nodes.map((n) => n.z)) - Math.min(...g3d.nodes.map((n) => n.z));
  assert.ok(zSpread > 120, "3D 节点应在 Z 轴具备真实空间分布");

  const cam = defaultCamera3D(g3d.radius);
  const proj = projectGraph3D(g3d, cam, 840, 560);
  assert.equal(proj.nodes.length, 24);
  assert.equal(proj.edges.length, 4);
  // 画家算法：由远及近排序
  assert.ok(proj.nodes[0].depth >= proj.nodes[proj.nodes.length - 1].depth);
  const front = proj.nodes[proj.nodes.length - 1];
  assert.equal(hitTest3DNode(proj.nodes, front.sx, front.sy)?.id, front.id);
  const pe0 = proj.edges[0];
  const emx = 0.25 * pe0.pa.sx + 0.5 * pe0.cx + 0.25 * pe0.pb.sx;
  const emy = 0.25 * pe0.pa.sy + 0.5 * pe0.cy + 0.25 * pe0.pb.sy;
  assert.ok(hitTest3DEdge(proj.edges, emx, emy, 12));

  const focusCam = computeFocusCamera3D(g3d.byId.get("10002"), cam, g3d.radius);
  assert.equal(focusCam.targetX, g3d.byId.get("10002").x);
  assert.equal(focusCam.targetZ, g3d.byId.get("10002").z);
  const oldTx = cam.targetX;
  panCamera3D(cam, 40, -20);
  assert.notEqual(cam.targetX, oldTx);

  // 3) ProfileRelationGraph 双模式切换不丢筛选与选中态 + 双人互回原话抽屉 + 紧凑顶栏 SSR 渲染安全
  const { default: ProfilesSfc } = await get("views/ProfilesView.vue");
  const topbarHtml = await renderToString(createSSRApp(ProfilesSfc));
  assert.match(topbarHtml, /class="prof-topbar"/);
  assert.doesNotMatch(topbarHtml, /class="page-header"/);

  const { default: GraphSfc } = await get("components/profiles/ProfileRelationGraph.vue");
  const ssrHtml = await renderToString(createSSRApp(GraphSfc, { groupId: "", comparison: [] }));
  assert.match(ssrHtml, /2D 弹性图谱/);
  assert.match(ssrHtml, /3D 星空网/);
  assert.doesNotMatch(ssrHtml, /prof-graph-sub/);

  const { default: PairDrawerSfc } = await get("components/profiles/ProfilePairReplies.vue");
  const drawerHtml = await renderToString(
    createSSRApp(PairDrawerSfc, {
      groupId: "",
      memberA: { id: "10001", display_name: "晓星" },
      memberB: { id: "10002", display_name: "小王" },
    })
  );
  assert.match(drawerHtml, /class="prof-pair-drawer-overlay"/);
  assert.match(drawerHtml, /class="prof-pair-drawer-panel"/);
  assert.match(drawerHtml, /prof-chip-avatar-btn/);
  assert.match(drawerHtml, /role="dialog"/);
  assert.match(drawerHtml, /晓星/);
  assert.match(drawerHtml, /小王/);

  // 4) 双人互回抽屉去噪与微信双边气泡逻辑 + SourceContext 15 条文案
  const { stripLeadingMention, cleanQuotedPreview, buildPairTimeline } = await get("core/pairChat.js");

  assert.equal(stripLeadingMention("@超级长昵称小王 你好呀", ["超级长昵称小王", "10002"]), "你好呀");
  assert.equal(stripLeadingMention("@小王旧名\u2005确实不错", ["超级长昵称小王", "小王旧名", "10002"]), "确实不错");
  assert.equal(stripLeadingMention("＠10002：收到", ["10002"]), "收到");
  assert.equal(stripLeadingMention("@10002", ["10002"]), "@10002");
  assert.equal(stripLeadingMention("@AlexJones 嗨", ["Alex"]), "@AlexJones 嗨");

  assert.equal(
    cleanQuotedPreview(
      { target_content: "@晓星 这是被回复的干货内容\n第二行", reply_preview: "小王: 旧摘要" },
      ["晓星", "小王"]
    ),
    "这是被回复的干货内容 第二行"
  );
  assert.equal(
    cleanQuotedPreview({ reply_preview: "超级长昵称小王：@晓星 仅回退摘要" }, ["超级长昵称小王", "晓星"]),
    "仅回退摘要"
  );

  const chatItems = [
    {
      id: 11,
      message_id: "m11",
      timestamp: 1700000000,
      from_id: "10001",
      from_name: "晓星",
      to_id: "10002",
      to_name: "小王旧名",
      direction: "a_to_b",
      content: "@小王旧名 刚看到你的方案",
      target_row_id: 10,
      target_message_id: "m10",
      target_content: "早前的消息内容",
    },
    {
      id: 12,
      message_id: "m12",
      timestamp: 1700000120, // +2 分钟，紧邻回复 m11 -> 隐藏引用框、不插时间线
      from_id: "10002",
      from_name: "小王",
      to_id: "10001",
      to_name: "晓星",
      direction: "b_to_a",
      content: "@晓星\u2005哈哈刚发完你就看到了",
      target_row_id: 11,
      target_message_id: "m11",
      target_content: "@小王旧名 刚看到你的方案",
    },
    {
      id: 13,
      message_id: "m13",
      timestamp: 1700000500, // +6 分 20 秒 (>5min, <=10min) 且紧邻回复 m12 -> 插时间线、仍隐藏复读引用框
      from_id: "10001",
      from_name: "晓星",
      to_id: "10002",
      to_name: "小王",
      direction: "a_to_b",
      content: "@小王 顺便问下性能如何",
      target_row_id: 12,
      target_message_id: "m12",
      target_content: "@晓星 哈哈刚发完你就看到了",
    },
    {
      id: 14,
      message_id: "m14",
      timestamp: 1700000560, // 隔空回复更早的 m10 -> 保留精简引用框
      from_id: "10002",
      from_name: "小王",
      to_id: "10001",
      to_name: "晓星",
      direction: "b_to_a",
      content: "@10001 性能 60fps 很稳",
      target_row_id: 10,
      target_message_id: "m10",
      target_content: "早前的消息内容",
    },
  ];

  const timeline = buildPairTimeline(chatItems, {
    memberA: { id: "10001", display_name: "晓星" },
    memberB: { id: "10002", display_name: "小王" },
    directionFilter: "all",
    order: "asc",
  });
  assert.deepEqual(timeline.map((x) => x.side), ["left", "right", "left", "right"]);
  assert.deepEqual(timeline.map((x) => x.displayContent), [
    "刚看到你的方案",
    "哈哈刚发完你就看到了",
    "顺便问下性能如何",
    "性能 60fps 很稳",
  ]);
  assert.deepEqual(timeline.map((x) => x.showTimeDivider), [true, false, true, false]);
  assert.deepEqual(timeline.map((x) => x.showQuote), [true, false, false, true]);

  // 单向筛选时即使紧邻也应展示精简引用条，帮助定位所回原话
  const filteredOnlyB = buildPairTimeline(chatItems, {
    memberA: { id: "10001", display_name: "晓星" },
    memberB: { id: "10002", display_name: "小王" },
    directionFilter: "b_to_a",
    order: "asc",
  });
  assert.equal(filteredOnlyB.length, 2);
  assert.equal(filteredOnlyB[0].showQuote, true);
  assert.equal(filteredOnlyB[0].displayQuote, "刚看到你的方案");

  const { evidence } = await get("core/knowledge.js");
  evidence.value = { message_row: 11, group_id: "g1", group_name: "测试群", excerpt: "原话", sent_at: 1700000000 };
  const { default: SourceContextSfc } = await get("components/SourceContext.vue");
  const ctxHtml = await renderToString(createSSRApp(SourceContextSfc));
  evidence.value = null;
  assert.match(ctxHtml, /前后各最多 15 条/);

  const scriptServer = await createServer({
    root,
    configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    plugins: [
      {
        name: "sfc-script-only-graph",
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

  const { default: GraphComp } = await scriptServer.ssrLoadModule(
    "/src/components/profiles/ProfileRelationGraph.vue"
  );
  const vm = scope.run(() =>
    GraphComp.setup({ groupId: "", comparison: [] }, { expose() {}, emit() {} })
  );
  vm.graph.value = sample;
  vm.minWeight.value = 5;
  vm.maxNodes.value = 36;
  vm.selectNode("10001");
  vm.openPeerReplies("10002");
  assert.equal(vm.selectedEdgeKey.value, edgeKey("10001", "10002"));

  // 切换至 3D 再切回 2D，筛选参数与当前选中状态完整保留
  vm.viewMode.value = "3d";
  assert.equal(vm.minWeight.value, 5);
  assert.equal(vm.maxNodes.value, 36);
  assert.equal(vm.activeId.value, "10001");
  assert.deepEqual(vm.selectedPair.value, { aId: "10001", bId: "10002" });
  vm.viewMode.value = "2d";
  assert.equal(vm.activeId.value, "10001");
  assert.equal(vm.selectedEdgeKey.value, edgeKey("10001", "10002"));

  // 点击连线直接打开对应双人原话面板
  vm.selectEdge(sample.edges[2]);
  assert.deepEqual(vm.selectedPair.value, { aId: "10002", bId: "10004" });
  assert.equal(vm.activeId.value, "10002");
});

test("悬浮人设小卡片：真实 QQ 头像、3 秒速览瘦身、手动备注置顶、未建档兜底、智能避让与历史发言直达", async (t) => {
  const get = await load(t);
  const {
    computeMiniCardPosition,
    ensureMiniIndex,
    getMiniNameMap,
    invalidateMiniIndex,
    resolveMiniCardItem,
  } = await get("core/profileMini.js");
  const { renderDigestCards } = await get("core/markdown.js");
  const { store, openMemberHistoryModal } = await get("core/store.js");

  // 1) 视口智能避让：靠右/靠底自动翻转且不越界
  const normalPos = computeMiniCardPosition(
    { left: 120, right: 200, top: 100, bottom: 122, width: 80, height: 22 },
    { width: 336, height: 260 },
    { width: 1280, height: 800 }
  );
  assert.equal(normalPos.placementY, "bottom");
  assert.equal(normalPos.placementX, "right");
  assert.equal(normalPos.top, 130);
  assert.equal(normalPos.left, 120);

  const cornerPos = computeMiniCardPosition(
    { left: 1120, right: 1220, top: 720, bottom: 744, width: 100, height: 24 },
    { width: 336, height: 280 },
    { width: 1280, height: 800 }
  );
  assert.equal(cornerPos.placementY, "top");
  assert.equal(cornerPos.placementX, "left");
  assert.ok(cornerPos.top >= 10 && cornerPos.top + 280 <= 790);
  assert.ok(cornerPos.left >= 10 && cornerPos.left + 336 <= 1270);

  // 2) mini-index 同时覆盖已建档与未建档成员，且支持未入库兜底
  invalidateMiniIndex();
  t.mock.method(globalThis, "fetch", async (url) => {
    if (String(url).startsWith("/api/profiles/mini-index")) {
      return Response.json({
        by_sender_id: {
          g88: {
            "12345678": {
              id: 7,
              has_profile: true,
              sender_id: "12345678",
              group_id: "g88",
              display_name: "首阳二一",
              one_liner: "长期跟踪宏微观与产业周期的实盘派",
              tags: ["宏观", "周期", "实盘", "数据派", "理性", "复盘", "超出截断"],
              user_tags: ["重点关注"],
              user_note: "私下交流过，判断节奏非常稳",
              has_cross_group: true,
              effective_msgs: 64,
              msg_count: 88,
              facts: [
                { label: "所在城市", value: "上海", confidence: "fact", evidence: "原话" },
                { label: "擅长领域", value: "制造业与宏观", confidence: "fact", evidence: "原话" },
                { label: "不应出现的第三条", value: "溢出内容", confidence: "fact", evidence: "原话" },
              ],
            },
            "87654321": {
              id: null,
              has_profile: false,
              sender_id: "87654321",
              group_id: "g88",
              display_name: "新来的路人",
              msg_count: 14,
              effective_msgs: 0,
              one_liner: "",
              tags: [],
              user_tags: [],
              user_note: "",
              has_cross_group: false,
              facts: [],
            },
          },
        },
        by_name: {
          g88: {
            首阳二一: "12345678",
            新来的路人: "87654321",
          },
        },
        ambiguous_names: { g88: ["重名路人"] },
      });
    }
    return Response.json({ items: [], total: 0 });
  });

  await ensureMiniIndex("g88");
  const profiled = resolveMiniCardItem("g88", { name: "首阳二一" });
  assert.equal(profiled.has_profile, true);
  assert.equal(profiled.sender_id, "12345678");
  const unprofiled = resolveMiniCardItem("g88", { name: "新来的路人" });
  assert.equal(unprofiled.has_profile, false);
  assert.equal(unprofiled.sender_id, "87654321");
  assert.equal(unprofiled.msg_count, 14);
  const expiredFallback = resolveMiniCardItem("g88", { name: "过期旧群友" });
  assert.equal(expiredFallback.has_profile, false);
  assert.equal(expiredFallback.fallback, true);
  assert.equal(resolveMiniCardItem("g88", { senderId: "999999", name: "黑名单", blockedSenders: ["999999"] }), null);

  // 3) 日报内正文提及群友自动挂载 data-profile-name 与纯数字 data-profile-sender，不破坏代码块与引用
  const nameMap = getMiniNameMap("g88");
  const digest = renderDigestCards(
    [
      "## 💡 核心干货与深度讨论",
      "### 1. 周期讨论",
      "- **观点**：首阳二一认为下半年有拐点，新来的路人补充了数据。",
      "`首阳二一` 代码内不应包裹。",
      "> 「节奏最重要」 —— 首阳二一 (10:15)",
    ].join("\n"),
    [],
    [],
    { profileNameMap: nameMap, filterKeyword: "首阳" }
  );
  assert.match(digest.html, /data-profile-name="首阳二一" data-profile-sender="12345678"/);
  assert.match(digest.html, /data-profile-name="新来的路人" data-profile-sender="87654321"/);
  assert.match(digest.html, /<code><mark class="reader-hl">首阳<\/mark>二一<\/code>/);
  assert.match(digest.html, /class="quote-author" data-profile-name="首阳二一"/);

  // 4) SSR 验证 ProfileMiniCard：真实 QQ 头像 /api/avatar/<qq>、手动备注高亮、最多 2 条维度与未建档轻量卡
  const { default: MiniCardSfc } = await get("components/profiles/ProfileMiniCard.vue");
  const renderCardWith = async (mockItem) => {
    const app = createSSRApp({
      components: { MiniCardSfc },
      template: "<MiniCardSfc ref='mc' />",
      created() {},
    });
    // 直接通过 setup 渲染：包装一次受控状态
    const wrapped = {
      ...MiniCardSfc,
      setup(props, ctx) {
        const res = MiniCardSfc.setup(props, ctx);
        if (res && res.item) res.item.value = mockItem;
        return res;
      },
    };
    return renderToString(createSSRApp(wrapped));
  };

  const profHtml = await renderCardWith(profiled);
  assert.match(profHtml, /src="\/api\/avatar\/12345678"/);
  assert.match(profHtml, /QQ 12345678/);
  assert.match(profHtml, /prof-mini-note/);
  assert.match(profHtml, /私下交流过，判断节奏非常稳/);
  assert.match(profHtml, /查看完整画像/);
  assert.match(profHtml, /历史发言/);
  assert.doesNotMatch(profHtml, /不应出现的第三条/);
  assert.doesNotMatch(profHtml, /超出截断/);

  const unprofHtml = await renderCardWith(unprofiled);
  assert.match(unprofHtml, /src="\/api\/avatar\/87654321"/);
  assert.match(unprofHtml, /未建档/);
  assert.match(unprofHtml, /本地近期 14 条发言/);
  assert.match(unprofHtml, /前往建档/);
  assert.match(unprofHtml, /历史发言/);

  // 5) 历史发言直达 store 与 FeaturedHistoryModal 单人模式
  store.activeArchiveContext = { id: 42, group_id: "g88", group_name: "测试群", start_ts: 100, end_ts: 200 };
  openMemberHistoryModal({ groupId: "g88", sender: "87654321", senderName: "新来的路人", hasProfile: false });
  assert.equal(store.memberHistoryModal.open, true);
  assert.equal(store.memberHistoryModal.archive?.id, 42);

  const { default: FeaturedSfc } = await get("components/FeaturedHistoryModal.vue");
  const memberHistHtml = await renderToString(
    createSSRApp(FeaturedSfc, {
      group: { group_id: "g88", name: "测试群", featured_members: [], featured_senders: [] },
      sender: "87654321",
      senderName: "新来的路人",
      hasProfile: false,
      archive: store.activeArchiveContext,
      memberMode: true,
    })
  );
  assert.match(memberHistHtml, /is-single-member/);
  assert.match(memberHistHtml, /src="\/api\/avatar\/87654321"/);
  assert.match(memberHistHtml, /前往建档/);
  assert.match(memberHistHtml, /本篇时段/);
  assert.doesNotMatch(memberHistHtml, /member-rail/);

  // 6) 维度摘要区采用独立滚动容器（防穿透），单条摘要不截断且无半截字残影，头尾固定不滚动
  const css = readFileSync(new URL("../src/styles/profiles.css", import.meta.url), "utf8");
  const extractRule = (selector) => {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const m = css.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`));
    assert.ok(m, `未找到样式规则 ${selector}`);
    return m[1];
  };
  const cardRule = extractRule(".prof-mini");
  assert.match(cardRule, /overflow:\s*hidden/);
  assert.match(cardRule, /overscroll-behavior:\s*contain/);
  for (const fixedSel of [".prof-mini-head", ".prof-mini-oneliner", ".prof-mini-note", ".prof-mini-tags", ".prof-mini-actions"]) {
    assert.match(extractRule(fixedSel), /flex-shrink:\s*0/, `${fixedSel} 应固定不随内容压缩`);
  }
  const factsRule = extractRule(".prof-mini-facts");
  assert.match(factsRule, /max-height:\s*170px/);
  assert.match(factsRule, /overflow-y:\s*auto/);
  assert.match(factsRule, /overscroll-behavior:\s*contain/);
  assert.match(factsRule, /min-height:\s*0/);
  const factRule = extractRule(".prof-mini-fact");
  assert.doesNotMatch(factRule, /-webkit-line-clamp/);
  assert.doesNotMatch(factRule, /overflow:\s*hidden/);
  assert.match(factRule, /flex-shrink:\s*0/);
});

test("群友画像提速 · 并发进度汇总、有更新新增门槛筛选与预检弹窗模型/并发/预筛参数", async (t) => {
  const get = await load(t);
  const {
    NEW_MSG_THRESHOLD_PRESETS,
    selectMembersByNewThreshold,
    formatProfileTaskSummary,
  } = await get("core/profiles.js");

  // 1) 「有更新」批量勾选新增门槛筛选
  assert.deepEqual(NEW_MSG_THRESHOLD_PRESETS, [10, 30, 50, 100]);
  const sampleMembers = [
    { sender_id: "u1", display_name: "水友1", has_profile: true, new_effective_since_profile: 5 },
    { sender_id: "u2", display_name: "活跃2", has_profile: true, new_effective_since_profile: 30 },
    { sender_id: "u3", display_name: "话痨3", has_profile: true, new_effective_since_profile: 120 },
    { sender_id: "u4", display_name: "未建档4", has_profile: false, new_effective_since_profile: 80 },
  ];
  assert.deepEqual(selectMembersByNewThreshold(sampleMembers, 10), ["u2", "u3"]);
  assert.deepEqual(selectMembersByNewThreshold(sampleMembers, 30), ["u2", "u3"]);
  assert.deepEqual(selectMembersByNewThreshold(sampleMembers, 50), ["u3"]);
  assert.deepEqual(selectMembersByNewThreshold(sampleMembers, 100), ["u3"]);

  // 2) 并发任务进度条文案与汇总计数格式化
  const taskView = formatProfileTaskSummary({
    current: 12,
    total: 56,
    concurrency: 3,
    completed_members: [{ sender_id: "a" }, { sender_id: "b" }],
    skipped_no_change: [{ sender_id: "c" }, { sender_id: "d" }, { sender_id: "e" }],
    failed_members: [{ sender_id: "f" }],
    active_members: [
      { sender_id: "1", display_name: "张三" },
      { sender_id: "2", display_name: "李四" },
      { sender_id: "3", display_name: "王五" },
    ],
  });
  assert.equal(taskView.headline, "👤 画像生成中 (12/56) · 3 并发");
  assert.equal(taskView.detail, "已完成 2 / 跳过 3 / 失败 1 · 正在并行处理 3 人：张三、李四、王五");
  assert.equal(taskView.percent, 21);

  // 3) 预检弹窗切换快模型极速模式 / 并发数 / 快模型预筛（及全量模式自动关闭预筛）
  const genBodies = [];
  t.mock.method(globalThis, "fetch", async (url, options = {}) => {
    if (url === "/api/profiles/preflight") {
      return Response.json({
        group_id: "80001",
        group_name: "测试群",
        mode: "incremental",
        force: false,
        selected_count: 3,
        runnable_count: 3,
        skipped_count: 0,
        total_messages: 90,
        total_effective_messages: 80,
        total_chars: 4200,
        estimated_chunks: 3,
        model: "flagship-pro",
        map_model: "fast-flash",
        items: [],
      });
    }
    if (url === "/api/profiles/generate") {
      genBodies.push(JSON.parse(options.body));
      return Response.json({ ok: true, task_id: "prof_fast", already_running: false, task: { task_id: "prof_fast", status: "running" } });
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
        name: "sfc-script-only-prof-speed",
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
  const vm = scope.run(() =>
    PreflightComp.setup(
      { groupId: "80001", senderIds: ["u1", "u2", "u3"], topN: 0, initialMode: "incremental", initialForce: false, minEffectiveMsgs: 20, minChars: 300 },
      { expose() {}, emit() {} }
    )
  );
  await vm.runPreflight();
  assert.equal(vm.concurrency.value, 3);
  assert.equal(vm.fastScreen.value, true);
  assert.equal(vm.resolvedModel.value, "");

  // 切换到快模型极速模式 + 5 并发 + 开启预筛
  vm.modelPreset.value = "fast";
  vm.concurrency.value = 5;
  await vm.confirmGenerate();
  assert.equal(genBodies[0].model, "fast-flash");
  assert.equal(genBodies[0].concurrency, 5);
  assert.equal(genBodies[0].fast_screen, true);

  // 切换全量重算 -> 自动关闭预筛
  vm.mode.value = "full";
  vm.modelPreset.value = "custom";
  vm.customModel.value = "my-custom-model";
  vm.concurrency.value = 2;
  await vm.confirmGenerate();
  assert.equal(genBodies[1].model, "my-custom-model");
  assert.equal(genBodies[1].concurrency, 2);
  assert.equal(genBodies[1].fast_screen, false);

  // 4) 侧边栏在「有更新」批量模式下渲染新增条数门槛快捷勾选栏
  const { default: SidebarSfc } = await get("components/profiles/ProfileMemberSidebar.vue");
  const sidebarHtml = await renderToString(
    createSSRApp(SidebarSfc, {
      loading: false,
      items: sampleMembers,
      summary: { total_members: 4, qualified_members: 3, profiled_members: 3, has_new_members: 3 },
      activeSenderId: "u2",
      selectedIds: new Set(),
      filterMode: "has_new",
      sortBy: "new_msgs",
      keyword: "",
      batchMode: true,
    })
  );
  assert.match(sidebarHtml, /勾选新增 ≥ 30 条 \(2\)/);
  assert.match(sidebarHtml, /≥10/);
  assert.match(sidebarHtml, /≥30/);
  assert.match(sidebarHtml, /≥50/);
  assert.match(sidebarHtml, /≥100/);
});
