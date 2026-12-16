import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createServer } from "vite";
import { createSSRApp } from "vue";
import { renderToString } from "vue/server-renderer";
import {
  buildDailyTrendChart,
  buildDiagnosisCopyText,
  computeNiceMax,
  formatBytes,
  formatDurationMs,
  formatTokensCompact,
  getLatencyLevel,
  sortModelMetrics,
} from "../src/core/monitor.js";

const root = fileURLToPath(new URL("../", import.meta.url));

test("格式化与延迟等级工具函数边界行为准确", () => {
  assert.equal(formatTokensCompact(0), "0");
  assert.equal(formatTokensCompact(850), "850");
  assert.equal(formatTokensCompact(15200), "15.2k");
  assert.equal(formatTokensCompact(1_250_000), "1.25M");

  assert.equal(formatDurationMs(0), "-");
  assert.equal(formatDurationMs(640), "640 ms");
  assert.equal(formatDurationMs(2450), "2.45 s");
  assert.equal(formatDurationMs(125_000), "2m 5s");

  assert.equal(formatBytes(512), "512 B");
  assert.equal(formatBytes(2048), "2.0 KB");
  assert.equal(formatBytes(3 * 1024 * 1024), "3.00 MB");

  assert.equal(getLatencyLevel(0).level, "none");
  assert.equal(getLatencyLevel(900).level, "fast");
  assert.equal(getLatencyLevel(3200).level, "normal");
  assert.equal(getLatencyLevel(8500).level, "slow");
});

test("离线 SVG 每日趋势图计算堆叠柱、刻度与 30 天稀疏标签", () => {
  assert.equal(computeNiceMax(0), 100);
  assert.equal(computeNiceMax(1350), 2000);
  assert.equal(computeNiceMax(4200), 5000);
  assert.equal(computeNiceMax(7800), 10000);

  const days = [
    { date: "2026-12-09", label: "12-09", prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, ok_calls: 0, error_calls: 0, cache_hits: 0 },
    { date: "2026-12-10", label: "12-10", prompt_tokens: 3000, completion_tokens: 1000, total_tokens: 4000, ok_calls: 2, error_calls: 1, cache_hits: 2 },
    { date: "2026-12-11", label: "12-11", prompt_tokens: 1200, completion_tokens: 300, total_tokens: 1500, ok_calls: 1, error_calls: 0, cache_hits: 0 },
  ];
  const chart = buildDailyTrendChart(days, { width: 760, height: 232 });
  assert.equal(chart.hasData, true);
  assert.equal(chart.yMax, 5000);
  assert.equal(chart.yTicks.length, 5);
  assert.equal(chart.bars.length, 3);

  const bar0 = chart.bars[0];
  assert.equal(bar0.promptH, 0);
  assert.equal(bar0.compH, 0);

  const bar1 = chart.bars[1];
  assert.ok(bar1.promptH > bar1.compH);
  assert.ok(bar1.compY < bar1.promptY);
  assert.equal(bar1.error_calls, 1);

  // 30 天时自动稀疏显示 X 轴标签避免重叠
  const month = Array.from({ length: 30 }, (_, i) => ({
    date: `2026-11-${String(i + 1).padStart(2, "0")}`,
    label: `11-${String(i + 1).padStart(2, "0")}`,
    prompt_tokens: 100,
    completion_tokens: 50,
    total_tokens: 150,
  }));
  const monthChart = buildDailyTrendChart(month);
  const shown = monthChart.bars.filter((b) => b.showLabel);
  assert.equal(monthChart.bars[0].showLabel, true);
  assert.equal(monthChart.bars[29].showLabel, true);
  assert.ok(shown.length < 15);
});

test("模型性能榜单排序与诊断摘要复制文本正确", () => {
  const rows = [
    { model: "b-model", total_tokens: 1000, avg_ttft_ms: 800, success_rate: 100 },
    { model: "a-model", total_tokens: 5000, avg_ttft_ms: 2600, success_rate: 85.5 },
  ];
  assert.equal(sortModelMetrics(rows, "total_tokens", "desc")[0].model, "a-model");
  assert.equal(sortModelMetrics(rows, "avg_ttft_ms", "asc")[0].model, "b-model");
  assert.equal(sortModelMetrics(rows, "model", "asc")[0].model, "a-model");

  const txt = buildDiagnosisCopyText({
    id: 42,
    model: "deepseek-chat",
    task_label: "流式问答",
    group_name: "投研交流群",
    status: "error",
    duration_ms: 12000,
    ttft_ms: 0,
    retries: 2,
    error_type: "timeout",
    error_label: "响应超时",
    error_message: "ReadTimeout",
    suggestion: "请调大超时时间",
  });
  assert.match(txt, /#42/);
  assert.match(txt, /响应超时/);
  assert.match(txt, /请调大超时时间/);
});

test("拆分后的监控、知识整合与问答子组件均可正常 SSR 渲染", async (t) => {
  const server = await createServer({
    root,
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  const load = (p) => server.ssrLoadModule("/src/" + p);

  const { default: MonitorOverviewTab } = await load("components/monitor/MonitorOverviewTab.vue");
  const { default: MonitorModelsTab } = await load("components/monitor/MonitorModelsTab.vue");
  const { default: SynthesisSidebar } = await load("components/synthesis/SynthesisSidebar.vue");
  const { default: SynthesisSourcesSection } = await load("components/synthesis/SynthesisSourcesSection.vue");
  const { default: QaThreadHeader } = await load("components/qa/QaThreadHeader.vue");
  const { default: QaTurnItem } = await load("components/qa/QaTurnItem.vue");
  const { default: QaComposer } = await load("components/qa/QaComposer.vue");

  const ovHtml = await renderToString(
    createSSRApp(MonitorOverviewTab, { windowDays: 7, overview: { daily_trend: [], by_task_type: [], by_group: [], error_breakdown: [] } })
  );
  assert.match(ovHtml, /每日 Token 消耗趋势/);

  const modHtml = await renderToString(
    createSSRApp(MonitorModelsTab, {
      windowDays: 7,
      models: [{ model: "deepseek-chat", total_calls: 3, ok_calls: 3, error_calls: 0, cache_hits: 0, success_rate: 100, retry_rate: 0, avg_ttft_ms: 800, avg_duration_ms: 2100, tokens_per_sec: 42.5, prompt_tokens: 1000, completion_tokens: 500, total_tokens: 1500, last_used_at: 1700000000 }],
    })
  );
  assert.match(modHtml, /deepseek-chat/);

  const sbHtml = await renderToString(
    createSSRApp(SynthesisSidebar, { items: [{ id: 1, mode: "topic", title: "测试专题", source_count: 2, total_tokens: 500, updated_at: 1700000000 }], total: 1 })
  );
  assert.match(sbHtml, /测试专题/);

  const srcHtml = await renderToString(
    createSSRApp(SynthesisSourcesSection, {
      synthesisId: 1,
      sources: [{ ref_key: "D1", source_kind: "summary", source_id: 10, source_title: "投研交流群日报", source_date: "2026-12-15", source_excerpt: "摘要", exists: true }],
    })
  );
  assert.match(srcHtml, /\[D1\]/);

  const hdrHtml = await renderToString(createSSRApp(QaThreadHeader, { title: "测试追问" }));
  assert.match(hdrHtml, /qa-thread-header/);

  const turnHtml = await renderToString(
    createSSRApp(QaTurnItem, {
      turn: {
        turnNumber: 1,
        key: "t-1",
        anchorId: "qa-turn-1-1",
        userMsg: { id: 1, content: "问题内容", created_at: 1700000000 },
        assistantMsg: { id: 2, model: "deepseek-chat", content: "回答正文", total_tokens: 120 },
      },
    })
  );
  assert.match(turnHtml, /回答正文/);

  const compHtml = await renderToString(
    createSSRApp(QaComposer, { modelOptions: ["deepseek-chat"], selectedModel: "deepseek-chat", question: "hi" })
  );
  assert.match(compHtml, /deepseek-chat/);
});
