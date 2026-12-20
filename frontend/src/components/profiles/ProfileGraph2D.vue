<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  createAvatarCache,
  createForceGraph2D,
  edgeKey,
  selectVisibleLabels,
  truncateLabel,
} from "@/core/profileGraph";
import { getAvatarStyle } from "@/core/utils";

const props = defineProps({
  graph: { type: Object, required: true },
  activeId: { type: String, default: "" },
  selectedEdgeKey: { type: String, default: "" },
});

const emit = defineEmits(["select-node", "select-edge"]);

const stageEl = ref(null);
const canvasEl = ref(null);
const hoverHint = ref("");

let sim = null;
let avatarCache = null;
let resizeObserver = null;
let rafId = 0;
let width = 800;
let height = 560;
let dpr = 1;

// 视图变换（支持平滑复位）
const cam = { x: 400, y: 280, scale: 1 };
let camTarget = null;

// 交互状态
let hoverNodeId = "";
let hoverEdgeKey = "";
let dragMode = ""; // "node" | "pan" | ""
let dragNodeId = "";
let pointerDownX = 0;
let pointerDownY = 0;
let lastPointerX = 0;
let lastPointerY = 0;
let dragMoved = false;

// 平滑聚焦透明度插值缓存（聚焦时非直接关系淡化至 ~10%）
const nodeAlphaMap = new Map();
const edgeAlphaMap = new Map();

function describeEdge(e) {
  return `${e.a.display_name} → ${e.b.display_name}  ${e.a_to_b} 次 · 反向 ${e.b_to_a} 次 · 点击查看互回原话`;
}

function screenToWorld(sx, sy) {
  return {
    wx: (sx - cam.x) / cam.scale,
    wy: (sy - cam.y) / cam.scale,
  };
}

function worldToScreen(wx, wy) {
  return {
    sx: wx * cam.scale + cam.x,
    sy: wy * cam.scale + cam.y,
  };
}

function computeFocusSets() {
  if (!sim) return { activeFocus: false, nodes: new Set(), edges: new Set(), primaryId: "" };

  if (hoverEdgeKey) {
    const e = sim.edges.find((item) => item.key === hoverEdgeKey);
    if (e) {
      return {
        activeFocus: true,
        nodes: new Set([e.source, e.target]),
        edges: new Set([e.key]),
        primaryId: "",
      };
    }
  }

  const focusNodeId = hoverNodeId || "";
  if (focusNodeId && sim.byId.has(focusNodeId)) {
    const nodes = new Set([focusNodeId]);
    const edges = new Set();
    for (const e of sim.edges) {
      if (e.source === focusNodeId || e.target === focusNodeId) {
        nodes.add(e.source);
        nodes.add(e.target);
        edges.add(e.key);
      }
    }
    return { activeFocus: true, nodes, edges, primaryId: focusNodeId };
  }

  if (props.selectedEdgeKey) {
    const e = sim.edges.find((item) => item.key === props.selectedEdgeKey);
    if (e) {
      return {
        activeFocus: true,
        nodes: new Set([e.source, e.target]),
        edges: new Set([e.key]),
        primaryId: props.activeId,
      };
    }
  }

  if (props.activeId && sim.byId.has(props.activeId)) {
    const nodes = new Set([props.activeId]);
    const edges = new Set();
    for (const e of sim.edges) {
      if (e.source === props.activeId || e.target === props.activeId) {
        nodes.add(e.source);
        nodes.add(e.target);
        edges.add(e.key);
      }
    }
    return { activeFocus: true, nodes, edges, primaryId: props.activeId };
  }

  return { activeFocus: false, nodes: new Set(), edges: new Set(), primaryId: "" };
}

function requestFrame() {
  if (rafId || !canvasEl.value) return;
  rafId = requestAnimationFrame(loop);
}

function syncCanvasSize() {
  const host = stageEl.value;
  const canvas = canvasEl.value;
  if (!host || !canvas) return;
  const rect = host.getBoundingClientRect();
  const nextW = Math.max(320, Math.round(rect.width));
  const nextH = Math.max(420, Math.round(rect.height));
  dpr = Math.min(2, window.devicePixelRatio || 1);
  if (nextW !== width || nextH !== height || canvas.width !== Math.round(nextW * dpr)) {
    width = nextW;
    height = nextH;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    canvas.style.width = width + "px";
    canvas.style.height = height + "px";
    if (sim && !dragMode) {
      const fitted = sim.fitTransform(width, height, 68);
      cam.x = fitted.x;
      cam.y = fitted.y;
      cam.scale = fitted.scale;
    }
    requestFrame();
  }
}

function rebuildSimulation() {
  sim = createForceGraph2D(props.graph, width, height);
  nodeAlphaMap.clear();
  edgeAlphaMap.clear();
  hoverNodeId = "";
  hoverEdgeKey = "";
  hoverHint.value = "";
  for (const n of sim.nodes) {
    nodeAlphaMap.set(n.id, 1);
    avatarCache?.get(n.sender_id || n.id);
  }
  for (const e of sim.edges) {
    edgeAlphaMap.set(e.key, 1);
  }
  const fitted = sim.fitTransform(width, height, 68);
  cam.x = fitted.x;
  cam.y = fitted.y;
  cam.scale = fitted.scale;
  camTarget = null;
  requestFrame();
}

function drawDotGrid(ctx) {
  ctx.fillStyle = "#f7faff";
  ctx.fillRect(0, 0, width, height);

  const step = Math.max(16, 26 * cam.scale);
  if (step < 10) return;
  const ox = ((cam.x % step) + step) % step;
  const oy = ((cam.y % step) + step) % step;
  ctx.fillStyle = "rgba(148, 163, 184, 0.24)";
  for (let x = ox; x < width; x += step) {
    for (let y = oy; y < height; y += step) {
      ctx.fillRect(x, y, 1.4, 1.4);
    }
  }
}

function drawArrowhead(ctx, fromX, fromY, toX, toY, size, color) {
  const angle = Math.atan2(toY - fromY, toX - fromX);
  ctx.save();
  ctx.translate(toX, toY);
  ctx.rotate(angle);
  ctx.beginPath();
  ctx.moveTo(0, 0);
  ctx.lineTo(-size * 1.45, -size * 0.65);
  ctx.lineTo(-size * 1.05, 0);
  ctx.lineTo(-size * 1.45, size * 0.65);
  ctx.closePath();
  ctx.fillStyle = color;
  ctx.fill();
  ctx.restore();
}

function quadPoint(t, ax, ay, cx, cy, bx, by) {
  const mt = 1 - t;
  return {
    x: mt * mt * ax + 2 * mt * t * cx + t * t * bx,
    y: mt * mt * ay + 2 * mt * t * cy + t * t * by,
  };
}

function drawAvatarNode(ctx, n, sx, sy, sr, alpha, role) {
  ctx.save();
  ctx.globalAlpha = alpha;

  const isActive = role === "active";
  const isHover = role === "hover";
  const isPair = role === "pair";
  const isNeighbor = role === "neighbor";

  // 聚焦外光晕
  if (isActive || isHover || isPair) {
    const glowR = sr + (isActive ? 11 : 8);
    const grad = ctx.createRadialGradient(sx, sy, sr * 0.7, sx, sy, glowR);
    const glowColor = isPair
      ? "rgba(245, 158, 11, 0.34)"
      : isActive
        ? "rgba(37, 99, 235, 0.34)"
        : "rgba(14, 165, 233, 0.30)";
    grad.addColorStop(0, glowColor);
    grad.addColorStop(1, "rgba(37, 99, 235, 0)");
    ctx.beginPath();
    ctx.arc(sx, sy, glowR, 0, Math.PI * 2);
    ctx.fillStyle = grad;
    ctx.fill();
  }

  // 节点底阴影（轻微层次）
  if (alpha > 0.35) {
    ctx.save();
    ctx.shadowColor = "rgba(15, 23, 42, 0.14)";
    ctx.shadowBlur = isActive || isHover ? 12 : 6;
    ctx.shadowOffsetY = 2;
    ctx.beginPath();
    ctx.arc(sx, sy, sr, 0, Math.PI * 2);
    ctx.fillStyle = "#ffffff";
    ctx.fill();
    ctx.restore();
  }

  // 圆形裁剪绘头像或彩底首字母
  const palette = getAvatarStyle(n.display_name || n.id);
  const avatar = avatarCache?.get(n.sender_id || n.id);

  ctx.save();
  ctx.beginPath();
  ctx.arc(sx, sy, sr, 0, Math.PI * 2);
  ctx.clip();

  if (avatar && avatar.status === "loaded" && avatar.img) {
    ctx.drawImage(avatar.img, sx - sr, sy - sr, sr * 2, sr * 2);
  } else {
    ctx.fillStyle = palette.bg;
    ctx.fillRect(sx - sr, sy - sr, sr * 2, sr * 2);
    ctx.fillStyle = palette.fg;
    ctx.font = `700 ${Math.max(11, Math.round(sr * 0.88))}px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const initial = Array.from(n.display_name || "群")[0] || "群";
    ctx.fillText(initial, sx, sy + 0.5);
  }
  ctx.restore();

  // 白色内描边 + 身份状态外环
  ctx.beginPath();
  ctx.arc(sx, sy, sr, 0, Math.PI * 2);
  ctx.lineWidth = isActive || isHover ? 3 : 2;
  ctx.strokeStyle = "#ffffff";
  ctx.stroke();

  ctx.beginPath();
  ctx.arc(sx, sy, sr + (isActive || isHover ? 1.5 : 0.8), 0, Math.PI * 2);
  ctx.lineWidth = isActive || isPair ? 2.4 : isHover || isNeighbor ? 1.8 : 1.1;
  ctx.strokeStyle = isPair
    ? "#f59e0b"
    : isActive
      ? "#2563eb"
      : isHover
        ? "#0284c7"
        : isNeighbor
          ? "#0d9488"
          : "#cbd5e1";
  ctx.stroke();

  ctx.restore();
}

function drawRoundedPill(ctx, x, y, w, h, r) {
  const rx = x - w * 0.5;
  const ry = y - h * 0.5;
  ctx.beginPath();
  ctx.moveTo(rx + r, ry);
  ctx.arcTo(rx + w, ry, rx + w, ry + h, r);
  ctx.arcTo(rx + w, ry + h, rx, ry + h, r);
  ctx.arcTo(rx, ry + h, rx, ry, r);
  ctx.arcTo(rx, ry, rx + w, ry, r);
  ctx.closePath();
}

function render() {
  const canvas = canvasEl.value;
  if (!canvas || !sim) return false;
  const ctx = canvas.getContext("2d");
  if (!ctx) return false;

  ctx.save();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  drawDotGrid(ctx);

  const focus = computeFocusSets();
  let animating = false;

  // 1) 相机平滑动画（复位/缩放）
  if (camTarget) {
    const ease = 0.16;
    cam.x += (camTarget.x - cam.x) * ease;
    cam.y += (camTarget.y - cam.y) * ease;
    cam.scale += (camTarget.scale - cam.scale) * ease;
    if (
      Math.abs(camTarget.x - cam.x) < 0.4 &&
      Math.abs(camTarget.y - cam.y) < 0.4 &&
      Math.abs(camTarget.scale - cam.scale) < 0.003
    ) {
      cam.x = camTarget.x;
      cam.y = camTarget.y;
      cam.scale = camTarget.scale;
      camTarget = null;
    } else {
      animating = true;
    }
  }

  // 2) 更新平滑透明度
  const DIM_ALPHA = 0.1;
  for (const n of sim.nodes) {
    const targetA = !focus.activeFocus || focus.nodes.has(n.id) ? 1.0 : DIM_ALPHA;
    const cur = nodeAlphaMap.get(n.id) ?? 1.0;
    const next = cur + (targetA - cur) * 0.22;
    if (Math.abs(next - targetA) > 0.01) animating = true;
    nodeAlphaMap.set(n.id, Math.abs(next - targetA) <= 0.01 ? targetA : next);
  }
  for (const e of sim.edges) {
    const targetA = !focus.activeFocus || focus.edges.has(e.key) ? 1.0 : DIM_ALPHA;
    const cur = edgeAlphaMap.get(e.key) ?? 1.0;
    const next = cur + (targetA - cur) * 0.22;
    if (Math.abs(next - targetA) > 0.01) animating = true;
    edgeAlphaMap.set(e.key, Math.abs(next - targetA) <= 0.01 ? targetA : next);
  }

  // 3) 先画背景淡化连线，再画聚焦高亮连线
  const dimEdges = [];
  const hotEdges = [];
  for (const e of sim.edges) {
    const isHot =
      e.key === hoverEdgeKey ||
      e.key === props.selectedEdgeKey ||
      (focus.activeFocus && focus.edges.has(e.key));
    (isHot ? hotEdges : dimEdges).push(e);
  }

  function drawEdge(e, isHot) {
    const a = worldToScreen(e.a.x, e.a.y);
    const b = worldToScreen(e.b.x, e.b.y);
    const ctrlW = sim.getEdgeCurve(e);
    const c = worldToScreen(ctrlW.cx, ctrlW.cy);
    const alpha = edgeAlphaMap.get(e.key) ?? 1;
    const isSelectedPair = e.key === props.selectedEdgeKey;
    const isHovered = e.key === hoverEdgeKey;
    const lw = Math.max(1, e.thickness * Math.min(1.4, cam.scale)) * (isSelectedPair || isHovered ? 1.28 : 1);

    ctx.save();
    ctx.globalAlpha = isHot ? alpha * 0.92 : alpha * 0.72;
    ctx.beginPath();
    ctx.moveTo(a.sx, a.sy);
    ctx.quadraticCurveTo(c.sx, c.sy, b.sx, b.sy);

    if (isSelectedPair || isHovered) {
      const grad = ctx.createLinearGradient(a.sx, a.sy, b.sx, b.sy);
      grad.addColorStop(0, "#2563eb");
      grad.addColorStop(1, "#f59e0b");
      ctx.strokeStyle = grad;
      ctx.lineWidth = lw + 1;
    } else if (isHot) {
      const grad = ctx.createLinearGradient(a.sx, a.sy, b.sx, b.sy);
      grad.addColorStop(0, "#3b82f6");
      grad.addColorStop(1, "#0d9488");
      ctx.strokeStyle = grad;
      ctx.lineWidth = lw;
    } else {
      ctx.strokeStyle = "#b8c7dc";
      ctx.lineWidth = lw;
    }
    ctx.lineCap = "round";
    ctx.stroke();

    // 聚焦或悬停连线绘制方向箭头（指向被回复较多的一方，双方均衡则双向小箭头）
    if (isHot && alpha > 0.4) {
      const arrowSize = Math.max(5.5, Math.min(9, 4.5 + lw * 0.65));
      const arrowColor = isSelectedPair || isHovered ? "#d97706" : "#2563eb";
      if (e.a_to_b >= e.b_to_a && e.a_to_b > 0) {
        const p1 = quadPoint(0.62, a.sx, a.sy, c.sx, c.sy, b.sx, b.sy);
        const p2 = quadPoint(0.66, a.sx, a.sy, c.sx, c.sy, b.sx, b.sy);
        drawArrowhead(ctx, p1.x, p1.y, p2.x, p2.y, arrowSize, arrowColor);
      }
      if (e.b_to_a >= e.a_to_b && e.b_to_a > 0) {
        const p1 = quadPoint(0.38, a.sx, a.sy, c.sx, c.sy, b.sx, b.sy);
        const p2 = quadPoint(0.34, a.sx, a.sy, c.sx, c.sy, b.sx, b.sy);
        drawArrowhead(ctx, p1.x, p1.y, p2.x, p2.y, arrowSize, "#0d9488");
      }

      // 悬停或选中连线时在弧线中点展示清晰互动数浮标
      if (isSelectedPair || isHovered) {
        const mid = quadPoint(0.5, a.sx, a.sy, c.sx, c.sy, b.sx, b.sy);
        const badgeText = `${e.weight} 次互回`;
        ctx.font = '600 11px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
        const tw = ctx.measureText(badgeText).width + 14;
        drawRoundedPill(ctx, mid.x, mid.y, tw, 20, 10);
        ctx.fillStyle = "rgba(15, 23, 42, 0.86)";
        ctx.fill();
        ctx.fillStyle = "#ffffff";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(badgeText, mid.x, mid.y + 0.5);
      }
    }
    ctx.restore();
  }

  for (const e of dimEdges) drawEdge(e, false);
  for (const e of hotEdges) drawEdge(e, true);

  // 4) 绘制头像节点（先画淡化节点，再画聚焦与激活节点，确保前景层次清晰）
  const orderedNodes = [...sim.nodes].sort((a, b) => {
    const score = (n) => {
      if (n.id === dragNodeId) return 5;
      if (n.id === hoverNodeId) return 4;
      if (n.id === props.activeId) return 3;
      if (focus.nodes.has(n.id)) return 2;
      return 1;
    };
    return score(a) - score(b);
  });

  const pairIds = new Set();
  if (props.selectedEdgeKey) {
    const se = sim.edges.find((item) => item.key === props.selectedEdgeKey);
    if (se) {
      pairIds.add(se.source);
      pairIds.add(se.target);
    }
  }

  const labelCandidates = [];
  ctx.font = '600 12px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';

  for (const n of orderedNodes) {
    const { sx, sy } = worldToScreen(n.x, n.y);
    const sr = Math.max(9, n.r * cam.scale);
    const alpha = nodeAlphaMap.get(n.id) ?? 1;
    let role = "normal";
    if (n.id === props.activeId) role = "active";
    else if (pairIds.has(n.id)) role = "pair";
    else if (n.id === hoverNodeId) role = "hover";
    else if (focus.activeFocus && focus.nodes.has(n.id)) role = "neighbor";

    drawAvatarNode(ctx, n, sx, sy, sr, alpha, role);

    // 收集智能避让标签候选
    const isForced = role === "active" || role === "hover" || role === "pair";
    const showInZoom = cam.scale >= 1.15 || role === "neighbor" || n.index < 8;
    if (alpha >= 0.35 && (isForced || showInZoom)) {
      const label = truncateLabel(n.display_name, isForced ? 10 : cam.scale >= 1.3 ? 8 : 6);
      const tw = ctx.measureText(label).width + 12;
      labelCandidates.push({
        id: n.id,
        text: label,
        x: sx,
        y: sy + sr + 13,
        width: tw,
        height: 19,
        alpha,
        role,
        force: isForced,
        priority:
          role === "hover"
            ? 100
            : role === "active"
              ? 95
              : role === "pair"
                ? 90
                : role === "neighbor"
                  ? 65 + n.weight * 0.01
                  : 20 + n.weight * 0.01,
      });
    }
  }

  // 5) 智能避让绘制昵称浮标
  const visibleLabels = selectVisibleLabels(labelCandidates, 4);
  for (const lb of visibleLabels) {
    ctx.save();
    ctx.globalAlpha = lb.alpha;
    const isHighlight = lb.role === "active" || lb.role === "hover" || lb.role === "pair";
    drawRoundedPill(ctx, lb.x, lb.y, lb.width, lb.height, 9);
    ctx.fillStyle = isHighlight ? "rgba(30, 58, 138, 0.92)" : "rgba(255, 255, 255, 0.9)";
    ctx.fill();
    ctx.lineWidth = 1;
    ctx.strokeStyle = isHighlight ? "rgba(147, 197, 253, 0.6)" : "rgba(203, 213, 225, 0.85)";
    ctx.stroke();

    ctx.font = `${isHighlight ? "700" : "600"} 12px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`;
    ctx.fillStyle = isHighlight ? "#ffffff" : "#1e293b";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(lb.text, lb.x, lb.y + 0.5);
    ctx.restore();
  }

  ctx.restore();
  return animating;
}

function loop() {
  rafId = 0;
  if (!sim) return;
  const simActive = sim.step(1);
  const visualActive = render();
  if (simActive || visualActive || dragMode) {
    requestFrame();
  }
}

function getLocalPos(evt) {
  const rect = canvasEl.value.getBoundingClientRect();
  return {
    sx: evt.clientX - rect.left,
    sy: evt.clientY - rect.top,
  };
}

function updateHoverAt(sx, sy) {
  if (!sim || dragMode) return;
  const { wx, wy } = screenToWorld(sx, sy);
  const hitNode = sim.hitTestNode(wx, wy, 5 / cam.scale);
  if (hitNode) {
    const changed = hoverNodeId !== hitNode.id || hoverEdgeKey !== "";
    hoverNodeId = hitNode.id;
    hoverEdgeKey = "";
    hoverHint.value = `${hitNode.display_name} · ${hitNode.weight} 次互动（拖拽可弹性拉扯，点击聚焦）`;
    if (canvasEl.value) canvasEl.value.style.cursor = "grab";
    if (changed) requestFrame();
    return;
  }

  const hitEdge = sim.hitTestEdge(wx, wy, 10 / cam.scale);
  if (hitEdge) {
    const changed = hoverEdgeKey !== hitEdge.key || hoverNodeId !== "";
    hoverNodeId = "";
    hoverEdgeKey = hitEdge.key;
    hoverHint.value = describeEdge(hitEdge);
    if (canvasEl.value) canvasEl.value.style.cursor = "pointer";
    if (changed) requestFrame();
    return;
  }

  if (hoverNodeId || hoverEdgeKey) {
    hoverNodeId = "";
    hoverEdgeKey = "";
    hoverHint.value = "";
    if (canvasEl.value) canvasEl.value.style.cursor = "default";
    requestFrame();
  }
}

function onPointerDown(evt) {
  if (evt.button !== 0 || !sim) return;
  camTarget = null;
  const { sx, sy } = getLocalPos(evt);
  pointerDownX = sx;
  pointerDownY = sy;
  lastPointerX = sx;
  lastPointerY = sy;
  dragMoved = false;

  const { wx, wy } = screenToWorld(sx, sy);
  const hitNode = sim.hitTestNode(wx, wy, 5 / cam.scale);
  if (hitNode) {
    dragMode = "node";
    dragNodeId = hitNode.id;
    sim.pinNode(hitNode.id, hitNode.x, hitNode.y);
    if (canvasEl.value) canvasEl.value.style.cursor = "grabbing";
  } else {
    dragMode = "pan";
    dragNodeId = "";
    if (canvasEl.value) canvasEl.value.style.cursor = "grabbing";
  }
  canvasEl.value?.setPointerCapture?.(evt.pointerId);
  requestFrame();
}

function onPointerMove(evt) {
  if (!sim) return;
  const { sx, sy } = getLocalPos(evt);
  if (!dragMode) {
    updateHoverAt(sx, sy);
    return;
  }

  const dx = sx - lastPointerX;
  const dy = sy - lastPointerY;
  lastPointerX = sx;
  lastPointerY = sy;
  if (Math.hypot(sx - pointerDownX, sy - pointerDownY) >= 5) {
    dragMoved = true;
  }

  if (dragMode === "node" && dragNodeId) {
    const { wx, wy } = screenToWorld(sx, sy);
    sim.pinNode(dragNodeId, wx, wy);
  } else if (dragMode === "pan") {
    cam.x += dx;
    cam.y += dy;
  }
  requestFrame();
}

function onPointerUp(evt) {
  if (!sim || !dragMode) return;
  const { sx, sy } = getLocalPos(evt);
  const wasMode = dragMode;
  const wasNodeId = dragNodeId;
  dragMode = "";
  dragNodeId = "";
  if (wasMode === "node" && wasNodeId) {
    sim.unpinNode(wasNodeId);
  }
  if (canvasEl.value) canvasEl.value.style.cursor = "default";

  if (!dragMoved) {
    const { wx, wy } = screenToWorld(sx, sy);
    const hitNode = sim.hitTestNode(wx, wy, 5 / cam.scale);
    if (hitNode) {
      emit("select-node", hitNode.id);
    } else {
      const hitEdge = sim.hitTestEdge(wx, wy, 10 / cam.scale);
      if (hitEdge) {
        emit("select-edge", hitEdge);
      }
    }
  }
  updateHoverAt(sx, sy);
  requestFrame();
}

function onPointerLeave() {
  if (dragMode) return;
  if (hoverNodeId || hoverEdgeKey) {
    hoverNodeId = "";
    hoverEdgeKey = "";
    hoverHint.value = "";
    requestFrame();
  }
}

function onWheel(evt) {
  if (!sim) return;
  evt.preventDefault();
  camTarget = null;
  const { sx, sy } = getLocalPos(evt);
  const factor = evt.deltaY < 0 ? 1.12 : 1 / 1.12;
  const nextScale = Math.max(0.35, Math.min(3.2, cam.scale * factor));
  const ratio = nextScale / cam.scale;
  cam.x = sx - (sx - cam.x) * ratio;
  cam.y = sy - (sy - cam.y) * ratio;
  cam.scale = nextScale;
  requestFrame();
}

function zoomBy(factor) {
  const nextScale = Math.max(0.35, Math.min(3.2, cam.scale * factor));
  const cx = width * 0.5;
  const cy = height * 0.5;
  const ratio = nextScale / cam.scale;
  camTarget = {
    x: cx - (cx - cam.x) * ratio,
    y: cy - (cy - cam.y) * ratio,
    scale: nextScale,
  };
  requestFrame();
}

function resetView() {
  if (!sim) return;
  camTarget = sim.fitTransform(width, height, 68);
  requestFrame();
}

function scatterLayout() {
  if (!sim) return;
  sim.scatter();
  camTarget = sim.fitTransform(width, height, 68);
  requestFrame();
}

watch(
  () => props.graph,
  () => {
    rebuildSimulation();
  }
);

watch(
  [() => props.activeId, () => props.selectedEdgeKey],
  () => {
    requestFrame();
  }
);

onMounted(() => {
  avatarCache = createAvatarCache(() => requestFrame());
  syncCanvasSize();
  rebuildSimulation();
  if (typeof ResizeObserver !== "undefined" && stageEl.value) {
    resizeObserver = new ResizeObserver(() => syncCanvasSize());
    resizeObserver.observe(stageEl.value);
  }
});

onBeforeUnmount(() => {
  if (rafId) {
    cancelAnimationFrame(rafId);
    rafId = 0;
  }
  resizeObserver?.disconnect();
  resizeObserver = null;
  avatarCache?.dispose();
  avatarCache = null;
  sim = null;
});

defineExpose({ resetView, zoomBy, scatterLayout });
</script>

<template>
  <div ref="stageEl" class="prof-canvas-stage prof-stage-2d">
    <canvas
      ref="canvasEl"
      class="prof-graph-canvas"
      aria-label="2D 弹性头像互动关系图谱"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="onPointerUp"
      @pointerleave="onPointerLeave"
      @wheel.prevent="onWheel"
    />
    <div class="prof-canvas-tools" role="toolbar" aria-label="2D 图谱视角控制">
      <button type="button" class="prof-tool-btn" title="放大" @click="zoomBy(1.22)">＋</button>
      <button type="button" class="prof-tool-btn" title="缩小" @click="zoomBy(0.82)">－</button>
      <button type="button" class="prof-tool-btn" title="复位视角" @click="resetView">⌖ 复位</button>
      <button type="button" class="prof-tool-btn" title="重新弹性散开" @click="scatterLayout">✦ 重排</button>
    </div>
    <div class="prof-canvas-hint">
      {{ hoverHint || `${(graph?.nodes || []).length} 人 · ${(graph?.edges || []).length} 组互动 · 拖拽头像弹性拉扯 · 滚轮缩放 · 点击连线查互回原话` }}
    </div>
  </div>
</template>
