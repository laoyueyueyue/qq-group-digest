import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { createSSRApp } from "vue";
import { renderToString } from "vue/server-renderer";

const root = fileURLToPath(new URL("../", import.meta.url));
const anchor = "> 「先保存再更新游标」 —— 青禾 (15:30)";
const citation = { id: 3, message_row: 17, anchor, excerpt: "先保存再更新游标", sender_name: "青禾", sent_at: 123 };
const archive = { id: 9, group_id: "abc", group_name: "读书群" };

async function load(t) {
  const server = await createServer({
    root, server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  return (name) => server.ssrLoadModule("/src/" + name);
}

test("同一原话在主题卡和普通段落显示对应状态，不为代码和未核对引文创建按钮", async (t) => {
  const get = await load(t);
  const { renderDigestCards, renderMarkdown } = await get("core/markdown.js");
  const md = "## 核心观点\n### 1. 实践\n" + anchor + "\n> 「同名或改写的引文」 —— 青禾 (15:30)";
  const { html } = renderDigestCards(md, [citation]);
  assert.equal(html.match(/data-citation="3"/g).length, 1);
  assert.match(html, /查看原话/);
  assert.match(html, /未核对/);
  assert.match(renderDigestCards(anchor, [{ ...citation, message_row: null }]).html, /查看保留摘录/);
  assert.match(renderDigestCards(anchor, [{ ...citation, legacy: 1 }]).html, /查看历史匹配/);
  assert.doesNotMatch(renderMarkdown(anchor), /data-citation/);
  assert.doesNotMatch(renderDigestCards("```" + "\n" + anchor + "\n```", [citation]).html, /data-citation/);
});

test("过期原话可以回看和追问，追问只打开草稿并携带正确群号与日报", async (t) => {
  const get = await load(t);
  const kb = await get("core/knowledge.js");
  const { store } = await get("core/store.js");
  const { default: panel } = await get("components/SourceContext.vue");
  kb.showCitation(archive, { ...citation, message_row: null });
  const html = await renderToString(createSSRApp(panel));
  assert.match(html, /原消息已清理/);
  assert.match(html, /先保存再更新游标/);
  assert.match(html, /收藏摘录/);
  kb.askAbout({ content: citation.excerpt, summary_id: archive.id, group_ids: ["abc"], source_label: "青禾" });
  assert.equal(kb.evidence.value, null);
  assert.equal(store.qaDrawer.open, true);
  assert.equal(store.qaDrawer.draft.summaryId, 9);
  assert.deepEqual(store.qaDrawer.draft.groupIds, ["abc"]);
  assert.equal(store.qaDrawer.draft.quotedText, citation.excerpt);
  assert.equal(store.qaDrawer.draft.initialQuestion, "");
});

test("聊天消息和收藏编辑器保留来源并对未受信任的文本转义", async (t) => {
  const get = await load(t);
  const kb = await get("core/knowledge.js");
  const { default: editor } = await get("components/FavoriteEditor.vue");
  const { default: timeline } = await get("components/ChatTimeline.vue");
  const m = { id: 8, sender_name: "青禾", timestamp: 1000, content: "<script>test</script>\n备注内容" };
  const chat = await renderToString(createSSRApp(timeline, { items: [m] }));
  assert.match(chat, /☆ 收藏/);
  kb.collectMessage(m);
  assert.equal(kb.editor.value.source_id, 8);
  assert.equal(kb.editor.value.kind, "message");
  const html = await renderToString(createSSRApp(editor));
  assert.match(html, /&lt;script&gt;test/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /保存收藏/);
});
