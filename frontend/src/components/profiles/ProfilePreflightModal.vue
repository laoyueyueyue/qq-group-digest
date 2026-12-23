<script setup>
import { computed, onMounted, ref, watch } from "vue";
import { apiJson } from "@/core/api";
import { store } from "@/core/store";

const CONCURRENCY_OPTIONS = [1, 2, 3, 4, 5, 6];

const props = defineProps({
  groupId: { type: String, required: true },
  senderIds: { type: Array, default: () => [] },
  topN: { type: Number, default: 0 },
  initialMode: { type: String, default: "incremental" },
  initialForce: { type: Boolean, default: false },
  minEffectiveMsgs: { type: Number, default: 20 },
  minChars: { type: Number, default: 300 },
});

const emit = defineEmits(["close", "started"]);

const mode = ref(props.initialMode || "incremental");
const force = ref(Boolean(props.initialForce));
const modelPreset = ref("flagship"); // "flagship" | "fast" | "custom"
const customModel = ref("");
const concurrency = ref(3);
const fastScreen = ref(true);
const loading = ref(false);
const submitting = ref(false);
const errorMsg = ref("");
const preflight = ref(null);

const mainModelName = computed(() => preflight.value?.model || store.meta.llm_model || "");
const fastModelName = computed(
  () => preflight.value?.map_model || store.meta.llm_map_model || mainModelName.value
);
const hasDistinctFastModel = computed(
  () => Boolean(fastModelName.value && mainModelName.value && fastModelName.value !== mainModelName.value)
);

const selectableModels = computed(() => {
  const seen = new Set();
  const out = [];
  for (const raw of [
    ...(store.availableModels || []),
    mainModelName.value,
    fastModelName.value,
  ]) {
    const val = String(raw || "").trim();
    if (val && !seen.has(val)) {
      seen.add(val);
      out.push(val);
    }
  }
  return out;
});

const resolvedModel = computed(() => {
  if (modelPreset.value === "fast") return fastModelName.value;
  if (modelPreset.value === "custom") return customModel.value.trim();
  return "";
});

const displayMainModel = computed(() => resolvedModel.value || mainModelName.value || "默认主模型");
const effectiveFastScreen = computed(() => mode.value === "incremental" && fastScreen.value);
const isBatchTarget = computed(
  () =>
    (props.topN || 0) > 1 ||
    (props.senderIds || []).length > 1 ||
    (preflight.value?.selected_count || 0) > 1
);

watch(modelPreset, (val) => {
  if (val === "custom" && !customModel.value && selectableModels.value.length) {
    customModel.value = selectableModels.value[0];
  }
});

async function runPreflight() {
  loading.value = true;
  errorMsg.value = "";
  try {
    preflight.value = await apiJson("/api/profiles/preflight", "POST", {
      group_id: props.groupId,
      sender_ids: props.senderIds || [],
      top_n: props.topN || 0,
      mode: mode.value,
      force: force.value,
      min_effective_msgs: props.minEffectiveMsgs,
      min_chars: props.minChars,
    });
  } catch (err) {
    errorMsg.value = err.message || "预检失败";
    preflight.value = null;
  } finally {
    loading.value = false;
  }
}

async function confirmGenerate() {
  if (!preflight.value || preflight.value.runnable_count <= 0) return;
  submitting.value = true;
  errorMsg.value = "";
  try {
    const safeConcurrency = Math.max(1, Math.min(6, Number(concurrency.value) || 3));
    const res = await apiJson("/api/profiles/generate", "POST", {
      group_id: props.groupId,
      sender_ids: props.senderIds || [],
      top_n: props.topN || 0,
      mode: mode.value,
      force: force.value,
      min_effective_msgs: props.minEffectiveMsgs,
      min_chars: props.minChars,
      model: resolvedModel.value,
      concurrency: safeConcurrency,
      fast_screen: effectiveFastScreen.value,
    });
    emit("started", res);
    emit("close");
  } catch (err) {
    errorMsg.value = err.message || "启动任务失败";
  } finally {
    submitting.value = false;
  }
}

watch([mode, force], () => runPreflight());
onMounted(() => runPreflight());

defineExpose({
  mode,
  force,
  modelPreset,
  customModel,
  resolvedModel,
  concurrency,
  fastScreen,
  effectiveFastScreen,
  preflight,
  errorMsg,
  runPreflight,
  confirmGenerate,
});
</script>

<template>
  <div class="modal">
    <div class="modal-backdrop" @click="$emit('close')"></div>
    <div class="modal-dialog prof-preflight-dialog" role="dialog" aria-modal="true" aria-label="群友画像生成预检">
      <div class="modal-header">
        <h3>🔍 群友画像 · 0 Token 生成预检</h3>
        <button type="button" class="btn btn-ghost btn-sm" @click="$emit('close')">✕ 关闭</button>
      </div>

      <div class="modal-body prof-preflight-body">
        <div class="prof-preflight-controls">
          <div class="field">
            <label>更新模式</label>
            <div class="syn-mode-tabs">
              <button
                type="button"
                class="syn-chip"
                :class="{ active: mode === 'incremental' }"
                @click="mode = 'incremental'"
              >
                🔄 增量融合（默认省 Token）
              </button>
              <button
                type="button"
                class="syn-chip"
                :class="{ active: mode === 'full' }"
                @click="mode = 'full'"
              >
                ♻️ 全量重算
              </button>
            </div>
          </div>

          <div class="field">
            <label>模型与速度档位</label>
            <div class="syn-mode-tabs">
              <button
                type="button"
                class="syn-chip"
                :class="{ active: modelPreset === 'flagship' }"
                @click="modelPreset = 'flagship'"
              >
                🏆 旗舰精修（{{ mainModelName || "默认主模型" }}）
              </button>
              <button
                type="button"
                class="syn-chip"
                :class="{ active: modelPreset === 'fast' }"
                @click="modelPreset = 'fast'"
              >
                ⚡ 快模型极速（{{ fastModelName || "Map 快模型" }}）
              </button>
              <button
                type="button"
                class="syn-chip"
                :class="{ active: modelPreset === 'custom' }"
                @click="modelPreset = 'custom'"
              >
                🎛️ 手动选模型
              </button>
            </div>
            <div v-if="modelPreset === 'fast' && !hasDistinctFastModel" class="small muted prof-preflight-hint">
              当前未单独配置 Map 快模型（与主力模型相同），可在「系统设置」配置独立快模型或切到「手动选模型」。
            </div>
            <div v-if="modelPreset === 'custom'" class="prof-custom-model-row">
              <select v-if="selectableModels.length" v-model="customModel" aria-label="手动选择模型">
                <option value="">沿用默认主模型 ({{ mainModelName }})</option>
                <option v-for="m in selectableModels" :key="m" :value="m">{{ m }}</option>
              </select>
              <input
                v-else
                v-model="customModel"
                type="text"
                placeholder="输入模型 ID（留空沿用默认主模型）"
                aria-label="手动输入模型 ID"
              />
            </div>
          </div>

          <div class="field">
            <label>
              并发数控制（1~6）
              <span class="small muted" style="font-weight: 400">
                {{ isBatchTarget ? "· 多人并行提速，推荐 3 并发兼顾速度与限流安全" : "· 单人分析将自动开启 Map 多段并发提炼" }}
              </span>
            </label>
            <div class="prof-concurrency-chips" role="group" aria-label="并发数选择">
              <button
                v-for="n in CONCURRENCY_OPTIONS"
                :key="n"
                type="button"
                class="syn-chip prof-conc-chip"
                :class="{ active: concurrency === n }"
                @click="concurrency = n"
              >
                {{ n }} 并发<template v-if="n === 3">（推荐）</template>
              </button>
            </div>
          </div>

          <label class="checkbox-label" :class="{ 'is-disabled': mode === 'full' }">
            <input v-model="fastScreen" type="checkbox" :disabled="mode === 'full'" />
            <span>
              🕵️ 快模型预筛（增量更新先用快模型侦察，无新信息自动跳过慢模型重写，仅推进水位线与行为统计）
              <template v-if="mode === 'full'"> · 全量重算时自动关闭</template>
            </span>
          </label>

          <label class="checkbox-label">
            <input v-model="force" type="checkbox" />
            <span>⚡ 无视门槛强制分析（语料不足时由模型如实标注「暂无依据」，绝不编造）</span>
          </label>
        </div>

        <div v-if="errorMsg" class="prof-error-banner">{{ errorMsg }}</div>

        <div v-if="loading" class="empty-state" style="padding: 28px 10px">
          正在 0 Token 统计待分析消息与分段数...
        </div>

        <template v-else-if="preflight">
          <div class="prof-preflight-stats">
            <div class="prof-kpi-box">
              <div class="prof-kpi-val">{{ preflight.runnable_count }} / {{ preflight.selected_count }}</div>
              <div class="prof-kpi-lbl">可执行 / 已选人数</div>
            </div>
            <div class="prof-kpi-box">
              <div class="prof-kpi-val">{{ preflight.total_effective_messages }}</div>
              <div class="prof-kpi-lbl">待分析有效消息</div>
            </div>
            <div class="prof-kpi-box">
              <div class="prof-kpi-val">{{ preflight.total_chars }}</div>
              <div class="prof-kpi-lbl">待分析总字数</div>
            </div>
            <div class="prof-kpi-box">
              <div class="prof-kpi-val">{{ preflight.estimated_chunks }}</div>
              <div class="prof-kpi-lbl">预计分段数</div>
            </div>
          </div>

          <div class="small muted" style="margin-bottom: 10px">
            主模型：<code>{{ displayMainModel }}</code>
            · Map/预筛模型：<code>{{ preflight.map_model }}</code>
            · 并发：<code>{{ concurrency }}</code>
            · 预筛：<code>{{ effectiveFastScreen ? "开启" : "关闭" }}</code>
            · 均<strong>不会覆盖</strong>手动备注与自定义标签。
          </div>

          <div class="prof-preflight-list">
            <div
              v-for="item in preflight.items"
              :key="item.sender_id"
              class="prof-preflight-row"
              :class="{ 'is-skipped': item.status !== 'ready' }"
            >
              <div class="prof-preflight-name">
                <strong>{{ item.display_name }}</strong>
                <span class="small muted">({{ item.sender_id }})</span>
                <span
                  class="prof-badge"
                  :class="item.status === 'ready' ? 'prof-badge-ready' : 'prof-badge-low'"
                >
                  {{ item.status === "ready" ? (item.effective_mode === "incremental" ? "增量" : item.effective_mode === "full" ? "全量" : "首次") : "跳过" }}
                </span>
              </div>
              <div class="small muted">
                {{ item.reason }}
                <template v-if="item.status === 'ready'">
                  · 有效 {{ item.effective_msg_count }} 条 / {{ item.char_count }} 字 / 预计 {{ item.estimated_chunks }} 段
                </template>
              </div>
            </div>
          </div>
        </template>
      </div>

      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" @click="$emit('close')">取消</button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="loading || submitting || !preflight || preflight.runnable_count <= 0"
          @click="confirmGenerate"
        >
          {{ submitting ? "正在启动..." : `🚀 确认生成 (${preflight?.runnable_count || 0} 人)` }}
        </button>
      </div>
    </div>
  </div>
</template>
