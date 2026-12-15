<script setup>
import { computed, onMounted, ref, watch } from "vue";
import { apiJson } from "@/core/api";
import { showToast, store } from "@/core/store";

const props = defineProps({
  initialPreset: { type: Object, default: () => ({}) },
});
const emit = defineEmits(["close", "started"]);

const PERIOD_OPTIONS = [
  { key: "this_week", label: "本周综述（周一至今）" },
  { key: "last_week", label: "上周周报" },
  { key: "7days", label: "近 7 天综述" },
  { key: "30days", label: "近 30 天综述" },
  { key: "this_month", label: "本月综述" },
  { key: "last_month", label: "上月月报" },
  { key: "custom", label: "自定义时段" },
];

const mode = ref(props.initialPreset?.mode || "period");
const periodPreset = ref(props.initialPreset?.periodPreset || "7days");
const startDate = ref("");
const endDate = ref("");
const topicQuery = ref(props.initialPreset?.topicQuery || "");
const selectedGroupIds = ref([...(props.initialPreset?.groupIds || [])]);
const includeFavorites = ref(true);
const includeQa = ref(true);

const title = ref("");
const titleEdited = ref(false);
const style = ref("auto");
const customFocus = ref("");
const modelOverride = ref("");

const loadingCandidates = ref(false);
const submitting = ref(false);
const errorMsg = ref("");
const candidateData = ref(null);

const pickedSummaryIds = ref(new Set());
const pickedFavoriteIds = ref(new Set());
const pickedQaIds = ref(new Set());

const groups = computed(() => store.dashboard?.groups || []);
const stylePresets = computed(() => store.meta?.style_presets || [{ key: "auto", label: "自动适配（推荐）" }]);
const availableModels = computed(() => store.availableModels || []);

function toggleGroup(gid) {
  const idx = selectedGroupIds.value.indexOf(gid);
  if (idx >= 0) selectedGroupIds.value.splice(idx, 1);
  else selectedGroupIds.value.push(gid);
}

function toggleSet(setRef, id) {
  const next = new Set(setRef.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  setRef.value = next;
}

function selectAll(setRef, list, onlyRecommended = false) {
  const next = new Set();
  for (const item of list || []) {
    if (!onlyRecommended || item.recommended) next.add(item.id);
  }
  setRef.value = next;
}

function clearSet(setRef) {
  setRef.value = new Set();
}

const selectedStats = computed(() => {
  const data = candidateData.value;
  if (!data) return { count: 0, chars: 0, chunks: 0 };
  let chars = 0;
  let count = 0;
  for (const s of data.summaries || []) {
    if (pickedSummaryIds.value.has(s.id)) {
      chars += s.char_count || 0;
      count++;
    }
  }
  for (const f of data.favorites || []) {
    if (pickedFavoriteIds.value.has(f.id)) {
      chars += f.char_count || 0;
      count++;
    }
  }
  for (const q of data.qa_sessions || []) {
    if (pickedQaIds.value.has(q.id)) {
      chars += q.char_count || 0;
      count++;
    }
  }
  const maxC = data.chunk_max_chars || 12000;
  const chunks = chars > 0 ? Math.max(1, Math.ceil(chars / maxC)) : 0;
  return { count, chars, chunks };
});

async function fetchCandidates() {
  errorMsg.value = "";
  if (mode.value === "period" && periodPreset.value === "custom" && (!startDate.value || !endDate.value)) {
    errorMsg.value = "请填写完整的开始和结束日期";
    return;
  }
  loadingCandidates.value = true;
  try {
    const res = await apiJson("/api/syntheses/candidates", "POST", {
      mode: mode.value,
      period_preset: periodPreset.value,
      start_date: startDate.value || null,
      end_date: endDate.value || null,
      group_ids: selectedGroupIds.value,
      topic_query: topicQuery.value.trim(),
      include_favorites: includeFavorites.value,
      include_qa: includeQa.value,
    });
    candidateData.value = res;
    selectAll(pickedSummaryIds, res.summaries, true);
    selectAll(pickedFavoriteIds, res.favorites, true);
    selectAll(pickedQaIds, res.qa_sessions, true);
    if (!titleEdited.value) {
      title.value = res.suggested_title || "";
    }
  } catch (err) {
    errorMsg.value = err.message || "检索候选素材失败";
  } finally {
    loadingCandidates.value = false;
  }
}

async function submitGenerate() {
  if (!selectedStats.value.count) {
    showToast("请至少勾选 1 份历史日报、收藏或问答", "error");
    return;
  }
  submitting.value = true;
  errorMsg.value = "";
  try {
    const data = candidateData.value || {};
    const res = await apiJson("/api/syntheses/generate", "POST", {
      mode: mode.value,
      title: title.value.trim(),
      topic_query: topicQuery.value.trim(),
      period_label: data.period_label || "",
      start_date: data.start_date || startDate.value || "",
      end_date: data.end_date || endDate.value || "",
      summary_ids: [...pickedSummaryIds.value],
      favorite_ids: [...pickedFavoriteIds.value],
      qa_session_ids: [...pickedQaIds.value],
      style: style.value,
      custom_focus: customFocus.value.trim(),
      model: modelOverride.value.trim(),
    });
    emit("started", res);
    emit("close");
  } catch (err) {
    errorMsg.value = err.message || "启动知识整合失败";
  } finally {
    submitting.value = false;
  }
}

watch(mode, () => {
  titleEdited.value = false;
  candidateData.value = null;
  if (mode.value === "period") fetchCandidates();
});

onMounted(() => {
  fetchCandidates();
});
</script>

<template>
  <div class="modal">
    <div class="modal-backdrop" @click="emit('close')"></div>
    <div class="modal-dialog syn-builder-dialog" role="dialog" aria-modal="true" aria-label="新建跨日报知识整合">
      <div class="modal-header">
        <div>
          <h3>🧩 新建跨日报知识整合</h3>
          <p class="small muted syn-modal-sub">先 0 Token 预览并筛选素材，确认后再调用模型；不改动任何群的增量进度。</p>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" @click="emit('close')">✕</button>
      </div>

      <div class="syn-builder-body">
        <!-- 1. 模式选择 -->
        <div class="syn-mode-tabs">
          <button type="button" class="syn-chip" :class="{ active: mode === 'period' }" @click="mode = 'period'">
            📅 周期综述（周报 / 月报）
          </button>
          <button type="button" class="syn-chip" :class="{ active: mode === 'topic' }" @click="mode = 'topic'">
            🧭 专题整合（主题与观点演化）
          </button>
        </div>

        <!-- 2. 检索条件 -->
        <div class="kb-row">
          <template v-if="mode === 'period'">
            <label class="syn-field" style="flex: 1 1 200px">
              <span class="small muted">周期时段</span>
              <select v-model="periodPreset" @change="periodPreset !== 'custom' && fetchCandidates()">
                <option v-for="opt in PERIOD_OPTIONS" :key="opt.key" :value="opt.key">{{ opt.label }}</option>
              </select>
            </label>
            <template v-if="periodPreset === 'custom'">
              <label class="syn-field" style="flex: 1 1 140px">
                <span class="small muted">开始日期</span>
                <input v-model="startDate" type="date" />
              </label>
              <label class="syn-field" style="flex: 1 1 140px">
                <span class="small muted">结束日期</span>
                <input v-model="endDate" type="date" />
              </label>
            </template>
          </template>
          <template v-else>
            <label class="syn-field" style="flex: 2 1 260px">
              <span class="small muted">专题名称 / 检索关键词（支持多词空格分隔，留空则列出近期素材手动挑）</span>
              <input
                v-model="topicQuery"
                type="text"
                placeholder="例如：AI Agent、HBM、美股宏观..."
                @keydown.enter="fetchCandidates"
              />
            </label>
            <label class="syn-field" style="flex: 1 1 130px">
              <span class="small muted">起始日期（可选）</span>
              <input v-model="startDate" type="date" />
            </label>
            <label class="syn-field" style="flex: 1 1 130px">
              <span class="small muted">结束日期（可选）</span>
              <input v-model="endDate" type="date" />
            </label>
          </template>
        </div>

        <!-- 群聊筛选 chip -->
        <div v-if="groups.length" class="kb-line">
          <span class="small muted">群聊范围：</span>
          <button
            type="button"
            class="syn-chip"
            :class="{ active: selectedGroupIds.length === 0 }"
            @click="selectedGroupIds = []"
          >
            全部群
          </button>
          <button
            v-for="g in groups"
            :key="g.group_id"
            type="button"
            class="syn-chip"
            :class="{ active: selectedGroupIds.includes(g.group_id) }"
            @click="toggleGroup(g.group_id)"
          >
            {{ g.name }}
          </button>
        </div>

        <div class="kb-line" style="justify-content: space-between">
          <div class="kb-line">
            <label class="kb-line small" style="cursor: pointer">
              <input v-model="includeFavorites" type="checkbox" /> 检索知识收藏
            </label>
            <label class="kb-line small" style="cursor: pointer">
              <input v-model="includeQa" type="checkbox" /> 检索历史问答
            </label>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" :disabled="loadingCandidates" @click="fetchCandidates">
            {{ loadingCandidates ? "检索中…" : "🔍 0 Token 预览候选素材" }}
          </button>
        </div>

        <div v-if="errorMsg" role="alert" class="kb-error">{{ errorMsg }}</div>

        <!-- 3. 候选素材清单 -->
        <template v-if="candidateData">
          <!-- 日报候选 -->
          <div class="syn-candidate-group">
            <div class="syn-candidate-head">
              <span>📚 历史日报（已选 {{ pickedSummaryIds.size }} / {{ candidateData.summaries.length }}）</span>
              <div class="kb-line">
                <button type="button" class="kb-link" @click="selectAll(pickedSummaryIds, candidateData.summaries, true)">智能推荐</button>
                <button type="button" class="kb-link" @click="selectAll(pickedSummaryIds, candidateData.summaries, false)">全选</button>
                <button type="button" class="kb-link" @click="clearSet(pickedSummaryIds)">清空</button>
              </div>
            </div>
            <div v-if="!candidateData.summaries.length" class="small muted" style="padding: 12px">
              当前条件下没有找到历史日报，可放宽日期或关键词后再试。
            </div>
            <div v-else class="syn-candidate-list">
              <label
                v-for="s in candidateData.summaries"
                :key="'s-' + s.id"
                class="syn-candidate-row"
              >
                <input
                  type="checkbox"
                  :checked="pickedSummaryIds.has(s.id)"
                  @change="toggleSet(pickedSummaryIds, s.id)"
                />
                <div class="syn-candidate-main">
                  <div class="kb-line">
                    <strong>{{ s.group_name }}</strong>
                    <span class="pill pill-info pill-compact">{{ s.summary_date }}</span>
                    <span class="small muted">{{ s.range_mode }} · {{ s.char_count }} 字</span>
                    <span v-if="s.dedup_hint" class="syn-dedup-tag">{{ s.dedup_hint }}</span>
                  </div>
                  <div class="syn-source-excerpt">{{ s.snippet }}</div>
                </div>
              </label>
            </div>
          </div>

          <!-- 收藏候选 -->
          <div v-if="includeFavorites && candidateData.favorites.length" class="syn-candidate-group">
            <div class="syn-candidate-head">
              <span>⭐ 知识收藏（已选 {{ pickedFavoriteIds.size }} / {{ candidateData.favorites.length }}）</span>
              <div class="kb-line">
                <button type="button" class="kb-link" @click="selectAll(pickedFavoriteIds, candidateData.favorites, false)">全选</button>
                <button type="button" class="kb-link" @click="clearSet(pickedFavoriteIds)">清空</button>
              </div>
            </div>
            <div class="syn-candidate-list">
              <label v-for="f in candidateData.favorites" :key="'f-' + f.id" class="syn-candidate-row">
                <input
                  type="checkbox"
                  :checked="pickedFavoriteIds.has(f.id)"
                  @change="toggleSet(pickedFavoriteIds, f.id)"
                />
                <div class="syn-candidate-main">
                  <div class="kb-line">
                    <strong>{{ f.title }}</strong>
                    <span class="small muted">{{ f.source_label }} · {{ f.source_date }} · {{ f.char_count }} 字</span>
                  </div>
                  <div class="syn-source-excerpt">{{ f.snippet }}</div>
                </div>
              </label>
            </div>
          </div>

          <!-- 问答候选 -->
          <div v-if="includeQa && candidateData.qa_sessions.length" class="syn-candidate-group">
            <div class="syn-candidate-head">
              <span>🗂️ 历史问答（已选 {{ pickedQaIds.size }} / {{ candidateData.qa_sessions.length }}）</span>
              <div class="kb-line">
                <button type="button" class="kb-link" @click="selectAll(pickedQaIds, candidateData.qa_sessions, false)">全选</button>
                <button type="button" class="kb-link" @click="clearSet(pickedQaIds)">清空</button>
              </div>
            </div>
            <div class="syn-candidate-list">
              <label v-for="q in candidateData.qa_sessions" :key="'q-' + q.id" class="syn-candidate-row">
                <input
                  type="checkbox"
                  :checked="pickedQaIds.has(q.id)"
                  @change="toggleSet(pickedQaIds, q.id)"
                />
                <div class="syn-candidate-main">
                  <div class="kb-line">
                    <strong>{{ q.title }}</strong>
                    <span class="small muted">{{ q.turn_count }} 轮 · {{ q.source_date }} · {{ q.char_count }} 字</span>
                  </div>
                  <div class="syn-source-excerpt">{{ q.snippet }}</div>
                </div>
              </label>
            </div>
          </div>

          <!-- 4. 标题与可选参数 -->
          <div class="kb-row">
            <label class="syn-field" style="flex: 2 1 240px">
              <span class="small muted">整合笔记标题</span>
              <input v-model="title" type="text" placeholder="自动生成，可按需修改" @input="titleEdited = true" />
            </label>
            <label class="syn-field" style="flex: 1 1 150px">
              <span class="small muted">风格偏向</span>
              <select v-model="style">
                <option v-for="st in stylePresets" :key="st.key" :value="st.key">{{ st.label }}</option>
              </select>
            </label>
            <label v-if="availableModels.length" class="syn-field" style="flex: 1 1 180px">
              <span class="small muted">主模型（默认跟随系统设置）</span>
              <select v-model="modelOverride">
                <option value="">默认主模型 ({{ store.meta?.llm_model }})</option>
                <option v-for="m in availableModels" :key="m" :value="m">{{ m }}</option>
              </select>
            </label>
          </div>
          <label class="syn-field">
            <span class="small muted">额外关注重点（可选）</span>
            <input v-model="customFocus" type="text" placeholder="例如：重点对比不同日期的仓位变化与风险提示" />
          </label>

          <!-- 预估预算条 -->
          <div class="syn-budget-bar">
            <span>
              已选 <strong>{{ selectedStats.count }}</strong> 份素材 · 约 <strong>{{ selectedStats.chars.toLocaleString() }}</strong> 字
              <template v-if="selectedStats.chunks > 1">
                · 预计 <strong>{{ selectedStats.chunks }} 段</strong> 双模型 Map-Reduce（带分段缓存）
              </template>
              <template v-else-if="selectedStats.chunks === 1">
                · 预计 <strong>单段直出</strong>（1 次模型调用）
              </template>
            </span>
          </div>
        </template>
      </div>

      <div class="syn-builder-footer">
        <button type="button" class="btn btn-ghost" @click="emit('close')">取消</button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="submitting || !selectedStats.count"
          @click="submitGenerate"
        >
          {{ submitting ? "提交中…" : "⚡ 开始生成知识整合" }}
        </button>
      </div>
    </div>
  </div>
</template>
