<script setup>
import { computed, ref } from "vue";
import { normalizeMediaEntry, openLightbox } from "@/core/lightbox";
import AudioBubble from "./AudioBubble.vue";

const props = defineProps({
  media: { type: Array, default: () => [] },
  gallery: { type: Array, default: null },
  compact: { type: Boolean, default: false },
  senderName: { type: String, default: "" },
  timestamp: { type: Number, default: 0 },
  showKeptBadge: { type: Boolean, default: false },
  highlight: { type: String, default: "" },
});

const brokenIds = ref(new Set());

const normalizedMedia = computed(() =>
  (props.media || [])
    .map((m) =>
      normalizeMediaEntry(m, {
        sender_name: props.senderName,
        timestamp: props.timestamp,
      })
    )
    .filter(Boolean)
);

const imageMedia = computed(() =>
  normalizedMedia.value.filter((item) => item.media_type !== "audio")
);

const audioMedia = computed(() =>
  normalizedMedia.value.filter((item) => item.media_type === "audio")
);

const gridClass = computed(() => {
  const count = imageMedia.value.length;
  return {
    "media-thumb-grid": true,
    "is-compact": props.compact,
    "is-single": count === 1,
    "is-two": count === 2,
    "is-multi": count >= 3,
  };
});

function isTallImage(m) {
  return m.width > 0 && m.height > m.width * 2.2;
}

function onImgError(item) {
  const next = new Set(brokenIds.value);
  next.add(item.id ?? item.url);
  brokenIds.value = next;
}

function openItem(item, localIdx) {
  const rawGallery =
    Array.isArray(props.gallery) && props.gallery.length
      ? props.gallery.filter((g) => g && g.media_type !== "audio")
      : imageMedia.value;
  const sourceGallery = rawGallery.length ? rawGallery : imageMedia.value;
  let targetIdx = localIdx;
  if (sourceGallery !== imageMedia.value) {
    const found = sourceGallery.findIndex(
      (g) => (item.id != null && g.id === item.id) || g.url === item.url
    );
    if (found >= 0) targetIdx = found;
  }
  openLightbox(sourceGallery, targetIdx);
}
</script>

<template>
  <div v-if="imageMedia.length || audioMedia.length" class="media-attach-wrap">
    <div v-if="audioMedia.length" class="media-audio-list">
      <AudioBubble
        v-for="(item, idx) in audioMedia"
        :key="item.id ?? `${item.url}_${idx}`"
        :item="item"
        :compact="compact"
        :highlight="highlight"
        :show-kept-badge="showKeptBadge"
      />
    </div>

    <div v-if="imageMedia.length" :class="gridClass">
      <button
        v-for="(item, idx) in imageMedia"
        :key="item.id ?? `${item.url}_${idx}`"
        type="button"
        class="media-thumb-btn"
        :class="{ 'is-tall': isTallImage(item), 'is-broken': brokenIds.has(item.id ?? item.url) }"
        :title="item.original_name ? `点击查看大图：${item.original_name}` : '点击查看高清大图'"
        @click.stop="openItem(item, idx)"
      >
        <div v-if="brokenIds.has(item.id ?? item.url)" class="media-thumb-fallback">
          <span>🖼️ 图片暂不可用</span>
        </div>
        <img
          v-else
          :src="item.url"
          :alt="item.original_name || '群聊图片'"
          loading="lazy"
          decoding="async"
          class="media-thumb-img"
          @error="onImgError(item)"
        />
        <span v-if="isTallImage(item) && !brokenIds.has(item.id ?? item.url)" class="media-thumb-badge is-tall">
          长图
        </span>
        <span v-if="showKeptBadge && item.keep_forever" class="media-thumb-badge is-kept" title="已永久保留，不随消息过期清理">
          ★ 永久
        </span>
      </button>
    </div>
  </div>
</template>
