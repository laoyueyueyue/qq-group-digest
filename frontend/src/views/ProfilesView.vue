<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import ProfileComparePanel from "@/components/profiles/ProfileComparePanel.vue";
import ProfileRelationGraph from "@/components/profiles/ProfileRelationGraph.vue";
import ProfileCrossGroupPanel from "@/components/profiles/ProfileCrossGroupPanel.vue";
import { invalidateMiniIndex } from "@/core/profileMini";
import ChatAvatar from "@/components/ChatAvatar.vue";
import ProfileBehaviorPanel from "@/components/profiles/ProfileBehaviorPanel.vue";
import ProfileBiographyPanel from "@/components/profiles/ProfileBiographyPanel.vue";
import ProfileMemberSidebar from "@/components/profiles/ProfileMemberSidebar.vue";
import ProfilePreflightModal from "@/components/profiles/ProfilePreflightModal.vue";
import ProfileStructuredCard from "@/components/profiles/ProfileStructuredCard.vue";
import { api, apiJson } from "@/core/api";
import {
  computeMemberRosterView,
  formatProfileTaskSummary,
  getConfidenceMeta,
  parseCustomTagsInput,
  selectMembersByNewThreshold,
} from "@/core/profiles";
import { loadDashboard, showToast, store } from "@/core/store";
import { formatTime } from "@/core/time";
import { copyToClipboard } from "@/core/utils";

const groups = computed(() => store.dashboard?.groups || []);
const activeGroupId = ref("");
const mode = ref("member");
const crossSenderId = ref("");
const comparison = ref([]);
const modes = [
  ["member", "成员画像"], ["cross", "跨群总档案"], ["compare", "群友对比"], ["graph", "互动关系图谱"],
];
const checkedProfiles = computed(() => rawMembers.value
  .filter(m => selectedIds.value.has(m.sender_id) && m.profile_id).map(m => m.profile_id));
function compareChecked() {
  comparison.value = checkedProfiles.value;
  mode.value = "compare";
}
function showMember(sid) {
  mode.value = "member";
  openMember(sid);
}
function addComparison(id) {
  if (comparison.value.length < 4 && !comparison.value.includes(id)) comparison.value = [...comparison.value,id];
}

const minEffectiveMsgs = ref(20);
const minChars = ref(300);
const topNCount = ref(5);

const filterMode = ref("all");
const sortBy = ref("effective");
const keyword = ref("");
const listCollapsed = ref(false);
const batchMode = ref(false);
const fontLarge = ref(false);

const rosterLoading = ref(false);
const rawMembers = ref([]);
const rosterView = computed(() =>
  computeMemberRosterView(rawMembers.value, {
    minEffectiveMsgs: minEffectiveMsgs.value,
    minChars: minChars.value,
    filterMode: filterMode.value,
    sortBy: sortBy.value,
    keyword: keyword.value,
  })
);
const members = computed(() => rosterView.value.items);
const summary = computed(() => rosterView.value.summary);
const selectedIds = ref(new Set());

const activeSenderId = ref("");
const workspaceLoading = ref(false);
const workspaceError = ref("");
const workspace = ref(null); // { group_id, group_name, sender_id, display_name, stats, profile }

// 手动备注与自定义标签表单
const noteDraft = ref("");
const userTagsDraft = ref("");
const savingNote = ref(false);
const evidenceOpen = ref(false);

// 预检弹窗
const preflightOpen = ref(false);
const preflightPayload = ref({
  senderIds: [],
  topN: 0,
  initialMode: "incremental",
  initialForce: false,
});

// 运行中任务轮询
const activeTask = ref(null);
let pollTimer = null;
let workspaceReqSeq = 0;
let rosterSeq = 0;
let workspaceAbort = null;
let rosterAbort = null;
let suppressNextGroupWatch = false;

const activeProfile = computed(() => workspace.value?.profile || null);
const activeStats = computed(() => workspace.value?.stats || null);
const workspaceMatchesActive = computed(
  () =>
    Boolean(workspace.value) &&
    String(workspace.value.group_id ?? "") === String(activeGroupId.value ?? "") &&
    String(workspace.value.sender_id ?? "") === String(activeSenderId.value ?? "")
);
const activeMemberMeta = computed(
  () =>
    members.value.find((m) => m.sender_id === activeSenderId.value) ||
    rawMembers.value.find((m) => m.sender_id === activeSenderId.value) ||
    null
);

const taskSummary = computed(() => formatProfileTaskSummary(activeTask.value));
const taskPercent = computed(() => taskSummary.value.percent);

function syncNoteForm(prof) {
  noteDraft.value = prof?.user_note || "";
  userTagsDraft.value = (prof?.user_tags || []).join(", ");
}

function toggleCheck(senderId) {
  const next = new Set(selectedIds.value);
  if (next.has(senderId)) next.delete(senderId);
  else next.add(senderId);
  selectedIds.value = next;
}

function selectAllQualified() {
  const next = new Set(selectedIds.value);
  for (const m of members.value) {
    if (m.qualified) next.add(m.sender_id);
  }
  selectedIds.value = next;
}

function selectByNewThreshold(threshold = 30) {
  selectedIds.value = new Set(selectMembersByNewThreshold(members.value, threshold));
}

function clearChecks() {
  selectedIds.value = new Set();
}

function patchRawMember(senderId, patch) {
  const sid = String(senderId ?? "").trim();
  const idx = rawMembers.value.findIndex((m) => m.sender_id === sid);
  if (idx < 0) return;
  const next = rawMembers.value.slice();
  next[idx] = { ...next[idx], ...patch };
  rawMembers.value = next;
}

async function loadRoster(selectSender = null, { forceRefreshActive = false } = {}) {
  rosterAbort?.abort();
  rosterAbort = null;
  if (!activeGroupId.value) {
    rawMembers.value = [];
    workspace.value = null;
    workspaceError.value = "";
    rosterLoading.value = false;
    return;
  }
  const seq = ++rosterSeq;
  const controller = new AbortController();
  rosterAbort = controller;
  const showSkeleton = rawMembers.value.length === 0;
  if (showSkeleton) rosterLoading.value = true;

  let nextSenderToOpen = null;
  let shouldOpen = false;
  try {
    const qs = new URLSearchParams({
      min_effective_msgs: String(Math.max(1, Number(minEffectiveMsgs.value) || 20)),
      min_chars: String(Math.max(1, Number(minChars.value) || 300)),
      filter_mode: "all",
      sort_by: "effective",
    });
    const data = await api(
      `/api/profiles/groups/${encodeURIComponent(activeGroupId.value)}/members?${qs.toString()}`,
      { signal: controller.signal }
    );
    if (seq !== rosterSeq) return;
    rawMembers.value = data.items || [];
    rosterLoading.value = false;

    const targetSelect = selectSender ? String(selectSender).trim() : "";
    if (targetSelect) {
      nextSenderToOpen = targetSelect;
      shouldOpen = true;
    } else if (
      activeSenderId.value &&
      rawMembers.value.some((m) => m.sender_id === activeSenderId.value)
    ) {
      if (forceRefreshActive || !workspaceMatchesActive.value) {
        nextSenderToOpen = activeSenderId.value;
        shouldOpen = true;
      }
    } else if (members.value.length) {
      nextSenderToOpen = members.value[0].sender_id;
      shouldOpen = true;
    } else if (rawMembers.value.length) {
      nextSenderToOpen = rawMembers.value[0].sender_id;
      shouldOpen = true;
    } else {
      workspaceAbort?.abort();
      workspaceAbort = null;
      workspaceReqSeq++;
      activeSenderId.value = "";
      workspace.value = null;
      workspaceError.value = "";
      workspaceLoading.value = false;
    }
  } catch (err) {
    if (err?.name === "AbortError" || seq !== rosterSeq) return;
    showToast(`加载群成员列表失败: ${err.message}`, "error");
  } finally {
    if (seq === rosterSeq) {
      rosterLoading.value = false;
      if (rosterAbort === controller) rosterAbort = null;
    }
  }

  if (shouldOpen && nextSenderToOpen && seq === rosterSeq) {
    await openMember(nextSenderToOpen);
  }
}

async function openMember(senderId) {
  const sid = String(senderId ?? "").trim();
  if (!activeGroupId.value || !sid) return;

  workspaceAbort?.abort();
  const controller = new AbortController();
  workspaceAbort = controller;

  const reqSeq = ++workspaceReqSeq;
  const isSwitching =
    workspace.value?.sender_id !== sid || workspace.value?.group_id !== activeGroupId.value;
  activeSenderId.value = sid;
  workspaceError.value = "";
  workspaceLoading.value = true;
  if (isSwitching) {
    evidenceOpen.value = false;
  }

  try {
    const qs = new URLSearchParams({
      group_id: activeGroupId.value,
      sender_id: sid,
    });
    const data = await api(`/api/profiles/by-member?${qs.toString()}`, {
      signal: controller.signal,
    });
    if (reqSeq !== workspaceReqSeq) return;
    workspace.value = data;
    workspaceError.value = "";
    syncNoteForm(data.profile);
  } catch (err) {
    if (err?.name === "AbortError" || reqSeq !== workspaceReqSeq) return;
    workspaceError.value = err?.message || "加载群友档案失败";
    showToast(`读取群友信息失败: ${workspaceError.value}`, "error");
  } finally {
    if (reqSeq === workspaceReqSeq) {
      workspaceLoading.value = false;
      if (workspaceAbort === controller) workspaceAbort = null;
    }
  }
}

function openPreflight({ senderIds = [], topN = 0, initialMode = "incremental", initialForce = false }) {
  if (!activeGroupId.value) {
    showToast("请先选择一个白名单群聊", "info");
    return;
  }
  preflightPayload.value = { senderIds, topN, initialMode, initialForce };
  preflightOpen.value = true;
}

function triggerSingleGenerate(mode = "incremental", force = false) {
  if (!activeSenderId.value) return;
  openPreflight({
    senderIds: [activeSenderId.value],
    topN: 0,
    initialMode: mode,
    initialForce: force,
  });
}

function triggerBatchSelected() {
  const ids = [...selectedIds.value];
  if (!ids.length) {
    batchMode.value = true;
    showToast("已开启批量选择模式，请在左侧勾选要分析的群友", "info");
    return;
  }
  openPreflight({ senderIds: ids, topN: 0, initialMode: "incremental", initialForce: false });
}

function triggerTopN() {
  const n = Math.max(1, Math.min(50, Number(topNCount.value) || 5));
  openPreflight({ senderIds: [], topN: n, initialMode: "incremental", initialForce: false });
}

async function saveUserAnnotations() {
  const prof = activeProfile.value;
  if (!prof) return;
  savingNote.value = true;
  try {
    const tags = parseCustomTagsInput(userTagsDraft.value);
    const updated = await apiJson(`/api/profiles/${prof.id}`, "PATCH", {
      user_note: noteDraft.value,
      user_tags: tags,
    });
    workspace.value = { ...workspace.value, profile: updated };
    invalidateMiniIndex();
    syncNoteForm(updated);
    patchRawMember(updated.sender_id, {
      user_note: updated.user_note,
      user_tags: updated.user_tags,
      profile_updated_at: updated.updated_at || Math.floor(Date.now() / 1000),
    });
    showToast("已保存手动备注与自定义标签（增量更新永不覆盖）", "success");
  } catch (err) {
    showToast(`保存失败: ${err.message}`, "error");
  } finally {
    savingNote.value = false;
  }
}

async function togglePin() {
  const prof = activeProfile.value;
  if (!prof) return;
  try {
    const updated = await apiJson(`/api/profiles/${prof.id}`, "PATCH", {
      pinned: !prof.pinned,
    });
    workspace.value = { ...workspace.value, profile: updated };
    patchRawMember(updated.sender_id, {
      pinned: Boolean(updated.pinned),
      profile_updated_at: updated.updated_at || Math.floor(Date.now() / 1000),
    });
    showToast(updated.pinned ? "已置顶该群友画像" : "已取消置顶", "success");
  } catch (err) {
    showToast(`操作失败: ${err.message}`, "error");
  }
}

async function copyBiography() {
  const prof = activeProfile.value;
  if (!prof) return;
  const text = [
    `# ${prof.display_name} · 群友画像 (v${prof.version})`,
    prof.one_liner ? `\n> ${prof.one_liner}\n` : "",
    prof.biography_md || "",
  ]
    .filter(Boolean)
    .join("\n");
  const ok = await copyToClipboard(text);
  showToast(ok ? "已复制人物志 Markdown" : "复制失败", ok ? "success" : "error");
}

async function removeCurrentProfile() {
  const prof = activeProfile.value;
  if (!prof) return;
  if (!confirm(`确定删除「${prof.display_name}」的群友画像与归档文件？原始聊天记录不会被删除。`)) return;
  try {
    await api(`/api/profiles/${prof.id}`, { method: "DELETE" });
    invalidateMiniIndex();
    comparison.value = comparison.value.filter(id => id !== prof.id);
    showToast("已删除该群友画像", "success");
    await loadRoster(prof.sender_id, { forceRefreshActive: true });
  } catch (err) {
    showToast(`删除失败: ${err.message}`, "error");
  }
}

// ---------- 任务轮询与安全取消 ----------

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function startPolling(taskId) {
  stopPolling();
  const poll = async () => {
    try {
      const t = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
      activeTask.value = t;
      if (t.status !== "running") invalidateMiniIndex();
      if (t.status === "done") {
        stopPolling();
        showToast(t.message || "群友画像已生成并归档", "success");
        activeTask.value = null;
        clearChecks();
        await loadRoster(activeSenderId.value || null, { forceRefreshActive: true });
      } else if (t.status === "cancelled") {
        stopPolling();
        showToast(t.message || "已停止画像生成，已完成成员的结果已保留", "info");
        activeTask.value = null;
        await loadRoster(activeSenderId.value || null, { forceRefreshActive: true });
      } else if (t.status === "failed") {
        stopPolling();
        showToast(`群友画像生成失败: ${t.error || t.message}`, "error");
        activeTask.value = null;
        await loadRoster(activeSenderId.value || null, { forceRefreshActive: true });
      }
    } catch (_) {
      stopPolling();
      activeTask.value = null;
    }
  };
  poll();
  pollTimer = setInterval(poll, 1200);
}

function onTaskStarted(res) {
  if (res.already_running) {
    showToast("本群已有画像任务正在运行，已自动接入进度条", "info");
  } else {
    showToast("已启动群友画像后台生成任务", "info");
  }
  activeTask.value = res.task || { task_id: res.task_id, status: "running", message: "任务启动中..." };
  startPolling(res.task_id);
}

async function cancelActiveTask() {
  if (!activeTask.value?.task_id) return;
  try {
    await api(`/api/tasks/${encodeURIComponent(activeTask.value.task_id)}/cancel`, { method: "POST" });
    showToast("已发送停止指令，已完成成员的画像将保留", "info");
  } catch (err) {
    showToast(`停止失败: ${err.message}`, "error");
  }
}

async function checkRunningTask() {
  if (!activeGroupId.value) return;
  try {
    const res = await api(`/api/profiles/groups/${encodeURIComponent(activeGroupId.value)}/running-task`);
    if (res.running?.task_id) {
      activeTask.value = res.running;
      startPolling(res.running.task_id);
    } else {
      stopPolling();
      activeTask.value = null;
    }
  } catch (_) {}
}

async function applyPendingOpen() {
  const pending = store.pendingOpenProfile;
  if (!pending) return;
  store.pendingOpenProfile = null;
  mode.value = pending.crossGroup ? "cross" : "member";
  crossSenderId.value = pending.crossGroup ? pending.senderId : "";
  const groupChanged = Boolean(pending.groupId && pending.groupId !== activeGroupId.value);
  if (groupChanged) {
    suppressNextGroupWatch = true;
    clearChecks();
    comparison.value = [];
    rawMembers.value = [];
    workspaceAbort?.abort();
    workspaceAbort = null;
    workspaceReqSeq++;
    activeSenderId.value = "";
    workspace.value = null;
    workspaceError.value = "";
    activeGroupId.value = pending.groupId;
  }
  filterMode.value = "all";
  keyword.value = pending.keyword || "";
  await nextTick();
  if (groupChanged || !rawMembers.value.length) {
    await loadRoster(pending.senderId || null, { forceRefreshActive: true });
  } else if (pending.senderId) {
    await openMember(pending.senderId);
  }
  await checkRunningTask();
}

watch(activeGroupId, async () => {
  if (suppressNextGroupWatch) {
    suppressNextGroupWatch = false;
    return;
  }
  clearChecks();
  comparison.value = [];
  rawMembers.value = [];
  workspaceAbort?.abort();
  workspaceAbort = null;
  workspaceReqSeq++;
  activeSenderId.value = "";
  workspace.value = null;
  workspaceError.value = "";
  await loadRoster();
  await checkRunningTask();
});

watch(
  () => store.pendingOpenProfile,
  async (val) => {
    if (val) await applyPendingOpen();
  }
);

onMounted(async () => {
  if (!store.dashboard) {
    await loadDashboard();
  }
  const pending = store.pendingOpenProfile;
  if (pending?.groupId) {
    await applyPendingOpen();
    return;
  }
  if (!activeGroupId.value && groups.value.length) {
    activeGroupId.value = groups.value[0].group_id;
  }
});

onBeforeUnmount(() => {
  stopPolling();
  rosterAbort?.abort();
  workspaceAbort?.abort();
});

defineExpose({
  activeGroupId,
  activeSenderId,
  rawMembers,
  members,
  summary,
  filterMode,
  sortBy,
  keyword,
  batchMode,
  selectedIds,
  selectByNewThreshold,
  activeTask,
  taskSummary,
  minEffectiveMsgs,
  minChars,
  workspace,
  workspaceLoading,
  workspaceError,
  workspaceMatchesActive,
  noteDraft,
  userTagsDraft,
  saveUserAnnotations,
  togglePin,
  openPreflight,
  loadRoster,
  openMember,
});
</script>

<template>
  <section class="tab-panel active prof-page" :class="{ 'is-graph-mode': mode === 'graph' }">
    <header class="prof-topbar">
      <div class="prof-topbar-left">
        <h1
          class="prof-topbar-title"
          title="查看群友的发言轨迹、跨群经历与高频互动。原始消息过期后仍可查阅已保存的档案。"
        >
          👤 群友画像
        </h1>
        <nav class="prof-modes" aria-label="群友画像视图">
          <button
            v-for="[key, label] in modes"
            :key="key"
            type="button"
            :aria-pressed="mode === key"
            @click="mode = key"
          >
            {{ label }}<span v-if="key === 'compare' && comparison.length"> · {{ comparison.length }}</span>
          </button>
        </nav>
      </div>

      <div class="prof-topbar-right">
        <select
          v-if="mode !== 'cross'"
          v-model="activeGroupId"
          class="prof-group-select"
          aria-label="选择目标群聊"
          title="切换目标白名单群聊"
        >
          <option v-if="!groups.length" value="">请先在设置页添加白名单群聊</option>
          <option v-for="g in groups" :key="g.group_id" :value="g.group_id">
            {{ g.name }} ({{ g.group_id }})
          </option>
        </select>

        <button
          v-if="mode === 'member'"
          type="button"
          class="btn btn-ghost btn-sm"
          @click="listCollapsed = !listCollapsed"
        >
          {{ listCollapsed ? "📂 展开成员" : "◀ 收起成员" }}
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          @click="store.zenMode = !store.zenMode"
        >
          {{ store.zenMode ? "↩️ 退出宽屏" : "🖥️ 沉浸宽屏" }}
        </button>
      </div>
    </header>

    <div v-if="mode === 'member'" class="card prof-toolbar">
      <div class="prof-toolbar-group prof-threshold-inputs">
        <label class="small muted">活跃门槛：有效发言 ≥</label>
        <input v-model.number="minEffectiveMsgs" type="number" min="1" max="5000" aria-label="最低有效发言数" />
        <span class="small muted">条 或 总字数 ≥</span>
        <input v-model.number="minChars" type="number" min="1" max="200000" aria-label="最低总字数" />
        <span class="small muted">字</span>
      </div>

      <div class="prof-toolbar-actions">
        <button
          v-if="selectedIds.size >= 2 && selectedIds.size <= 4"
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="checkedProfiles.length !== selectedIds.size"
          title="选择 2 至 4 位已建档成员"
          @click="compareChecked"
        >
          对比已勾选
        </button>
        <div class="prof-topn-wrap">
          <span class="small muted">活跃 Top</span>
          <input v-model.number="topNCount" type="number" min="1" max="50" aria-label="Top N 数量" />
          <button type="button" class="btn btn-secondary btn-sm" @click="triggerTopN">
            ⚡ 一键分析 Top {{ topNCount }}
          </button>
        </div>

        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="selectedIds.size === 0"
          @click="triggerBatchSelected"
        >
          ☑️ 批量分析已勾选 ({{ selectedIds.size }})
        </button>
      </div>
    </div>

    <!-- 运行中后台任务进度条（支持并发活跃成员与汇总进度展示） -->
    <div v-if="activeTask" class="syn-task-banner prof-task-compact" role="status" aria-live="polite">
      <div class="prof-task-inline">
        <strong>{{ taskSummary.headline }}</strong>
        <span class="small muted prof-task-msg" :title="taskSummary.detail">{{ taskSummary.detail }}</span>
        <div class="syn-task-bar prof-task-bar">
          <div class="syn-task-fill" :style="{ width: Math.max(8, taskPercent) + '%' }" />
        </div>
      </div>
      <button type="button" class="btn btn-danger btn-sm" @click="cancelActiveTask">
        ⏹️ 停止
      </button>
    </div>

    <div v-if="!groups.length" class="card empty-state">
      <div class="empty-icon">👤</div>
      <h3>暂无白名单群聊</h3>
      <p class="muted small">请先在「系统与白名单设置」添加白名单群聊并采集或导入聊天记录。</p>
    </div>

    <ProfileCrossGroupPanel v-else-if="mode === 'cross'" :sender-id="crossSenderId" />
    <ProfileComparePanel v-else-if="mode === 'compare'" v-model:ids="comparison" :group-id="activeGroupId"
      @open="showMember" />
    <ProfileRelationGraph v-else-if="mode === 'graph' && activeGroupId" :key="activeGroupId"
      :group-id="activeGroupId" :comparison="comparison" @open="showMember" @compare="addComparison" />
    <div v-else class="prof-layout" :class="{ 'is-list-collapsed': listCollapsed }">
      <ProfileMemberSidebar
        v-if="!listCollapsed"
        v-model:filter-mode="filterMode"
        v-model:sort-by="sortBy"
        v-model:keyword="keyword"
        v-model:batch-mode="batchMode"
        :loading="rosterLoading"
        :items="members"
        :summary="summary"
        :active-sender-id="activeSenderId"
        :selected-ids="selectedIds"
        @select="openMember"
        @toggle-check="toggleCheck"
        @select-all-qualified="selectAllQualified"
        @select-by-new-threshold="selectByNewThreshold"
        @clear-checks="clearChecks"
        @batch-generate="triggerBatchSelected"
      />

      <!-- 右侧详情工作区 -->
      <main class="prof-main">
        <div v-if="!activeSenderId" class="card empty-state" style="padding: 56px 20px">
          <div class="empty-icon">👤</div>
          <h3>点击左侧任意群友，立即 0 Token 查看行为统计</h3>
          <p class="muted small">支持单人分析、勾选批量分析、一键分析本群活跃 Top N，以及无视门槛强制分析任意成员。</p>
        </div>

        <div v-else-if="!workspaceMatchesActive && workspaceError" class="card prof-switch-state">
          <div class="prof-header-left">
            <ChatAvatar
              class="prof-hero-avatar"
              :identifier="activeSenderId"
              :name="activeMemberMeta?.display_name || activeSenderId"
            />
            <div style="min-width: 0">
              <div class="kb-line">
                <h2 class="prof-hero-name">{{ activeMemberMeta?.display_name || activeSenderId }}</h2>
                <span class="pill pill-muted pill-compact">{{ activeSenderId }}</span>
              </div>
              <p class="small prof-switch-error">读取档案失败：{{ workspaceError }}</p>
            </div>
          </div>
          <button type="button" class="btn btn-primary btn-sm" @click="openMember(activeSenderId)">
            🔄 重试加载
          </button>
        </div>

        <div v-else-if="!workspaceMatchesActive" class="card prof-switch-state" role="status" aria-live="polite">
          <div class="prof-header-left">
            <ChatAvatar
              class="prof-hero-avatar"
              :identifier="activeSenderId"
              :name="activeMemberMeta?.display_name || activeSenderId"
            />
            <div style="min-width: 0">
              <div class="kb-line">
                <h2 class="prof-hero-name">{{ activeMemberMeta?.display_name || activeSenderId }}</h2>
                <span class="pill pill-muted pill-compact">{{ activeSenderId }}</span>
                <span class="pill pill-info pill-compact">切换中...</span>
              </div>
              <div class="small muted" style="margin-top: 4px">
                正在加载「{{ activeMemberMeta?.display_name || activeSenderId }}」的行为统计与群友档案...
              </div>
            </div>
          </div>
        </div>

        <template v-else-if="workspace">
          <!-- 成员头部操作卡片 -->
          <header class="card prof-member-header">
            <div class="prof-header-left">
              <ChatAvatar
                class="prof-hero-avatar"
                :identifier="workspace.sender_id"
                :name="workspace.display_name"
              />
              <div style="min-width: 0">
                <div class="kb-line">
                  <h2 class="prof-hero-name">
                    <span v-if="activeProfile?.pinned">📌 </span>{{ workspace.display_name }}
                  </h2>
                  <span class="pill pill-muted pill-compact">{{ workspace.sender_id }}</span>
                  <span v-if="activeProfile" class="pill pill-safe pill-compact">
                    已建档 · v{{ activeProfile.version }}
                  </span>
                  <span v-else-if="activeMemberMeta?.qualified" class="pill pill-info pill-compact">
                    已达分析门槛
                  </span>
                  <span v-else class="pill pill-warn pill-compact">
                    语料低于默认门槛
                  </span>
                </div>
                <div class="small muted" style="margin-top: 4px">
                  群聊：{{ workspace.group_name }}
                  <template v-if="activeProfile">
                    · 已累计分析 <strong>{{ activeProfile.analyzed_msg_count }}</strong> 条有效发言
                    · 模型 <code>{{ activeProfile.model }}</code>
                    · 更新于 {{ formatTime(activeProfile.updated_at, store.activeTimeZone) }}
                  </template>
                </div>
              </div>
            </div>

            <div class="prof-header-actions">
              <template v-if="!activeProfile">
                <button
                  type="button"
                  class="btn btn-primary btn-sm"
                  @click="triggerSingleGenerate('incremental', false)"
                >
                  ✨ 生成群友画像
                </button>
                <button
                  v-if="!activeMemberMeta?.qualified"
                  type="button"
                  class="btn btn-secondary btn-sm"
                  title="即使发言极少也可强制触发，证据不足字段将由模型如实标注「暂无依据」"
                  @click="triggerSingleGenerate('incremental', true)"
                >
                  ⚡ 无视门槛强制分析
                </button>
              </template>

              <template v-else>
                <button
                  type="button"
                  class="btn btn-primary btn-sm"
                  @click="triggerSingleGenerate('incremental', false)"
                >
                  🔄 增量更新<template v-if="(activeStats?.new_effective_since_profile || 0) > 0"> (+{{ activeStats.new_effective_since_profile }})</template>
                </button>
                <button
                  type="button"
                  class="btn btn-secondary btn-sm"
                  @click="triggerSingleGenerate('full', !activeMemberMeta?.qualified)"
                >
                  ♻️ 全量重算
                </button>
                <button type="button" class="btn btn-ghost btn-sm" @click="togglePin">
                  {{ activeProfile.pinned ? "取消置顶" : "📌 置顶" }}
                </button>
                <button type="button" class="btn btn-ghost btn-sm" @click="copyBiography">
                  📋 复制
                </button>
                <a
                  class="btn btn-ghost btn-sm"
                  download
                  :href="`/api/profiles/${activeProfile.id}/download`"
                >
                  ⬇️ 导出 .md
                </a>
                <button type="button" class="btn btn-danger btn-sm" @click="removeCurrentProfile">
                  删除
                </button>
              </template>
            </div>
          </header>

          <!-- 1) 顶部：0 Token 客观行为面板 -->
          <ProfileBehaviorPanel
            v-if="activeStats"
            :stats="activeStats"
            @select-peer="openMember"
          />

          <!-- 未建档空态提示 -->
          <section v-if="!activeProfile" class="card prof-unprofiled-cta">
            <h3>尚未为「{{ workspace.display_name }}」生成 AI 深度画像</h3>
            <p class="muted small">
              上方行为面板完全 0 Token 实时生成。点击下方按钮将先进入 0 Token 预检，确认待分析消息数与预计分段后再调用大模型。
            </p>
            <div class="form-actions" style="justify-content: center">
              <button
                type="button"
                class="btn btn-primary"
                @click="triggerSingleGenerate('incremental', false)"
              >
                ✨ 预检并生成画像
              </button>
              <button
                type="button"
                class="btn btn-secondary"
                @click="triggerSingleGenerate('incremental', true)"
              >
                ⚡ 无视门槛强制分析
              </button>
            </div>
          </section>

          <template v-else>
            <!-- 2) 中部：结构化档案卡片 + 一句话速写 + 特征标签 -->
            <ProfileStructuredCard :profile="activeProfile" />

            <!-- 3) 下部：深度长文人物志（Markdown 杂志特写阅读区） -->
            <ProfileBiographyPanel
              v-model:font-large="fontLarge"
              :markdown="activeProfile.biography_md"
            />

            <!-- 4) 底部折叠区：证据链原话与信息变更记录 -->
            <section class="card prof-evidence-section">
              <button
                type="button"
                class="prof-collapse-trigger"
                :aria-expanded="evidenceOpen"
                @click="evidenceOpen = !evidenceOpen"
              >
                <span>
                  🔎 证据链原话 ({{ (activeProfile.evidences || []).length }}) 与 信息变更记录 ({{ (activeProfile.change_log || []).length }})
                </span>
                <span class="small muted">{{ evidenceOpen ? "▲ 收起" : "▼ 展开核查" }}</span>
              </button>

              <div v-if="evidenceOpen" class="prof-evidence-body">
                <div class="prof-sub-title">证据链原话</div>
                <div v-if="(activeProfile.evidences || []).length" class="prof-evidence-list">
                  <div
                    v-for="(ev, idx) in activeProfile.evidences"
                    :key="idx"
                    class="prof-evidence-item"
                  >
                    <div class="kb-line small">
                      <span class="conf-pill" :class="getConfidenceMeta(ev.confidence).cls">
                        {{ getConfidenceMeta(ev.confidence).dot }} {{ getConfidenceMeta(ev.confidence).label }}
                      </span>
                      <span v-if="ev.dimension" class="pill pill-muted pill-compact">{{ ev.dimension }}</span>
                      <span class="muted">{{ ev.date }} {{ ev.time }}</span>
                    </div>
                    <blockquote class="prof-quote">「{{ ev.quote }}」</blockquote>
                    <div v-if="ev.note" class="small muted">{{ ev.note }}</div>
                  </div>
                </div>
                <div v-else class="small muted" style="margin-bottom: 12px">暂无登记的原话证据</div>

                <div class="prof-sub-title" style="margin-top: 16px">信息变更与矛盾轨迹</div>
                <div v-if="(activeProfile.change_log || []).length" class="prof-change-list">
                  <div
                    v-for="(chg, idx) in activeProfile.change_log"
                    :key="idx"
                    class="prof-change-item"
                  >
                    <div class="small">
                      <strong>{{ chg.date || "历史" }} · {{ chg.dimension }}</strong>
                    </div>
                    <div class="prof-change-diff">
                      <span class="prof-change-old">{{ chg.previous || "（无）" }}</span>
                      <span>→</span>
                      <span class="prof-change-new">{{ chg.current || "（无）" }}</span>
                    </div>
                    <div v-if="chg.evidence" class="small muted">依据：{{ chg.evidence }}</div>
                  </div>
                </div>
                <div v-else class="small muted">暂无经历或说法变更记录</div>
              </div>
            </section>

            <!-- 5) 用户手动备注与自定义标签 -->
            <section class="card prof-user-note-section">
              <div class="prof-section-head">
                <div>
                  <h3>📝 我的手动备注与自定义标签</h3>
                  <span class="small muted">🔒 增量滚雪球更新与全量重算均永不覆盖手动备注与标签</span>
                </div>
                <button
                  type="button"
                  class="btn btn-primary btn-sm"
                  :disabled="savingNote"
                  @click="saveUserAnnotations"
                >
                  {{ savingNote ? "保存中..." : "💾 保存备注与标签" }}
                </button>
              </div>

              <div class="field" style="margin-bottom: 10px">
                <label>自定义标签（逗号分隔，如：核心大佬, 线下见过, 后端专家）</label>
                <input
                  v-model="userTagsDraft"
                  type="text"
                  placeholder="输入自定义标签，用逗号分隔..."
                />
              </div>

              <div class="field">
                <label>手动备注（私密补充信息、人脉备忘、核实记录）</label>
                <textarea
                  v-model="noteDraft"
                  rows="3"
                  placeholder="写下你对这位群友的手动补充备注..."
                />
              </div>
            </section>
          </template>
        </template>
      </main>
    </div>

    <!-- 0 Token 预检与确认生成弹窗 -->
    <ProfilePreflightModal
      v-if="preflightOpen"
      :group-id="activeGroupId"
      :sender-ids="preflightPayload.senderIds"
      :top-n="preflightPayload.topN"
      :initial-mode="preflightPayload.initialMode"
      :initial-force="preflightPayload.initialForce"
      :min-effective-msgs="minEffectiveMsgs"
      :min-chars="minChars"
      @close="preflightOpen = false"
      @started="onTaskStarted"
    />
  </section>
</template>
