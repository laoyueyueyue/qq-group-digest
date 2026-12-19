// 固定种子和迭代次数让同一组数据每次打开时保持同样的布局。
export function layoutProfileGraph(graph, width = 800, height = 540) {
  const input = graph?.nodes || [];
  const max = Math.max(1, ...input.map(n => n.weight));
  const nodes = input.map((n, i) => {
    const angle = i * 2.39996323;
    const radius = Math.sqrt(i / input.length);
    return {
      ...n,
      x: width * (0.5 + 0.42 * radius * Math.cos(angle)),
      y: height * (0.5 + 0.4 * radius * Math.sin(angle)),
      r: 8 + 14 * Math.sqrt(n.weight / max),
    };
  });
  const byId = new Map(nodes.map(n => [n.id, n]));
  const edges = (graph?.edges || []).map(e => ({
    ...e, a: byId.get(e.source), b: byId.get(e.target),
    thickness: Math.min(9, 1 + Math.log2(e.weight)),
  })).filter(e => e.a && e.b);

  function adjust(a, b, target, strength) {
    const dx = b.x - a.x, dy = b.y - a.y;
    const d = Math.hypot(dx, dy) || 1;
    const delta = (d - target) * strength / d;
    a.x += dx * delta;
    a.y += dy * delta;
    b.x -= dx * delta;
    b.y -= dy * delta;
  }
  for (let pass = 0; pass < 90; pass++) {
    for (const e of edges) adjust(e.a, e.b, 185 - e.thickness * 10, 0.026);
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        const d = Math.hypot(a.x - b.x, a.y - b.y);
        const spacing = Math.min(143, 92 + a.r + b.r, 730 / Math.sqrt(nodes.length));
        if (d < spacing) adjust(a, b, spacing, 0.24);
      }
      const pull = i === 0 ? 0.08 : 0.004;
      a.x += (width / 2 - a.x) * pull;
      a.y += (height / 2 - a.y) * pull;
      a.x = Math.min(width - 48, Math.max(48, a.x));
      a.y = Math.min(height - 54, Math.max(34, a.y));
    }
  }
  return { nodes, edges, width, height };
}
