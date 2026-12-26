<script setup>
import { computed, onMounted, provide } from "vue";
import { batchKey, useOcrBatch } from "./core/ocrBatch";
import OcrBatchModal from "./components/OcrBatchModal.vue";
import { editor, evidence } from "./core/knowledge";
import { compareStore } from "./core/reading";
import CompareDock from "./components/CompareDock.vue";
import FavoriteEditor from "./components/FavoriteEditor.vue";
import FeaturedHistoryModal from "./components/FeaturedHistoryModal.vue";
import ImageLightbox from "./components/ImageLightbox.vue";
import MediaBackfillModal from "./components/MediaBackfillModal.vue";
import SourceContext from "./components/SourceContext.vue";
import FavoritesView from "./views/FavoritesView.vue";
import ProfileMiniCard from "./components/profiles/ProfileMiniCard.vue";
import ProfilesView from "./views/ProfilesView.vue";
import SynthesesView from "./views/SynthesesView.vue";
import MemberPickerModal from "./components/MemberPickerModal.vue";
import MessagesPreviewModal from "./components/MessagesPreviewModal.vue";
import OverlapGuardModal from "./components/OverlapGuardModal.vue";
import QuoteAskDrawer from "./components/QuoteAskDrawer.vue";
import SidebarNav from "./components/SidebarNav.vue";
import ToastContainer from "./components/ToastContainer.vue";
import { closeMemberHistoryModal, loadDashboard, loadMeta, store } from "./core/store";
import ArchivesView from "./views/ArchivesView.vue";
import DashboardView from "./views/DashboardView.vue";
import ImportView from "./views/ImportView.vue";
import MonitorView from "./views/MonitorView.vue";
import QaHistoryView from "./views/QaHistoryView.vue";
import QaView from "./views/QaView.vue";
import SettingsView from "./views/SettingsView.vue";

const batch = useOcrBatch(() => store.dashboard?.groups);
provide(batchKey, batch);
onMounted(batch.sync);

const memberHistoryGroup = computed(() => {
  const gid = String(store.memberHistoryModal.groupId || "");
  if (!gid) return null;
  const hit = (store.dashboard?.groups || []).find((g) => String(g.group_id) === gid);
  if (hit) return hit;
  return {
    group_id: gid,
    name: store.memberHistoryModal.archive?.group_name || `群 ${gid}`,
    featured_members: [],
    featured_senders: [],
    blocked_senders: [],
  };
});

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
  <div
    class="app-shell"
    :class="{
      'zen-mode': store.zenMode,
      'has-compare-dock': compareStore.open && compareStore.items.length > 0,
    }"
  >
    <SidebarNav />

    <main class="main-content">
      <DashboardView v-if="store.activeTab === 'dashboard'" />
      <ArchivesView v-else-if="store.activeTab === 'archives'" />
      <FavoritesView v-else-if="store.activeTab === 'favorites'" />
      <SynthesesView v-else-if="store.activeTab === 'syntheses'" />
      <ProfilesView v-else-if="store.activeTab === 'profiles'" />
      <QaHistoryView v-else-if="store.activeTab === 'qa_history'" />
      <QaView v-else-if="store.activeTab === 'qa'" />
      <ImportView v-else-if="store.activeTab === 'import'" />
      <MonitorView v-else-if="store.activeTab === 'monitor'" />
      <SettingsView v-else-if="store.activeTab === 'settings'" />
    </main>

    <!-- 右侧真分屏并排对照栏 -->
    <CompareDock />

    <!-- 全局弹窗与右侧引用追问抽屉 -->
    <QuoteAskDrawer />
    <MessagesPreviewModal />
    <MediaBackfillModal />
    <OcrBatchModal :timezone="store.activeTimeZone" />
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
    <FeaturedHistoryModal
      v-if="store.memberHistoryModal.open && memberHistoryGroup"
      :key="`${store.memberHistoryModal.groupId}:${store.memberHistoryModal.sender}`"
      :group="memberHistoryGroup"
      :sender="store.memberHistoryModal.sender"
      :sender-name="store.memberHistoryModal.senderName"
      :has-profile="store.memberHistoryModal.hasProfile"
      :archive="store.memberHistoryModal.archive"
      member-mode
      @close="closeMemberHistoryModal"
    />
    <ProfileMiniCard />
    <ImageLightbox />
    <ToastContainer />
  </div>
</template>
