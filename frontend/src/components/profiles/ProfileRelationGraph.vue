<script setup>
import { computed, ref, watch } from "vue";
import { api } from "@/core/api";
import { layoutProfileGraph } from "@/core/profileGraph";

const props = defineProps({ groupId: String, comparison: Array });
defineEmits(["open", "compare"]);
const minWeight = ref(2), maxNodes = ref(24);
const graph = ref(null), activeId = ref(""), hover = ref(null);
const error = ref(""), loading = ref(false);
const layout = computed(() => layoutProfileGraph(graph.value));
const active = computed(() => layout.value.nodes.find(n => n.id === activeId.value));
const related = computed(() => layout.value.edges.filter(e => e.source === activeId.value || e.target === activeId.value));
const neighbors = computed(() => new Set(related.value.flatMap(e => [e.source, e.target])));
const added = computed(() => props.comparison.includes(active.value?.profile_id));

watch([() => props.groupId, minWeight, maxNodes], ([gid, min, max], _, cleanup) => {
  const controller = new AbortController();
  loading.value = true;
  hover.value = null;
  error.value = "";
  const timer = setTimeout(async () => {
    try {
      const qs = new URLSearchParams({ min_weight: min, max_nodes: max });
      const data = await api("/api/profiles/groups/" + encodeURIComponent(gid) + "/interaction-graph?" + qs,
        { signal: controller.signal });
      if (controller.signal.aborted) return;
      graph.value = data;
      if (!active.value) activeId.value = data.nodes[0]?.id || "";
    } catch (err) {
      if (!controller.signal.aborted) error.value = err.message;
    } finally {
      if (!controller.signal.aborted) loading.value = false;
    }
  }, 160);
  cleanup(() => { clearTimeout(timer); controller.abort(); });
}, { immediate: true });

function describe(e) {
  return e.a.display_name + " → " + e.b.display_name + "  " + e.a_to_b + " 次 · 反向 " + e.b_to_a + " 次";
}
</script>

<template>
  <section class="card prof-graph">
    <div class="prof-row">
      <strong>高频回复关系</strong>
      <span class="pill pill-safe pill-compact">本地统计 · 0 Token</span>
      <label>至少 {{ minWeight }} 次 <input type="range" min="1" max="30" v-model.number="minWeight"></label>
      <label>最多 {{ maxNodes }} 人 <input type="range" min="2" max="60" v-model.number="maxNodes"></label>
    </div>
    <p class="muted small">根据当前保留的群消息统计双向回复。圆点越大，互动越多。选中成员可查看直接互动对象。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-else-if="!layout.nodes.length" class="empty-state">
      {{ loading ? "正在统计回复…" : "当前没有符合条件的回复关系，可降低最小次数。" }}
    </div>
    <div v-else class="prof-graph-columns" :aria-busy="loading">
      <div class="prof-network">
        <svg viewBox="0 0 800 540" aria-label="群内互动图谱">
          <g v-for="e in layout.edges" :key="JSON.stringify([e.source,e.target])"
            @mouseenter="hover = e" @mouseleave="hover = null">
            <line :x1="e.a.x" :y1="e.a.y" :x2="e.b.x" :y2="e.b.y"
              :stroke="related.includes(e) || hover === e ? '#78a4ea' : '#dce4f0'" :stroke-width="e.thickness" />
            <line :x1="e.a.x" :y1="e.a.y" :x2="e.b.x" :y2="e.b.y" stroke="transparent" stroke-width="14">
              <title>{{ describe(e) }}</title>
            </line>
          </g>
          <g v-for="n in layout.nodes" :key="n.id" :transform="'translate(' + n.x + ',' + n.y + ')'"
            tabindex="0" role="button" :aria-label="n.display_name" :aria-pressed="activeId === n.id"
            @click="activeId = n.id" @keydown.enter="activeId = n.id" @keydown.space.prevent="activeId = n.id">
            <title>{{ n.display_name }} · {{ n.weight }} 次互动</title>
            <circle :r="n.r + 6" v-if="activeId === n.id" fill="#c7dbfb"/>
            <circle :r="n.r" :fill="activeId === n.id ? '#1d4ed8' : neighbors.has(n.id) ? '#0d9488' : '#94a3b8'" stroke="white" stroke-width="2"/>
            <text text-anchor="middle" :y="n.r + 17">{{ Array.from(n.display_name).slice(0,6).join("") }}</text>
          </g>
        </svg>
        <div class="small muted">{{ hover ? describe(hover) : layout.nodes.length + ' 人 · ' + layout.edges.length + ' 组互动' }}</div>
      </div>
      <aside v-if="active" class="prof-graph-detail">
        <strong>{{ active.display_name }}</strong>
        <p class="muted small">{{ active.total_msgs }} 条发言 · {{ active.weight }} 次互动</p>
        <p>{{ active.one_liner || "尚未生成画像" }}</p>
        <div class="prof-row">
          <button class="btn btn-primary btn-sm" @click="$emit('open',active.id)">{{ active.has_profile ? "查看画像" : "前往建档" }}</button>
          <button v-if="active.profile_id" :disabled="added || comparison.length >= 4" class="btn btn-secondary btn-sm"
            @click="$emit('compare',active.profile_id)">{{ added ? "已加入" : "加入对比" }}</button>
        </div>
        <h4>直接互动 · {{ related.length }} 人</h4>
        <button v-for="e in related" :key="e.source + ':' + e.target" class="prof-peer"
          @click="activeId = e.source === active.id ? e.target : e.source">
          <span>{{ e.source === active.id ? e.b.display_name : e.a.display_name }}</span>
          <span class="muted small">发出 {{ e.source === active.id ? e.a_to_b : e.b_to_a }} · 收到 {{ e.source === active.id ? e.b_to_a : e.a_to_b }}</span>
        </button>
      </aside>
    </div>
  </section>
</template>
