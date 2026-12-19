<script setup>
import { computed, ref, watch } from "vue";
import { api, apiJson } from "@/core/api";
import { PROFILE_DIMENSIONS, getConfidenceMeta, normalizeFieldEntry } from "@/core/profiles";

const props = defineProps({ ids: Array, groupId: String });
const emit = defineEmits(["update:ids", "open"]);
const options = ref([]), profiles = ref([]), commonTags = ref([]), error = ref("");
const onlyDiff = ref(false), knownOnly = ref(true);
const available = computed(() => options.value.filter(p => !props.ids.includes(p.profile_id)));
const rows = computed(() => PROFILE_DIMENSIONS.map(dim => ({
  ...dim,
  fields: dim.fields.map(field => ({
    ...field, cells: profiles.value.map(p => normalizeFieldEntry(p.card, dim.key, field.key)),
  })).filter(({ cells }) =>
    (!knownOnly.value || cells.some(c => c.value)) &&
    (!onlyDiff.value || new Set(cells.map(c => c.value + "/" + c.confidence)).size > 1)),
})).filter(d => d.fields.length));
function add(event) {
  const id = Number(event.target.value);
  if (id && props.ids.length < 4) emit("update:ids", [...props.ids, id]);
  event.target.value = "";
}

watch(() => props.groupId, async (gid, _, cleanup) => {
  let current = true;
  cleanup(() => { current = false; });
  options.value = [];
  if (!gid) return;
  try {
    const data = await api("/api/profiles/groups/" + encodeURIComponent(gid) + "/members?filter_mode=profiled");
    if (current) options.value = data.items;
  } catch (err) { if (current) error.value = err.message; }
}, { immediate: true });

watch(() => props.ids, async (ids, _, cleanup) => {
  let current = true;
  cleanup(() => { current = false; });
  profiles.value = [];
  commonTags.value = [];
  error.value = "";
  if (ids.length < 2) return;
  try {
    const data = await apiJson("/api/profiles/compare", "POST", { profile_ids: ids });
    if (current) {
      profiles.value = data.profiles;
      commonTags.value = data.common_tags;
    }
  } catch (err) { if (current) error.value = err.message; }
}, { immediate: true });
</script>

<template>
  <section class="card">
    <div class="prof-row">
      <strong>群友对比 · {{ ids.length }}/4</strong>
      <select :disabled="ids.length >= 4" @change="add" aria-label="添加对比成员">
        <option value="">＋ 添加已建档成员</option>
        <option v-for="p in available" :key="p.profile_id" :value="p.profile_id">{{ p.display_name }} · {{ p.sender_id }}</option>
      </select>
      <label><input type="checkbox" v-model="onlyDiff"> 仅看差异</label>
      <label><input type="checkbox" v-model="knownOnly"> 隐藏全无依据字段</label>
      <button v-if="ids.length" class="btn btn-ghost btn-sm" @click="emit('update:ids',[])">清空</button>
    </div>
    <div class="prof-row prof-chip-line">
      <button class="btn btn-secondary btn-sm" v-for="id in ids" :key="id"
        @click="emit('update:ids',ids.filter(x => x !== id))">
        {{ options.find(x => x.profile_id === id)?.display_name || profiles.find(p => p.id === id)?.display_name || id }} ×
      </button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-else-if="ids.length < 2" class="empty-state">
      选择 2 至 4 位已建档群友，逐项对比自述、推断和证据。此操作不调用模型。
    </div>
    <template v-else-if="profiles.length">
      <p class="small">共同标签　<span v-if="!commonTags.length" class="muted">暂无</span>
        <span v-for="tag in commonTags" :key="tag" class="pill pill-safe pill-compact">{{ tag }}</span>
      </p>
      <div class="prof-matrix">
        <table>
          <thead><tr><th>档案</th><th v-for="p in profiles" :key="p.id">
            <button class="btn btn-secondary btn-sm" @click="emit('open', p.sender_id)">{{ p.display_name }} ↗</button>
            <p class="small">{{ p.one_liner }}</p>
            <span v-for="tag in [...new Set([...p.tags,...p.user_tags])]" :key="tag"
              class="pill pill-compact" :class="commonTags.includes(tag) ? 'pill-safe' : 'pill-muted'">{{ tag }}</span>
          </th></tr></thead>
          <tbody v-for="dim in rows" :key="dim.key">
            <tr><th class="prof-matrix-section" :colspan="profiles.length + 1">{{ dim.label }}</th></tr>
            <tr v-for="f in dim.fields" :key="f.key">
              <th>{{ f.label }}</th>
              <td v-for="(cell,i) in f.cells" :key="i">
                <span :title="getConfidenceMeta(cell.confidence).label">{{ getConfidenceMeta(cell.confidence).dot }}</span>
                {{ cell.value || '暂无依据' }}
                <div class="muted small">{{ cell.evidence || cell.basis }}</div>
              </td>
            </tr>
          </tbody>
        </table>
        <p class="muted" v-if="!rows.length">没有符合筛选条件的字段。</p>
      </div>
    </template>
  </section>
</template>
