import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { getDateOffsetStr } from "../src/core/time.js";

test("快捷日期按工作时区的自然日计算，跨夏令时也不重复或跳过日期", (t) => {
  const now = t.mock.method(Date, "now", () => Date.parse("2026-03-09T04:10:00Z"));
  assert.equal(getDateOffsetStr(-1, "America/New_York"), "2026-03-08");
  now.mock.mockImplementation(() => Date.parse("2026-11-02T04:30:00Z"));
  assert.equal(getDateOffsetStr(-1, "America/New_York"), "2026-10-31");
  assert.equal(getDateOffsetStr(0, "Asia/Shanghai"), "2026-11-02");
});

test("精选和干货章节、独立话题默认展开，并保留目录和追问", async (t) => {
  const server = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  const { renderDigestCards } = await server.ssrLoadModule("/src/core/markdown.js");
  const { html, toc } = renderDigestCards([
    "## 今日概览", "摘要", "## 精选群友 · 观点与预期", "### 小周", "建议试点",
    "## 核心干货与深度讨论", "### 1. 方案", "先做验证", "### 2. 时间", "下周开始",
  ].join("\n"));
  assert.equal(html.match(/<details open /g).length, 5);
  assert.equal(html.match(/<\/details>/g).length, 5);
  assert.equal(html.match(/<summary><h3 class="topic-card-title">/g).length, 3);
  assert.equal(html.match(/data-quick-ask="topic"/g).length, 3);
  for (const entry of toc) assert.ok(html.includes(`id="${entry.id}"`));
  const plain = renderDigestCards("## 精选群友 · 观点与预期\n仅有一条观点").html;
  assert.match(plain, /<details open [^>]*sec-featured/);
  assert.match(plain, /仅有一条观点/);
});
