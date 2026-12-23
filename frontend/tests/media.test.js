import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { effectScope, reactive } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";

import {
  closeLightbox,
  lightboxState,
  markMediaKept,
  normalizeMediaEntry,
  openLightbox,
  stepLightbox,
} from "../src/core/lightbox.js";
import { isBareImagePlaceholder, isNoiseMessage } from "../src/core/utils.js";

const root = fileURLToPath(new URL("../", import.meta.url));

test("lightbox state opens, clamps index, steps cleanly, and marks kept", () => {
  closeLightbox();
  assert.equal(openLightbox([]), false);
  assert.equal(lightboxState.open, false);

  const ok = openLightbox(
    [
      { id: 10, url: "/api/media/files/10", width: 800, height: 600, keep_forever: false },
      { id: 11, url: "/api/media/files/11", width: 1200, height: 3200, keep_forever: false },
    ],
    5
  );
  assert.equal(ok, true);
  assert.equal(lightboxState.open, true);
  assert.equal(lightboxState.index, 1);

  assert.equal(stepLightbox(1), 1);
  assert.equal(stepLightbox(-1), 0);
  assert.equal(stepLightbox(-1), 0);

  markMediaKept(10);
  assert.equal(lightboxState.items[0].keep_forever, true);
  assert.equal(lightboxState.items[1].keep_forever, false);

  closeLightbox();
  assert.equal(lightboxState.open, false);
});

test("normalizeMediaEntry fills fallback url and metadata", () => {
  const entry = normalizeMediaEntry({ id: 42, width: 640, height: 480 }, { sender_name: "老王", timestamp: 1700000000 });
  assert.equal(entry.url, "/api/media/files/42");
  assert.equal(entry.sender_name, "老王");
  assert.equal(entry.timestamp, 1700000000);
  assert.equal(normalizeMediaEntry({}), null);
});

test("isNoiseMessage never hides messages carrying stored media and detects bare image placeholders", () => {
  assert.equal(isNoiseMessage({ content: "[图片]", is_noise: true }), true);
  assert.equal(
    isNoiseMessage({
      content: "[图片]",
      is_noise: true,
      media: [{ id: 1, url: "/api/media/files/1" }],
    }),
    false
  );
  assert.equal(isBareImagePlaceholder("[图片]"), true);
  assert.equal(isBareImagePlaceholder("  [图片] [图片] "), true);
  assert.equal(isBareImagePlaceholder("看这张财报截图 [图片]"), false);
});

test("collectMedia opens FavoriteEditor with kind=media and preview url", async (t) => {
  const server = await createServer({
    root,
    configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());

  const { collectMedia, editor, kinds } = await server.ssrLoadModule("/src/core/knowledge.js");
  editor.value = null;
  assert.equal(kinds.media, "图片");
  collectMedia({
    id: 99,
    url: "/api/media/files/99",
    original_name: "kline.webp",
    sender_name: "研究员",
  });
  assert.equal(editor.value.kind, "media");
  assert.equal(editor.value.source_id, 99);
  assert.equal(editor.value.mediaUrl, "/api/media/files/99");
  editor.value = null;
});

test("ChatTimeline keeps image messages visible with hideNoise enabled and builds page gallery", async (t) => {
  const server = await createServer({
    root,
    configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    plugins: [
      {
        name: "timeline-media-test",
        transform(source, id) {
          if (id.endsWith("ChatTimeline.vue")) {
            return compileScript(parse(source).descriptor, { id: "timeline-media-test" }).content;
          }
          if (id.endsWith(".vue")) {
            return "export default {};";
          }
        },
      },
    ],
  });
  const scope = effectScope();
  t.after(async () => {
    scope.stop();
    await server.close();
  });

  const { default: component } = await server.ssrLoadModule("/src/components/ChatTimeline.vue");
  const props = reactive({
    items: [
      {
        id: 1,
        message_id: "m1",
        sender_id: "1001",
        sender_name: "甲",
        content: "[表情]",
        msg_type: "sticker",
        timestamp: 1700000100,
        floor: 1,
        is_noise: true,
        media: [],
      },
      {
        id: 2,
        message_id: "m2",
        sender_id: "1001",
        sender_name: "甲",
        content: "[图片]",
        msg_type: "image",
        timestamp: 1700000120,
        floor: 2,
        is_noise: false,
        media: [{ id: 501, url: "/api/media/files/501", width: 800, height: 600 }],
      },
      {
        id: 3,
        message_id: "m3",
        sender_id: "1002",
        sender_name: "乙",
        content: "附带说明文字 [图片]",
        msg_type: "text",
        timestamp: 1700000140,
        floor: 3,
        is_noise: false,
        media: [{ id: 502, url: "/api/media/files/502", width: 1200, height: 900 }],
      },
    ],
    groupId: "g1",
    idPrefix: "test",
    modalMode: false,
    singleSender: false,
    highlight: "",
    loading: false,
    expired: false,
    retentionDays: 15,
    expectedCount: 3,
    senderWhitelistActive: false,
    allowedSenders: [],
    blockedCount: 0,
    includeAll: false,
    onebotConnected: false,
    fontLarge: false,
  });

  const setupRes = scope.run(() =>
    component.setup(props, { emit: () => {}, expose: () => {}, slots: {}, attrs: {} })
  );

  const model = setupRes.timelineModel.value;
  // 纯表情被隐藏，两条带图消息保留
  assert.equal(model.count, 2);
  assert.equal(model.allMedia.length, 2);
  assert.deepEqual(
    model.allMedia.map((m) => m.id),
    [501, 502]
  );

  const groups = model.blocks.filter((b) => b.kind === "group");
  assert.equal(groups.length, 2);
  assert.equal(groups[0].data.bubbles[0].hideText, true);
  assert.equal(groups[1].data.bubbles[0].hideText, false);
});

test("media components enforce lazy loading, top-layer dialog lightbox, and zero external CDN", () => {
  const thumbSrc = readFileSync(new URL("../src/components/MediaThumbGrid.vue", import.meta.url), "utf-8");
  const lightboxSrc = readFileSync(new URL("../src/components/ImageLightbox.vue", import.meta.url), "utf-8");
  const settingsSrc = readFileSync(new URL("../src/views/SettingsView.vue", import.meta.url), "utf-8");
  const healthSrc = readFileSync(new URL("../src/components/monitor/MonitorHealthTab.vue", import.meta.url), "utf-8");

  assert.match(thumbSrc, /loading="lazy"/);
  assert.match(lightboxSrc, /<dialog[\s\S]*media-lightbox-dialog/);
  assert.match(lightboxSrc, /@cancel\.prevent="closeLightbox"/);
  assert.doesNotMatch(lightboxSrc, /https?:\/\//i);
  assert.match(settingsSrc, /row\.save_images/);
  assert.match(healthSrc, /storage-seg-media/);
});
