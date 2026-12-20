<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { renderMarkdown } from "@/core/markdown";
import { renderBiographyWithOutline } from "@/core/profiles";

const props = defineProps({
  markdown: { type: String, default: "" },
  title: { type: String, default: "📖 深度人物志" },
  subtitle: { type: String, default: "结合具体情境与本人原话展开的人物小传" },
  fontLarge: { type: Boolean, default: undefined },
});

const emit = defineEmits(["update:fontLarge"]);

const internalFontLarge = ref(false);
const outlineOpen = ref(true);
const activeSectionId = ref("");
const articleEl = ref(null);

const isFontLarge = computed(() =>
  props.fontLarge !== undefined ? Boolean(props.fontLarge) : internalFontLarge.value
);

function toggleFontLarge() {
  const next = !isFontLarge.value;
  internalFontLarge.value = next;
  emit("update:fontLarge", next);
}

const parsed = computed(() => renderBiographyWithOutline(props.markdown, renderMarkdown));
const toc = computed(() => parsed.value.toc);
const showToc = computed(() => toc.value.length >= 2 && outlineOpen.value);

let headingObserver = null;

function setupHeadingObserver() {
  headingObserver?.disconnect();
  headingObserver = null;
  if (typeof window === "undefined" || !("IntersectionObserver" in window)) return;
  if (!articleEl.value || toc.value.length < 2) return;

  const headings = Array.from(articleEl.value.querySelectorAll("h2[id]"));
  if (!headings.length) return;

  headingObserver = new IntersectionObserver(
    (entries) => {
      const visible = entries
        .filter((e) => e.isIntersecting)
        .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
      if (visible.length) {
        activeSectionId.value = visible[0].target.id;
      }
    },
    { rootMargin: "-10% 0px -65% 0px", threshold: 0.01 }
  );
  for (const h of headings) headingObserver.observe(h);
}

function jumpToSection(id) {
  activeSectionId.value = id;
  if (typeof document === "undefined") return;
  const target = articleEl.value?.querySelector(`#${id}`) || document.getElementById(id);
  if (!target) return;
  target.scrollIntoView({ behavior: "smooth", block: "start" });
  target.classList.remove("reader-jump-flash");
  void target.offsetWidth;
  target.classList.add("reader-jump-flash");
  setTimeout(() => target.classList.remove("reader-jump-flash"), 1400);
}

watch(
  toc,
  async (items) => {
    activeSectionId.value = items[0]?.id || "";
    await nextTick();
    setupHeadingObserver();
  },
  { immediate: true }
);

onMounted(() => {
  setupHeadingObserver();
});

onBeforeUnmount(() => {
  headingObserver?.disconnect();
  headingObserver = null;
});
</script>

<template>
  <section class="card prof-bio-section">
    <div class="prof-section-head prof-bio-head">
      <div>
        <h3>{{ title }}</h3>
        <span class="small muted">{{ subtitle }}</span>
      </div>
      <div class="prof-bio-tools">
        <button
          v-if="toc.length >= 2"
          type="button"
          class="btn btn-ghost btn-sm"
          :class="{ 'is-active-tool': outlineOpen }"
          :aria-pressed="outlineOpen"
          @click="outlineOpen = !outlineOpen"
        >
          {{ outlineOpen ? "隐藏目录" : "📑 章节目录" }}
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :class="{ 'is-active-tool': isFontLarge }"
          :aria-pressed="isFontLarge"
          @click="toggleFontLarge"
        >
          {{ isFontLarge ? "标准字号" : "大字号" }}
        </button>
      </div>
    </div>

    <div v-if="!parsed.html" class="small muted prof-bio-empty">
      暂无深度人物志内容
    </div>

    <div v-else class="prof-bio-shell" :class="{ 'has-toc': showToc }">
      <div class="prof-bio-main">
        <article
          ref="articleEl"
          class="prof-bio-article markdown-body"
          :class="{ 'font-lg': isFontLarge }"
          v-html="parsed.html"
        />
      </div>

      <aside v-if="showToc" class="prof-bio-toc" aria-label="人物志章节目录">
        <div class="prof-bio-toc-title">章节目录</div>
        <nav class="prof-bio-toc-list">
          <button
            v-for="item in toc"
            :key="item.id"
            type="button"
            class="prof-bio-toc-item"
            :class="{ active: activeSectionId === item.id }"
            :title="item.title"
            @click="jumpToSection(item.id)"
          >
            <span class="prof-bio-toc-num">{{ item.num }}</span>
            <span class="prof-bio-toc-label">{{ item.title }}</span>
          </button>
        </nav>
      </aside>
    </div>
  </section>
</template>
