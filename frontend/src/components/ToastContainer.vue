<script setup>
import { store } from "@/core/store";
</script>

<template>
  <div class="toast-container">
    <div
      v-for="t in store.toasts"
      :key="t.id"
      class="toast"
      :class="{
        'toast-error': t.type === 'error',
        'toast-warning': t.type === 'warning',
        'toast-success': t.type === 'success',
      }"
    >
      {{ t.msg }}
    </div>
  </div>
</template>
