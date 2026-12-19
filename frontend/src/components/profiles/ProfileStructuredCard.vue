<script setup>
import { PROFILE_DIMENSIONS, getConfidenceMeta, normalizeFieldEntry } from "@/core/profiles";

defineProps({
  profile: { type: Object, required: true },
});
</script>

<template>
  <section class="prof-section card prof-card-panel">
    <div class="prof-section-head">
      <div>
        <h3>🗂️ 结构化档案卡片</h3>
        <span class="small muted">严格区分三档置信度，无据留空不硬编</span>
      </div>
      <div class="prof-conf-legend small">
        <span class="conf-pill conf-fact">🟢 自述事实</span>
        <span class="conf-pill conf-inferred">🟡 线索推断</span>
        <span class="conf-pill conf-unknown">⚪ 暂无依据</span>
      </div>
    </div>

    <!-- 一句话速写 + 特征标签 -->
    <div class="prof-oneliner-box">
      <div class="prof-oneliner-text">
        {{ profile.one_liner || "（暂无一句话速写）" }}
      </div>
      <div v-if="(profile.tags || []).length || (profile.user_tags || []).length" class="prof-tags-bar">
        <span v-for="t in profile.tags || []" :key="`ai-${t}`" class="prof-tag prof-tag-ai">
          # {{ t }}
        </span>
        <span
          v-for="t in profile.user_tags || []"
          :key="`user-${t}`"
          class="prof-tag prof-tag-user"
          title="用户自定义标签（增量更新永不覆盖）"
        >
          🏷️ {{ t }}
        </span>
      </div>
    </div>

    <!-- 5 大维度卡片网格 -->
    <div class="prof-dim-grid">
      <div v-for="dim in PROFILE_DIMENSIONS" :key="dim.key" class="prof-dim-card">
        <div class="prof-dim-title">{{ dim.icon }} {{ dim.label }}</div>
        <div class="prof-dim-fields">
          <div
            v-for="f in dim.fields"
            :key="f.key"
            class="prof-field-row"
            :class="getConfidenceMeta(normalizeFieldEntry(profile.card, dim.key, f.key).confidence).cls"
          >
            <div class="prof-field-head">
              <span class="prof-field-label">{{ f.label }}</span>
              <span
                class="conf-pill"
                :class="getConfidenceMeta(normalizeFieldEntry(profile.card, dim.key, f.key).confidence).cls"
              >
                {{ getConfidenceMeta(normalizeFieldEntry(profile.card, dim.key, f.key).confidence).dot }}
                {{ getConfidenceMeta(normalizeFieldEntry(profile.card, dim.key, f.key).confidence).label }}
              </span>
            </div>

            <div class="prof-field-value">
              <template v-if="normalizeFieldEntry(profile.card, dim.key, f.key).value">
                {{ normalizeFieldEntry(profile.card, dim.key, f.key).value }}
              </template>
              <span v-else class="muted small">暂无依据</span>
            </div>

            <div
              v-if="normalizeFieldEntry(profile.card, dim.key, f.key).evidence || normalizeFieldEntry(profile.card, dim.key, f.key).basis"
              class="prof-field-evidence small muted"
            >
              <div v-if="normalizeFieldEntry(profile.card, dim.key, f.key).evidence">
                📎 {{ normalizeFieldEntry(profile.card, dim.key, f.key).evidence }}
              </div>
              <div v-if="normalizeFieldEntry(profile.card, dim.key, f.key).basis">
                💡 {{ normalizeFieldEntry(profile.card, dim.key, f.key).basis }}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
