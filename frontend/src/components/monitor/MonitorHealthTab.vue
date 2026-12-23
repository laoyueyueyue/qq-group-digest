<script setup>
import { computed, onMounted, ref, watch } from "vue";
import { api, apiJson } from "@/core/api";
import { formatBytes } from "@/core/monitor";
import { openMediaBackfillModal, showToast, store, switchTab } from "@/core/store";
import { formatShortTime } from "@/core/time";

const props = defineProps({
  refreshToken: { type: Number, default: 0 },
});

const emit = defineEmits(["jump-logs", "overview-dirty", "health-change", "api-error", "api-ok"]);

const loadingHealth = ref(false);
const probingLlm = ref(false);
const repairingArchives = ref(false);
const healthData = ref(null);

const loadingCache = ref(false);
const cleaningCache = ref(false);
const cacheData = ref(null);

const storageSegments = computed(() => {
  const st = healthData.value?.storage;
  if (!st || !st.total_bytes) {
    return { db: 0, arch: 0, media: 0, cache: 0, avatar: 0 };
  }
  const t = st.total_bytes;
  return {
    db: Math.max(st.db_bytes > 0 ? 2 : 0, (st.db_bytes / t) * 100),
    arch: Math.max(st.archive_bytes > 0 ? 2 : 0, (st.archive_bytes / t) * 100),
    media: Math.max((st.media_bytes || 0) > 0 ? 2 : 0, ((st.media_bytes || 0) / t) * 100),
    cache: Math.max(st.cache_bytes > 0 ? 2 : 0, (st.cache_bytes / t) * 100),
    avatar: Math.max(st.avatar_bytes > 0 ? 2 : 0, (st.avatar_bytes / t) * 100),
  };
});

async function loadHealth(probeLlm = false) {
  loadingHealth.value = true;
  probingLlm.value = probeLlm;
  try {
    healthData.value = await api(`/api/monitor/health?probe_llm=${probeLlm ? "true" : "false"}`);
    emit("api-ok");
    emit("health-change", healthData.value);
    if (probeLlm) {
      const ok = healthData.value?.probe_llm?.ok;
      showToast(
        ok
          ? `模型网关探测成功（${healthData.value.probe_llm.latency_ms} ms）`
          : "模型网关探测失败，请查看体检详情",
        ok ? "success" : "error"
      );
    }
  } catch (err) {
    emit("api-error", { prefix: "执行健康体检失败", err });
  } finally {
    loadingHealth.value = false;
    probingLlm.value = false;
  }
}

async function loadCache() {
  loadingCache.value = true;
  try {
    cacheData.value = await api("/api/monitor/cache?limit=120");
    emit("api-ok");
  } catch (err) {
    emit("api-error", { prefix: "读取分段缓存失败", err });
  } finally {
    loadingCache.value = false;
  }
}

async function onRepairArchives() {
  repairingArchives.value = true;
  try {
    const res = await apiJson("/api/monitor/health/repair", "POST", {});
    showToast(
      `归档无损修复完成：修复 ${res.repaired_count} 处，剩余异常 ${res.remaining_count} 处`,
      res.ok ? "success" : "info"
    );
    await loadHealth(false);
  } catch (err) {
    showToast(`修复归档失败: ${err.message}`, "error");
  } finally {
    repairingArchives.value = false;
  }
}

async function onCleanupCache(mode) {
  if (mode === "all") {
    const ok = confirm(
      "确定要清空全部 Map-Reduce 分段缓存吗？\n清理后仅释放临时磁盘空间，不会影响已归档的日报与知识整合；未完成的长任务重跑时将重新提炼。"
    );
    if (!ok) return;
  }
  cleaningCache.value = true;
  try {
    const res = await apiJson("/api/monitor/cache/cleanup", "POST", { mode, days: 3 });
    cacheData.value = res.cache;
    showToast(
      mode === "all"
        ? `已清空全部分段缓存（共删除 ${res.removed} 个文件）`
        : `已清理 3 天前过期缓存 ${res.removed} 个文件`,
      "success"
    );
    emit("overview-dirty");
    await loadHealth(false);
  } catch (err) {
    showToast(`清理缓存失败: ${err.message}`, "error");
  } finally {
    cleaningCache.value = false;
  }
}

async function onDeleteCacheEntry(key) {
  try {
    await api(`/api/monitor/cache/${encodeURIComponent(key)}`, { method: "DELETE" });
    showToast("已删除该条分段缓存", "success");
    emit("overview-dirty");
    await loadCache();
  } catch (err) {
    showToast(`删除缓存失败: ${err.message}`, "error");
  }
}

function handleHealthAction(action) {
  if (action === "repair_archives") {
    onRepairArchives();
  } else if (action === "view_errors") {
    emit("jump-logs", { status: "error" });
  } else if (action === "open_settings") {
    switchTab("settings");
  } else if (action === "cleanup_cache") {
    onCleanupCache("expired");
  } else if (action === "backfill_media") {
    openMediaBackfillModal({
      groupId: "all",
      onDone: () => loadHealth(false),
    });
  }
}

watch(
  () => props.refreshToken,
  () => {
    Promise.all([loadHealth(false), loadCache()]);
  }
);

onMounted(() => {
  Promise.all([loadHealth(false), loadCache()]);
});
</script>

<template>
  <!-- 一键系统健康体检 -->
  <div class="card">
    <div class="trend-card-header">
      <h3 style="margin: 0;">🩺 一键系统健康体检</h3>
      <div style="display: flex; gap: 8px; flex-wrap: wrap;">
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="loadingHealth"
          @click="loadHealth(false)"
        >
          ⚡ 本地快速体检
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="loadingHealth"
          @click="loadHealth(true)"
        >
          🌐 {{ probingLlm ? "探测网关中..." : "含模型网关实时探测" }}
        </button>
        <button
          v-if="(healthData?.archive_issue_count || 0) > 0"
          type="button"
          class="btn btn-danger btn-sm"
          :disabled="repairingArchives"
          @click="onRepairArchives"
        >
          🛠️ {{ repairingArchives ? "修复中..." : `一键无损修复 ${healthData.archive_issue_count} 处归档` }}
        </button>
      </div>
    </div>

    <div v-if="healthData" :class="['health-banner', healthData.overall]">
      <div>
        <strong style="font-size: 14.5px;">
          {{
            healthData.overall === "healthy"
              ? "✅ 系统整体健康，数据与归档均状态正常"
              : healthData.overall === "warn"
                ? "⚠️ 系统可用，存在若干建议优化或可修复项"
                : "❌ 发现需要处理的异常项，请查看下方明细"
          }}
        </strong>
        <div class="small muted">
          Schema v{{ healthData.schema_version }} · 体检时间：{{
            formatShortTime(healthData.checked_at, store.activeTimeZone)
          }}
        </div>
      </div>
      <span class="pill pill-info">本地数据总占用 {{ healthData.storage?.total_mb ?? 0 }} MB</span>
    </div>

    <div v-if="healthData?.checks?.length" class="health-checks-grid">
      <div
        v-for="chk in healthData.checks"
        :key="chk.key"
        class="health-check-card"
        :class="`status-${chk.status}`"
      >
        <div class="health-check-top">
          <span class="health-check-title">{{ chk.title }}</span>
          <span
            class="status-tag"
            :class="
              chk.status === 'error'
                ? 'status-error'
                : chk.status === 'warn'
                  ? 'pill-warn'
                  : chk.status === 'info'
                    ? 'pill-info'
                    : 'status-ok'
            "
          >
            {{
              chk.status === "error"
                ? "异常"
                : chk.status === "warn"
                  ? "需关注"
                  : chk.status === "info"
                    ? "提示"
                    : "正常"
            }}
          </span>
        </div>
        <div class="small"><b>{{ chk.summary }}</b></div>
        <div v-if="chk.key === 'media' && chk.metrics" class="media-health-badges">
          <span class="media-health-badge is-ready">已就绪 ready: {{ chk.metrics.ready_count ?? 0 }}</span>
          <span class="media-health-badge is-pending">待处理 pending: {{ chk.metrics.pending_count ?? 0 }}</span>
          <span class="media-health-badge is-failed">失败 failed: {{ chk.metrics.failed_count ?? 0 }}</span>
        </div>
        <div class="small muted">{{ chk.detail }}</div>
        <div v-if="chk.action" style="margin-top: 4px;">
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            @click="handleHealthAction(chk.action)"
          >
            {{
              chk.action === "repair_archives"
                ? "🛠️ 无损修复归档"
                : chk.action === "view_errors"
                  ? "🧾 查看失败流水"
                  : chk.action === "cleanup_cache"
                    ? "🧹 清理过期缓存"
                    : chk.action === "backfill_media"
                      ? "🖼️ 补拉缺失图片/语音"
                      : "⚙️ 前往设置核对"
            }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="healthData?.storage" style="margin-top: 16px;">
      <div class="small"><strong>本地存储构成（共 {{ healthData.storage.total_mb }} MB）</strong></div>
      <div class="storage-bar">
        <div class="storage-seg-db" :style="{ width: `${storageSegments.db}%` }" title="SQLite 数据库"></div>
        <div class="storage-seg-arch" :style="{ width: `${storageSegments.arch}%` }" title="Markdown 归档"></div>
        <div class="storage-seg-media" :style="{ width: `${storageSegments.media}%` }" title="聊天图片 (data/media/)"></div>
        <div class="storage-seg-cache" :style="{ width: `${storageSegments.cache}%` }" title="分段断点缓存"></div>
        <div class="storage-seg-avatar" :style="{ width: `${storageSegments.avatar}%` }" title="头像缓存"></div>
      </div>
      <div class="storage-legend">
        <span><i class="legend-dot storage-seg-db"></i> 数据库: {{ healthData.storage.db_mb }} MB</span>
        <span>
          <i class="legend-dot storage-seg-arch"></i>
          归档: {{ healthData.storage.archive_mb }} MB ({{ healthData.storage.archive_files }} 份)
        </span>
        <span>
          <i class="legend-dot storage-seg-media"></i>
          聊天图片: {{ healthData.storage.image_mb ?? 0 }} MB ({{ healthData.storage.image_files ?? 0 }} 张)
        </span>
        <span>
          <i class="legend-dot storage-seg-audio"></i>
          群聊语音: {{ healthData.storage.audio_mb ?? 0 }} MB ({{ healthData.storage.audio_files ?? 0 }} 条)
        </span>
        <span>
          <i class="legend-dot storage-seg-cache"></i>
          分段缓存: {{ healthData.storage.cache_mb }} MB ({{ healthData.storage.cache_files }} 片)
        </span>
        <span>
          <i class="legend-dot storage-seg-avatar"></i>
          头像缓存: {{ healthData.storage.avatar_mb }} MB ({{ healthData.storage.avatar_files }} 个)
        </span>
      </div>
    </div>
  </div>

  <!-- 分段缓存可视化管理 -->
  <div class="card">
    <div class="trend-card-header">
      <div>
        <h3 style="margin: 0;">💾 分段断点缓存管理 (ChunkCache)</h3>
        <p class="muted small" style="margin: 4px 0 0;">
          Map-Reduce 提炼片段的本地缓存：长群聊中途失败或取消后重跑可直接复用，零重复 Token 消耗。
        </p>
      </div>
      <div style="display: flex; gap: 8px; flex-wrap: wrap;">
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="cleaningCache || !(cacheData?.expired_files > 0)"
          @click="onCleanupCache('expired')"
        >
          🧹 清理 3 天前过期 ({{ cacheData?.expired_files ?? 0 }})
        </button>
        <button
          type="button"
          class="btn btn-danger btn-sm"
          :disabled="cleaningCache || !(cacheData?.total_files > 0)"
          @click="onCleanupCache('all')"
        >
          🗑️ 清空全部缓存
        </button>
      </div>
    </div>

    <div v-if="loadingCache" class="muted small">正在扫描分段缓存...</div>
    <div v-else-if="cacheData?.items?.length" class="monitor-table-wrap">
      <table class="monitor-table">
        <thead>
          <tr>
            <th>缓存键 (SHA1)</th>
            <th>写入时间</th>
            <th>大小</th>
            <th>状态</th>
            <th>提炼片段预览</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="c in cacheData.items" :key="c.key">
            <td class="mono-num small" :title="c.key">{{ c.key.slice(0, 12) }}…</td>
            <td class="small mono-num">
              {{ formatShortTime(c.mtime, store.activeTimeZone) }}
              <span class="muted">({{ c.age_hours }}h 前)</span>
            </td>
            <td class="mono-num small">{{ formatBytes(c.size_bytes) }}</td>
            <td>
              <span class="status-tag" :class="c.expired ? 'pill-warn' : 'status-ok'">
                {{ c.expired ? "已过期 (>3天)" : "有效缓存" }}
              </span>
            </td>
            <td class="cache-preview-cell" :title="c.preview">{{ c.preview || "(空)" }}</td>
            <td>
              <button type="button" class="btn btn-ghost btn-sm" @click="onDeleteCacheEntry(c.key)">
                删除
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="safe-box">
      ✨ 当前暂无分段缓存文件（单段直出总结不产生缓存，多段 Map-Reduce 提炼时会自动落盘）。
    </div>
  </div>
</template>
