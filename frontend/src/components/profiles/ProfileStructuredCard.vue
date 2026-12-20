<script setup>
import { computed, ref, watch } from "vue";
import {
  PROFILE_DIMENSIONS,
  getConfidenceMeta,
  normalizeFieldEntry,
  parseFieldEvidenceItems,
} from "@/core/profiles";

const props = defineProps({
  profile: { type: Object, required: true },
});

const expandedFields = ref(new Set());

watch(
  () => [props.profile?.id, props.profile?.sender_id, props.profile?.updated_at],
  () => {
    expandedFields.value = new Set();
  }
);

function buildSection(dim) {
  const knownFields = [];
  const unknownFields = [];
  for (const f of dim.fields) {
    const entry = normalizeFieldEntry(props.profile?.card, dim.key, f.key);
    const fullKey = `${dim.key}.${f.key}`;
    if (entry.value && entry.confidence !== "unknown") {
      knownFields.push({
        key: f.key,
        fullKey,
        label: f.label,
        entry,
        confMeta: getConfidenceMeta(entry.confidence),
        evidenceItems: parseFieldEvidenceItems(entry),
      });
    } else {
      unknownFields.push({ key: f.key, fullKey, label: f.label });
    }
  }
  return {
    ...dim,
    knownFields,
    unknownFields,
  };
}

const sections = computed(() => PROFILE_DIMENSIONS.map(buildSection));
const basicSection = computed(() => sections.value.find((s) => s.key === "basic_info") || null);
const detailSections = computed(() => sections.value.filter((s) => s.key !== "basic_info"));

const toggleableFieldKeys = computed(() => {
  const keys = [];
  for (const sec of sections.value) {
    for (const f of sec.knownFields) {
      if (f.evidenceItems.length > 0) keys.push(f.fullKey);
    }
  }
  return keys;
});

const allExpanded = computed(
  () =>
    toggleableFieldKeys.value.length > 0 &&
    toggleableFieldKeys.value.every((k) => expandedFields.value.has(k))
);

function isExpanded(fullKey) {
  return expandedFields.value.has(fullKey);
}

function toggleField(fullKey) {
  const next = new Set(expandedFields.value);
  if (next.has(fullKey)) next.delete(fullKey);
  else next.add(fullKey);
  expandedFields.value = next;
}

function toggleAllEvidence() {
  if (allExpanded.value) {
    expandedFields.value = new Set();
  } else {
    expandedFields.value = new Set(toggleableFieldKeys.value);
  }
}

defineExpose({
  expandedFields,
  toggleableFieldKeys,
  allExpanded,
  toggleField,
  toggleAllEvidence,
});
</script>

<template>
  <section class="prof-section card prof-card-panel">
    <div class="prof-section-head">
      <div>
        <h3>🗂️ 结构化档案卡片</h3>
        <span class="small muted">严格区分置信度，原话依据默认折叠按需展开</span>
      </div>
      <div class="prof-card-head-right">
        <div class="prof-conf-legend small">
          <span class="conf-pill conf-fact">🟢 自述事实</span>
          <span class="conf-pill conf-inferred">🟡 线索推断</span>
        </div>
        <button
          v-if="toggleableFieldKeys.length > 0"
          type="button"
          class="btn btn-ghost btn-sm prof-toggle-all-btn"
          :aria-pressed="allExpanded"
          @click="toggleAllEvidence"
        >
          {{ allExpanded ? "收起全部依据 ▴" : "展开全部依据 ▾" }}
        </button>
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

    <!-- 基础信息：横向紧凑 Infobox 信息铭牌 -->
    <div v-if="basicSection" class="prof-infobox" :class="{ 'is-empty': !basicSection.knownFields.length }">
      <div class="prof-infobox-head">
        <span class="prof-infobox-kicker">{{ basicSection.icon }} {{ basicSection.label }}</span>
        <span v-if="!basicSection.knownFields.length" class="prof-dim-missing is-inline">
          未提及：{{ basicSection.unknownFields.map((f) => f.label).join("、") }}
        </span>
      </div>

      <div v-if="basicSection.knownFields.length" class="prof-infobox-grid">
        <div
          v-for="f in basicSection.knownFields"
          :key="f.key"
          class="prof-infobox-item"
          :class="f.confMeta.cls"
        >
          <div class="prof-infobox-item-top">
            <span class="prof-infobox-label">{{ f.label }}</span>
            <span class="conf-pill conf-pill-xs" :class="f.confMeta.cls" :title="f.confMeta.label">
              {{ f.confMeta.dot }} {{ f.confMeta.label }}
            </span>
          </div>
          <div class="prof-infobox-value">{{ f.entry.value }}</div>
          <button
            v-if="f.evidenceItems.length"
            type="button"
            class="prof-ev-trigger"
            :class="{ active: isExpanded(f.fullKey) }"
            :aria-expanded="isExpanded(f.fullKey)"
            @click="toggleField(f.fullKey)"
          >
            📎 {{ f.evidenceItems.length }} 条依据 {{ isExpanded(f.fullKey) ? "▴" : "▾" }}
          </button>
          <div v-if="f.evidenceItems.length && isExpanded(f.fullKey)" class="prof-field-evidence">
            <div
              v-for="(ev, idx) in f.evidenceItems"
              :key="idx"
              class="prof-field-ev-item"
              :class="ev.kind === 'basis' ? 'is-basis' : 'is-quote'"
            >
              <span class="prof-ev-icon" aria-hidden="true">{{ ev.kind === "basis" ? "💡" : "📎" }}</span>
              <span class="prof-ev-content">
                <span v-if="ev.date" class="prof-ev-date">{{ ev.date }}</span>
                <span>{{ ev.text }}</span>
              </span>
            </div>
          </div>
        </div>
      </div>

      <div
        v-if="basicSection.knownFields.length && basicSection.unknownFields.length"
        class="prof-dim-missing"
      >
        未提及：{{ basicSection.unknownFields.map((f) => f.label).join("、") }}
      </div>
    </div>

    <!-- 其余 4 大维度：2 列宽卡网格 -->
    <div class="prof-dim-grid">
      <div
        v-for="dim in detailSections"
        :key="dim.key"
        class="prof-dim-card"
        :class="{ 'is-empty': !dim.knownFields.length }"
      >
        <div class="prof-dim-title">
          <span>{{ dim.icon }} {{ dim.label }}</span>
          <span class="prof-dim-count">{{ dim.knownFields.length }}/{{ dim.fields.length }}</span>
        </div>

        <div v-if="dim.knownFields.length" class="prof-dim-fields">
          <div
            v-for="f in dim.knownFields"
            :key="f.key"
            class="prof-field-row"
            :class="f.confMeta.cls"
          >
            <div class="prof-field-head">
              <span class="prof-field-label">{{ f.label }}</span>
              <div class="prof-field-controls">
                <span class="conf-pill conf-pill-xs" :class="f.confMeta.cls">
                  {{ f.confMeta.dot }} {{ f.confMeta.label }}
                </span>
                <button
                  v-if="f.evidenceItems.length"
                  type="button"
                  class="prof-ev-trigger"
                  :class="{ active: isExpanded(f.fullKey) }"
                  :aria-expanded="isExpanded(f.fullKey)"
                  @click="toggleField(f.fullKey)"
                >
                  📎 {{ f.evidenceItems.length }} 条依据 {{ isExpanded(f.fullKey) ? "▴" : "▾" }}
                </button>
              </div>
            </div>

            <div class="prof-field-value">
              {{ f.entry.value }}
            </div>

            <div v-if="f.evidenceItems.length && isExpanded(f.fullKey)" class="prof-field-evidence">
              <div
                v-for="(ev, idx) in f.evidenceItems"
                :key="idx"
                class="prof-field-ev-item"
                :class="ev.kind === 'basis' ? 'is-basis' : 'is-quote'"
              >
                <span class="prof-ev-icon" aria-hidden="true">{{ ev.kind === "basis" ? "💡" : "📎" }}</span>
                <span class="prof-ev-content">
                  <span v-if="ev.date" class="prof-ev-date">{{ ev.date }}</span>
                  <span>{{ ev.text }}</span>
                </span>
              </div>
            </div>
          </div>
        </div>

        <div v-if="dim.unknownFields.length" class="prof-dim-missing">
          未提及：{{ dim.unknownFields.map((f) => f.label).join("、") }}
        </div>
      </div>
    </div>
  </section>
</template>
