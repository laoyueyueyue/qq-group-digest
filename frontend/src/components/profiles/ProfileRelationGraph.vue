<script setup>
import { computed, ref, watch } from "vue";
import ChatAvatar from "@/components/ChatAvatar.vue";
import ProfileGraph2D from "@/components/profiles/ProfileGraph2D.vue";
import ProfileGraph3D from "@/components/profiles/ProfileGraph3D.vue";
import ProfilePairReplies from "@/components/profiles/ProfilePairReplies.vue";
import { api } from "@/core/api";
import { edgeKey } from "@/core/profileGraph";

const props = defineProps({
  groupId: String,
  comparison: { type: Array, default: () => [] },
});
defineEmits(["open", "compare"]);

const viewMode = ref("2d"); // "2d" | "3d"
const minWeight = ref(2);
const maxNodes = ref(24);
const graph = ref(null);
const activeId = ref("");
const selectedPair = ref(null); // { aId, bId } | null
const error = ref("");
const loading = ref(false);

const nodes = computed(() => graph.value?.nodes || []);
const edges = computed(() => graph.value?.edges || []);
const nodeById = computed(() => new Map(nodes.value.map((n) => [n.id, n])));

const active = computed(() => nodeById.value.get(activeId.value) || null);

const related = computed(() => {
  if (!activeId.value) return [];
  const map = nodeById.value;
  return edges.value
    .filter((e) => e.source === activeId.value || e.target === activeId.value)
    .map((e) => {
      const isSource = e.source === activeId.value;
      const peerId = isSource ? e.target : e.source;
      const peer = map.get(peerId);
      if (!peer) return null;
      return {
        key: edgeKey(e.source, e.target),
        edge: e,
        peer,
        sent: isSource ? e.a_to_b : e.b_to_a,
        received: isSource ? e.b_to_a : e.a_to_b,
        weight: e.weight,
      };
    })
    .filter(Boolean)
    .sort((a, b) => b.weight - a.weight);
});

const maxPeerWeight = computed(() => Math.max(1, ...related.value.map((r) => r.weight)));

const selectedPairMembers = computed(() => {
  if (!selectedPair.value) return null;
  const a = nodeById.value.get(selectedPair.value.aId);
  const b = nodeById.value.get(selectedPair.value.bId);
  if (!a || !b) return null;
  return { a, b };
});

const selectedEdgeKey = computed(() => {
  if (!selectedPairMembers.value) return "";
  return edgeKey(selectedPairMembers.value.a.id, selectedPairMembers.value.b.id);
});

const added = computed(() => (props.comparison || []).includes(active.value?.profile_id));

watch(
  [() => props.groupId, minWeight, maxNodes],
  ([gid, min, max], _, cleanup) => {
    if (!gid) {
      graph.value = null;
      activeId.value = "";
      selectedPair.value = null;
      loading.value = false;
      return;
    }
    const controller = new AbortController();
    loading.value = true;
    error.value = "";
    const timer = setTimeout(async () => {
      try {
        const qs = new URLSearchParams({ min_weight: min, max_nodes: max });
        const data = await api(
          "/api/profiles/groups/" + encodeURIComponent(gid) + "/interaction-graph?" + qs,
          { signal: controller.signal }
        );
        if (controller.signal.aborted) return;
        graph.value = data;
        const validIds = new Set((data.nodes || []).map((n) => n.id));
        if (!activeId.value || !validIds.has(activeId.value)) {
          activeId.value = data.nodes?.[0]?.id || "";
        }
        if (
          selectedPair.value &&
          (!validIds.has(selectedPair.value.aId) || !validIds.has(selectedPair.value.bId))
        ) {
          selectedPair.value = null;
        }
      } catch (err) {
        if (!controller.signal.aborted) error.value = err.message;
      } finally {
        if (!controller.signal.aborted) loading.value = false;
      }
    }, 160);
    cleanup(() => {
      clearTimeout(timer);
      controller.abort();
    });
  },
  { immediate: true }
);

function selectNode(nodeId) {
  activeId.value = nodeId;
  selectedPair.value = null;
}

function selectEdge(edge) {
  if (!edge) return;
  const aId = edge.source;
  const bId = edge.target;
  if (activeId.value === bId) {
    selectedPair.value = { aId: bId, bId: aId };
  } else {
    activeId.value = aId;
    selectedPair.value = { aId, bId };
  }
}

function openPeerReplies(peerId) {
  if (!activeId.value || !peerId || peerId === activeId.value) return;
  selectedPair.value = { aId: activeId.value, bId: peerId };
}

function focusFromPair(memberId) {
  activeId.value = memberId;
  selectedPair.value = null;
}

defineExpose({
  viewMode,
  minWeight,
  maxNodes,
  graph,
  activeId,
  selectedPair,
  selectedEdgeKey,
  selectNode,
  selectEdge,
  openPeerReplies,
});
</script>

<template>
  <section class="card prof-graph">
    <div class="prof-graph-head">
      <div class="prof-row">
        <strong>高频回复关系</strong>
        <span class="pill pill-safe pill-compact">本地统计 · 0 Token</span>
        <div class="prof-graph-mode-switch" role="group" aria-label="图谱渲染模式">
          <button
            type="button"
            class="prof-mode-btn"
            :class="{ active: viewMode === '2d' }"
            :aria-pressed="viewMode === '2d'"
            @click="viewMode = '2d'"
          >
            🫧 2D 弹性图谱
          </button>
          <button
            type="button"
            class="prof-mode-btn"
            :class="{ active: viewMode === '3d' }"
            :aria-pressed="viewMode === '3d'"
            @click="viewMode = '3d'"
          >
            🌌 3D 星空网
          </button>
        </div>
      </div>

      <div class="prof-row prof-graph-sliders">
        <label>
          至少 <strong>{{ minWeight }}</strong> 次
          <input type="range" min="1" max="30" v-model.number="minWeight" />
        </label>
        <label>
          最多 <strong>{{ maxNodes }}</strong> 人
          <input type="range" min="2" max="60" v-model.number="maxNodes" />
        </label>
      </div>
    </div>

    <p class="muted small prof-graph-sub">
      {{
        viewMode === "2d"
          ? "2D 弹性力导向：拖拽头像体验弹性拉扯，悬停/点选聚焦直接关系圈，点击任意连线或右侧群友立即 0 Token 查双人互回原话。"
          : "3D 星空关系网：左键 360° 自由旋转，滚轮缩放，右键/Shift 拖拽平移，点击节点镜头平滑聚焦，点击星轨连线查双人互回原话。"
      }}
    </p>

    <p v-if="error" role="alert">{{ error }}</p>
    <div v-else-if="!nodes.length" class="empty-state">
      {{ loading ? "正在统计回复…" : "当前没有符合条件的回复关系，可降低最小次数。" }}
    </div>

    <div v-else class="prof-graph-columns" :aria-busy="loading">
      <div class="prof-network prof-network-canvas" :class="{ 'is-dark': viewMode === '3d' }">
        <ProfileGraph2D
          v-if="viewMode === '2d'"
          :graph="graph"
          :active-id="activeId"
          :selected-edge-key="selectedEdgeKey"
          @select-node="selectNode"
          @select-edge="selectEdge"
        />
        <ProfileGraph3D
          v-else
          :graph="graph"
          :active-id="activeId"
          :selected-edge-key="selectedEdgeKey"
          @select-node="selectNode"
          @select-edge="selectEdge"
        />
      </div>

      <aside class="prof-graph-detail">
        <ProfilePairReplies
          v-if="selectedPairMembers"
          :group-id="groupId"
          :member-a="selectedPairMembers.a"
          :member-b="selectedPairMembers.b"
          @close="selectedPair = null"
          @focus-member="focusFromPair"
          @open-profile="$emit('open', $event)"
        />

        <template v-else-if="active">
          <div class="prof-graph-member-head">
            <ChatAvatar
              class="prof-graph-avatar"
              :identifier="active.sender_id || active.id"
              :name="active.display_name"
            />
            <div style="min-width: 0">
              <strong class="prof-graph-member-name">{{ active.display_name }}</strong>
              <p class="muted small" style="margin: 2px 0 0">
                {{ active.total_msgs }} 条发言 · {{ active.weight }} 次互动
              </p>
            </div>
          </div>

          <p class="prof-graph-oneliner">{{ active.one_liner || "尚未生成 AI 深度画像" }}</p>

          <div class="prof-row">
            <button type="button" class="btn btn-primary btn-sm" @click="$emit('open', active.id)">
              {{ active.has_profile ? "查看画像" : "前往建档" }}
            </button>
            <button
              v-if="active.profile_id"
              type="button"
              :disabled="added || comparison.length >= 4"
              class="btn btn-secondary btn-sm"
              @click="$emit('compare', active.profile_id)"
            >
              {{ added ? "已加入对比" : "加入对比" }}
            </button>
          </div>

          <div class="prof-peer-section-head">
            <h4>直接互动 · {{ related.length }} 人</h4>
            <span class="muted small">点击看互回原话</span>
          </div>

          <div class="prof-peer-list">
            <div v-for="item in related" :key="item.key" class="prof-peer-row">
              <button
                type="button"
                class="prof-peer prof-peer-main"
                :title="`查看 ${active.display_name} 与 ${item.peer.display_name} 的双向互回原话`"
                @click="openPeerReplies(item.peer.id)"
              >
                <ChatAvatar
                  class="prof-peer-avatar"
                  :identifier="item.peer.sender_id || item.peer.id"
                  :name="item.peer.display_name"
                />
                <span class="prof-peer-info">
                  <span class="prof-peer-top">
                    <span class="prof-peer-name">{{ item.peer.display_name }}</span>
                    <span class="prof-peer-count">{{ item.weight }} 次</span>
                  </span>
                  <span class="prof-peer-sub muted small">
                    发出 {{ item.sent }} · 收到 {{ item.received }} · 看原话 ›
                  </span>
                  <span class="prof-peer-bar-track" aria-hidden="true">
                    <span
                      class="prof-peer-bar-fill"
                      :style="{ width: Math.max(12, Math.round((item.weight / maxPeerWeight) * 100)) + '%' }"
                    />
                  </span>
                </span>
              </button>
              <button
                type="button"
                class="prof-peer-focus-btn"
                :title="`切换聚焦到 ${item.peer.display_name}`"
                :aria-label="`切换聚焦到 ${item.peer.display_name}`"
                @click="selectNode(item.peer.id)"
              >
                🎯
              </button>
            </div>
          </div>
        </template>
      </aside>
    </div>
  </section>
</template>
