<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  computeFocusCamera3D,
  createAvatarCache,
  createStarfieldGraph3D,
  defaultCamera3D,
  hitTest3DEdge,
  hitTest3DNode,
  panCamera3D,
  projectGraph3D,
  projectPoint3D,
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
const autoOrbit = ref(true);
const hoverHint = ref("");

let graph3D = null;
let avatarCache = null;
let resizeObserver = null;
let rafId = 0;
let width = 800;
let height = 560;
let dpr = 1;

// 3D 轨道相机状态 + 惯性 + 平滑聚焦目标
let camera = defaultCamera3D(220);
let cameraTarget = null;
let velYaw = 0;
let velPitch = 0;
let clock = 0;

// 交互状态
let lastProjected = { nodes: [], edges: [], byId: new Map() };
let hoverNodeId = "";
let hoverEdgeKey = "";
let dragMode = ""; // "rotate" | "pan" | ""
let pointerDownX = 0;
let pointerDownY = 0;
let lastPointerX = 0;
let lastPointerY = 0;
let dragMoved = false;

const nodeAlphaMap = new Map();
const edgeAlphaMap = new Map();

function describeEdge(e) {
  return `${e.a.display_name} → ${e.b.display_name}  ${e.a_to_b} 次 · 反向 ${e.b_to_a} 次 · 点击查看互回原话`;
}

function computeFocusSets() {
  if (!graph3D) return { activeFocus: false, nodes: new Set(), edges: new Set() };

  if (hoverEdgeKey) {
    const e = graph3D.edges.find((item) => item.key === hoverEdgeKey);
    if (e) {
      return { activeFocus: true, nodes: new Set([e.source, e.target]), edges: new Set([e.key]) };
    }
  }

  if (hoverNodeId && graph3D.byId.has(hoverNodeId)) {
    const nodes = new Set([hoverNodeId]);
    const edges = new Set();
    for (const e of graph3D.edges) {
      if (e.source === hoverNodeId || e.target === hoverNodeId) {
        nodes.add(e.source);
        nodes.add(e.target);
        edges.add(e.key);
      }
    }
    return { activeFocus: true, nodes, edges };
  }

  if (props.selectedEdgeKey) {
    const e = graph3D.edges.find((item) => item.key === props.selectedEdgeKey);
    if (e) {
      return { activeFocus: true, nodes: new Set([e.source, e.target]), edges: new Set([e.key]) };
    }
  }

  if (props.activeId && graph3D.byId.has(props.activeId)) {
    const nodes = new Set([props.activeId]);
    const edges = new Set();
    for (const e of graph3D.edges) {
      if (e.source === props.activeId || e.target === props.activeId) {
        nodes.add(e.source);
        nodes.add(e.target);
        edges.add(e.key);
      }
    }
    return { activeFocus: true, nodes, edges };
  }

  return { activeFocus: false, nodes: new Set(), edges: new Set() };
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
    camera.fov = Math.max(460, Math.min(680, Math.min(width, height) * 1.08));
  }
}

function rebuildGraph3D() {
  graph3D = createStarfieldGraph3D(props.graph);
  camera = defaultCamera3D(graph3D.radius);
  camera.fov = Math.max(460, Math.min(680, Math.min(width, height) * 1.08));
  cameraTarget = null;
  velYaw = 0;
  velPitch = 0;
  hoverNodeId = "";
  hoverEdgeKey = "";
  hoverHint.value = "";
  nodeAlphaMap.clear();
  edgeAlphaMap.clear();
  for (const n of graph3D.nodes) {
    nodeAlphaMap.set(n.id, 1);
    avatarCache?.get(n.sender_id || n.id);
  }
  for (const e of graph3D.edges) {
    edgeAlphaMap.set(e.key, 1);
  }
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

function quadPoint(t, ax, ay, cx, cy, bx, by) {
  const mt = 1 - t;
  return {
    x: mt * mt * ax + 2 * mt * t * cx + t * t * bx,
    y: mt * mt * ay + 2 * mt * t * cy + t * t * by,
  };
}

function drawSpaceBackdrop(ctx) {
  const bg = ctx.createRadialGradient(
    width * 0.5,
    height * 0.45,
    30,
    width * 0.5,
    height * 0.5,
    Math.max(width, height) * 0.78
  );
  bg.addColorStop(0, "#13203d");
  bg.addColorStop(0.55, "#091022");
  bg.addColorStop(1, "#040711");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, width, height);

  // 轻微星云氛围光晕
  const nebula = ctx.createRadialGradient(width * 0.25, height * 0.28, 10, width * 0.25, height * 0.28, width * 0.42);
  nebula.addColorStop(0, "rgba(56, 189, 248, 0.08)");
  nebula.addColorStop(1, "rgba(56, 189, 248, 0)");
  ctx.fillStyle = nebula;
  ctx.fillRect(0, 0, width, height);

  const nebula2 = ctx.createRadialGradient(width * 0.76, height * 0.72, 10, width * 0.76, height * 0.72, width * 0.4);
  nebula2.addColorStop(0, "rgba(99, 102, 241, 0.09)");
  nebula2.addColorStop(1, "rgba(99, 102, 241, 0)");
  ctx.fillStyle = nebula2;
  ctx.fillRect(0, 0, width, height);

  // 3D 视差星空粒子（随相机旋转缓慢视差运动）
  const starCam = {
    yaw: camera.yaw * 0.55,
    pitch: camera.pitch * 0.55,
    distance: 900,
    targetX: 0,
    targetY: 0,
    targetZ: 0,
    fov: camera.fov,
  };
  for (const s of graph3D.stars) {
    const p = projectPoint3D(s.x, s.y, s.z, starCam, width, height);
    if (!p || p.sx < -4 || p.sx > width + 4 || p.sy < -4 || p.sy > height + 4) continue;
    const twinkle = 0.65 + 0.35 * Math.sin(clock * s.twinkleSpeed + s.phase);
    ctx.globalAlpha = s.baseAlpha * twinkle;
    ctx.fillStyle = s.color;
    ctx.beginPath();
    ctx.arc(p.sx, p.sy, s.size, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.globalAlpha = 1;
}

function draw3DNode(ctx, p, alpha, role) {
  const n = p.node;
  const { sx, sy, sr, scale } = p;
  const depthFactor = Math.max(0.45, Math.min(1.15, scale * 0.95));
  const isActive = role === "active";
  const isHover = role === "hover";
  const isPair = role === "pair";
  const isNeighbor = role === "neighbor";

  ctx.save();
  ctx.globalAlpha = Math.min(1, alpha * (isActive || isHover || isPair ? 1 : 0.42 + 0.58 * depthFactor));

  // 1) 外层星辉光晕
  const glowR = sr * (isActive || isPair ? 2.15 : isHover ? 1.95 : isNeighbor ? 1.65 : 1.38);
  const glow = ctx.createRadialGradient(sx, sy, sr * 0.35, sx, sy, glowR);
  const coreTint = isPair
    ? "rgba(251, 191, 36, 0.52)"
    : isActive
      ? "rgba(56, 189, 248, 0.58)"
      : isHover
        ? "rgba(125, 211, 252, 0.52)"
        : isNeighbor
          ? "rgba(45, 212, 191, 0.38)"
          : "rgba(148, 163, 184, 0.22)";
  glow.addColorStop(0, coreTint);
  glow.addColorStop(1, "rgba(15, 23, 42, 0)");
  ctx.beginPath();
  ctx.arc(sx, sy, glowR, 0, Math.PI * 2);
  ctx.fillStyle = glow;
  ctx.fill();

  // 2) 球体内容（优先真实 QQ 头像，失败回退 3D 光泽彩球 + 首字母）
  const palette = getAvatarStyle(n.display_name || n.id);
  const avatar = avatarCache?.get(n.sender_id || n.id);

  ctx.save();
  ctx.beginPath();
  ctx.arc(sx, sy, sr, 0, Math.PI * 2);
  ctx.clip();

  if (avatar && avatar.status === "loaded" && avatar.img) {
    ctx.drawImage(avatar.img, sx - sr, sy - sr, sr * 2, sr * 2);
    // 叠加轻微球面暗角与高光，让头像具备 3D 星球立体质感
    const shade = ctx.createRadialGradient(
      sx - sr * 0.35,
      sy - sr * 0.35,
      sr * 0.12,
      sx,
      sy,
      sr * 1.05
    );
    shade.addColorStop(0, "rgba(255, 255, 255, 0.22)");
    shade.addColorStop(0.68, "rgba(15, 23, 42, 0)");
    shade.addColorStop(1, "rgba(2, 6, 23, 0.38)");
    ctx.fillStyle = shade;
    ctx.fillRect(sx - sr, sy - sr, sr * 2, sr * 2);
  } else {
    const orb = ctx.createRadialGradient(
      sx - sr * 0.35,
      sy - sr * 0.35,
      sr * 0.1,
      sx,
      sy,
      sr
    );
    orb.addColorStop(0, "#ffffff");
    orb.addColorStop(0.28, palette.bg);
    orb.addColorStop(1, palette.fg);
    ctx.fillStyle = orb;
    ctx.fillRect(sx - sr, sy - sr, sr * 2, sr * 2);

    ctx.fillStyle = "#ffffff";
    ctx.font = `700 ${Math.max(9, Math.round(sr * 0.85))}px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(Array.from(n.display_name || "群")[0] || "群", sx, sy + 0.5);
  }
  ctx.restore();

  // 3) 发光边缘环
  ctx.beginPath();
  ctx.arc(sx, sy, sr, 0, Math.PI * 2);
  ctx.lineWidth = isActive || isPair ? 2.4 : isHover ? 2 : isNeighbor ? 1.5 : 1;
  ctx.strokeStyle = isPair
    ? "#fbbf24"
    : isActive
      ? "#38bdf8"
      : isHover
        ? "#e0f2fe"
        : isNeighbor
          ? "#2dd4bf"
          : "rgba(203, 213, 225, 0.45)";
  ctx.stroke();

  ctx.restore();
}

function updateCameraPhysics() {
  if (cameraTarget) {
    const ease = 0.12;
    camera.yaw += (cameraTarget.yaw - camera.yaw) * ease;
    camera.pitch += (cameraTarget.pitch - camera.pitch) * ease;
    camera.distance += (cameraTarget.distance - camera.distance) * ease;
    camera.targetX += (cameraTarget.targetX - camera.targetX) * ease;
    camera.targetY += (cameraTarget.targetY - camera.targetY) * ease;
    camera.targetZ += (cameraTarget.targetZ - camera.targetZ) * ease;

    const done =
      Math.abs(cameraTarget.yaw - camera.yaw) < 0.002 &&
      Math.abs(cameraTarget.pitch - camera.pitch) < 0.002 &&
      Math.abs(cameraTarget.distance - camera.distance) < 0.6 &&
      Math.hypot(
        cameraTarget.targetX - camera.targetX,
        cameraTarget.targetY - camera.targetY,
        cameraTarget.targetZ - camera.targetZ
      ) < 0.5;
    if (done) {
      Object.assign(camera, cameraTarget);
      cameraTarget = null;
    }
    return;
  }

  if (!dragMode) {
    if (Math.abs(velYaw) > 0.0001 || Math.abs(velPitch) > 0.0001) {
      camera.yaw += velYaw;
      camera.pitch = Math.max(-1.45, Math.min(1.45, camera.pitch + velPitch));
      velYaw *= 0.92;
      velPitch *= 0.92;
    } else if (autoOrbit.value && !hoverNodeId && !hoverEdgeKey) {
      camera.yaw += 0.0022;
    }
  }
}

function renderFrame() {
  const canvas = canvasEl.value;
  if (!canvas || !graph3D) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  clock += 0.016;
  updateCameraPhysics();

  ctx.save();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  drawSpaceBackdrop(ctx);

  const projected = projectGraph3D(graph3D, camera, width, height);
  lastProjected = projected;

  const focus = computeFocusSets();
  const DIM_ALPHA = 0.1;

  for (const n of graph3D.nodes) {
    const targetA = !focus.activeFocus || focus.nodes.has(n.id) ? 1.0 : DIM_ALPHA;
    const cur = nodeAlphaMap.get(n.id) ?? 1.0;
    const next = cur + (targetA - cur) * 0.2;
    nodeAlphaMap.set(n.id, Math.abs(next - targetA) < 0.01 ? targetA : next);
  }
  for (const e of graph3D.edges) {
    const targetA = !focus.activeFocus || focus.edges.has(e.key) ? 1.0 : DIM_ALPHA;
    const cur = edgeAlphaMap.get(e.key) ?? 1.0;
    const next = cur + (targetA - cur) * 0.2;
    edgeAlphaMap.set(e.key, Math.abs(next - targetA) < 0.01 ? targetA : next);
  }

  // 1) 深度排序绘制 3D 星轨连线
  for (const pe of projected.edges) {
    const e = pe.edge;
    const alpha = edgeAlphaMap.get(e.key) ?? 1;
    const isSelectedPair = e.key === props.selectedEdgeKey;
    const isHovered = e.key === hoverEdgeKey;
    const isHot = isSelectedPair || isHovered || (focus.activeFocus && focus.edges.has(e.key));

    ctx.save();
    ctx.beginPath();
    ctx.moveTo(pe.pa.sx, pe.pa.sy);
    ctx.quadraticCurveTo(pe.cx, pe.cy, pe.pb.sx, pe.pb.sy);
    ctx.lineCap = "round";

    if (isSelectedPair || isHovered) {
      const grad = ctx.createLinearGradient(pe.pa.sx, pe.pa.sy, pe.pb.sx, pe.pb.sy);
      grad.addColorStop(0, "#38bdf8");
      grad.addColorStop(1, "#fbbf24");
      ctx.strokeStyle = grad;
      ctx.lineWidth = pe.sw + 1.4;
      ctx.globalAlpha = Math.min(1, alpha * 0.96);
    } else if (isHot) {
      const grad = ctx.createLinearGradient(pe.pa.sx, pe.pa.sy, pe.pb.sx, pe.pb.sy);
      grad.addColorStop(0, "#38bdf8");
      grad.addColorStop(1, "#818cf8");
      ctx.strokeStyle = grad;
      ctx.lineWidth = pe.sw + 0.4;
      ctx.globalAlpha = Math.min(1, alpha * 0.85);
    } else {
      ctx.strokeStyle = "#64748b";
      ctx.lineWidth = Math.max(0.75, pe.sw * 0.8);
      ctx.globalAlpha = alpha * 0.36;
    }
    ctx.stroke();

    // 聚焦连线上的微光粒子流动（指示主要回复方向）
    if (isHot && alpha > 0.45) {
      const pulsePhase = (clock * 0.45 + (e.a.index * 0.17)) % 1;
      const t = e.a_to_b >= e.b_to_a ? pulsePhase : 1 - pulsePhase;
      const pt = quadPoint(t, pe.pa.sx, pe.pa.sy, pe.cx, pe.cy, pe.pb.sx, pe.pb.sy);
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, isSelectedPair || isHovered ? 3.2 : 2.3, 0, Math.PI * 2);
      ctx.fillStyle = isSelectedPair || isHovered ? "#fde68a" : "#e0f2fe";
      ctx.globalAlpha = 0.95;
      ctx.fill();

      if (isSelectedPair || isHovered) {
        const mid = quadPoint(0.5, pe.pa.sx, pe.pa.sy, pe.cx, pe.cy, pe.pb.sx, pe.pb.sy);
        const badgeText = `${e.weight} 次互回`;
        ctx.font = '600 11px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
        const tw = ctx.measureText(badgeText).width + 14;
        drawRoundedPill(ctx, mid.x, mid.y, tw, 20, 10);
        ctx.fillStyle = "rgba(15, 23, 42, 0.92)";
        ctx.fill();
        ctx.lineWidth = 1;
        ctx.strokeStyle = "rgba(251, 191, 36, 0.7)";
        ctx.stroke();
        ctx.fillStyle = "#fef3c7";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(badgeText, mid.x, mid.y + 0.5);
      }
    }
    ctx.restore();
  }

  // 2) 深度排序绘制 3D 节点球体
  const pairIds = new Set();
  if (props.selectedEdgeKey) {
    const se = graph3D.edges.find((item) => item.key === props.selectedEdgeKey);
    if (se) {
      pairIds.add(se.source);
      pairIds.add(se.target);
    }
  }

  const labelCandidates = [];
  ctx.font = '600 12px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';

  for (const p of projected.nodes) {
    const n = p.node;
    const alpha = nodeAlphaMap.get(n.id) ?? 1;
    let role = "normal";
    if (n.id === props.activeId) role = "active";
    else if (pairIds.has(n.id)) role = "pair";
    else if (n.id === hoverNodeId) role = "hover";
    else if (focus.activeFocus && focus.nodes.has(n.id)) role = "neighbor";

    draw3DNode(ctx, p, alpha, role);

    const isForced = role === "active" || role === "hover" || role === "pair";
    const inFront = p.scale >= 0.82;
    if (alpha >= 0.35 && (isForced || role === "neighbor" || (inFront && n.index < 12))) {
      const text = truncateLabel(n.display_name, isForced ? 10 : 6);
      const tw = ctx.measureText(text).width + 12;
      labelCandidates.push({
        id: n.id,
        text,
        x: p.sx,
        y: p.sy + p.sr + 13,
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
                  ? 65 + p.scale * 10
                  : 20 + p.scale * 15,
      });
    }
  }

  // 3) 清晰星空浮标（碰撞避让）
  const visibleLabels = selectVisibleLabels(labelCandidates, 4);
  for (const lb of visibleLabels) {
    ctx.save();
    ctx.globalAlpha = lb.alpha;
    const isHighlight = lb.role === "active" || lb.role === "hover" || lb.role === "pair";
    drawRoundedPill(ctx, lb.x, lb.y, lb.width, lb.height, 9);
    ctx.fillStyle = isHighlight ? "rgba(14, 116, 144, 0.9)" : "rgba(15, 23, 42, 0.78)";
    ctx.fill();
    ctx.lineWidth = 1;
    ctx.strokeStyle =
      lb.role === "pair"
        ? "rgba(251, 191, 36, 0.85)"
        : isHighlight
          ? "rgba(125, 211, 252, 0.85)"
          : "rgba(148, 163, 184, 0.35)";
    ctx.stroke();

    ctx.font = `${isHighlight ? "700" : "600"} 12px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`;
    ctx.fillStyle = isHighlight ? "#ffffff" : "#e2e8f0";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(lb.text, lb.x, lb.y + 0.5);
    ctx.restore();
  }

  ctx.restore();
}

function tick() {
  renderFrame();
  rafId = requestAnimationFrame(tick);
}

function getLocalPos(evt) {
  const rect = canvasEl.value.getBoundingClientRect();
  return {
    sx: evt.clientX - rect.left,
    sy: evt.clientY - rect.top,
  };
}

function updateHoverAt(sx, sy) {
  if (dragMode) return;
  const hitNode = hitTest3DNode(lastProjected.nodes, sx, sy, 5);
  if (hitNode) {
    hoverNodeId = hitNode.id;
    hoverEdgeKey = "";
    hoverHint.value = `${hitNode.node.display_name} · ${hitNode.node.weight} 次互动（点击镜头平滑聚焦）`;
    if (canvasEl.value) canvasEl.value.style.cursor = "pointer";
    return;
  }
  const hitEdge = hitTest3DEdge(lastProjected.edges, sx, sy, 10);
  if (hitEdge) {
    hoverNodeId = "";
    hoverEdgeKey = hitEdge.edge.key;
    hoverHint.value = describeEdge(hitEdge.edge);
    if (canvasEl.value) canvasEl.value.style.cursor = "pointer";
    return;
  }
  if (hoverNodeId || hoverEdgeKey) {
    hoverNodeId = "";
    hoverEdgeKey = "";
    hoverHint.value = "";
    if (canvasEl.value) canvasEl.value.style.cursor = "grab";
  }
}

function focusOnNode(nodeId) {
  const node = graph3D?.byId?.get(nodeId);
  if (!node) return;
  cameraTarget = computeFocusCamera3D(node, camera, graph3D.radius);
}

function onPointerDown(evt) {
  if (!graph3D) return;
  const { sx, sy } = getLocalPos(evt);
  pointerDownX = sx;
  pointerDownY = sy;
  lastPointerX = sx;
  lastPointerY = sy;
  dragMoved = false;
  cameraTarget = null;
  velYaw = 0;
  velPitch = 0;

  // 右键或 Shift + 左键平移；普通左键 360° 旋转
  if (evt.button === 2 || (evt.button === 0 && evt.shiftKey)) {
    dragMode = "pan";
  } else if (evt.button === 0) {
    dragMode = "rotate";
  } else {
    return;
  }
  if (canvasEl.value) canvasEl.value.style.cursor = "grabbing";
  canvasEl.value?.setPointerCapture?.(evt.pointerId);
}

function onPointerMove(evt) {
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

  if (dragMode === "rotate") {
    const dYaw = dx * 0.0068;
    const dPitch = dy * 0.0062;
    camera.yaw += dYaw;
    camera.pitch = Math.max(-1.45, Math.min(1.45, camera.pitch + dPitch));
    velYaw = dYaw * 0.65;
    velPitch = dPitch * 0.65;
  } else if (dragMode === "pan") {
    panCamera3D(camera, dx, dy);
  }
}

function onPointerUp(evt) {
  if (!dragMode) return;
  const { sx, sy } = getLocalPos(evt);
  const wasMode = dragMode;
  dragMode = "";
  if (canvasEl.value) canvasEl.value.style.cursor = "grab";

  if (!dragMoved && wasMode === "rotate") {
    const hitNode = hitTest3DNode(lastProjected.nodes, sx, sy, 5);
    if (hitNode) {
      focusOnNode(hitNode.id);
      emit("select-node", hitNode.id);
      return;
    }
    const hitEdge = hitTest3DEdge(lastProjected.edges, sx, sy, 10);
    if (hitEdge) {
      const e = hitEdge.edge;
      cameraTarget = {
        ...camera,
        targetX: (e.a.x + e.b.x) * 0.5,
        targetY: (e.a.y + e.b.y) * 0.5,
        targetZ: (e.a.z + e.b.z) * 0.5,
      };
      emit("select-edge", e);
      return;
    }
  }
  updateHoverAt(sx, sy);
}

function onPointerLeave() {
  if (dragMode) return;
  hoverNodeId = "";
  hoverEdgeKey = "";
  hoverHint.value = "";
}

function onWheel(evt) {
  evt.preventDefault();
  cameraTarget = null;
  const factor = evt.deltaY < 0 ? 0.89 : 1.12;
  camera.distance = Math.max(190, Math.min(1300, camera.distance * factor));
}

function zoomBy(factor) {
  const nextDist = Math.max(190, Math.min(1300, camera.distance / factor));
  cameraTarget = { ...camera, distance: nextDist };
}

function resetView() {
  velYaw = 0;
  velPitch = 0;
  cameraTarget = defaultCamera3D(graph3D?.radius || 220);
  cameraTarget.fov = camera.fov;
}

watch(
  () => props.graph,
  () => {
    rebuildGraph3D();
  }
);

watch(
  () => props.activeId,
  (nextId) => {
    if (nextId && graph3D?.byId?.has(nextId)) {
      focusOnNode(nextId);
    }
  }
);

onMounted(() => {
  avatarCache = createAvatarCache(() => {});
  syncCanvasSize();
  rebuildGraph3D();
  if (props.activeId && graph3D?.byId?.has(props.activeId)) {
    focusOnNode(props.activeId);
  }
  if (typeof ResizeObserver !== "undefined" && stageEl.value) {
    resizeObserver = new ResizeObserver(() => syncCanvasSize());
    resizeObserver.observe(stageEl.value);
  }
  rafId = requestAnimationFrame(tick);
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
  graph3D = null;
  lastProjected = { nodes: [], edges: [], byId: new Map() };
});

defineExpose({ resetView, zoomBy, focusOnNode });
</script>

<template>
  <div ref="stageEl" class="prof-canvas-stage prof-stage-3d">
    <canvas
      ref="canvasEl"
      class="prof-graph-canvas"
      aria-label="3D 可旋转星空互动关系网"
      @contextmenu.prevent
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="onPointerUp"
      @pointerleave="onPointerLeave"
      @wheel.prevent="onWheel"
    />
    <div class="prof-canvas-tools prof-tools-dark" role="toolbar" aria-label="3D 星空视角控制">
      <button type="button" class="prof-tool-btn" title="拉近镜头" @click="zoomBy(1.22)">＋</button>
      <button type="button" class="prof-tool-btn" title="拉远镜头" @click="zoomBy(0.82)">－</button>
      <button
        type="button"
        class="prof-tool-btn"
        :class="{ active: autoOrbit }"
        :aria-pressed="autoOrbit"
        title="切换星空自动巡航旋转"
        @click="autoOrbit = !autoOrbit"
      >
        {{ autoOrbit ? "⏸ 巡航" : "▶ 巡航" }}
      </button>
      <button type="button" class="prof-tool-btn" title="复位 3D 视角" @click="resetView">⌖ 复位</button>
    </div>
    <div class="prof-canvas-hint prof-hint-dark">
      {{ hoverHint || `${(graph?.nodes || []).length} 颗节点星 · ${(graph?.edges || []).length} 条连线 · 左键 360° 旋转 · 滚轮缩放 · 右键/Shift 平移 · 点击聚焦` }}
    </div>
  </div>
</template>
