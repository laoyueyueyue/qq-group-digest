import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { setImmediate as settle } from "node:timers/promises";
import { createServer } from "vite";
import { renderToString } from "vue/server-renderer";
import { createSSRApp, effectScope, nextTick } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";

// 使用组件自身的 setup 和响应式状态，手动控制各次 HTTP 响应顺序。
test("切群时忽略过期的加载、同步及保存响应", async (t) => {
  const root = fileURLToPath(new URL("../", import.meta.url));
  const server = await createServer({
    root, configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    plugins: [{
      name: "picker-setup",
      transform(source, id) {
        if (id.endsWith("MemberPickerModal.vue")) {
          return compileScript(parse(source).descriptor, { id: "picker-test" }).content;
        }
      },
    }],
  });
  const scope = effectScope();
  t.after(async () => {
    scope.stop();
    await server.close();
  });
  const pending = new Map();
  t.mock.method(globalThis, "fetch", (url) => new Promise(resolve => {
    pending.set(url, (data) => resolve(Response.json(data)));
  }));
  const { store, openMemberPicker } = await server.ssrLoadModule("/src/core/store.js");
  const { default: component } = await server.ssrLoadModule("/src/components/MemberPickerModal.vue");
  const vm = scope.run(() => component.setup({}, { expose() {} }));
  async function open(groupId) {
    openMemberPicker({ groupId, mode: "dashboard" });
    await nextTick();
  }
  async function reply(path, data) {
    assert.ok(pending.has(path), path);
    pending.get(path)(data);
    pending.delete(path);
    await settle();
  }
  await open("a");
  await open("b");
  const current = { members: [{ sender_id: "2" }], allowed_senders: ["2"] };
  await reply("/api/groups/b/members", current);
  await reply("/api/groups/a/members", { members: [], allowed_senders: ["1"] });
  assert.deepEqual(vm.selectedList.value, ["2"]);
  assert.equal(vm.members.value[0].sender_id, "2");
  const sync = vm.syncFromQQ();
  await open("a");
  await reply("/api/groups/a/members", { members: [{ sender_id: "1" }] });
  await reply("/api/groups/b/members/sync", current);
  await sync;
  assert.equal(vm.members.value[0].sender_id, "1");
  assert.equal(vm.syncing.value, false);
  vm.manualInput.value = "12345";
  vm.addManual();
  assert.deepEqual(vm.selectedList.value, ["12345"]);
  const save = vm.confirmSelection();
  await open("b");
  await reply("/api/groups/b/members", current);
  await reply("/api/groups/a/allowed-senders", { allowed_senders: ["12345"] });
  await reply("/api/dashboard", {});
  await save;
  assert.equal(store.memberPicker.open, true);
  assert.deepEqual(vm.selectedList.value, ["2"]);
  openMemberPicker({ groupId: "b", mode: "dashboard", featured: true });
  await nextTick();
  await reply("/api/groups/b/members?limit=2000", { ...current, featured_senders: ["3"] });
  assert.deepEqual(vm.selectedList.value, ["3"]);
  const featuredSave = vm.confirmSelection();
  await reply("/api/groups/b/featured-senders", { featured_senders: ["3"] });
  await reply("/api/dashboard", {});
  await featuredSave;
  assert.equal(store.memberPicker.open, false);
  assert.equal(pending.size, 0);
});


test("控制台卡片不平铺白名单成员名，悬停提示保留名片与对应 QQ 号", async (t) => {
  const root = fileURLToPath(new URL("../", import.meta.url));
  const server = await createServer({
    root, server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  const { store } = await server.ssrLoadModule("/src/core/store.js");
  const { default: dashboard } = await server.ssrLoadModule("/src/views/DashboardView.vue");
  store.dashboard = {
    groups: [{
      group_id: "demo", name: "模拟群", enabled: true, allowed_senders: ["10001", "10002"],
      allowed_sender_names: ["青禾", "10002"], pending_messages: 2,
    }],
  };
  const html = await renderToString(createSSRApp(dashboard));
  assert.match(html, /精选群友/);
  assert.doesNotMatch(html, /selected-senders/);
  assert.doesNotMatch(html, /仅看 青禾、10002/);
  assert.match(html, /青禾 \(10001\)、10002/);
});

test("成员选择弹窗固定区块禁止压缩，已选标签区防裁切且列表独占剩余高度", () => {
  const css = readFileSync(fileURLToPath(new URL("../src/styles/modals.css", import.meta.url)), "utf8");
  const ruleOf = (selector) => {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{[^}]*\\}`))?.[0] || "";
  };

  for (const sel of [".modal-header", ".mp-filter-tabs", ".mp-hint", ".mp-toolbar", ".mp-selected-chips", ".mp-footer"]) {
    assert.match(ruleOf(sel), /flex-shrink:\s*0/, `${sel} 应声明 flex-shrink: 0`);
  }

  const chipsRule = ruleOf(".mp-selected-chips");
  assert.match(chipsRule, /max-height:\s*18vh/);
  assert.match(chipsRule, /overflow-y:\s*auto/);

  const chipRule = ruleOf(".mp-chip");
  assert.match(chipRule, /max-width:\s*100%/);
  assert.match(ruleOf(".mp-chip-label"), /text-overflow:\s*ellipsis/);

  const listRule = ruleOf(".mp-member-list");
  assert.match(listRule, /flex:\s*1 1 auto/);
  assert.match(listRule, /min-height:\s*180px/);
});
