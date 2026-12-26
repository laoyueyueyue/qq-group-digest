import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { effectScope, reactive } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";

import {
  audioPlayerState,
  formatAudioClock,
  formatAudioDuration,
  seekAudio,
  setAudioFactory,
  stopAudio,
  toggleAudio,
} from "../src/core/audioPlayer.js";
import {
  closeLightbox,
  lightboxState,
  markMediaKept,
  normalizeMediaEntry,
  openLightbox,
  stepLightbox,
} from "../src/core/lightbox.js";
import { isBareAudioPlaceholder, isBareImagePlaceholder, isBareMediaPlaceholder, isNoiseMessage } from "../src/core/utils.js";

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
        is_noise: true,
        media: [{ id: 501, url: "/api/media/files/501", width: 800, height: 600, ocr_text: "截图关键词" }],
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
  setupRes.keyword.value = "截图关键词";
  assert.deepEqual(setupRes.timelineModel.value.allMedia.map((m) => m.id), [501]);

  const gallery = await server.ssrLoadModule("/src/core/lightbox.js");
  const { useImageOcr } = await server.ssrLoadModule("/src/core/useImageOcr.js");
  props.items[2].media.push({ media_type: "audio", id: 503, transcript_text: "录音关键词" });
  const results = [
    { items: [{ id: 501, ocr_status: "idle" }] },
    { ok: true, media: { id: 501, ocr_status: "done", ocr_text: "刚识别的内容" } },
    { items: [{ id: 501, ocr_status: "done", ocr_text: "刚识别的内容" }] },
    { ok: true, media: { id: 501, ocr_status: "empty" } },
  ];
  t.mock.method(globalThis, "fetch", async () => new Response(JSON.stringify(results.shift())));
  async function recognizeAndClose() {
    gallery.openLightbox(setupRes.timelineModel.value.allMedia);
    const panel = effectScope();
    const ui = panel.run(() => useImageOcr(gallery.lightboxState.items[0]));
    await new Promise(resolve => setImmediate(resolve));
    await ui.run();
    gallery.closeLightbox();
    panel.stop();
  }
  await recognizeAndClose();
  setupRes.keyword.value = "刚识别";
  assert.deepEqual(setupRes.timelineModel.value.allMedia.map(m => m.id), [501]);
  assert.equal(setupRes.timelineModel.value.allMedia[0].ocr_text, "刚识别的内容");
  await recognizeAndClose();
  assert.equal(setupRes.timelineModel.value.count, 0);
  setupRes.keyword.value = "截图关键词";
  assert.equal(setupRes.timelineModel.value.count, 0);
  assert.equal(props.items[1].media[0].ocr_text, "截图关键词");
  setupRes.keyword.value = "录音关键词";
  assert.deepEqual(setupRes.timelineModel.value.allMedia.map(m => m.id), [502]);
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
  assert.match(settingsSrc, /row\.save_audio/);
  assert.match(settingsSrc, /form\.asr\.mode/);
  assert.match(healthSrc, /storage-seg-media/);
  assert.match(healthSrc, /storage-seg-audio/);

  const audioBubbleSrc = readFileSync(new URL("../src/components/AudioBubble.vue", import.meta.url), "utf-8");
  assert.doesNotMatch(audioBubbleSrc, /https?:\/\//i);
  assert.match(audioBubbleSrc, /\/api\/media\/\$\{id\}\/transcribe/);
  assert.match(thumbSrc, /AudioBubble/);

  const backfillModalSrc = readFileSync(new URL("../src/components/MediaBackfillModal.vue", import.meta.url), "utf-8");
  const dashboardSrc = readFileSync(new URL("../src/views/DashboardView.vue", import.meta.url), "utf-8");
  assert.doesNotMatch(backfillModalSrc, /https?:\/\//i);
  assert.match(backfillModalSrc, /近 24 小时/);
  assert.match(backfillModalSrc, /近 3 天/);
  assert.match(backfillModalSrc, /近 7 天/);
  assert.match(backfillModalSrc, /同时重试此前下载失败的媒体/);
  assert.match(dashboardSrc, /补拉缺失图片\/语音/);
  assert.match(healthSrc, /media-health-badge/);
  assert.match(healthSrc, /ready_count/);
  assert.match(healthSrc, /pending_count/);
  assert.match(healthSrc, /failed_count/);
});

test("audioPlayer enforces single active track, pause/resume, seeking, and duration formatting", async () => {
  assert.equal(formatAudioDuration(0), "语音");
  assert.equal(formatAudioDuration(28.4), '28"');
  assert.equal(formatAudioDuration(65), `1'05"`);
  assert.equal(formatAudioClock(75), "1:15");

  const fakeEvents = [];
  const fakeEl = {
    src: "",
    currentTime: 0,
    duration: 20,
    paused: true,
    load() {
      fakeEvents.push("load:" + this.src);
    },
    play() {
      this.paused = false;
      fakeEvents.push("play:" + this.src);
      return Promise.resolve();
    },
    pause() {
      this.paused = true;
      fakeEvents.push("pause:" + this.src);
    },
    addEventListener() {},
  };
  setAudioFactory(() => fakeEl);

  const a1 = { id: 1, url: "/api/media/files/1", duration_sec: 20 };
  const a2 = { id: 2, url: "/api/media/files/2", duration_sec: 35 };

  await toggleAudio(a1);
  assert.equal(audioPlayerState.activeKey, "media:1");
  assert.equal(audioPlayerState.playing, true);

  // 点击另一条语音自动暂停上一条并切换
  await toggleAudio(a2);
  assert.equal(audioPlayerState.activeKey, "media:2");
  assert.equal(audioPlayerState.playing, true);
  assert.ok(fakeEvents.includes("pause:/api/media/files/1"));

  // 拖动进度条
  assert.equal(seekAudio(a2, 0.5), true);
  assert.equal(audioPlayerState.currentTime, 10);

  // 再次点击当前播放条暂停
  await toggleAudio(a2);
  assert.equal(audioPlayerState.playing, false);

  stopAudio();
  setAudioFactory(null);
});

test("lightbox ignores audio items and media placeholders match [语音]", () => {
  closeLightbox();
  assert.equal(
    openLightbox([
      { id: 1, media_type: "audio", url: "/api/media/files/1", duration_sec: 12 },
    ]),
    false
  );
  assert.equal(
    openLightbox([
      { id: 1, media_type: "audio", url: "/api/media/files/1", duration_sec: 12 },
      { id: 2, media_type: "image", url: "/api/media/files/2", width: 400, height: 300 },
    ]),
    true
  );
  assert.equal(lightboxState.items.length, 1);
  assert.equal(lightboxState.items[0].id, 2);
  closeLightbox();

  const audioDto = normalizeMediaEntry({
    id: 7,
    media_type: "audio",
    duration_sec: 28,
    transcript_text: "测试转写",
    asr_status: "done",
    playable: true,
  });
  assert.equal(audioDto.media_type, "audio");
  assert.equal(audioDto.duration_sec, 28);
  assert.equal(audioDto.transcript_text, "测试转写");
  assert.equal(audioDto.asr_status, "done");
  assert.equal(audioDto.playable, true);

  assert.equal(isBareAudioPlaceholder("[语音]"), true);
  assert.equal(isBareMediaPlaceholder("[语音]"), true);
  assert.equal(isBareMediaPlaceholder("看这段语音 [语音]"), false);
});

test("asrPoller batches queued/transcribing audio ids, syncs queue size, and stops when unsubscribed", async (t) => {
  const root = fileURLToPath(new URL("../", import.meta.url));
  const server = await createServer({
    root,
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(async () => {
    await server.close();
  });

  const { store } = await server.ssrLoadModule("/src/core/store.js");
  const {
    subscribeAsrStatus,
    pollAsrStatusesNow,
    getSubscribedAsrIds,
    resetAsrPoller,
  } = await server.ssrLoadModule("/src/core/asrPoller.js");

  t.after(() => resetAsrPoller());
  resetAsrPoller();

  const requestedUrls = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    requestedUrls.push(String(url));
    return Response.json({
      items: [
        { id: 101, asr_status: "done", transcript_text: "转写完成文本", asr_error: "", analysis_model: "api:whisper-1", analyzed_at: 1700000100 },
        { id: 102, asr_status: "failed", transcript_text: "", asr_error: "语音转写超时", analysis_model: "", analyzed_at: 0 },
      ],
      by_id: {
        "101": { id: 101, asr_status: "done", transcript_text: "转写完成文本", asr_error: "", analysis_model: "api:whisper-1", analyzed_at: 1700000100 },
        "102": { id: 102, asr_status: "failed", transcript_text: "", asr_error: "语音转写超时", analysis_model: "", analyzed_at: 0 },
      },
      asr_queue_size: 2,
      asr_queued_count: 1,
      asr_active_count: 1,
      asr_completed_count: 5,
      asr_failed_count: 1,
    });
  });

  const received101 = [];
  const received102 = [];
  const unsub1 = subscribeAsrStatus(101, (entry) => received101.push(entry));
  const unsub2 = subscribeAsrStatus(102, (entry) => received102.push(entry));
  assert.deepEqual(getSubscribedAsrIds(), [101, 102]);

  await pollAsrStatusesNow();
  assert.equal(requestedUrls.length, 1);
  assert.equal(requestedUrls[0], "/api/media/asr-status?ids=101,102");
  assert.equal(received101.length, 1);
  assert.equal(received101[0].asr_status, "done");
  assert.equal(received101[0].transcript_text, "转写完成文本");
  assert.equal(received102.length, 1);
  assert.equal(received102[0].asr_status, "failed");
  assert.equal(received102[0].asr_error, "语音转写超时");
  assert.equal(store.mediaQueue.asr_queue_size, 2);
  assert.equal(store.mediaQueue.asr_completed_count, 5);

  unsub1();
  unsub2();
  assert.deepEqual(getSubscribedAsrIds(), []);
});

test("AudioBubble distinguishes queued/transcribing/failed states and TaskBannerStack displays ASR remaining count", async (t) => {
  const root = fileURLToPath(new URL("../", import.meta.url));
  const server = await createServer({
    root,
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());

  const { createSSRApp } = await import("vue");
  const { renderToString } = await import("vue/server-renderer");
  const { store } = await server.ssrLoadModule("/src/core/store.js");
  const { default: AudioBubble } = await server.ssrLoadModule("/src/components/AudioBubble.vue");
  const { default: TaskBannerStack } = await server.ssrLoadModule("/src/components/TaskBannerStack.vue");

  const queuedHtml = await renderToString(
    createSSRApp(AudioBubble, {
      item: { id: 11, media_type: "audio", url: "/api/media/files/11", playable: true, asr_status: "queued" },
    })
  );
  assert.match(queuedHtml, /排队转写中/);
  assert.match(queuedHtml, /立即转写/);

  const txHtml = await renderToString(
    createSSRApp(AudioBubble, {
      item: { id: 12, media_type: "audio", url: "/api/media/files/12", playable: true, asr_status: "transcribing" },
    })
  );
  assert.match(txHtml, /⏳ 转写中/);

  const failedHtml = await renderToString(
    createSSRApp(AudioBubble, {
      item: {
        id: 13,
        media_type: "audio",
        url: "/api/media/files/13",
        playable: true,
        asr_status: "failed",
        asr_error: "语音转写超时（超过 120s）",
      },
    })
  );
  assert.match(failedHtml, /重试转写/);
  assert.match(failedHtml, /语音转写超时/);

  store.mediaQueue.pending_total = 0;
  store.mediaQueue.asr_queue_size = 4;
  store.mediaQueue.asr_completed_count = 3;
  const bannerHtml = await renderToString(createSSRApp(TaskBannerStack));
  assert.match(bannerHtml, /语音转写中：剩余 4 条/);
  store.mediaQueue.asr_queue_size = 0;
  store.mediaQueue.asr_completed_count = 0;
});
