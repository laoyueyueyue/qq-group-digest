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
