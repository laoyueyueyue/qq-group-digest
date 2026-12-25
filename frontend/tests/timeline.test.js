import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { effectScope, nextTick, reactive } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";

const root = fileURLToPath(new URL("../", import.meta.url));

async function mountTimelineSetup(t, initialProps) {
  const server = await createServer({
    root,
    configFile: false,
    resolve: { alias: { "@": fileURLToPath(new URL("../src", import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    plugins: [
      {
        name: "timeline-setup",
        transform(source, id) {
          if (id.endsWith("ChatTimeline.vue")) {
            return compileScript(parse(source).descriptor, { id: "timeline-test" }).content;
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
    items: [],
    groupId: "g1",
    idPrefix: "featured",
    modalMode: true,
    singleSender: true,
    highlight: "",
    loading: false,
    expired: false,
    retentionDays: 15,
    expectedCount: 0,
    senderWhitelistActive: false,
    allowedSenders: [],
    blockedCount: 0,
    includeAll: false,
    onebotConnected: false,
    fontLarge: false,
    ...initialProps,
  });
  const emitted = [];
  let exposed = {};
  const vm = scope.run(() =>
    component.setup(props, {
      emit(event, ...args) {
        emitted.push([event, ...args]);
      },
      expose(obj) {
        exposed = obj;
      },
    }),
  );
  return { vm, props, emitted, exposed };
}

function makeMessages(startId, count, { startTs = 1700000000, stepSec = 900, floorStart = startId } = {}) {
  return Array.from({ length: count }, (_, idx) => ({
    id: startId + idx,
    message_id: `m_${startId + idx}`,
    floor: floorStart + idx,
    sender_id: "10001",
    sender_name: "测试群友",
    timestamp: startTs + idx * stepSec,
    content: `第 ${startId + idx} 条发言内容`,
  }));
}

function createFakeTimelineEl(props, vm, { viewportTop = 100, clientHeight = 500, bubbleHeight = 80 } = {}) {
  let scrollTop = 0;
  const el = {
    clientHeight,
    get scrollHeight() {
      const count = vm.timelineModel.value.blocks.reduce(
        (sum, blk) => sum + (blk.kind === "group" ? blk.data.bubbles.length : 0),
        0,
      );
      return count * bubbleHeight;
    },
    get scrollTop() {
      return scrollTop;
    },
    set scrollTop(val) {
      const max = Math.max(0, el.scrollHeight - el.clientHeight);
      scrollTop = Math.max(0, Math.min(val, max));
    },
    getBoundingClientRect() {
      return { top: viewportTop, bottom: viewportTop + clientHeight };
    },
    querySelectorAll(selector) {
      if (selector !== ".chat-bubble") return [];
      const bubbles = [];
      let index = 0;
      for (const blk of vm.timelineModel.value.blocks) {
        if (blk.kind !== "group") continue;
        for (const b of blk.data.bubbles) {
          const offsetY = index * bubbleHeight;
          const bubbleKey = b.key;
          const bubbleFloor = String(b.floor);
          bubbles.push({
            dataset: { msgKey: bubbleKey, floor: bubbleFloor },
            getBoundingClientRect() {
              const top = viewportTop + offsetY - el.scrollTop;
              return { top, bottom: top + bubbleHeight };
            },
          });
          index += 1;
        }
      }
      return bubbles;
    },
    querySelector(selector) {
      const match = selector.match(/data-floor="([^"]+)"/);
      if (!match) return null;
      return el.querySelectorAll(".chat-bubble").find((b) => b.dataset.floor === match[1]) || null;
    },
  };
  return el;
}

test("时间轴样式禁用离屏高度估算并保持弹窗容器无滚动锚点干扰", () => {
  const css = readFileSync(fileURLToPath(new URL("../src/styles/timeline.css", import.meta.url)), "utf8");
  const groupRule = css.match(/\.chat-group\s*\{[^}]*\}/)?.[0] || "";
  assert.ok(groupRule, "应存在 .chat-group 样式规则");
  assert.doesNotMatch(groupRule, /content-visibility/);
  assert.doesNotMatch(groupRule, /contain-intrinsic-size/);

  const modalTimelineRule = css.match(/\.source-pane\.modal-mode\s+\.source-timeline\s*\{[^}]*\}/)?.[0] || "";
  assert.match(modalTimelineRule, /overflow-anchor:\s*none/);
});

test("前置加载更早 100 条消息时 block key 稳定，且正倒序均不因索引偏移重写已有节点", async (t) => {
  const recent = makeMessages(101, 100, { startTs: 1700100000, stepSec: 900 });
  const older = makeMessages(1, 100, { startTs: 1700000000, stepSec: 900 });
  const { vm, props } = await mountTimelineSetup(t, { items: recent });

  const beforeAscKeys = vm.timelineModel.value.blocks.map((b) => b.key);
  assert.equal(new Set(beforeAscKeys).size, beforeAscKeys.length);
  assert.ok(beforeAscKeys.every((k) => !/^(grp|div)_\d+$/.test(k)));

  props.items = [...older, ...recent];
  const afterAscKeys = vm.timelineModel.value.blocks.map((b) => b.key);
  assert.equal(new Set(afterAscKeys).size, afterAscKeys.length);
  assert.deepEqual(afterAscKeys.slice(-beforeAscKeys.length), beforeAscKeys);

  vm.toggleSortOrder();
  assert.equal(vm.sortOrder.value, "desc");
  props.items = recent;
  const beforeDescKeys = vm.timelineModel.value.blocks.map((b) => b.key);
  props.items = [...older, ...recent];
  const afterDescKeys = vm.timelineModel.value.blocks.map((b) => b.key);
  assert.deepEqual(afterDescKeys.slice(0, beforeDescKeys.length), beforeDescKeys);
});

test("正倒序滚轮方向触发更早加载，前置补入 100 条时当前阅读消息稳在原位且不重入触发", async (t) => {
  const recent = makeMessages(101, 100, { startTs: 1700100000, stepSec: 900, floorStart: 101 });
  // 模拟阅读期间有新消息到达导致楼层号交界重叠（older 末尾也含 floor=101，但 id 不同）
  const older = makeMessages(1, 100, { startTs: 1700000000, stepSec: 900, floorStart: 2 });
  const { vm, props, emitted, exposed } = await mountTimelineSetup(t, { items: recent });

  const el = createFakeTimelineEl(props, vm);
  vm.timelineEl.value = el;
  await exposed.scrollToBottomInstant();
  assert.equal(el.scrollTop, el.scrollHeight - el.clientHeight);

  // 向下/原地或远离顶部不触发 older
  el.scrollTop = 200;
  vm.onTimelineScroll();
  assert.equal(emitted.length, 0);

  // 向上滚动至顶部阈值内触发 older
  el.scrollTop = 20;
  vm.onTimelineScroll();
  assert.deepEqual(emitted, [["older"]]);

  // 在顶部阈值内反向往下滚（离开更早方向）不再触发 older
  el.scrollTop = 28;
  vm.onTimelineScroll();
  assert.equal(emitted.length, 1);

  // 记录当前首条可见气泡的视口纵坐标，前置加载 100 条后应完全保持在原位
  const anchorBefore = el
    .querySelectorAll(".chat-bubble")
    .find((b) => b.getBoundingClientRect().bottom > el.getBoundingClientRect().top);
  const topBefore = anchorBefore.getBoundingClientRect().top;

  await exposed.prependKeepingPosition(() => {
    props.items = [...older, ...recent];
  });

  const anchorAfter = el
    .querySelectorAll(".chat-bubble")
    .find((b) => b.dataset.msgKey === anchorBefore.dataset.msgKey);
  assert.ok(anchorAfter);
  assert.equal(anchorAfter.getBoundingClientRect().top, topBefore);
  assert.equal(el.scrollTop, 28 + 100 * 80);

  // 位置恢复后触发的异步 scroll 事件不应再次触发 older
  vm.onTimelineScroll();
  assert.equal(emitted.length, 1);

  // 切换到「最新在上」(desc)：向下滚至底部触发 older，反向往上滚不触发
  vm.toggleSortOrder();
  await nextTick();
  assert.equal(vm.sortOrder.value, "desc");
  assert.equal(el.scrollTop, 0);

  const remaining = el.scrollHeight - el.clientHeight;
  el.scrollTop = remaining - 10;
  vm.onTimelineScroll();
  assert.equal(emitted.length, 2);

  el.scrollTop = remaining - 20;
  vm.onTimelineScroll();
  assert.equal(emitted.length, 2);
});

test("工具栏具备 30vh 高度护栏、单行横滚轨道及右侧统计防裁切样式", () => {
  const css = readFileSync(fileURLToPath(new URL("../src/styles/timeline.css", import.meta.url)), "utf8");
  const ruleOf = (selector) => {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{[^}]*\\}`))?.[0] || "";
  };

  const toolbarRule = ruleOf(".source-toolbar");
  assert.match(toolbarRule, /max-height:\s*30vh/);
  assert.match(toolbarRule, /overflow-y:\s*auto/);
  assert.match(toolbarRule, /flex-shrink:\s*0/);

  const modalTimelineRule = ruleOf(".source-pane.modal-mode .source-timeline");
  assert.match(modalTimelineRule, /flex:\s*1 1 auto/);
  assert.match(modalTimelineRule, /min-height:\s*0/);

  const countTagRule = ruleOf(".source-count-tag");
  assert.match(countTagRule, /white-space:\s*nowrap/);
  assert.match(countTagRule, /flex-shrink:\s*0/);

  const trackRule = ruleOf(".jump-chips-track");
  assert.match(trackRule, /flex-wrap:\s*nowrap/);
  assert.match(trackRule, /overflow-x:\s*auto/);
});

test("跨度 >= 3 天自动按日期聚合直达并支持展开单日小时，<= 2 天保留按小时直达，支持仅看含图/语音过滤", async (t) => {
  // 构造跨 5 天（每天 3 个不同小时）的消息，并混入图片和语音附件
  const baseTs = Date.UTC(2026, 9, 1, 1, 0, 0) / 1000; // 2026-10-01 09:00 Asia/Shanghai
  const multiDayItems = [];
  let seq = 1;
  for (let d = 0; d < 5; d += 1) {
    for (let h = 0; h < 3; h += 1) {
      const id = seq++;
      multiDayItems.push({
        id,
        message_id: `md_${id}`,
        floor: id,
        sender_id: "10001",
        sender_name: "群友A",
        timestamp: baseTs + d * 86400 + h * 3600,
        content: `第 ${d + 1} 天第 ${h + 1} 时段消息`,
        media:
          id === 2
            ? [{ id: 901, media_type: "image", url: "/api/media/files/901" }]
            : id === 8
              ? [{ id: 902, media_type: "audio", url: "/api/media/files/902", playable: true }]
              : [],
      });
    }
  }

  const { vm, props } = await mountTimelineSetup(t, {
    items: multiDayItems,
    singleSender: false,
    idPrefix: "mdl",
  });

  // >= 3 天：自动按日期聚合
  assert.equal(vm.timelineModel.value.dayCount, 5);
  assert.equal(vm.timelineModel.value.useDayNav, true);
  assert.equal(vm.timelineModel.value.days.length, 5);
  assert.equal(vm.timelineModel.value.days[0].label, "10-01 (3)");
  assert.equal(vm.timelineModel.value.days[0].hours.length, 3);
  assert.equal(vm.selectedDayObj.value, null);

  // 点击某日：高亮该日并按需展开该日小时列表，锚点指向该日首条气泡
  const day3 = vm.timelineModel.value.days[2];
  vm.jumpToDay(day3);
  assert.equal(vm.selectedJumpDay.value, day3.day);
  assert.equal(vm.selectedDayObj.value?.day, day3.day);
  assert.equal(vm.selectedDayObj.value?.hours.length, 3);
  assert.equal(vm.activeHourAnchor.value, day3.anchorId);
  const allBubbles = vm.timelineModel.value.blocks
    .filter((b) => b.kind === "group")
    .flatMap((b) => b.data.bubbles);
  assert.ok(allBubbles.some((b) => b.anchorId === day3.anchorId));

  // 仅看含图/语音本地过滤（0 请求）
  assert.equal(vm.mediaMsgCount.value, 2);
  vm.onlyMedia.value = true;
  assert.equal(vm.timelineModel.value.count, 2);
  assert.equal(vm.timelineModel.value.useDayNav, false); // 过滤后仅剩 2 天 -> 自动切回小时模式
  assert.equal(vm.selectedDayObj.value, null); // 不存在的选中日自动收起

  // <= 2 天场景：直接按小时直达
  vm.onlyMedia.value = false;
  props.items = multiDayItems.slice(0, 6); // 仅前 2 天
  assert.equal(vm.timelineModel.value.dayCount, 2);
  assert.equal(vm.timelineModel.value.useDayNav, false);
  assert.equal(vm.timelineModel.value.hours.length, 6);
});

test("ChatTimeline SSR 渲染多天日期导航、两天小时导航与仅看含图/语音控件", async (t) => {
  const server = await createServer({
    root,
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());

  const { createSSRApp } = await import("vue");
  const { renderToString } = await import("vue/server-renderer");
  const { default: ChatTimeline } = await server.ssrLoadModule("/src/components/ChatTimeline.vue");

  const baseTs = Date.UTC(2026, 9, 1, 2, 0, 0) / 1000;
  const makeDayMsg = (idx, dayOffset, hourOffset = 0) => ({
    id: idx,
    message_id: `ssr_${idx}`,
    floor: idx,
    sender_id: "20001",
    sender_name: "老王",
    timestamp: baseTs + dayOffset * 86400 + hourOffset * 3600,
    content: `消息 ${idx}`,
    media: idx === 1 ? [{ id: 501, media_type: "image", url: "/api/media/files/501" }] : [],
  });

  // 8 天数据：展示按日期直达 + 展开全部按钮 + 仅看含图/语音
  const multiItems = Array.from({ length: 8 }, (_, i) => makeDayMsg(i + 1, i));
  const multiHtml = await renderToString(
    createSSRApp(ChatTimeline, { items: multiItems, modalMode: true, singleSender: false, idPrefix: "mdl" })
  );
  assert.match(multiHtml, /按日期直达/);
  assert.match(multiHtml, /展开全部 \(8\)/);
  assert.match(multiHtml, /仅看含图\/语音/);
  assert.match(multiHtml, /source-count-tag/);

  // 2 天数据：展示按时段直达
  const twoDayItems = [makeDayMsg(1, 0, 0), makeDayMsg(2, 0, 2), makeDayMsg(3, 1, 1)];
  const twoDayHtml = await renderToString(
    createSSRApp(ChatTimeline, { items: twoDayItems, modalMode: false, singleSender: false, idPrefix: "src" })
  );
  assert.match(twoDayHtml, /按时段直达/);
  assert.doesNotMatch(twoDayHtml, /按日期直达/);
});
