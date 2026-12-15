<script setup>
import { onMounted } from "vue";
import { editor, evidence } from "./core/knowledge";
import FavoriteEditor from "./components/FavoriteEditor.vue";
import SourceContext from "./components/SourceContext.vue";
import FavoritesView from "./views/FavoritesView.vue";
import MemberPickerModal from "./components/MemberPickerModal.vue";
import MessagesPreviewModal from "./components/MessagesPreviewModal.vue";
import OverlapGuardModal from "./components/OverlapGuardModal.vue";
import QuoteAskDrawer from "./components/QuoteAskDrawer.vue";
import SidebarNav from "./components/SidebarNav.vue";
import ToastContainer from "./components/ToastContainer.vue";
import { loadDashboard, loadMeta, store } from "./core/store";
import ArchivesView from "./views/ArchivesView.vue";
import DashboardView from "./views/DashboardView.vue";
import ImportView from "./views/ImportView.vue";
import QaHistoryView from "./views/QaHistoryView.vue";
import QaView from "./views/QaView.vue";
import SettingsView from "./views/SettingsView.vue";

function scrollPageTop() {
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function scrollPageBottom() {
  window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" });
}

onMounted(async () => {
  await loadMeta();
  await loadDashboard();
});
</script>

<template>
  <div class="app-shell" :class="{ 'zen-mode': store.zenMode }">
    <SidebarNav />

    <main class="main-content">
      <DashboardView v-if="store.activeTab === 'dashboard'" />
      <ArchivesView v-else-if="store.activeTab === 'archives'" />
      <FavoritesView v-else-if="store.activeTab === 'favorites'" />
      <QaHistoryView v-else-if="store.activeTab === 'qa_history'" />
      <QaView v-else-if="store.activeTab === 'qa'" />
      <ImportView v-else-if="store.activeTab === 'import'" />
      <SettingsView v-else-if="store.activeTab === 'settings'" />
    </main>

    <!-- 全局弹窗与右侧引用追问抽屉 -->
    <QuoteAskDrawer />
    <MessagesPreviewModal />
    <MemberPickerModal />
    <OverlapGuardModal />

    <!-- 页面右下角悬浮直达导航（在自带内滚容器的问答页自动隐藏，避免遮挡发送按钮） -->
    <div
      v-if="store.activeTab !== 'qa_history' && store.activeTab !== 'qa'"
      class="floating-nav"
    >
      <button type="button" class="float-btn" title="一键回到顶部" @click="scrollPageTop">⬆️</button>
      <button type="button" class="float-btn" title="一键直达最底部" @click="scrollPageBottom">⬇️</button>
    </div>

    <SourceContext v-if="evidence" />
    <FavoriteEditor v-if="editor" />
    <ToastContainer />
  </div>
</template>
