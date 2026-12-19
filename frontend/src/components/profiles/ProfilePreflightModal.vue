<script setup>
import { onMounted, ref, watch } from "vue";
import { apiJson } from "@/core/api";
import { store } from "@/core/store";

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
const model = ref("");
const loading = ref(false);
const submitting = ref(false);
const errorMsg = ref("");
const preflight = ref(null);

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
    const res = await apiJson("/api/profiles/generate", "POST", {
      group_id: props.groupId,
      sender_ids: props.senderIds || [],
      top_n: props.topN || 0,
      mode: mode.value,
      force: force.value,
      min_effective_msgs: props.minEffectiveMsgs,
      min_chars: props.minChars,
      model: model.value.trim(),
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

defineExpose({ mode, force, preflight, errorMsg, runPreflight, confirmGenerate });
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

          <label class="checkbox-label">
            <input v-model="force" type="checkbox" />
            <span>⚡ 无视门槛强制分析（语料不足时由模型如实标注「暂无依据」，绝不编造）</span>
          </label>

          <div v-if="(store.availableModels || []).length" class="field">
            <label>主模型覆盖（留空使用全局默认）</label>
            <select v-model="model">
              <option value="">默认主模型 ({{ preflight?.model || store.meta.llm_model }})</option>
              <option v-for="m in store.availableModels" :key="m" :value="m">{{ m }}</option>
            </select>
          </div>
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
            主模型：<code>{{ model || preflight.model }}</code>
            · Map 分段模型：<code>{{ preflight.map_model }}</code>
            · 增量更新与全量重算均<strong>不会覆盖</strong>你的手动备注与自定义标签。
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
