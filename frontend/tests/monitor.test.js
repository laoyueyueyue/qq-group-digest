import assert from "node:assert/strict";
import { test } from "node:test";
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
