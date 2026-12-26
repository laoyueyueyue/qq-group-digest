<script setup>
import { collectMessage } from "@/core/knowledge";
import { computed, ref } from "vue";
import MediaThumbGrid from "@/components/MediaThumbGrid.vue";
import QaThreadPanel from "@/components/QaThreadPanel.vue";
import { api } from "@/core/api";
import {
  getModeLabel,
  openArchiveInTab,
  openProfileInTab,
  openQaHistorySession,
  openQuoteAskDrawer,
  showToast,
  store,
} from "@/core/store";
import { formatTime } from "@/core/time";
import { formatSourceText, isBareMediaPlaceholder, splitSearchSnippet } from "@/core/utils";

const activeSubTab = ref("search"); // "search" | "chat"
const groups = computed(() => store.dashboard?.groups || []);
const retentionDays = computed(() => store.meta.retention_days || 15);

// 选中的群聊集合（空数组 = 全部群聊）
const selectedGroupIds = ref([]);

function toggleGroupChip(gid) {
  const idx = selectedGroupIds.value.indexOf(gid);
  if (idx >= 0) {
    selectedGroupIds.value.splice(idx, 1);
  } else {
    selectedGroupIds.value.push(gid);
  }
}

function selectAllGroups() {
  selectedGroupIds.value = [];
}

// ---------- Tab 1: 跨群全文检索 (FTS5) ----------
const searchQuery = ref("");
const searchScope = ref("all"); // all | messages | summaries | qa
const searching = ref(false);
const searchResult = ref(null);

async function runCrossGroupSearch() {
  const q = searchQuery.value.trim();
  if (!q) return showToast("请输入要搜索的关键词", "info");
  searching.value = true;
  try {
    const qs = new URLSearchParams({
      q,
      scope: searchScope.value,
      limit: "40",
    });
    if (selectedGroupIds.value.length) {
      qs.set("group_ids", selectedGroupIds.value.join(","));
    }
    searchResult.value = await api(`/api/search?${qs.toString()}`);
  } catch (err) {
    showToast(`检索失败: ${err.message}`, "error");
  } finally {
    searching.value = false;
  }
}

function askAboutProfile(p) {
  openQuoteAskDrawer({
    groupIds: p.group_ids,
    quotedText: [p.display_name, p.one_liner, ...p.facts, p.snippet].join("\n"),
    quoteSection: "群友画像 · " + p.group_name,
    sourceType: "group_qa",
    contextMode: p.cross_group ? "cross_group" : "hybrid",
  });
}

function askAboutMessage(m) {
  openQuoteAskDrawer({
    groupIds: [m.group_id],
    quotedText: `[${m.group_name}] ${m.sender_name}: ${m.content}`,
    quoteSection: `跨群检索 · ${m.group_name}`,
    sourceType: "group_qa",
    contextMode: "hybrid",
  });
}

function askAboutSummaryHit(s) {
  openQuoteAskDrawer({
    summaryId: s.id,
    summaryTitle: `${s.group_name} · ${s.summary_date}`,
    groupIds: [s.group_id],
    quotedText: s.snippet,
    quoteSection: `${s.group_name} · ${s.summary_date}`,
    sourceType: "summary_quote",
    contextMode: "hybrid",
  });
}

// ---------- Tab 2: 多轮单群 / 跨群持久化 AI 问答 ----------
const chatSessionId = ref(null);
const chatDraftKey = ref(0);

const chatDraft = computed(() => {
  void chatDraftKey.value;
  const gids = [...selectedGroupIds.value];
  const isCross = gids.length !== 1;
  return {
    summaryId: null,
    summaryTitle: "",
    groupIds: gids,
    quotedText: "",
    quoteSection: "",
    sourceType: isCross ? "cross_group_qa" : "group_qa",
    contextMode: isCross ? "cross_group" : "chat_strict",
    initialQuestion: "",
  };
});

function startNewChatSession() {
  chatSessionId.value = null;
  chatDraftKey.value += 1;
}

function onChatCreated(sess) {
  chatSessionId.value = sess.id;
}
</script>

<template>
  <section class="tab-panel active">
    <div class="page-header">
      <div>
        <h1>跨群全文搜索 &amp; 多轮 AI 问答</h1>
        <p class="muted">
          基于 SQLite FTS5 全文引擎，毫秒级跨群检索近 {{ retentionDays }} 天原始记录、全部日报归档与历史提问库，并支持多轮流式 AI 问答自动沉淀。
        </p>
      </div>
      <div class="reader-mode-bar" style="margin-top: 0;">
        <button
          type="button"
          class="mode-tab"
          :class="{ active: activeSubTab === 'search' }"
          @click="activeSubTab = 'search'"
        >
          🌐 跨群全文搜索
        </button>
        <button
          type="button"
          class="mode-tab"
          :class="{ active: activeSubTab === 'chat' }"
          @click="activeSubTab = 'chat'"
        >
          🤖 多轮 AI 问答
        </button>
      </div>
    </div>

    <!-- 群聊范围多选胶囊 -->
    <div class="card" style="padding: 13px 16px; margin-bottom: 16px;">
      <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
        <span class="muted small" style="font-weight: 600;">🎯 检索/问答群范围：</span>
        <div class="group-chip-list">
          <button
            type="button"
            class="group-select-chip"
            :class="{ active: selectedGroupIds.length === 0 }"
            @click="selectAllGroups"
          >
            🌐 全部白名单群 ({{ groups.length }})
          </button>
          <button
            v-for="g in groups"
            :key="g.group_id"
            type="button"
            class="group-select-chip"
            :class="{ active: selectedGroupIds.includes(g.group_id) }"
            @click="toggleGroupChip(g.group_id)"
          >
            {{ g.name }}
          </button>
        </div>
      </div>
    </div>

    <!-- Tab 1: 跨群全文搜索 -->
    <div v-if="activeSubTab === 'search'">
      <div class="card">
        <div class="form-row" style="margin-bottom: 0;">
          <div class="field" style="max-width: 190px;">
            <label>搜索范围</label>
            <select v-model="searchScope">
              <option value="all">全部（含群友画像）</option>
              <option value="profiles">仅群友画像</option>
              <option value="messages">仅原始聊天记录</option>
              <option value="summaries">仅历史日报归档</option>
              <option value="qa">仅历史提问库</option>
            </select>
          </div>
          <div class="field flex-1">
            <label>关键词（支持空格分隔多词，2 字短词与长句均可精准命中）</label>
            <input
              v-model="searchQuery"
              type="text"
              placeholder="例如：东瑞 能繁母猪  或  腾讯 估值  或  RapidOCR"
              @keydown.enter="runCrossGroupSearch"
            />
          </div>
          <div class="field field-btn">
            <button
              type="button"
              class="btn btn-primary"
              :disabled="searching"
              @click="runCrossGroupSearch"
            >
              {{ searching ? "⏳ 检索中..." : "🔍 跨群搜索" }}
            </button>
          </div>
        </div>
      </div>

      <div v-if="searchResult">
        <div
          v-if="
            !searchResult.summaries.length &&
            !searchResult.messages.length &&
            !searchResult.qa_sessions.length && !searchResult.profiles?.length
          "
          class="card empty-state"
          style="padding: 46px 20px;"
        >
          <div style="font-size: 30px; margin-bottom: 8px;">🔎</div>
          <div>未在所选范围内找到包含「{{ searchResult.query }}」的内容</div>
        </div>

        <!-- 命中日报归档 -->
        <div v-if="searchResult.profiles?.length" class="card">
          <h3>👤 命中的群友画像（{{ searchResult.profiles.length }}）</h3>
          <div class="search-results-grid">
            <div v-for="p in searchResult.profiles" :key="p.cross_group + ':' + p.id" class="search-result-card">
              <div class="search-result-top">
                <strong>{{ p.display_name }}</strong>
                <span class="pill pill-info pill-compact">{{ p.cross_group ? '跨群 · ' : '' }}{{ p.group_name }}</span>
              </div>
              <div class="search-result-snippet" v-html="formatSourceText(p.snippet, searchResult.keywords[0] || '')"></div>
              <div class="prof-row">
                <button class="btn btn-secondary btn-sm" @click="openProfileInTab(p.group_id,p.sender_id,{ crossGroup: p.cross_group })">打开画像</button>
                <button class="btn btn-ghost btn-sm" @click="askAboutProfile(p)">引用追问</button>
              </div>
            </div>
          </div>
        </div>

        <div v-if="searchResult.summaries.length" class="card">
          <h3>📚 命中的历史日报归档（{{ searchResult.summaries.length }}）</h3>
          <div class="search-results-grid">
            <div v-for="s in searchResult.summaries" :key="`sum_${s.id}`" class="search-result-card">
              <div class="search-result-top">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <strong>{{ s.group_name }} · {{ s.summary_date }}</strong>
                  <span class="mode-badge">{{ getModeLabel(s.range_mode) }}</span>
                </div>
                <div style="display: flex; gap: 6px;">
                  <button type="button" class="btn btn-ghost btn-sm" @click="askAboutSummaryHit(s)">
                    💬 引用追问
                  </button>
                  <button type="button" class="btn btn-secondary btn-sm" @click="openArchiveInTab(s.id)">
                    📖 打开日报
                  </button>
                </div>
              </div>
              <div
                class="search-result-snippet"
                v-html="formatSourceText(s.snippet, searchResult.keywords[0] || '')"
              ></div>
            </div>
          </div>
        </div>

        <!-- 命中历史提问库 -->
        <div v-if="searchResult.qa_sessions.length" class="card">
          <h3>🗂️ 命中的历史提问记录（{{ searchResult.qa_sessions.length }}）</h3>
          <div class="search-results-grid">
            <div v-for="q in searchResult.qa_sessions" :key="`qa_${q.id}`" class="search-result-card">
              <div class="search-result-top">
                <strong>{{ q.pinned ? "⭐ " : "" }}{{ q.title || "未命名提问" }}</strong>
                <button
                  type="button"
                  class="btn btn-secondary btn-sm"
                  @click="openQaHistorySession(q.id)"
                >
                  🗂️ 查看多轮问答 →
                </button>
              </div>
              <div v-if="q.quoted_text" class="summary-qa-quote">{{ q.quoted_text }}</div>
              <div class="muted small">
                {{ q.turn_count }} 轮对话 · 🤖 {{ q.default_model || "AI" }} ·
                {{ formatTime(q.updated_at, store.activeTimeZone) }}
              </div>
            </div>
          </div>
        </div>

        <!-- 命中原始聊天记录 -->
        <div v-if="searchResult.messages.length" class="card">
          <h3>💬 命中的原始群聊消息（{{ searchResult.messages.length }}）</h3>
          <div class="search-results-grid">
            <div
              v-for="m in searchResult.messages"
              :key="`msg_${m.id}_${m.message_id}`"
              class="search-result-card"
            >
              <div class="search-result-top">
                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                  <span class="pill pill-info pill-compact">{{ m.group_name }}</span>
                  <strong :data-profile-group="m.group_id" :data-profile-sender="m.sender_id"
                    :data-profile-name="m.sender_name" tabindex="0">{{ m.sender_name }}</strong>
                  <span class="muted small">{{ formatTime(m.timestamp, store.activeTimeZone) }}</span>
                </div>
                <button type="button" class="kb-link" @click="collectMessage(m)">☆ 收藏</button>
                <button type="button" class="btn btn-ghost btn-sm" @click="askAboutMessage(m)">
                  💬 引用向 AI 追问
                </button>
              </div>
              <div v-if="m.reply_preview" class="chat-reply-box" style="margin: 2px 0;">
                ↪ 回复 {{ m.reply_preview }}
              </div>
              <div
                v-if="m.media?.some(item => item.media_type !== 'audio') && m.snippet && !isBareMediaPlaceholder(m.snippet)"
                class="search-result-snippet media-ocr-text-hit"
              >
                <template v-for="(part, i) in splitSearchSnippet(m.snippet, searchResult.keywords[0])" :key="i">
                  <mark v-if="i % 2">{{ part }}</mark><template v-else>{{ part }}</template>
                </template>
              </div>
              <div
                v-else-if="!(m.media?.length && isBareMediaPlaceholder(m.content))"
                class="search-result-snippet"
                v-html="formatSourceText(m.snippet || m.content, searchResult.keywords[0] || '')"
              ></div>
              <MediaThumbGrid
                v-if="m.media?.length"
                :media="m.media"
                :highlight="searchResult.keywords[0] || ''"
                compact
                :sender-name="m.sender_name"
                :timestamp="m.timestamp"
              />
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Tab 2: 多轮群聊 / 跨群 AI 问答（自动持久化至历史提问库） -->
    <div v-else>
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
        <span class="muted small">
          当前模式：{{
            selectedGroupIds.length === 1
              ? "单群精准检索问答"
              : selectedGroupIds.length > 1
                ? `跨 ${selectedGroupIds.length} 个群联合问答`
                : "全群联合检索问答"
          }}（所有对话自动存入左侧「🗂️ 历史提问库」）
        </span>
        <button
          v-if="chatSessionId"
          type="button"
          class="btn btn-secondary btn-sm"
          @click="startNewChatSession"
        >
          + 开启新对话
        </button>
      </div>
      <div class="qa-lib-detail" style="height: calc(100vh - 280px); min-height: 520px;">
        <QaThreadPanel
          :session-id="chatSessionId"
          :draft="chatSessionId ? null : chatDraft"
          :show-jump-to-history="true"
          @session-created="onChatCreated"
          @deleted="startNewChatSession"
          @jump-to-history="openQaHistorySession"
        />
      </div>
    </div>
  </section>
</template>
