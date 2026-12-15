<script setup>
import { computed, ref } from "vue";
import { getAvatarStyle } from "@/core/utils";

const props = defineProps({
  identifier: { type: String, required: true },
  name: { type: String, required: true },
  failed: Boolean,
});
const emit = defineEmits(["error"]);
const palette = computed(() => getAvatarStyle(props.name));
const failedId = ref("");
const showImage = computed(() => !props.failed && failedId.value !== props.identifier &&
  /^\d{5,13}$/.test(props.identifier));

function onError() {
  failedId.value = props.identifier;
  emit("error", props.identifier);
}
</script>

<template>
  <span class="chat-avatar" :style="{ background: palette.bg, color: palette.fg }" aria-hidden="true">
    {{ Array.from(name || "群")[0] }}
    <img v-if="showImage" :key="identifier" class="chat-avatar-img"
      :src="`/api/avatar/${identifier}`" loading="lazy" alt="" @error="onError" />
  </span>
</template>
