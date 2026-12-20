// 互动关系图谱核心算法：
// 1. layoutProfileGraph — 兼容既有静态布局接口（确定性、无副作用）
// 2. createForceGraph2D — 模式 A：2D 弹性力导向物理引擎 + 曲线连线 + 命中检测 + 智能标签避让
// 3. createStarfieldGraph3D / projectGraph3D — 模式 B：真 3D 球面力导向星空关系网 + 3D 轨道相机投影
// 4. createAvatarCache — Canvas 本地 QQ 头像缓存（离线 /api/avatar/{id}，失败优雅回退）

// 固定种子和迭代次数让同一组数据每次打开时保持同样的布局。
export function layoutProfileGraph(graph, width = 800, height = 540) {
  const input = graph?.nodes || [];
  const max = Math.max(1, ...input.map((n) => n.weight));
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
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const edges = (graph?.edges || [])
    .map((e) => ({
      ...e,
      a: byId.get(e.source),
      b: byId.get(e.target),
      thickness: Math.min(9, 1 + Math.log2(e.weight)),
    }))
    .filter((e) => e.a && e.b);

  function adjust(a, b, target, strength) {
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const d = Math.hypot(dx, dy) || 1;
    const delta = ((d - target) * strength) / d;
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

export function edgeKey(edgeOrA, maybeB) {
  const a = typeof edgeOrA === "string" ? edgeOrA : edgeOrA?.source ?? "";
  const b = typeof edgeOrA === "string" ? maybeB ?? "" : edgeOrA?.target ?? "";
  return a <= b ? `${a}\u0000${b}` : `${b}\u0000${a}`;
}

export function truncateLabel(name, maxChars = 7) {
  const chars = Array.from(String(name || ""));
  return chars.length > maxChars ? chars.slice(0, maxChars).join("") + "…" : chars.join("");
}

// ---------------------------------------------------------------------------
// 智能标签避让（屏幕空间 AABB 碰撞检测，按优先级保留关键标签）
// ---------------------------------------------------------------------------

export function selectVisibleLabels(candidates, padding = 4) {
  const sorted = [...candidates].sort((a, b) => (b.priority || 0) - (a.priority || 0));
  const placed = [];
  const accepted = [];

  for (const item of sorted) {
    const box = {
      x1: item.x - item.width / 2 - padding,
      y1: item.y - item.height / 2 - padding,
      x2: item.x + item.width / 2 + padding,
      y2: item.y + item.height / 2 + padding,
    };
    const collides =
      !item.force &&
      placed.some(
        (p) => !(box.x2 < p.x1 || box.x1 > p.x2 || box.y2 < p.y1 || box.y1 > p.y2)
      );
    if (!collides) {
      placed.push(box);
      accepted.push(item);
    }
  }
  return accepted;
}

// ---------------------------------------------------------------------------
// 二次贝塞尔曲线与点到曲线距离计算（用于 2D/3D 连线绘制与点击命中）
// ---------------------------------------------------------------------------

export function computeQuadControlPoint(ax, ay, bx, by, curveOffset = 0) {
  const mx = (ax + bx) * 0.5;
  const my = (ay + by) * 0.5;
  if (!curveOffset) return { cx: mx, cy: my };
  const dx = bx - ax;
  const dy = by - ay;
  const len = Math.hypot(dx, dy) || 1;
  return {
    cx: mx + (-dy / len) * curveOffset,
    cy: my + (dx / len) * curveOffset,
  };
}

export function pointToQuadDistance(px, py, ax, ay, cx, cy, bx, by, samples = 14) {
  let minSq = Infinity;
  let prevX = ax;
  let prevY = ay;
  for (let i = 1; i <= samples; i++) {
    const t = i / samples;
    const mt = 1 - t;
    const x = mt * mt * ax + 2 * mt * t * cx + t * t * bx;
    const y = mt * mt * ay + 2 * mt * t * cy + t * t * by;
    const vx = x - prevX;
    const vy = y - prevY;
    const lenSq = vx * vx + vy * vy;
    let u = lenSq > 0 ? ((px - prevX) * vx + (py - prevY) * vy) / lenSq : 0;
    if (u < 0) u = 0;
    else if (u > 1) u = 1;
    const projX = prevX + u * vx;
    const projY = prevY + u * vy;
    const dSq = (px - projX) ** 2 + (py - projY) ** 2;
    if (dSq < minSq) minSq = dSq;
    prevX = x;
    prevY = y;
  }
  return Math.sqrt(minSq);
}

// ---------------------------------------------------------------------------
// 模式 A：2D 弹性头像力导向物理引擎
// ---------------------------------------------------------------------------

export function createForceGraph2D(graph, width = 840, height = 560) {
  const input = graph?.nodes || [];
  const maxWeight = Math.max(1, ...input.map((n) => n.weight || 1));
  const count = input.length;
  const spread = Math.max(160, Math.min(340, 88 * Math.sqrt(Math.max(1, count))));

  const nodes = input.map((n, i) => {
    const angle = i * 2.39996323;
    const radius = count <= 1 ? 0 : Math.sqrt((i + 0.5) / count) * spread;
    const r = Math.round(16 + 16 * Math.sqrt((n.weight || 1) / maxWeight));
    return {
      ...n,
      index: i,
      r,
      x: Math.cos(angle) * radius,
      y: Math.sin(angle) * radius,
      vx: 0,
      vy: 0,
      fx: null,
      fy: null,
    };
  });

  const byId = new Map(nodes.map((n) => [n.id, n]));
  const maxEdgeWeight = Math.max(1, ...(graph?.edges || []).map((e) => e.weight || 1));
  const edges = (graph?.edges || [])
    .map((e, idx) => {
      const a = byId.get(e.source);
      const b = byId.get(e.target);
      if (!a || !b) return null;
      const w = e.weight || 1;
      const norm = Math.sqrt(w / maxEdgeWeight);
      const thickness = Math.min(8, 1.3 + Math.log2(w + 1) * 1.15);
      // 给连线轻微自然弧度，避免密集交叉时重叠成一条线
      const curveSign = idx % 2 === 0 ? 1 : -1;
      const curveFactor = 0.08 + (idx % 3) * 0.025;
      return {
        ...e,
        key: edgeKey(e.source, e.target),
        a,
        b,
        norm,
        thickness,
        curveSign,
        curveFactor,
      };
    })
    .filter(Boolean);

  let alpha = 1.0;

  function tickOnce() {
    const nLen = nodes.length;
    if (!nLen) return;

    const repulsionStrength = 3400 + Math.min(2400, nLen * 48);
    // 1) 库仑排斥 + 头像防重叠弹性碰撞
    for (let i = 0; i < nLen; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nLen; j++) {
        const b = nodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let dSq = dx * dx + dy * dy;
        if (dSq < 1) {
          dx = ((i + 1) * 0.37 - (j + 1) * 0.19) || 0.5;
          dy = ((j + 1) * 0.29 - (i + 1) * 0.13) || -0.5;
          dSq = dx * dx + dy * dy;
        }
        const d = Math.sqrt(dSq);
        const ux = dx / d;
        const uy = dy / d;

        // 远距库仑斥力
        const rep = (repulsionStrength / (dSq + 180)) * alpha;
        a.vx -= ux * rep;
        a.vy -= uy * rep;
        b.vx += ux * rep;
        b.vy += uy * rep;

        // 硬最小间距：保证头像 + 昵称标签呼吸空间，彻底告别毛线球重叠
        const minDist = a.r + b.r + 38;
        if (d < minDist) {
          const overlap = (minDist - d) * 0.36;
          a.vx -= ux * overlap;
          a.vy -= uy * overlap;
          b.vx += ux * overlap;
          b.vy += uy * overlap;
        }
      }
    }

    // 2) 弹簧边引力（互动越频繁，弹性连接越紧致）
    for (const e of edges) {
      const a = e.a;
      const b = e.b;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.hypot(dx, dy) || 1;
      const ideal = Math.max(a.r + b.r + 64, 215 - e.norm * 72);
      const k = (0.028 + e.norm * 0.032) * alpha;
      const force = (d - ideal) * k;
      const fx = (dx / d) * force;
      const fy = (dy / d) * force;
      a.vx += fx;
      a.vy += fy;
      b.vx -= fx;
      b.vy -= fy;
    }

    // 3) 向心重力 + 阻尼积分
    const damping = 0.82;
    const maxSpeed = 28;
    let hasPinned = false;
    for (const n of nodes) {
      if (n.fx !== null && n.fy !== null) {
        hasPinned = true;
        n.x = n.fx;
        n.y = n.fy;
        n.vx = 0;
        n.vy = 0;
        continue;
      }
      const centerPull = (n.index === 0 ? 0.022 : 0.011) * alpha;
      n.vx += -n.x * centerPull;
      n.vy += -n.y * centerPull;
      n.vx *= damping;
      n.vy *= damping;
      const spd = Math.hypot(n.vx, n.vy);
      if (spd > maxSpeed) {
        n.vx = (n.vx / spd) * maxSpeed;
        n.vy = (n.vy / spd) * maxSpeed;
      }
      n.x += n.vx;
      n.y += n.vy;
    }

    if (hasPinned) {
      alpha = Math.max(alpha * 0.988, 0.28);
    } else {
      alpha *= 0.982;
      if (alpha < 0.002) alpha = 0;
    }
  }

  // 预热 70 步：打开瞬间即呈现自然散开、无重叠的高颜值力导向结构
  for (let i = 0; i < 70; i++) tickOnce();
  alpha = 0.35;

  function step(iterations = 1) {
    if (alpha <= 0) return false;
    for (let i = 0; i < iterations; i++) {
      if (alpha <= 0) break;
      tickOnce();
    }
    return alpha > 0;
  }

  function reheat(nextAlpha = 0.65) {
    alpha = Math.max(alpha, nextAlpha);
  }

  function scatter() {
    nodes.forEach((n, i) => {
      const angle = i * 2.39996323 + 0.4;
      const radius = count <= 1 ? 0 : Math.sqrt((i + 0.5) / count) * spread * 1.1;
      n.x = Math.cos(angle) * radius;
      n.y = Math.sin(angle) * radius;
      n.vx = 0;
      n.vy = 0;
      n.fx = null;
      n.fy = null;
    });
    alpha = 1.0;
    for (let i = 0; i < 45; i++) tickOnce();
    alpha = 0.55;
  }

  function pinNode(id, x, y) {
    const n = byId.get(id);
    if (!n) return;
    n.fx = x;
    n.fy = y;
    n.x = x;
    n.y = y;
    n.vx = 0;
    n.vy = 0;
    reheat(0.45);
  }

  function unpinNode(id) {
    const n = byId.get(id);
    if (!n) return;
    n.fx = null;
    n.fy = null;
    reheat(0.32);
  }

  function getEdgeCurve(e) {
    const dist = Math.hypot(e.b.x - e.a.x, e.b.y - e.a.y);
    const offset = Math.min(34, dist * e.curveFactor) * e.curveSign;
    return computeQuadControlPoint(e.a.x, e.a.y, e.b.x, e.b.y, offset);
  }

  function fitTransform(viewWidth = width, viewHeight = height, pad = 64) {
    if (!nodes.length) {
      return { x: viewWidth / 2, y: viewHeight / 2, scale: 1 };
    }
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const n of nodes) {
      const margin = n.r + 22;
      if (n.x - margin < minX) minX = n.x - margin;
      if (n.x + margin > maxX) maxX = n.x + margin;
      if (n.y - margin < minY) minY = n.y - margin;
      if (n.y + margin + 16 > maxY) maxY = n.y + margin + 16;
    }
    const spanX = Math.max(120, maxX - minX);
    const spanY = Math.max(120, maxY - minY);
    const availW = Math.max(120, viewWidth - pad * 2);
    const availH = Math.max(120, viewHeight - pad * 2);
    const scale = Math.max(0.45, Math.min(1.35, Math.min(availW / spanX, availH / spanY)));
    const cx = (minX + maxX) * 0.5;
    const cy = (minY + maxY) * 0.5;
    return {
      x: viewWidth * 0.5 - cx * scale,
      y: viewHeight * 0.5 - cy * scale,
      scale,
    };
  }

  function hitTestNode(wx, wy, extraPad = 4) {
    // 反向遍历优先命中视觉上层节点
    for (let i = nodes.length - 1; i >= 0; i--) {
      const n = nodes[i];
      const d = Math.hypot(wx - n.x, wy - n.y);
      if (d <= n.r + extraPad) return n;
    }
    return null;
  }

  function hitTestEdge(wx, wy, threshold = 9) {
    let best = null;
    let bestDist = threshold;
    for (const e of edges) {
      // 避免把点在头像内部误判成点连线
      if (
        Math.hypot(wx - e.a.x, wy - e.a.y) <= e.a.r + 2 ||
        Math.hypot(wx - e.b.x, wy - e.b.y) <= e.b.r + 2
      ) {
        continue;
      }
      const { cx, cy } = getEdgeCurve(e);
      const d = pointToQuadDistance(wx, wy, e.a.x, e.a.y, cx, cy, e.b.x, e.b.y);
      const limit = Math.max(threshold, e.thickness * 0.8 + 5);
      if (d <= limit && d < bestDist) {
        bestDist = d;
        best = e;
      }
    }
    return best;
  }

  return {
    nodes,
    edges,
    byId,
    width,
    height,
    get alpha() {
      return alpha;
    },
    step,
    reheat,
    scatter,
    pinNode,
    unpinNode,
    getEdgeCurve,
    fitTransform,
    hitTestNode,
    hitTestEdge,
  };
}

// ---------------------------------------------------------------------------
// 模式 B：真 3D 球面/力导向星空关系网 + 轨道相机投影
// ---------------------------------------------------------------------------

function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function createStarfieldBackdrop(count = 190, seed = 20261220) {
  const rand = mulberry32(seed);
  const tints = ["#e2e8f0", "#bfdbfe", "#c7d2fe", "#a5f3fc", "#fde68a"];
  const stars = [];
  for (let i = 0; i < count; i++) {
    const u = rand();
    const v = rand();
    const theta = 2 * Math.PI * u;
    const phi = Math.acos(2 * v - 1);
    const radius = 640 + rand() * 340;
    stars.push({
      x: radius * Math.sin(phi) * Math.cos(theta),
      y: radius * Math.cos(phi),
      z: radius * Math.sin(phi) * Math.sin(theta),
      size: 0.7 + rand() * 1.55,
      baseAlpha: 0.25 + rand() * 0.55,
      twinkleSpeed: 0.8 + rand() * 2.1,
      phase: rand() * Math.PI * 2,
      color: tints[Math.floor(rand() * tints.length)],
    });
  }
  return stars;
}

export function createStarfieldGraph3D(graph) {
  const input = graph?.nodes || [];
  const count = input.length;
  const maxWeight = Math.max(1, ...input.map((n) => n.weight || 1));
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  const baseRadius = Math.max(145, Math.min(250, 95 + count * 3.1));

  // 1) 黄金螺旋 3D 球面初始化：核心高互动节点略靠内圈，其余均匀分布于球面
  const nodes = input.map((n, i) => {
    const ratio = count <= 1 ? 0 : i / (count - 1);
    const yNorm = count <= 1 ? 0 : 1 - ratio * 2;
    const ring = Math.sqrt(Math.max(0, 1 - yNorm * yNorm));
    const theta = goldenAngle * i;
    const shell = count <= 1 ? 0 : baseRadius * (0.58 + 0.46 * Math.sqrt((i + 0.4) / count));
    const r = Math.round(14 + 15 * Math.sqrt((n.weight || 1) / maxWeight));
    return {
      ...n,
      index: i,
      r,
      x: Math.cos(theta) * ring * shell,
      y: yNorm * shell * 0.92,
      z: Math.sin(theta) * ring * shell,
      vx: 0,
      vy: 0,
      vz: 0,
    };
  });

  const byId = new Map(nodes.map((n) => [n.id, n]));
  const maxEdgeWeight = Math.max(1, ...(graph?.edges || []).map((e) => e.weight || 1));
  const edges = (graph?.edges || [])
    .map((e) => {
      const a = byId.get(e.source);
      const b = byId.get(e.target);
      if (!a || !b) return null;
      const w = e.weight || 1;
      const norm = Math.sqrt(w / maxEdgeWeight);
      return {
        ...e,
        key: edgeKey(e.source, e.target),
        a,
        b,
        norm,
        thickness: Math.min(7, 1.1 + Math.log2(w + 1) * 1.05),
      };
    })
    .filter(Boolean);

  // 2) 真 3D 力导向分布迭代（3D 排斥 + 3D 边弹簧 + 柔性球壳约束）
  const repK = 4600 + count * 55;
  for (let pass = 0; pass < 85; pass++) {
    const cool = 1 - pass / 95;
    for (let i = 0; i < count; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < count; j++) {
        const b = nodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let dz = b.z - a.z;
        let dSq = dx * dx + dy * dy + dz * dz;
        if (dSq < 1) {
          dx = 0.5;
          dy = -0.3;
          dz = 0.4;
          dSq = 0.5;
        }
        const d = Math.sqrt(dSq);
        const ux = dx / d;
        const uy = dy / d;
        const uz = dz / d;
        const f = (repK / (dSq + 260)) * cool;
        a.vx -= ux * f;
        a.vy -= uy * f;
        a.vz -= uz * f;
        b.vx += ux * f;
        b.vy += uy * f;
        b.vz += uz * f;

        const minDist = a.r + b.r + 48;
        if (d < minDist) {
          const push = (minDist - d) * 0.28;
          a.vx -= ux * push;
          a.vy -= uy * push;
          a.vz -= uz * push;
          b.vx += ux * push;
          b.vy += uy * push;
          b.vz += uz * push;
        }
      }
    }

    for (const e of edges) {
      const dx = e.b.x - e.a.x;
      const dy = e.b.y - e.a.y;
      const dz = e.b.z - e.a.z;
      const d = Math.hypot(dx, dy, dz) || 1;
      const ideal = Math.max(92, 220 - e.norm * 85);
      const pull = (d - ideal) * (0.025 + e.norm * 0.028) * cool;
      const fx = (dx / d) * pull;
      const fy = (dy / d) * pull;
      const fz = (dz / d) * pull;
      e.a.vx += fx;
      e.a.vy += fy;
      e.a.vz += fz;
      e.b.vx -= fx;
      e.b.vy -= fy;
      e.b.vz -= fz;
    }

    for (const n of nodes) {
      const dist = Math.hypot(n.x, n.y, n.z) || 1;
      const targetShell = baseRadius * (n.index === 0 ? 0.35 : 0.88);
      const radialForce = (targetShell - dist) * 0.016 * cool;
      n.vx += (n.x / dist) * radialForce;
      n.vy += (n.y / dist) * radialForce;
      n.vz += (n.z / dist) * radialForce;

      n.vx *= 0.8;
      n.vy *= 0.8;
      n.vz *= 0.8;
      n.x += n.vx;
      n.y += n.vy;
      n.z += n.vz;
    }
  }

  // 质心居中到原点，便于 360° 旋转
  if (count > 0) {
    let sx = 0;
    let sy = 0;
    let sz = 0;
    for (const n of nodes) {
      sx += n.x;
      sy += n.y;
      sz += n.z;
    }
    sx /= count;
    sy /= count;
    sz /= count;
    for (const n of nodes) {
      n.x -= sx;
      n.y -= sy;
      n.z -= sz;
      n.vx = 0;
      n.vy = 0;
      n.vz = 0;
    }
  }

  let maxExtent = 120;
  for (const n of nodes) {
    const ext = Math.hypot(n.x, n.y, n.z) + n.r;
    if (ext > maxExtent) maxExtent = ext;
  }

  return {
    nodes,
    edges,
    byId,
    radius: maxExtent,
    stars: createStarfieldBackdrop(190),
  };
}

export function defaultCamera3D(radius = 220) {
  return {
    yaw: 0.52,
    pitch: 0.24,
    distance: Math.max(460, Math.min(820, radius * 2.65)),
    targetX: 0,
    targetY: 0,
    targetZ: 0,
    fov: 580,
  };
}

export function projectPoint3D(x, y, z, camera, width, height) {
  const dx = x - camera.targetX;
  const dy = y - camera.targetY;
  const dz = z - camera.targetZ;

  const cosY = Math.cos(camera.yaw);
  const sinY = Math.sin(camera.yaw);
  const cosP = Math.cos(camera.pitch);
  const sinP = Math.sin(camera.pitch);

  // 绕 Y 轴水平旋转，再绕 X 轴俯仰旋转
  const x1 = dx * cosY - dz * sinY;
  const z1 = dx * sinY + dz * cosY;
  const y2 = dy * cosP - z1 * sinP;
  const z2 = dy * sinP + z1 * cosP;

  const depth = camera.distance + z2;
  if (depth <= 45) return null;

  const scale = camera.fov / depth;
  return {
    sx: width * 0.5 + x1 * scale,
    sy: height * 0.5 + y2 * scale,
    depth,
    zCam: z2,
    scale,
  };
}

export function panCamera3D(camera, deltaScreenX, deltaScreenY) {
  // 按相机右向量与上向量平移观察点（右键或 Shift+左键拖拽）
  const cosY = Math.cos(camera.yaw);
  const sinY = Math.sin(camera.yaw);
  const cosP = Math.cos(camera.pitch);
  const sinP = Math.sin(camera.pitch);
  const factor = camera.distance / Math.max(200, camera.fov);

  const rightX = cosY;
  const rightZ = -sinY;
  const upX = sinY * sinP;
  const upY = cosP;
  const upZ = cosY * sinP;

  camera.targetX -= (deltaScreenX * rightX + deltaScreenY * upX) * factor;
  camera.targetY -= deltaScreenY * upY * factor;
  camera.targetZ -= (deltaScreenX * rightZ + deltaScreenY * upZ) * factor;
}

export function computeFocusCamera3D(node, currentCamera, graphRadius = 220) {
  if (!node) return defaultCamera3D(graphRadius);
  // 旋转镜头面向该节点的径向外侧，并将焦点平滑移至该节点
  const horiz = Math.hypot(node.x, node.z);
  const desiredYaw = horiz > 8 ? Math.atan2(-node.x, -node.z) : currentCamera.yaw;
  // 选择与当前 yaw 最短角距的目标角，避免 360° 绕远路
  const twoPi = Math.PI * 2;
  let yawDiff = ((desiredYaw - currentCamera.yaw) % twoPi + twoPi * 1.5) % twoPi - Math.PI;
  const targetYaw = currentCamera.yaw + yawDiff * 0.55;
  const targetPitch = Math.max(-0.95, Math.min(0.95, Math.atan2(node.y, Math.max(90, horiz)) * 0.45));
  return {
    yaw: targetYaw,
    pitch: targetPitch,
    distance: Math.max(320, Math.min(currentCamera.distance, Math.max(380, graphRadius * 1.85))),
    targetX: node.x,
    targetY: node.y,
    targetZ: node.z,
    fov: currentCamera.fov,
  };
}

export function projectGraph3D(graph3D, camera, width, height) {
  const projectedById = new Map();
  const projectedNodes = [];

  for (const n of graph3D.nodes || []) {
    const p = projectPoint3D(n.x, n.y, n.z, camera, width, height);
    if (!p) continue;
    const item = {
      node: n,
      id: n.id,
      sx: p.sx,
      sy: p.sy,
      depth: p.depth,
      zCam: p.zCam,
      scale: p.scale,
      sr: Math.max(5.5, n.r * p.scale),
    };
    projectedById.set(n.id, item);
    projectedNodes.push(item);
  }

  // 从远到近排序（画家算法：远景先画，近景后画）
  projectedNodes.sort((a, b) => b.depth - a.depth);

  const projectedEdges = [];
  for (const e of graph3D.edges || []) {
    const pa = projectedById.get(e.source);
    const pb = projectedById.get(e.target);
    if (!pa || !pb) continue;
    // 在 3D 空间沿径向略微抬升中点，使连线呈现优雅的星轨弧线
    const mx = (e.a.x + e.b.x) * 0.5;
    const my = (e.a.y + e.b.y) * 0.5;
    const mz = (e.a.z + e.b.z) * 0.5;
    const mLen = Math.hypot(mx, my, mz);
    const edgeLen = Math.hypot(e.b.x - e.a.x, e.b.y - e.a.y, e.b.z - e.a.z);
    const lift = Math.min(42, edgeLen * 0.14);
    const cx3 = mLen > 1 ? mx + (mx / mLen) * lift : mx;
    const cy3 = mLen > 1 ? my + (my / mLen) * lift : my + lift;
    const cz3 = mLen > 1 ? mz + (mz / mLen) * lift : mz;
    const pm = projectPoint3D(cx3, cy3, cz3, camera, width, height);
    const ctrlX = pm ? pm.sx : (pa.sx + pb.sx) * 0.5;
    const ctrlY = pm ? pm.sy : (pa.sy + pb.sy) * 0.5;
    const avgDepth = (pa.depth + pb.depth) * 0.5;
    const avgScale = (pa.scale + pb.scale) * 0.5;

    projectedEdges.push({
      edge: e,
      pa,
      pb,
      cx: ctrlX,
      cy: ctrlY,
      depth: avgDepth,
      sw: Math.max(0.8, e.thickness * Math.min(1.5, avgScale)),
    });
  }
  projectedEdges.sort((a, b) => b.depth - a.depth);

  return { nodes: projectedNodes, edges: projectedEdges, byId: projectedById };
}

export function hitTest3DNode(projectedNodes, sx, sy, extraPad = 4) {
  // 从近到远检测（数组末尾最近），保证重叠时永远命中前景节点
  for (let i = projectedNodes.length - 1; i >= 0; i--) {
    const p = projectedNodes[i];
    if (Math.hypot(sx - p.sx, sy - p.sy) <= p.sr + extraPad) {
      return p;
    }
  }
  return null;
}

export function hitTest3DEdge(projectedEdges, sx, sy, threshold = 9) {
  let best = null;
  let bestDist = threshold;
  for (let i = projectedEdges.length - 1; i >= 0; i--) {
    const pe = projectedEdges[i];
    if (
      Math.hypot(sx - pe.pa.sx, sy - pe.pa.sy) <= pe.pa.sr + 2 ||
      Math.hypot(sx - pe.pb.sx, sy - pe.pb.sy) <= pe.pb.sr + 2
    ) {
      continue;
    }
    const d = pointToQuadDistance(sx, sy, pe.pa.sx, pe.pa.sy, pe.cx, pe.cy, pe.pb.sx, pe.pb.sy, 12);
    const limit = Math.max(threshold, pe.sw + 5);
    if (d <= limit && d < bestDist) {
      bestDist = d;
      best = pe;
    }
  }
  return best;
}

// ---------------------------------------------------------------------------
// 本地离线 QQ 头像 Canvas 缓存（/api/avatar/{id}，失败优雅回退首字母彩底）
// ---------------------------------------------------------------------------

export function createAvatarCache(onChange = () => {}) {
  const map = new Map();
  let disposed = false;

  function get(identifier) {
    const id = String(identifier || "").trim();
    if (!/^\d{5,13}$/.test(id) || typeof Image === "undefined") {
      return { status: "fallback", img: null };
    }
    const cached = map.get(id);
    if (cached) return cached;

    const entry = { status: "loading", img: null };
    map.set(id, entry);
    const img = new Image();
    img.decoding = "async";
    img.onload = () => {
      if (disposed) return;
      if (img.naturalWidth > 0 && img.naturalHeight > 0) {
        entry.status = "loaded";
        entry.img = img;
      } else {
        entry.status = "error";
      }
      onChange(id);
    };
    img.onerror = () => {
      if (disposed) return;
      entry.status = "error";
      onChange(id);
    };
    img.src = `/api/avatar/${encodeURIComponent(id)}`;
    return entry;
  }

  function dispose() {
    disposed = true;
    map.clear();
  }

  return { get, dispose };
}
