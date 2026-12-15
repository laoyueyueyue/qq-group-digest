import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { createSSRApp } from "vue";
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

test("篇内筛词只展示命中条目并高亮正文，不破坏按钮且保留干净的对照快照", async (t) => {
  const get = await load(t);
  const { renderDigestCards } = await get("core/markdown.js");
  const md = [
    "## 今日概览",
    "今天重点聊了存储芯片与算力。",
    "",
    "## 核心干货与深度讨论",
    "### 1. HBM 产能紧张",
    "海力士 HBM3E 良率爬坡较快，关注 Q2 报价。",
    "### 2. 光模块出货节奏",
    "800G 订单稳健，1.6T 年底小批量。",
    "### 3. HBM 封装瓶颈",
    "CoWoS 产能与 HBM 堆叠共同决定出货上限。",
  ].join("\n");

  const full = renderDigestCards(md);
  assert.equal(full.filterStats.active, false);
  assert.equal(full.filterStats.totalCount, 4);
  assert.equal(Object.keys(full.items).length, 5); // 2 sections + 3 topics
  assert.match(full.html, /data-pin-item="digest-topic-1-0"/);

  const filtered = renderDigestCards(md, [], [], { filterKeyword: "HBM 产能" });
  assert.equal(filtered.filterStats.active, true);
  assert.equal(filtered.filterStats.matchedCount, 2);
  assert.equal(filtered.filterStats.totalCount, 4);
  assert.match(filtered.html, /<mark class="reader-hl">HBM<\/mark>/);
  assert.match(filtered.html, /<mark class="reader-hl">产能<\/mark>/);
  // 未命中的第 2 条（光模块）和概览应被标记为 is-filtered-out
  const hiddenCount = (filtered.html.match(/is-filtered-out/g) || []).length;
  assert.equal(hiddenCount, 2);
  // 按钮内文案不被 <mark> 破坏
  assert.doesNotMatch(filtered.html, /<button[^>]*>[^<]*<mark/);
  // items 快照保持干净，不带高亮标签
  assert.doesNotMatch(filtered.items["digest-topic-1-0"].html, /reader-hl/);

  const tocMatched = filtered.toc.filter((x) => x.level === "topic" && x.matched);
  assert.equal(tocMatched.length, 2);
});

test("全局并排对照栏支持钉住、去重更新、折叠、移除与自动收起", async (t) => {
  const get = await load(t);
  const {
    compareStore,
    pinCompareItem,
    togglePinCompareItem,
    toggleCompareItemCollapsed,
    unpinCompareItem,
    clearCompareItems,
    isComparePinned,
  } = await get("core/reading.js");

  clearCompareItems();
  assert.equal(compareStore.open, false);

  pinCompareItem({ key: "archive:1:t5", badge: "第 5 条", title: "条目五", html: "<p>内容五</p>" });
  pinCompareItem({ key: "archive:1:t15", badge: "第 15 条", title: "条目十五", html: "<p>内容十五</p>" });
  assert.equal(compareStore.open, true);
  assert.equal(compareStore.items.length, 2);
  assert.equal(isComparePinned("archive:1:t5"), true);

  toggleCompareItemCollapsed("archive:1:t5");
  assert.equal(compareStore.items.find((x) => x.key === "archive:1:t5")?.collapsed, true);

  // 再次 toggle 已钉住的条目会取消钉住
  togglePinCompareItem({ key: "archive:1:t5", title: "条目五" });
  assert.equal(compareStore.items.length, 1);
  assert.equal(isComparePinned("archive:1:t5"), false);

  unpinCompareItem("archive:1:t15");
  assert.equal(compareStore.items.length, 0);
  assert.equal(compareStore.open, false);
});

test("ReadingOutline 与 CompareDock 组件正常 SSR 渲染", async (t) => {
  const get = await load(t);
  const { default: ReadingOutline } = await get("components/ReadingOutline.vue");
  const { default: CompareDock } = await get("components/CompareDock.vue");
  const { pinCompareItem, clearCompareItems } = await get("core/reading.js");

  const outlineHtml = await renderToString(
    createSSRApp(ReadingOutline, {
      toc: [
        { id: "sec-1", label: "核心干货", level: "section", matched: true },
        { id: "tp-5", label: "5. 话题五", level: "topic", matched: true },
        { id: "tp-15", label: "15. 话题十五", level: "topic", matched: true },
      ],
      filterKeyword: "话题",
      filterStats: { active: true, matchedCount: 2, totalCount: 15 },
      activeId: "tp-5",
      hasPrevJump: true,
      allCollapsed: false,
      canPinWhole: true,
      pinnedIds: ["tp-5"],
    })
  );
  assert.match(outlineHtml, /篇内大纲/);
  assert.match(outlineHtml, /全折叠/);
  assert.match(outlineHtml, /上一处/);
  assert.match(outlineHtml, /5\. 话题五/);
  assert.match(outlineHtml, /15\. 话题十五/);

  clearCompareItems();
  pinCompareItem({
    key: "archive:9:tp-5",
    badge: "第 5 条",
    title: "话题五",
    meta: "投研群 · 2026-12-15",
    html: "<p>核心逻辑对比</p>",
    sourceAction: { type: "archive", id: 9, anchorId: "tp-5" },
  });
  const dockHtml = await renderToString(createSSRApp(CompareDock));
  assert.match(dockHtml, /并排对照/);
  assert.match(dockHtml, /第 5 条/);
  assert.match(dockHtml, /核心逻辑对比/);
  clearCompareItems();
});
