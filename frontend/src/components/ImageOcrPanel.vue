<script setup>
import { useImageOcr } from "@/core/useImageOcr";

const props = defineProps({ media: { type: Object, required: true } });
const { message, action, busy, error, copy, copyHint, run } = useImageOcr(props.media);
</script>

<template>
  <section class="media-ocr-panel" aria-label="图片识别文字">
    <div class="media-ocr-actions">
      <span role="status">{{ message }}</span>
      <button v-if="error || !busy" type="button" class="media-lb-btn" @click="run">{{ action }}</button>
      <button v-if="media.ocr_text" type="button" class="media-lb-btn" @click="copy">复制文字</button>
      <span role="status">{{ copyHint }}</span>
    </div>
    <div v-if="media.ocr_text" class="media-ocr-text">{{ media.ocr_text }}</div>
  </section>
</template>
