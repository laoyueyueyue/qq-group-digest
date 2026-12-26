<script setup>
import { computed, inject, onMounted, reactive, ref } from "vue";
import { batchKey, eligible } from "@/core/ocrBatch";
import OcrBatchBanner from "@/components/OcrBatchBanner.vue";
import TaskBannerStack from "@/components/TaskBannerStack.vue";
import FeaturedHistoryModal from "@/components/FeaturedHistoryModal.vue";
import { apiJson } from "@/core/api";
import {
  getModeLabel,
  getStyleShortLabel,
  loadDashboard,
  openArchiveInTab,
  openMediaBackfillModal,
  openMemberPicker,
  openMessagesPreviewModal,
  showToast,
  startPullTask,
  startSummaryWithGuard,
  store,
  switchTab,
} from "@/core/store";
import { formatRelativeTime, formatShortTime, getDateOffsetStr } from "@/core/time";

const groupSortMode = ref("custom");
const draggedGroupId = ref(null);
const dragOverGroupId = ref(null);
const history = ref(null);

// 每个群独立维护所选总结范围与自定义起止日期
const groupRangeState = reactive({});

function ensureRangeState(gid) {
  if (!groupRangeState[gid]) {
    groupRangeState[gid] = {
      mode: "incremental",
      startDate: getDateOffsetStr(-2, store.activeTimeZone),
      endDate: getDateOffsetStr(0, store.activeTimeZone),
    };
  }
  return groupRangeState[gid];
}

const dash = computed(() => store.dashboard);
const onebot = computed(() => dash.value?.onebot || null);
const backup = computed(() => dash.value?.backup || null);
const tokens = computed(() => dash.value?.tokens || { today_tokens: 0, week_tokens: 0, week_calls: 0, today_by_model: [] });
const retentionDays = computed(() => dash.value?.retention_days || store.meta.retention_days || 15);
const recentArchives = computed(() => dash.value?.recent_archives || []);

const sortedGroups = computed(() => {
  const list = [...(dash.value?.groups || [])];
  if (groupSortMode.value === "pending") {
    list.sort((a, b) => b.pending_messages - a.pending_messages || b.today_messages - a.today_messages);
  } else if (groupSortMode.value === "active") {
    list.sort((a, b) => b.last_message_ts - a.last_message_ts || b.today_messages - a.today_messages);
  }
  for (const g of list) ensureRangeState(g.group_id);
  return list;
});

function fmtTok(n) {
  const v = Number(n || 0);
  return v >= 10000 ? `${(v / 1000).toFixed(1)}k` : v.toLocaleString();
}

function metricTitleOf(g) {
  const allowed = g.allowed_senders?.length || 0;
  const blocked = g.blocked_senders?.length || 0;
  if (!allowed && !blocked) return "成员筛选 · 设置白名单或黑名单";
  const diff = Math.max(0, (g.total_messages_unfiltered || 0) - (g.total_messages_7d || 0));
  const names = (g.allowed_sender_names || []).map((name, i) =>
    name === g.allowed_senders?.[i] ? name : `${name} (${g.allowed_senders[i]})`
  );
  const wl = names.length ? `白名单 ${allowed} 人（${names.join("、")}）` : `白名单 ${allowed} 人`;
  return `${wl} · 黑名单 ${blocked} 人 · 共过滤 ${diff} 条消息`;
}

async function onStartSummary(groupId) {
  const st = ensureRangeState(groupId);
  await startSummaryWithGuard(groupId, st.mode, st.startDate, st.endDate);
}

function onPullGroup(groupId) {
  startPullTask("/api/onebot/pull-history", {
    group_id: groupId,
    stop_on_overlap: true,
    async_mode: true,
  });
}

function onPullAll() {
  startPullTask("/api/onebot/pull-all", {});
}

const batch = inject(batchKey, null);

function onBackfillAllMedia() {
  openMediaBackfillModal({ groupId: "all" });
}

function onBackfillGroupMedia(g) {
  openMediaBackfillModal({ groupId: g.group_id, groupName: g.name });
}

async function onCleanupNow() {
  try {
    const res = await apiJson("/api/maintenance/cleanup", "POST", {});
    showToast(`清理完成：删除超过 ${res.retention_days} 天的原始消息 ${res.deleted_messages} 条`, "success");
    await loadDashboard();
  } catch (err) {
    showToast(`清理失败: ${err.message}`, "error");
  }
}

async function onBackupMarkDone() {
  try {
    const alsoClean = confirm(
      `是否顺手清理超过保留期的旧原始聊天记录以释放本地空间？\n（点击「确定」= 标记已备份并清理过期记录；点击「取消」= 仅标记已备份并重置 ${backup.value?.reminder_days || 15} 天倒计时）`
    );
    const res = await apiJson("/api/backup/mark-done", "POST", { cleanup_after: alsoClean });
    const extra = alsoClean ? `，同时清理了 ${res.deleted_messages} 条过期消息` : "";
    showToast(`已记录上传网盘，${res.backup.reminder_days} 天后再提醒你${extra}！`, "success");
    await loadDashboard();
  } catch (err) {
    showToast(`更新备份状态失败: ${err.message}`, "error");
  }
}

async function onBackupSnooze() {
  try {
    await apiJson("/api/backup/snooze", "POST", {});
    showToast("好的，明天再提醒你打包上传网盘", "info");
    await loadDashboard();
  } catch (err) {
    showToast(`操作失败: ${err.message}`, "error");
  }
}

function openFeatured(g) {
  const first = g.featured_members?.[0];
  if (first) history.value = { group: g, sender: first.identifier };
  else onOpenMemberPicker(g, true);
}

function onOpenMemberPicker(g, featured = false) {
  openMemberPicker({
    mode: "dashboard",
    featured,
    groupId: g.group_id,
    groupName: g.name,
    initialSelected: (featured ? g.featured_senders : g.allowed_senders) || [],
    initialBlocked: g.blocked_senders || [],
    blockTab: !featured && (!g.allowed_senders?.length || !!g.blocked_senders?.length),
  });
}

// 拖拽排序（仅自定义排序模式启用）
function onDragStart(e, gid) {
  if (groupSortMode.value !== "custom") return;
  if (e.target?.closest?.("button, select, input, a")) {
    e.preventDefault();
    return;
  }
  draggedGroupId.value = gid;
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", gid);
}

function onDragOver(e, gid) {
  if (!draggedGroupId.value || draggedGroupId.value === gid) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  dragOverGroupId.value = gid;
}

function onDragLeave(gid) {
  if (dragOverGroupId.value === gid) dragOverGroupId.value = null;
}

async function onDrop(e, targetId) {
  e.preventDefault();
  dragOverGroupId.value = null;
  const fromId = draggedGroupId.value;
  if (!fromId || !targetId || fromId === targetId || !store.dashboard) return;

  const list = [...(store.dashboard.groups || [])];
  const fromIdx = list.findIndex((g) => g.group_id === fromId);
  const toIdx = list.findIndex((g) => g.group_id === targetId);
  if (fromIdx < 0 || toIdx < 0) return;

  const [moved] = list.splice(fromIdx, 1);
  list.splice(toIdx, 0, moved);
  store.dashboard.groups = list;

  try {
    await apiJson("/api/groups/reorder", "PUT", { group_ids: list.map((g) => g.group_id) });
    showToast("已保存新的群聊顺序", "success");
  } catch (err) {
    showToast(`保存排序失败: ${err.message}`, "error");
    await loadDashboard();
  }
}

function onDragEnd() {
  draggedGroupId.value = null;
  dragOverGroupId.value = null;
}

onMounted(() => {
  loadDashboard();
});
</script>

<template>
  <section class="tab-panel active">
    <div class="page-header">
      <div>
        <h1>控制台与一键总结</h1>
        <p class="muted">采集阶段 0 Token 消耗，按需触发 DeepSeek 分段总结并永久存档为 Markdown。</p>
      </div>
      <div class="header-actions">
        <button
          v-if="onebot?.connected"
          type="button"
          class="btn btn-secondary"
          title="对全部监听群分页补抓关机离线期间漏掉的消息"
          @click="onPullAll"
        >
          📥 补抓全部离线
        </button>
        <button
          v-if="onebot?.connected"
          type="button"
          class="btn btn-secondary"
          title="0 Token 只读补拉近期老消息缺失的图片与语音，或重试下载失败项"
          @click="onBackfillAllMedia"
        >
          🖼️ 补拉缺失图片/语音
        </button>
        <button type="button" class="btn btn-secondary" @click="batch.open()">🔎 历史图片识字</button>
        <a href="/api/backup/export?include_raw=true" class="btn btn-secondary" download>
          📦 打包备份 (.zip)
        </a>
        <button type="button" class="btn btn-ghost" @click="onCleanupNow">🧹 清理过期记录</button>
        <button type="button" class="btn btn-ghost" @click="loadDashboard">🔄 刷新</button>
      </div>
    </div>

    <!-- 网盘备份提醒横幅 -->
    <div v-if="backup?.due" class="backup-banner">
      <div class="backup-banner-info">
        <div class="backup-banner-title">
          📦 已满 {{ backup.reminder_days }} 天，建议打包上传网盘备份！
        </div>
        <div class="muted small">
          距上次备份已过 {{ backup.days_since }} 天 · 当前本地有 {{ backup.archive_count }} 份总结归档 +
          {{ backup.raw_message_count }} 条原始消息（共占 {{ backup.storage_mb }} MB），点击打包即可直接上传网盘保存。
        </div>
      </div>
      <div class="backup-banner-actions">
        <a href="/api/backup/export?include_raw=true" class="btn btn-primary btn-sm" download>
          📦 一键打包下载 (.zip)
        </a>
        <button type="button" class="btn btn-secondary btn-sm" @click="onBackupMarkDone">
          ✅ 已上传网盘（重置倒计时）
        </button>
        <button type="button" class="btn btn-ghost btn-sm" @click="onBackupSnooze">⏰ 明天提醒</button>
      </div>
    </div>

    <!-- 顶部 4 张核心统计卡 -->
    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">QQ / OneBot 状态</div>
          <span class="stat-icon stat-icon-green">📡</span>
        </div>
        <div class="stat-value" :style="{ color: onebot?.connected ? '#059669' : '#64748b' }">
          {{ onebot?.connected ? "已连接" : "未连接" }}
        </div>
        <div class="stat-sub">
          <template v-if="onebot?.connected">
            模式: {{ onebot.mode }} | 账号: {{ onebot.bot_self_id || "在线" }} | 已收
            {{ onebot.received_group_events }} 条
          </template>
          <template v-else>
            当前模式: {{ onebot?.configured_mode || "reverse_ws" }}（可直接手动导入或配置 NapCatQQ）
          </template>
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">白名单群聊</div>
          <span class="stat-icon stat-icon-blue">💬</span>
        </div>
        <div class="stat-value">{{ dash?.groups?.length ?? 0 }}</div>
        <div class="stat-sub">
          <template v-if="backup">
            本地占 {{ backup.storage_mb }}MB · 留 {{ retentionDays }} 天 ·
            {{
              backup.enabled
                ? backup.due
                  ? "📦 已到期请备份网盘"
                  : `网盘备份倒计时 ${backup.days_remaining} 天`
                : "网盘提醒已关闭"
            }}
          </template>
          <template v-else>原始消息保留 {{ retentionDays }} 天自动清理</template>
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">今日 Token 消耗</div>
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            style="padding: 2px 8px; font-size: 11.5px;"
            title="查看每日趋势、模型性能与失败诊断"
            @click="switchTab('monitor')"
          >
            📈 监控详情
          </button>
        </div>
        <div class="stat-value">{{ (tokens.today_tokens || 0).toLocaleString() }}</div>
        <div class="stat-sub">
          近 7 天累计: {{ (tokens.week_tokens || 0).toLocaleString() }} ({{ tokens.week_calls || 0 }} 次)
          <template v-if="(tokens.week_errors || 0) > 0">
            · <span style="color: #dc2626; font-weight: 600;">{{ tokens.week_errors }} 次失败</span>
          </template>
        </div>
        <div v-if="(tokens.today_by_model || []).length" class="stat-sub-models">
          <span
            v-for="m in tokens.today_by_model.slice(0, 4)"
            :key="m.model"
            class="model-usage-pill"
            :title="`今日调用 ${m.calls} 次，共 ${m.tokens.toLocaleString()} Token`"
          >
            {{ m.model }}: {{ fmtTok(m.tokens) }}
          </span>
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-card-top">
          <div class="stat-label">当前总结模型</div>
          <span class="stat-icon stat-icon-violet">🤖</span>
        </div>
        <div class="model-dual-box">
          <div class="model-dual-row">
            <span class="model-role-tag tag-main">终稿</span>
            <span class="model-dual-name">{{ dash?.llm_model || "-" }}</span>
          </div>
          <div class="model-dual-row">
            <span class="model-role-tag tag-map">Map</span>
            <span
              v-if="dash?.llm_map_model"
              class="model-dual-sub"
              :title="`长群聊分段提炼模型：${dash.llm_map_model}`"
            >
              {{ dash.llm_map_model }}
            </span>
            <span v-else class="model-dual-sub">
              <span class="model-dual-link" @click="switchTab('settings')">
                未设 · 点此配双模型省 80% 额度
              </span>
            </span>
          </div>
        </div>
        <div class="stat-sub" style="margin-top: 4px;">{{ dash?.llm_base_url || "-" }}</div>
      </div>
    </div>

    <!-- 统一多任务进度条栈（总结与补抓并存互不覆盖） -->
    <TaskBannerStack />
    <OcrBatchBanner v-if="batch" />

    <!-- 白名单群列表 -->
    <div class="section-head">
      <div class="section-head-left">
        <h2>白名单群聊</h2>
        <span class="muted small">
          {{ groupSortMode === "custom" ? "可按住卡片拖动自定义排序" : "切换回「自定义」可拖动排序" }}
        </span>
      </div>
      <div class="section-head-right">
        <div class="sort-segmented" role="tablist">
          <button
            type="button"
            class="sort-seg-btn"
            :class="{ active: groupSortMode === 'custom' }"
            @click="groupSortMode = 'custom'"
          >
            ☰ 自定义
          </button>
          <button
            type="button"
            class="sort-seg-btn"
            :class="{ active: groupSortMode === 'pending' }"
            @click="groupSortMode = 'pending'"
          >
            🔥 待总结
          </button>
          <button
            type="button"
            class="sort-seg-btn"
            :class="{ active: groupSortMode === 'active' }"
            @click="groupSortMode = 'active'"
          >
            🕒 最近活跃
          </button>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" @click="switchTab('settings')">
          + 管理白名单群
        </button>
      </div>
    </div>

    <div class="group-grid">
      <div
        v-if="!sortedGroups.length"
        class="card"
        style="grid-column: 1 / -1; text-align: center; padding: 38px;"
      >
        <div style="font-size: 36px; margin-bottom: 8px;">📭</div>
        <div style="font-weight: 600; margin-bottom: 6px;">还没有配置白名单群聊</div>
        <div class="muted small" style="margin-bottom: 14px;">
          请前往「系统与白名单设置」添加你的 QQ 群号，或在「零风控手动导入」中导入聊天记录。
        </div>
        <button type="button" class="btn btn-primary btn-sm" @click="switchTab('settings')">
          去添加白名单群
        </button>
      </div>

      <div
        v-for="g in sortedGroups"
        :key="g.group_id"
        class="group-card"
        :class="{
          'card-paused': !g.enabled,
          'card-whitelist': g.enabled && (g.allowed_senders || []).length > 0,
          'is-dragging': draggedGroupId === g.group_id,
          'drag-over': dragOverGroupId === g.group_id,
        }"
        :draggable="groupSortMode === 'custom'"
        @dragstart="onDragStart($event, g.group_id)"
        @dragover="onDragOver($event, g.group_id)"
        @dragleave="onDragLeave(g.group_id)"
        @drop="onDrop($event, g.group_id)"
        @dragend="onDragEnd"
      >
        <div class="group-card-head">
          <div class="group-title-wrap">
            <span
              v-if="groupSortMode === 'custom'"
              class="drag-handle"
              title="按住拖动调整群顺序"
            >
              ⋮⋮
            </span>
            <div style="min-width: 0;">
              <div class="group-name">{{ g.name }}</div>
              <div class="group-id">
                群号 <code>{{ g.group_id }}</code> · 最近活跃
                {{ formatRelativeTime(g.last_message_ts, store.activeTimeZone) }}
              </div>
            </div>
          </div>
          <div class="group-head-badges">
            <span
              v-if="getStyleShortLabel(g.summary_style, (g.allowed_senders || []).length > 0)"
              class="pill pill-compact"
              :class="(g.allowed_senders || []).length > 0 ? 'pill-violet' : 'pill-info'"
            >
              🎨 {{ getStyleShortLabel(g.summary_style, (g.allowed_senders || []).length > 0) }}
            </span>
            <span class="pill pill-compact" :class="g.enabled ? 'pill-safe' : 'pill-muted'">
              {{ g.enabled ? "● 监听中" : "○ 已暂停" }}
            </span>
          </div>
        </div>

        <div class="group-metrics" :title="metricTitleOf(g)">
          <div>
            <div
              class="metric-num"
              :class="g.pending_messages > 0 ? 'metric-num-highlight' : 'metric-num-muted'"
            >
              {{ (g.pending_messages || 0).toLocaleString() }}
            </div>
            <div class="metric-lbl">待总结消息</div>
          </div>
          <div>
            <div class="metric-num">{{ (g.today_messages || 0).toLocaleString() }}</div>
            <div class="metric-lbl">今日消息</div>
          </div>
          <div>
            <div class="metric-num">{{ (g.total_messages_7d || 0).toLocaleString() }}</div>
            <div class="metric-lbl">
              {{ (g.allowed_senders || []).length ? "白名单库存" : `${retentionDays}天库存` }} /
              {{ g.archive_count }}存档
            </div>
          </div>
        </div>

        <div class="group-actions-primary">
          <select v-model="groupRangeState[g.group_id].mode">
            <option value="incremental">增量（含补抓消息）</option>
            <option value="today">今天全天</option>
            <option value="yesterday">昨天全天</option>
            <option value="this_week">本周汇总（周一至今）</option>
            <option value="last_week">上周周报（上周一~周日）</option>
            <option value="custom">自定义日期范围...</option>
          </select>
          <button type="button" class="btn btn-primary btn-sm" @click="onStartSummary(g.group_id)">
            ⚡ 生成总结
          </button>
          <button
            v-if="g.latest_summary_id"
            type="button"
            class="btn btn-secondary btn-sm"
            :title="`直达该群最新日报 (${g.latest_summary_date})`"
            @click="openArchiveInTab(g.latest_summary_id)"
          >
            📄 最新日报
          </button>
          <button
            v-else
            type="button"
            class="btn btn-ghost btn-sm"
            disabled
            title="该群还没有生成过总结归档"
          >
            📄 暂无日报
          </button>
        </div>

        <div v-if="groupRangeState[g.group_id].mode === 'custom'" class="group-custom-date-row">
          <span>📅 日期：</span>
          <input v-model="groupRangeState[g.group_id].startDate" type="date" />
          <span>至</span>
          <input v-model="groupRangeState[g.group_id].endDate" type="date" />
        </div>

        <div class="group-actions-tools">
          <div class="group-tool-btns">
            <button
              type="button"
              class="tool-link-btn"
              @click="openMessagesPreviewModal(g.group_id, g.name)"
            >
              👀 原消息
            </button>
            <button
              type="button"
              class="tool-link-btn"
              :class="{ 'tool-wl-active': g.allowed_senders?.length || g.blocked_senders?.length }"
              :title="metricTitleOf(g)"
              @click="onOpenMemberPicker(g)"
            >
              👤 成员筛选<span v-if="g.blocked_senders?.length" class="blocked-count">屏蔽 {{ g.blocked_senders.length }}</span>
            </button>
            <button
              type="button"
              class="tool-link-btn"
              :class="{ 'tool-featured-active': g.featured_senders?.length }"
              title="查看历史发言、生成深度报告或管理精选群友"
              @click="openFeatured(g)"
            >
              ⭐ 精选群友{{ g.featured_senders?.length ? ` (${g.featured_senders.length})` : "" }}
            </button>
            <button
              v-if="onebot?.connected && /^\d+$/.test(g.group_id)"
              type="button"
              class="tool-link-btn"
              @click="onPullGroup(g.group_id)"
            >
              📥 补抓离线
            </button>
            <button
              v-if="onebot?.connected && /^\d+$/.test(g.group_id) && (g.save_images !== false || g.save_audio !== false)"
              type="button"
              class="tool-link-btn"
              title="补拉该群近期老消息缺失的图片/语音，或重试此前失败项"
              @click="onBackfillGroupMedia(g)"
            >
              🖼️ 补拉缺失图片/语音
            </button>
            <button v-if="eligible(g)" type="button" class="tool-link-btn" @click="batch.open(g.group_id)">
              🔎 历史图片识字
            </button>
          </div>
          <span class="group-last-sum" title="上次总结时间">
            上次总结 {{ formatShortTime(g.latest_summary_created_at, store.activeTimeZone) }}
          </span>
        </div>
      </div>
    </div>

    <FeaturedHistoryModal v-if="history" v-bind="history" @close="history = null" />

    <!-- 最近生成日报速览 -->
    <div v-if="recentArchives.length" class="recent-archives-section">
      <div class="section-head">
        <h2>🕒 最近生成日报</h2>
        <button type="button" class="btn btn-ghost btn-sm" @click="switchTab('archives')">
          查看全部归档 →
        </button>
      </div>
      <div class="recent-archives-grid">
        <div
          v-for="item in recentArchives"
          :key="item.id"
          class="recent-arc-card"
          title="点击阅读完整精读日报"
          @click="openArchiveInTab(item.id)"
        >
          <div class="recent-arc-top">
            <div class="recent-arc-group">{{ item.group_name }}</div>
            <span
              class="mode-badge"
              :class="{
                'mode-today': item.range_mode === 'today',
                'mode-incremental': (item.range_mode || 'incremental') === 'incremental',
              }"
            >
              {{ getModeLabel(item.range_mode || "incremental") }}
            </span>
          </div>
          <div class="recent-arc-date">📅 {{ item.summary_date }}</div>
          <div class="recent-arc-meta">
            {{ item.message_count }} 条消息 · {{ (item.total_tokens || 0).toLocaleString() }} Token ·
            {{ formatShortTime(item.created_at, store.activeTimeZone) }}
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
