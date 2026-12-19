<script setup>
import { nextTick, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { ensureMiniIndex, lookupMiniProfile } from "@/core/profileMini";
import { openProfileInTab, store } from "@/core/store";

const item = ref(null);
const card = ref(null);
const position = ref({});
let anchor = null;
let timer;
let request = 0;

function hide() {
  clearTimeout(timer);
  request++;
  item.value = null;
  anchor = null;
}
function leave() {
  clearTimeout(timer);
  timer = setTimeout(hide, 220);
}
async function show(event) {
  const target = event.target;
  if (card.value?.contains(target)) {
    clearTimeout(timer);
    return;
  }
  const el = target.closest?.("[data-profile-name]");
  const group = el?.closest("[data-profile-group]")?.dataset.profileGroup;
  if (!group) {
    if (event.type === "click") hide();
    return;
  }
  clearTimeout(timer);
  if (anchor === el) return;
  hide();
  anchor = el;
  const seq = request;
  await ensureMiniIndex(group);
  if (request !== seq || !el.isConnected) return;
  item.value = lookupMiniProfile(group, { senderId: el.dataset.profileSender, name: el.dataset.profileName });
  if (!item.value) { anchor = null; return; }
  position.value = { visibility: "hidden" };
  await nextTick();
  if (!card.value || request !== seq) return;
  const rect = el.getBoundingClientRect();
  const { width, height } = card.value.getBoundingClientRect();
  const y = rect.bottom + height + 16 < innerHeight ? rect.bottom + 8 : rect.top - height - 8;
  position.value = {
    top: Math.max(8, y) + "px",
    left: Math.max(8, Math.min(innerWidth - width - 10, rect.left)) + "px",
  };
}
function onOut(event) {
  if (anchor?.contains(event.target) && !anchor.contains(event.relatedTarget)) leave();
}
function onScroll(event) {
  if (!card.value?.contains(event.target)) hide();
}
function onKey(event) {
  if (event.key === "Escape") hide();
  if (["Enter", " "].includes(event.key) && event.target.matches?.("[data-profile-name]")) show(event);
}
function open(crossGroup) {
  openProfileInTab(item.value.group_id, item.value.sender_id, { crossGroup });
  hide();
}
const handlers = { mouseover: show, mouseout: onOut, click: show, focusin: show, focusout: onOut, keydown: onKey, scroll: onScroll };
watch(() => store.activeTab, hide);
onMounted(() => {
  for (const [name, fn] of Object.entries(handlers)) document.addEventListener(name, fn, true);
  window.addEventListener("resize", hide);
});
onBeforeUnmount(() => {
  hide();
  for (const [name, fn] of Object.entries(handlers)) document.removeEventListener(name, fn, true);
  window.removeEventListener("resize", hide);
});
</script>

<template>
  <aside v-if="item" ref="card" class="card prof-mini" :style="position" @mouseleave="leave" aria-label="群友画像预览">
    <div class="prof-row">
      <span class="prof-monogram">{{ Array.from(item.display_name)[0] }}</span>
      <strong>{{ item.display_name }}</strong>
      <button class="btn btn-ghost btn-sm" style="margin-left:auto" aria-label="关闭预览" @click="hide">×</button>
    </div>
    <p>{{ item.one_liner }}</p>
    <div class="prof-row">
      <span v-for="tag in [...new Set([...item.tags, ...item.user_tags])].slice(0,6)" :key="tag" class="pill pill-info pill-compact">{{ tag }}</span>
    </div>
    <p v-for="field in item.facts" :key="field.label" :title="field.evidence" class="small">
      <span class="muted">{{ field.label }}</span> · {{ field.value }}
    </p>
    <p v-if="item.user_note" class="small muted">我的备注 · {{ item.user_note }}</p>
    <div class="prof-row">
      <button class="btn btn-primary btn-sm" @click="open(false)">查看完整画像</button>
      <button v-if="item.has_cross_group" class="btn btn-secondary btn-sm" @click="open(true)">跨群总档案</button>
    </div>
  </aside>
</template>
