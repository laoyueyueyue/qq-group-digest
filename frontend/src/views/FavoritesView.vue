<script setup>
import { computed, ref, watch } from "vue";
import MediaThumbGrid from "@/components/MediaThumbGrid.vue";
import { api } from "@/core/api";
import { kinds, editor, favoritesVersion, askAbout, showContext } from "@/core/knowledge";
import { normalizeMediaEntry } from "@/core/lightbox";
import { openArchiveInTab, openQaHistorySession, openSynthesisInTab, store, showToast } from "@/core/store";
import { formatTime } from "@/core/time";

const search = ref("");
const category = ref("");
const tag = ref("");
const kind = ref("");
const offset = ref(0);
const pageSize = 24;
const results = ref({ items: [], total: 0, categories: [], tags: [] });
const busy = ref(false);
const error = ref("");
const expanded = ref(new Set());
const query = computed(() => new URLSearchParams({
  keyword: search.value.trim(), category: category.value, tag: tag.value, kind: kind.value,
}).toString());
const hasFilter = computed(() => !!(search.value || category.value || tag.value || kind.value));
const favoritesGallery = computed(() =>
  (results.value.items || []).flatMap((item) =>
    (item.media || [])
      .map((m) =>
        normalizeMediaEntry(m, {
          sender_name: item.source_label,
          timestamp: item.source_ts,
        })
      )
      .filter(Boolean)
  )
);
function reset() {
  search.value = category.value = tag.value = kind.value = "";
}
function toggle(id) {
  if (expanded.value.has(id)) expanded.value.delete(id);
  else expanded.value.add(id);
}
async function remove(item) {
  if (!confirm(`删除收藏「${item.title}」和备注？来源内容会保留。`)) return;
  try {
    await api(`/api/favorites/${item.id}`, { method: "DELETE" });
    favoritesVersion.value++;
  } catch (err) {
    showToast(err.message, "error");
  }
}
watch(query, () => { offset.value = 0; });
watch([query, offset, favoritesVersion], ([qs, start], _, onCleanup) => {
  let active = true;
  busy.value = true;
  error.value = "";
  const timer = setTimeout(async () => {
    try {
      const data = await api(`/api/favorites?${qs}&limit=${pageSize}&offset=${start}`);
      if (!active) return;
      if (start && !data.items.length) {
        offset.value = Math.max(0, start - pageSize);
        return;
      }
      results.value = data;
      if (!data.categories.includes(category.value)) category.value = "";
      if (!data.tags.includes(tag.value)) tag.value = "";
    } catch (err) {
      if (active) error.value = err.message;
    } finally {
      if (active) busy.value = false;
    }
  }, search.value ? 180 : 0);
  onCleanup(() => { active = false; clearTimeout(timer); });
}, { immediate: true });
</script>

<template>
  <section class="tab-panel active kb-library">
    <div class="page-header">
      <div>
        <h1>知识收藏</h1>
        <p class="muted">集中回看原话、日报片段和问答。收藏内容独立保存在本地。</p>
      </div>
      <a v-if="results.total && !busy && !error" class="btn btn-secondary" download
        :href="'/api/favorites/export?' + query">导出{{ hasFilter ? "筛选结果" : "全部" }} · Markdown</a>
    </div>
    <div class="card kb-filters">
      <input v-model="search" type="text" aria-label="搜索收藏" placeholder="搜索标题、内容、来源或备注" />
      <select v-model="kind" aria-label="来源">
        <option value="">全部来源</option>
        <option v-for="(name, key) in kinds" :key="key" :value="key">{{ name }}</option>
      </select>
      <select v-model="category" aria-label="分类">
        <option value="">全部分类</option>
        <option v-for="c in results.categories" :key="c">{{ c }}</option>
      </select>
      <select v-model="tag" aria-label="标签">
        <option value="">全部标签</option>
        <option v-for="t in results.tags" :key="t">{{ t }}</option>
      </select>
      <button class="btn btn-ghost btn-sm" @click="reset">重置</button>
    </div>
    <div v-if="error" role="alert" class="kb-error">{{ error }}</div>
    <div v-else-if="!results.total && !busy" class="card empty-state">
      <h3>{{ hasFilter ? "没有符合条件的收藏" : "还没有收藏" }}</h3>
      {{ hasFilter ? "可以清空筛选条件后再试。" : "在日报中划词，或在聊天消息和问答旁点击「收藏」。" }}
    </div>
    <template v-else>
      <div class="kb-line kb-count small muted" aria-live="polite">
        {{ busy ? "查询中…" : "共 " + results.total + " 条收藏" }}
        <template v-if="results.total > pageSize">
          <button class="btn btn-ghost btn-sm" :disabled="!offset || busy" @click="offset -= pageSize">上一页</button>
          {{ 1 + offset / pageSize }} / {{ Math.ceil(results.total / pageSize) }}
          <button class="btn btn-ghost btn-sm" :disabled="offset + pageSize >= results.total || busy" @click="offset += pageSize">下一页</button>
        </template>
      </div>
      <article v-for="item in results.items" :key="item.id" class="card kb-item">
        <div class="kb-line">
          <span class="pill pill-info pill-compact">{{ kinds[item.kind] }}</span>
          <button v-if="item.category" class="kb-link" @click="category = item.category">{{ item.category }}</button>
          <span class="muted small">{{ item.source_label }} · {{ formatTime(item.source_ts, store.activeTimeZone) }}</span>
        </div>
        <h3>{{ item.title }}</h3>
        <div class="kb-text">{{ expanded.has(item.id) || item.content.length <= 360 ? item.content : item.content.slice(0, 360) + "…" }}</div>
        <button v-if="item.content.length > 360" class="kb-link" @click="toggle(item.id)">
          {{ expanded.has(item.id) ? "收起" : "展开全文" }}
        </button>
        <MediaThumbGrid
          v-if="item.media?.length"
          :media="item.media"
          :gallery="favoritesGallery"
          compact
          show-kept-badge
          :sender-name="item.source_label"
          :timestamp="item.source_ts"
        />
        <div v-if="item.note" class="kb-note kb-text">{{ item.note }}</div>
        <div v-if="item.tags.length" class="kb-line kb-tags">
          <button v-for="t in item.tags" :key="t" class="kb-link" @click="tag = t">#{{ t }}</button>
        </div>
        <footer class="kb-line">
          <button class="btn btn-secondary btn-sm" @click="askAbout(item)">引用追问</button>
          <button v-if="item.message_row" class="btn btn-ghost btn-sm" @click="showContext(item)">查看上下文</button>
          <span v-else-if="['message', 'citation'].includes(item.kind)" class="small muted">原消息已清理</span>
          <button v-if="item.summary_id" class="btn btn-ghost btn-sm" @click="openArchiveInTab(item.summary_id)">打开日报</button>
          <button v-if="item.synthesis_id" class="btn btn-ghost btn-sm" @click="openSynthesisInTab(item.synthesis_id)">打开整合</button>
          <button v-if="item.session_id" class="btn btn-ghost btn-sm" @click="openQaHistorySession(item.session_id)">继续问答</button>
          <button class="btn btn-ghost btn-sm" @click="editor = item">编辑</button>
          <a class="btn btn-ghost btn-sm" download :href="'/api/favorites/export?item_id=' + item.id">导出 .md</a>
          <button class="kb-link kb-error" @click="remove(item)">删除</button>
        </footer>
      </article>
    </template>
  </section>
</template>
