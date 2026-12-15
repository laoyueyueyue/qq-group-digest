<script setup>
import { computed, onMounted, ref, watch } from "vue";
import QaThreadPanel from "@/components/QaThreadPanel.vue";
import { api } from "@/core/api";
import { showToast, store } from "@/core/store";
import { formatShortTime } from "@/core/time";

const sourceTab = ref("all"); // all | summary_quote | group_qa | cross_group_qa | pinned
const filterGroup = ref("");
const filterCategory = ref("");
const filterTag = ref("");
const filterModel = ref("");
const filterKeyword = ref("");

const loading = ref(false);
const listCollapsed = ref(false);
const sessions = ref([]);
const facets = ref({ categories: [], tags: [], models: [] });
const selectedSessionId = ref(null);

const groups = computed(() => store.dashboard?.groups || []);

const SOURCE_BADGES = {
  summary_quote: "📝 日报引用",
  group_qa: "💬 单群问答",
  cross_group_qa: "🌐 跨群问答",
};

async function loadSessions(selectId = null) {
  loading.value = true;
  try {
    const qs = new URLSearchParams();
    if (sourceTab.value === "pinned") {
      qs.set("pinned_only", "true");
    } else if (sourceTab.value !== "all") {
      qs.set("source_type", sourceTab.value);
    }
    if (filterGroup.value) qs.set("group_id", filterGroup.value);
    if (filterCategory.value) qs.set("category", filterCategory.value);
    if (filterTag.value) qs.set("tag", filterTag.value);
    if (filterModel.value) qs.set("model", filterModel.value);
    if (filterKeyword.value.trim()) qs.set("keyword", filterKeyword.value.trim());

    const res = await api(`/api/qa/sessions?${qs.toString()}`);
    sessions.value = res.items || [];
    facets.value = res.facets || { categories: [], tags: [], models: [] };

    if (selectId) {
      selectedSessionId.value = selectId;
    } else if (
      (!selectedSessionId.value || !sessions.value.some((s) => s.id === selectedSessionId.value)) &&
      sessions.value.length
    ) {
      selectedSessionId.value = sessions.value[0].id;
    } else if (!sessions.value.length) {
      selectedSessionId.value = null;
    }
  } catch (err) {
    showToast(`加载历史提问库失败: ${err.message}`, "error");
  } finally {
    loading.value = false;
  }
}

function setSourceTab(tab) {
  sourceTab.value = tab;
  loadSessions();
}

function resetFilters() {
  sourceTab.value = "all";
  filterGroup.value = "";
  filterCategory.value = "";
  filterTag.value = "";
  filterModel.value = "";
  filterKeyword.value = "";
  loadSessions();
}

function onDeleted(removedId) {
  if (selectedSessionId.value === removedId) {
    selectedSessionId.value = null;
  }
  loadSessions();
}

watch(
  () => store.pendingOpenQaSessionId,
  async (sid) => {
    if (sid) {
      store.pendingOpenQaSessionId = null;
      await loadSessions(sid);
    }
  }
);

watch(
  () => store.qaChangeVersion,
  () => {
    loadSessions(selectedSessionId.value);
  }
);

onMounted(async () => {
  const pending = store.pendingOpenQaSessionId;
  store.pendingOpenQaSessionId = null;
  await loadSessions(pending);
});
</script>

<template>
  <section class="tab-panel active">
    <div class="page-header">
      <div>
        <h1>历史提问与研报追问库</h1>
        <p class="muted">
          自动沉淀你在日报中划词引用追问、单群问答与跨群检索的全部多轮历史记录，支持分类、标签、模型筛选、全文检索与随时续问。
        </p>
      </div>
      <div class="header-actions">
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :title="listCollapsed ? '展开左侧提问列表' : '收起左侧列表，获得更大阅读宽度'"
          @click="listCollapsed = !listCollapsed"
        >
          {{ listCollapsed ? "📂 展开列表" : "◀ 收起列表" }}
        </button>
        <button type="button" class="btn btn-secondary btn-sm" @click="store.zenMode = !store.zenMode">
          {{ store.zenMode ? "↩️ 退出宽屏" : "🖥️ 沉浸宽屏" }}
        </button>
        <button type="button" class="btn btn-ghost btn-sm" @click="resetFilters">🔄 重置筛选</button>
      </div>
    </div>

    <!-- 分类标签 + 多维筛选栏 -->
    <div class="qa-lib-filters">
      <div class="qa-filter-tabs">
        <button
          type="button"
          class="qa-filter-tab"
          :class="{ active: sourceTab === 'all' }"
          @click="setSourceTab('all')"
        >
          🗂️ 全部提问
        </button>
        <button
          type="button"
          class="qa-filter-tab"
          :class="{ active: sourceTab === 'summary_quote' }"
          @click="setSourceTab('summary_quote')"
        >
          📝 日报引用追问
        </button>
        <button
          type="button"
          class="qa-filter-tab"
          :class="{ active: sourceTab === 'group_qa' }"
          @click="setSourceTab('group_qa')"
        >
          💬 单群问答
        </button>
        <button
          type="button"
          class="qa-filter-tab"
          :class="{ active: sourceTab === 'cross_group_qa' }"
          @click="setSourceTab('cross_group_qa')"
        >
          🌐 跨群问答
        </button>
        <button
          type="button"
          class="qa-filter-tab"
          :class="{ active: sourceTab === 'pinned' }"
          @click="setSourceTab('pinned')"
        >
          ⭐ 已收藏
        </button>
        <span class="muted small" style="margin-left: auto;">共 {{ sessions.length }} 条提问记录</span>
      </div>

      <div class="qa-filter-row">
        <select v-model="filterGroup" @change="loadSessions()">
          <option value="">全部群聊</option>
          <option v-for="g in groups" :key="g.group_id" :value="g.group_id">{{ g.name }}</option>
        </select>
        <select v-model="filterCategory" @change="loadSessions()">
          <option value="">全部分类</option>
          <option v-for="c in facets.categories" :key="c" :value="c">📂 {{ c }}</option>
        </select>
        <select v-model="filterTag" @change="loadSessions()">
          <option value="">全部标签</option>
          <option v-for="t in facets.tags" :key="t" :value="t">#{{ t }}</option>
        </select>
        <select v-model="filterModel" @change="loadSessions()">
          <option value="">全部模型</option>
          <option v-for="m in facets.models" :key="m" :value="m">🤖 {{ m }}</option>
        </select>
        <input
          v-model="filterKeyword"
          type="text"
          placeholder="🔍 搜索提问标题、引用片段或回答全文..."
          style="flex: 1; min-width: 210px;"
          @keydown.enter="loadSessions()"
        />
        <button type="button" class="btn btn-secondary btn-sm" @click="loadSessions()">搜索</button>
      </div>
    </div>

    <!-- 左列表 + 右多轮对话详情双栏 -->
    <div class="qa-lib-layout" :class="{ 'is-list-collapsed': listCollapsed }">
      <div v-if="!listCollapsed" class="qa-lib-list">
        <div v-if="loading && !sessions.length" class="card empty-state" style="padding: 40px 16px;">
          ⏳ 正在加载历史提问记录...
        </div>
        <div v-else-if="!sessions.length" class="card empty-state" style="padding: 48px 18px;">
          <div style="font-size: 32px; margin-bottom: 8px;">🗂️</div>
          <div style="font-weight: 600; margin-bottom: 6px;">暂无符合条件的提问记录</div>
          <div class="muted small">
            去「📚 日报归档阅读」里划词选中任意内容点「💬 引用提问」，或在「🔍 跨群搜索 & 问答」发起提问，所有记录都会沉淀在这里。
          </div>
        </div>

        <div
          v-for="s in sessions"
          v-else
          :key="s.id"
          class="qa-session-card"
          :class="{ active: selectedSessionId === s.id }"
          @click="selectedSessionId = s.id"
        >
          <div class="summary-qa-card-top">
            <span class="pill pill-info pill-compact">
              {{ SOURCE_BADGES[s.source_type] || "💬 问答" }}
            </span>
            <span class="muted" style="font-size: 11px;">
              {{ s.turn_count }} 轮 · {{ formatShortTime(s.updated_at, store.activeTimeZone) }}
            </span>
          </div>
          <div class="qa-session-card-title">
            {{ s.pinned ? "⭐ " : "" }}{{ s.title || "未命名提问" }}
          </div>
          <div v-if="s.quoted_text" class="summary-qa-quote">{{ s.quoted_text }}</div>
          <div style="display: flex; flex-wrap: wrap; gap: 4px; align-items: center;">
            <span v-if="s.category" class="qa-tag-pill cat">{{ s.category }}</span>
            <span v-for="t in (s.tags || []).slice(0, 4)" :key="t" class="qa-tag-pill">#{{ t }}</span>
            <span v-if="s.default_model" class="qa-tag-pill">🤖 {{ s.default_model }}</span>
          </div>
          <div v-if="s.summary_title || (s.group_names && s.group_names.length)" class="muted" style="font-size: 11.5px;">
            <span v-if="s.summary_title">📄 {{ s.summary_title }}</span>
            <span v-else>💬 {{ s.group_names.join("、") }}</span>
          </div>
        </div>
      </div>

      <div class="qa-lib-detail">
        <QaThreadPanel
          v-if="selectedSessionId"
          :session-id="selectedSessionId"
          :enable-reading-tools="true"
          @deleted="onDeleted"
        />
        <div v-else class="empty-state" style="margin: auto; padding: 60px 20px;">
          <div class="empty-icon">💬</div>
          <div>从左侧选择一条历史提问记录，即可查看完整多轮对话或切换模型继续追问</div>
        </div>
      </div>
    </div>
  </section>
</template>
