<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { collectMedia, editor } from "@/core/knowledge";
import { closeLightbox, lightboxState, stepLightbox } from "@/core/lightbox";
import { formatBytes } from "@/core/monitor";
import { store } from "@/core/store";
import { formatTime } from "@/core/time";
import ImageOcrPanel from "./ImageOcrPanel.vue";

const dialogRef = ref(null);
const scale = ref(1);
const offsetX = ref(0);
const offsetY = ref(0);
const dragging = ref(false);
const imgBroken = ref(false);
const ocrOpen = ref(false);

let dragStartX = 0;
let dragStartY = 0;
let dragOriginX = 0;
let dragOriginY = 0;

const current = computed(() => lightboxState.items[lightboxState.index] || null);
const total = computed(() => lightboxState.items.length);
const hasPrev = computed(() => lightboxState.index > 0);
const hasNext = computed(() => lightboxState.index < total.value - 1);

const downloadUrl = computed(() => {
  if (!current.value?.url) return "";
  const sep = current.value.url.includes("?") ? "&" : "?";
  return `${current.value.url}${sep}download=1`;
});

const formatLabel = computed(() => {
  const mime = String(current.value?.mime_type || "");
  if (!mime.includes("/")) return "";
  return mime.split("/")[1].toUpperCase();
});

const metaLine = computed(() => {
  const cur = current.value;
  if (!cur) return "";
  const parts = [];
  if (cur.sender_name) parts.push(cur.sender_name);
  if (cur.timestamp) parts.push(formatTime(cur.timestamp, store.activeTimeZone));
  if (cur.width > 0 && cur.height > 0) parts.push(`${cur.width}×${cur.height}`);
  if (cur.file_size > 0) parts.push(formatBytes(cur.file_size));
  if (formatLabel.value) parts.push(formatLabel.value);
  return parts.join(" · ");
});

const imageStyle = computed(() => ({
  transform: `translate3d(${offsetX.value}px, ${offsetY.value}px, 0) scale(${scale.value})`,
  cursor: dragging.value ? "grabbing" : scale.value > 1 ? "grab" : "zoom-in",
}));

function resetTransform() {
  scale.value = 1;
  offsetX.value = 0;
  offsetY.value = 0;
  dragging.value = false;
  imgBroken.value = false;
}

function clampScale(next) {
  return Math.max(0.25, Math.min(5, Math.round(next * 100) / 100));
}

function zoomBy(factor) {
  const next = clampScale(scale.value * factor);
  scale.value = next;
  if (next <= 1) {
    offsetX.value = 0;
    offsetY.value = 0;
  }
}

function toggleDoubleClickZoom() {
  if (scale.value > 1.05) {
    resetTransform();
  } else {
    scale.value = 2;
  }
}

function onWheel(evt) {
  if (!lightboxState.open) return;
  evt.preventDefault();
  const factor = evt.deltaY < 0 ? 1.18 : 1 / 1.18;
  zoomBy(factor);
}

function onPointerDown(evt) {
  if (evt.button !== 0 || imgBroken.value) return;
  if (scale.value <= 1) return;
  dragging.value = true;
  dragStartX = evt.clientX;
  dragStartY = evt.clientY;
  dragOriginX = offsetX.value;
  dragOriginY = offsetY.value;
  evt.currentTarget?.setPointerCapture?.(evt.pointerId);
}

function onPointerMove(evt) {
  if (!dragging.value) return;
  offsetX.value = dragOriginX + (evt.clientX - dragStartX);
  offsetY.value = dragOriginY + (evt.clientY - dragStartY);
}

function onPointerUp(evt) {
  if (!dragging.value) return;
  dragging.value = false;
  evt.currentTarget?.releasePointerCapture?.(evt.pointerId);
}

function onBackdropClick(evt) {
  if (evt.target === evt.currentTarget) {
    closeLightbox();
  }
}

function onStageClick(evt) {
  if (evt.target === evt.currentTarget) {
    closeLightbox();
  }
}

function onFavoriteCurrent() {
  if (!current.value?.id) return;
  collectMedia(current.value);
}

function onKeydown(evt) {
  if (!lightboxState.open) return;
  // 若上层已打开收藏编辑弹窗，让收藏弹窗优先响应键盘
  if (editor.value) return;
  if (evt.key === "ArrowLeft") {
    evt.preventDefault();
    stepLightbox(-1);
  } else if (evt.key === "ArrowRight") {
    evt.preventDefault();
    stepLightbox(1);
  } else if (evt.key === "+" || evt.key === "=") {
    evt.preventDefault();
    zoomBy(1.2);
  } else if (evt.key === "-") {
    evt.preventDefault();
    zoomBy(1 / 1.2);
  } else if (evt.key === "0") {
    evt.preventDefault();
    resetTransform();
  }
}

watch(
  () => lightboxState.open,
  async (open) => {
    if (!open) ocrOpen.value = false;
    await nextTick();
    const dlg = dialogRef.value;
    if (!dlg) return;
    if (open) {
      resetTransform();
      if (!dlg.open) {
        dlg.showModal?.();
      }
    } else if (dlg.open) {
      dlg.close?.();
    }
  }
);

watch(
  () => lightboxState.index,
  () => {
    resetTransform();
  }
);

onMounted(() => {
  window.addEventListener("keydown", onKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKeydown);
  if (dialogRef.value?.open) {
    dialogRef.value.close();
  }
});
</script>

<template>
  <dialog
    ref="dialogRef"
    class="media-lightbox-dialog"
    aria-label="高清图片灯箱"
    @cancel.prevent="closeLightbox"
    @click="onBackdropClick"
  >
    <div v-if="lightboxState.open && current" class="media-lightbox-shell">
      <header class="media-lightbox-topbar">
        <div class="media-lightbox-counter">
          <span v-if="total > 1" class="media-lightbox-pill">{{ lightboxState.index + 1 }} / {{ total }}</span>
          <span class="media-lightbox-meta" :title="metaLine">{{ metaLine || current.original_name || "聊天图片" }}</span>
        </div>

        <div class="media-lightbox-tools">
          <button type="button" class="media-lb-btn" title="缩小 (-)" @click="zoomBy(1 / 1.25)">－</button>
          <button type="button" class="media-lb-btn is-scale" title="重置适应窗口 (0)" @click="resetTransform">
            {{ Math.round(scale * 100) }}%
          </button>
          <button type="button" class="media-lb-btn" title="放大 (+)" @click="zoomBy(1.25)">＋</button>
          <button
            v-if="current.id"
            type="button"
            class="media-lb-btn"
            :aria-expanded="ocrOpen"
            @click="ocrOpen = !ocrOpen"
          >{{ ocrOpen ? "收起文字" : "识别文字" }}</button>

          <button
            v-if="current.id"
            type="button"
            class="media-lb-btn"
            :class="{ 'is-kept': current.keep_forever }"
            :title="current.keep_forever ? '已加入知识收藏并永久免疫过期清理' : '收藏此图片（永久免疫过期清理）'"
            @click="onFavoriteCurrent"
          >
            {{ current.keep_forever ? "★ 已永久保留" : "☆ 收藏此图" }}
          </button>

          <a
            v-if="downloadUrl"
            :href="downloadUrl"
            download
            class="media-lb-btn"
            title="下载本地原图"
          >
            ⬇ 下载原图
          </a>

          <button type="button" class="media-lb-btn is-close" title="关闭 (Esc)" aria-label="关闭灯箱" @click="closeLightbox">
            ✕
          </button>
        </div>
      </header>

      <div class="media-lightbox-stage" @wheel="onWheel" @click="onStageClick">
        <button
          v-if="total > 1"
          type="button"
          class="media-lb-nav is-prev"
          :disabled="!hasPrev"
          title="上一张 (←)"
          aria-label="上一张"
          @click.stop="stepLightbox(-1)"
        >
          ‹
        </button>

        <div v-if="imgBroken" class="media-lightbox-broken">
          <div>🖼️ 无法加载该图片</div>
          <div class="small">可能原文件已被清理或下载失败。</div>
        </div>
        <img
          v-else
          :key="current.url"
          :src="current.url"
          :alt="current.original_name || '高清大图'"
          class="media-lightbox-img"
          :style="imageStyle"
          draggable="false"
          @dblclick.stop="toggleDoubleClickZoom"
          @pointerdown.stop="onPointerDown"
          @pointermove="onPointerMove"
          @pointerup="onPointerUp"
          @pointercancel="onPointerUp"
          @error="imgBroken = true"
        />

        <button
          v-if="total > 1"
          type="button"
          class="media-lb-nav is-next"
          :disabled="!hasNext"
          title="下一张 (→)"
          aria-label="下一张"
          @click.stop="stepLightbox(1)"
        >
          ›
        </button>
      </div>

      <ImageOcrPanel v-if="ocrOpen && current.id" :key="current.id" :media="current" />
      <footer class="media-lightbox-footer">
        <span>滚轮缩放 · 放大后可拖拽平移 · 双击切换 200% · 左右方向键切换 · Esc 关闭</span>
      </footer>
    </div>
  </dialog>
</template>
