<script setup>
import { computed, ref, watch } from "vue";
import { apiJson } from "@/core/api";
import {
  audioPlayerState,
  formatAudioClock,
  formatAudioDuration,
  getAudioKey,
  seekAudio,
  toggleAudio,
} from "@/core/audioPlayer";
import { showToast } from "@/core/store";
import { formatSourceText } from "@/core/utils";

const props = defineProps({
  item: { type: Object, required: true },
  compact: { type: Boolean, default: false },
  highlight: { type: String, default: "" },
  showKeptBadge: { type: Boolean, default: false },
});

const localTranscript = ref(String(props.item?.transcript_text || ""));
const localStatus = ref(String(props.item?.asr_status || (localTranscript.value ? "done" : "idle")));
const localError = ref(String(props.item?.asr_error || ""));
const localModel = ref(String(props.item?.analysis_model || ""));
const busyTranscribing = ref(false);

watch(
  () => props.item,
  (val) => {
    if (!val) return;
    localTranscript.value = String(val.transcript_text || "");
    localStatus.value = String(val.asr_status || (localTranscript.value ? "done" : "idle"));
    localError.value = String(val.asr_error || "");
    localModel.value = String(val.analysis_model || "");
  },
  { deep: false }
);

const audioKey = computed(() => getAudioKey(props.item));
const isActive = computed(() => audioPlayerState.activeKey === audioKey.value);
const isPlaying = computed(() => isActive.value && audioPlayerState.playing);
const isLoading = computed(() => isActive.value && audioPlayerState.loading);
const activeError = computed(() => (isActive.value ? audioPlayerState.error : ""));

const playable = computed(() => props.item?.playable !== false);

const totalDuration = computed(() => {
  if (isActive.value && audioPlayerState.duration > 0) return audioPlayerState.duration;
  return Number(props.item?.duration_sec || 0);
});

const currentSec = computed(() => (isActive.value ? audioPlayerState.currentTime : 0));

const progressRatio = computed(() => {
  if (!isActive.value || totalDuration.value <= 0) return 0;
  return Math.max(0, Math.min(1, currentSec.value / totalDuration.value));
});

const bubbleWidthStyle = computed(() => {
  const dur = Number(props.item?.duration_sec || 0);
  const minW = props.compact ? 168 : 196;
  const maxW = props.compact ? 270 : 328;
  const extra = dur > 0 ? Math.min(maxW - minW, Math.round(Math.sqrt(dur) * 18)) : 28;
  return { width: `${minW + extra}px` };
});

const durationLabel = computed(() => {
  if (isActive.value && totalDuration.value > 0) {
    return `${formatAudioClock(currentSec.value)} / ${formatAudioClock(totalDuration.value)}`;
  }
  return formatAudioDuration(totalDuration.value);
});

const formatBadge = computed(() => {
  const mime = String(props.item?.mime_type || "").toLowerCase();
  if (mime.includes("silk")) return "SILK";
  if (mime.includes("amr")) return "AMR";
  const ext = String(props.item?.original_name || "").split(".").pop();
  return ext ? ext.toUpperCase().slice(0, 6) : "音频";
});

const downloadUrl = computed(() =>
  props.item?.url ? `${props.item.url}${props.item.url.includes("?") ? "&" : "?"}download=true` : ""
);

const effectiveStatus = computed(() => {
  if (busyTranscribing.value) return "transcribing";
  if (localStatus.value === "transcribing") return "transcribing";
  if (localTranscript.value.trim()) return "done";
  return localStatus.value || "idle";
});

const transcriptHtml = computed(() =>
  formatSourceText(localTranscript.value, props.highlight)
);

function onTogglePlay() {
  if (!playable.value) return;
  toggleAudio(props.item);
}

function onSeekInput(ev) {
  if (!playable.value) return;
  const val = Number(ev.target.value || 0) / 1000;
  seekAudio(props.item, val);
}

async function triggerTranscribe() {
  const id = props.item?.id;
  if (!id || busyTranscribing.value) return;
  busyTranscribing.value = true;
  localError.value = "";
  try {
    const res = await apiJson(`/api/media/${id}/transcribe`, "POST", { force: true });
    const updated = res?.media || {};
    const text = String(res?.transcript_text ?? updated.transcript_text ?? "").trim();
    localTranscript.value = text;
    localModel.value = String(res?.analysis_model ?? updated.analysis_model ?? "");
    localStatus.value = text ? "done" : "empty";
    localError.value = "";
    // 同步回父对象，确保切换排序或刷新视图时不丢转写状态
    if (props.item) {
      props.item.transcript_text = text;
      props.item.analysis_model = localModel.value;
      props.item.asr_status = localStatus.value;
      props.item.asr_error = "";
    }
    showToast(text ? "语音转文字完成" : "已完成识别，未检测到清晰人声", "success");
  } catch (err) {
    localStatus.value = "failed";
    localError.value = err.message || "转写失败";
    if (props.item) {
      props.item.asr_status = "failed";
      props.item.asr_error = localError.value;
    }
    showToast(`语音转文字失败: ${err.message}`, "error");
  } finally {
    busyTranscribing.value = false;
  }
}
</script>

<template>
  <div class="audio-bubble" :class="{ 'is-compact': compact, 'is-playing': isPlaying, 'is-unplayable': !playable }">
    <div class="audio-bar" :style="bubbleWidthStyle">
      <button
        type="button"
        class="audio-play-btn"
        :disabled="!playable"
        :title="playable ? (isPlaying ? '暂停播放' : '播放语音') : '原格式浏览器暂不支持直接播放，请下载或安装 ffmpeg/pilk'"
        :aria-label="isPlaying ? '暂停语音' : '播放语音'"
        @click.stop="onTogglePlay"
      >
        <span v-if="isLoading" class="audio-spinner" aria-hidden="true"></span>
        <svg v-else-if="isPlaying" viewBox="0 0 16 16" width="14" height="14" fill="currentColor" aria-hidden="true">
          <rect x="3" y="2.5" width="3.5" height="11" rx="1"></rect>
          <rect x="9.5" y="2.5" width="3.5" height="11" rx="1"></rect>
        </svg>
        <svg v-else viewBox="0 0 16 16" width="14" height="14" fill="currentColor" aria-hidden="true">
          <path d="M4 2.6c0-.7.76-1.14 1.37-.78l8.45 5.4a.9.9 0 0 1 0 1.56l-8.45 5.4A.9.9 0 0 1 4 13.4V2.6z"></path>
        </svg>
      </button>

      <div class="audio-wave" :class="{ active: isPlaying }" aria-hidden="true">
        <span></span><span></span><span></span>
      </div>

      <template v-if="playable">
        <div class="audio-progress-wrap">
          <input
            type="range"
            class="audio-range"
            min="0"
            max="1000"
            step="1"
            :value="Math.round(progressRatio * 1000)"
            :style="{ '--audio-pct': `${Math.round(progressRatio * 100)}%` }"
            aria-label="语音播放进度"
            @input.stop="onSeekInput"
            @click.stop
          />
        </div>
        <span class="audio-duration">{{ durationLabel }}</span>
      </template>

      <template v-else>
        <span class="audio-unplayable-note">{{ formatBadge }} 原格式</span>
        <a
          v-if="downloadUrl"
          :href="downloadUrl"
          class="audio-dl-link"
          download
          title="下载原语音文件"
          @click.stop
        >
          下载
        </a>
      </template>

      <span
        v-if="showKeptBadge && item.keep_forever"
        class="audio-kept-pill"
        title="已永久保留，不随消息过期清理"
      >
        ★ 永久
      </span>
    </div>

    <div v-if="activeError" class="audio-error-line">⚠️ {{ activeError }}</div>

    <!-- 紧凑转写文字区 -->
    <div class="audio-transcript-row">
      <div v-if="effectiveStatus === 'transcribing'" class="audio-tx-state muted">
        ⏳ 转写中…
      </div>

      <div v-else-if="effectiveStatus === 'done'" class="audio-tx-card">
        <span class="audio-tx-text" v-html="transcriptHtml"></span>
        <button
          v-if="item.id"
          type="button"
          class="audio-tx-action is-subtle"
          :title="localModel ? `模型：${localModel} · 点击重新转写` : '重新转写'"
          @click.stop="triggerTranscribe"
        >
          🔄 重转
        </button>
      </div>

      <div v-else-if="effectiveStatus === 'empty'" class="audio-tx-state muted">
        <span>（未识别到清晰人声）</span>
        <button
          v-if="item.id"
          type="button"
          class="audio-tx-action is-subtle"
          title="重新转写"
          @click.stop="triggerTranscribe"
        >
          🔄 重转
        </button>
      </div>

      <div v-else class="audio-tx-state">
        <button
          v-if="item.id"
          type="button"
          class="audio-tx-action"
          :title="localError || '调用语音转文字（可在系统设置切换本地免费模型或 API）'"
          @click.stop="triggerTranscribe"
        >
          🎙️ {{ effectiveStatus === 'failed' ? '重试转文字' : '转文字' }}
        </button>
        <span v-if="effectiveStatus === 'failed' && localError" class="audio-tx-err" :title="localError">
          {{ localError }}
        </span>
      </div>
    </div>
  </div>
</template>
