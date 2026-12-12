<script setup>
import { computed } from "vue";
import QaThreadPanel from "./QaThreadPanel.vue";
import { closeQaDrawer, openQaHistorySession, store } from "@/core/store";

const drawer = computed(() => store.qaDrawer);

function onSessionCreated(sess) {
  store.qaDrawer.sessionId = sess.id;
}

function onDeleted() {
  closeQaDrawer();
}

function onJumpHistory(sessionId) {
  openQaHistorySession(sessionId);
}
</script>

<template>
  <div v-if="drawer.open" class="qa-drawer-overlay">
    <div class="qa-drawer-backdrop" @click="closeQaDrawer"></div>
    <div class="qa-drawer-panel">
      <QaThreadPanel
        :session-id="drawer.sessionId"
        :draft="drawer.draft"
        :show-close-button="true"
        :show-jump-to-history="true"
        @close="closeQaDrawer"
        @deleted="onDeleted"
        @session-created="onSessionCreated"
        @jump-to-history="onJumpHistory"
      />
    </div>
  </div>
</template>
