<script setup>
import { computed, nextTick, onMounted, ref } from "vue";
import { api } from "@/core/api";
import { askAbout, evidence, collect, collectMessage, favoritesVersion } from "@/core/knowledge";
import { normalizeMediaEntry } from "@/core/lightbox";
import { store } from "@/core/store";
import { formatTime, formatClock } from "@/core/time";
import MediaThumbGrid from "./MediaThumbGrid.vue";

const refInfo = evidence.value;
const dialog = ref(null);
const neighborsEl = ref(null);
const items = ref([]);
const savedSinceOpen = favoritesVersion.value;
const busy = ref(false);
const error = ref("");
const includeAll = ref(false);
const filtered = ref(false);
const target = computed(() => items.value.find(m => m.id === refInfo.message_row));
const matchParts = computed(() => {
  const body = target.value?.content || "";
  const start = body.indexOf(refInfo.excerpt);
  if (start < 0) return null;
  return [body.slice(0, start), body.slice(start + refInfo.excerpt.length)];
});
const offeredAll = computed(() => store.dashboard?.groups?.some(
  g => g.group_id === refInfo.group_id && g.allowed_senders?.length
));
const label = computed(() => [refInfo.group_name, refInfo.sender_name, formatTime(refInfo.sent_at, store.activeTimeZone)].filter(Boolean).join(" · "));
const contextGallery = computed(() =>
  items.value.flatMap((m) =>
    (m.media || [])
      .map((item) =>
        normalizeMediaEntry(item, {
          sender_name: m.sender_name,
          timestamp: m.timestamp,
          group_id: m.group_id || refInfo.group_id,
          message_id: m.message_id,
        })
      )
      .filter(Boolean)
  )
);

function centerTargetMessage() {
  const targetEl = dialog.value?.querySelector(".is-target");
  if (!targetEl) return;
  const container = neighborsEl.value;
  if (container && container.clientHeight > 0) {
    const containerRect = container.getBoundingClientRect();
    const targetRect = targetEl.getBoundingClientRect();
    const offsetWithin = targetRect.top - containerRect.top + container.scrollTop;
    const centeredTop = Math.max(0, offsetWithin - (container.clientHeight - targetRect.height) / 2);
    container.scrollTop = centeredTop;
    return;
  }
  targetEl.scrollIntoView?.({ block: "center" });
}

async function load() {
  if (!refInfo.message_row) return;
  busy.value = true;
  items.value = [];
  error.value = "";
  try {
    const params = new URLSearchParams({
      group_id: refInfo.group_id,
      radius: "15",
      include_all: includeAll.value,
    });
    const res = await api(`/api/messages/${refInfo.message_row}/context?${params}`);
    items.value = res.items;
    filtered.value = res.filtered;
    await nextTick();
    centerTargetMessage();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => centerTargetMessage());
    }
  } catch (err) {
    error.value = err.message;
  } finally {
    busy.value = false;
  }
}

function ask() {
  askAbout({
    group_ids: [refInfo.group_id], summary_id: refInfo.summary_id,
    content: label.value + "\n" + refInfo.excerpt, source_label: "群聊原话",
  });
}

onMounted(() => {
  dialog.value.showModal();
  load();
});
</script>

<template>
  <dialog ref="dialog" class="kb-dialog kb-context" aria-labelledby="context-title" @cancel="evidence = null">
    <header class="modal-header">
      <h3 id="context-title">原话与上下文</h3>
      <button class="btn btn-ghost btn-sm" @click="evidence = null">关闭</button>
    </header>
    <div class="kb-intro">
      <div class="small muted">{{ label }} {{ refInfo.legacy ? "· 历史逐字匹配" : "" }}</div>
      <div class="kb-quote">{{ refInfo.excerpt }}</div>
      <div class="kb-line">
        <button class="btn btn-primary btn-sm" @click="ask">引用追问</button>
        <button v-if="refInfo.citation_id" class="btn btn-secondary btn-sm"
          @click="collect('citation', refInfo.citation_id, '', refInfo.excerpt)">☆ 收藏摘录</button>
        <button v-if="target && refInfo.citation_id && target.content !== refInfo.excerpt"
          class="btn btn-ghost btn-sm" @click="collectMessage(target)">收藏完整消息</button>
        <span v-if="favoritesVersion > savedSinceOpen" class="small muted" role="status">已保存到知识收藏</span>
        <label v-if="refInfo.message_row && (offeredAll || filtered || includeAll)" class="small">
          <input v-model="includeAll" type="checkbox" :disabled="busy" @change="load" /> 临时看全员
        </label>
      </div>
    </div>
    <div v-if="!refInfo.message_row" class="kb-intro muted">原消息已清理，仅保留日报引用的摘录。</div>
    <div v-else-if="error" class="kb-intro muted">{{ error }}</div>
    <div v-else ref="neighborsEl" class="kb-neighbors">
      <div v-if="busy && !items.length" class="muted">正在查找原话…</div>
      <div v-else class="small muted">前后各最多 15 条 · {{ filtered ? "按当前成员筛选" : "同群消息" }}</div>
      <div v-for="m in items" :key="m.id" class="kb-chat" :class="{ 'is-target': m.id === refInfo.message_row }">
        <div class="kb-line small">
          <strong>{{ m.sender_name }}</strong>
          <span class="muted">{{ formatTime(m.timestamp, store.activeTimeZone).slice(0, 10) }} {{ formatClock(m.timestamp, store.activeTimeZone) }}</span>
          <span v-if="m.id === refInfo.message_row" class="pill pill-info pill-compact">引用原话</span>
          <button v-else class="kb-link" @click="collectMessage(m)">☆ 收藏</button>
        </div>
        <div v-if="m.reply_preview" class="small muted">↪ {{ m.reply_preview }}</div>
        <div v-if="m.id === refInfo.message_row && matchParts" class="kb-text">{{ matchParts[0] }}<mark>{{ refInfo.excerpt }}</mark>{{ matchParts[1] }}</div>
        <div v-else class="kb-text">{{ m.content }}</div>
        <MediaThumbGrid
          v-if="m.media?.length"
          :media="m.media"
          :gallery="contextGallery"
          compact
          :sender-name="m.sender_name"
          :timestamp="m.timestamp"
        />
      </div>
    </div>
  </dialog>
</template>
