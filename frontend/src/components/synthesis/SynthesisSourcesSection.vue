<script setup>
import { isComparePinned } from "@/core/reading";
import { openArchiveInTab, openQaHistorySession, switchTab } from "@/core/store";
import {
  SYNTHESIS_KIND_LABELS,
  cleanExcerptText,
  synthesisSourceCompareKey,
} from "@/core/synthesisCompare";

const props = defineProps({
  synthesisId: { type: Number, required: true },
  sources: { type: Array, default: () => [] },
  highlightedRef: { type: String, default: "" },
  previewSource: { type: Object, default: null },
});

const emit = defineEmits(["pin-source", "close-preview"]);

function isSourcePinned(src) {
  if (!props.synthesisId || !src) return false;
  return isComparePinned(synthesisSourceCompareKey(props.synthesisId, src.ref_key));
}
</script>

<template>
  <!-- 引用来源清单 -->
  <section v-if="sources.length" class="syn-sources-panel">
    <div class="kb-line" style="justify-content: space-between">
      <h3>📎 引用来源清单（{{ sources.length }}）</h3>
      <span class="small muted">点击正文中的 [D#] / [F#] / [Q#] 角标或下方卡片可回查出处</span>
    </div>
    <div class="syn-sources-grid">
      <div
        v-for="src in sources"
        :id="'syn-src-' + src.ref_key"
        :key="src.ref_key"
        class="syn-source-card"
        :class="{ 'is-highlight': highlightedRef === src.ref_key }"
      >
        <div class="kb-line">
          <span class="syn-ref-badge" :class="{ 'is-missing': !src.exists }">[{{ src.ref_key }}]</span>
          <span class="pill pill-info pill-compact">
            {{ SYNTHESIS_KIND_LABELS[src.source_kind] || src.source_kind }}
          </span>
          <span class="small muted">{{ src.source_date }}</span>
        </div>
        <strong>{{ src.source_title }}</strong>
        <div class="syn-source-excerpt">{{ cleanExcerptText(src.source_excerpt) }}</div>
        <div class="kb-line" style="margin-top: auto">
          <button
            v-if="src.exists && src.source_kind === 'summary'"
            type="button"
            class="kb-link"
            @click="openArchiveInTab(src.source_id)"
          >
            打开原日报 ↗
          </button>
          <button
            v-else-if="src.exists && src.source_kind === 'qa'"
            type="button"
            class="kb-link"
            @click="openQaHistorySession(src.source_id)"
          >
            查看原问答 ↗
          </button>
          <button
            v-else-if="src.exists && src.source_kind === 'favorite'"
            type="button"
            class="kb-link"
            @click="switchTab('favorites')"
          >
            前往知识收藏 ↗
          </button>
          <span v-else class="small muted">原记录已删除（已保留来源快照）</span>
          <button
            type="button"
            class="kb-link"
            style="margin-left: auto"
            title="在右侧对照栏加载完整原文并排对照"
            @click="emit('pin-source', src)"
          >
            {{ isSourcePinned(src) ? "📌 已钉对照" : "📌 对照全文" }}
          </button>
        </div>
      </div>
    </div>
  </section>

  <!-- 来源快照预览弹窗（用于收藏来源或已删除来源） -->
  <div v-if="previewSource" class="modal">
    <div class="modal-backdrop" @click="emit('close-preview')"></div>
    <div class="modal-dialog syn-source-dialog" role="dialog" aria-modal="true" aria-label="来源快照预览">
      <div class="modal-header">
        <div class="kb-line">
          <span class="syn-ref-badge" :class="{ 'is-missing': !previewSource.exists }">
            [{{ previewSource.ref_key }}]
          </span>
          <strong>{{ previewSource.source_title }}</strong>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" @click="emit('close-preview')">✕</button>
      </div>
      <div class="syn-source-popover">
        <div class="small muted">
          类型：{{ SYNTHESIS_KIND_LABELS[previewSource.source_kind] || previewSource.source_kind }}
          · 来源：{{ previewSource.source_group_name }}
          · 日期：{{ previewSource.source_date }}
        </div>
        <div class="kb-quote">{{ cleanExcerptText(previewSource.source_excerpt) || "（无摘要快照）" }}</div>
        <div v-if="!previewSource.exists" class="small muted">
          原始记录已被删除，当前显示的是生成整合时保存的来源快照。
        </div>
        <div class="kb-line" style="justify-content: flex-end">
          <button
            v-if="previewSource.exists && previewSource.source_kind === 'favorite'"
            type="button"
            class="btn btn-secondary btn-sm"
            @click="emit('close-preview'); switchTab('favorites')"
          >
            前往知识收藏 ↗
          </button>
          <button type="button" class="btn btn-primary btn-sm" @click="emit('close-preview')">关闭</button>
        </div>
      </div>
    </div>
  </div>
</template>
