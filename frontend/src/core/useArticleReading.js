import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";

/**
 * 为长篇结构化文章（日报归档、跨日报知识整合）提供：
 * - 篇内关键词即时筛选
 * - 一键全折叠 / 全展开（优先折叠话题卡片保留目录标题清单）
 * - 大纲定位跳转 + 双向乒乓「↩ 上一处」返回
 * - 滚动监听自动高亮当前所在章节/条目
 */
export function useArticleReading(articleEl, tocRef) {
  const inPageFilter = ref("");
  const allCollapsed = ref(false);
  const activeOutlineId = ref("");
  const prevScrollY = ref(null);
  let rafId = 0;

  function resetReadingState() {
    inPageFilter.value = "";
    allCollapsed.value = false;
    activeOutlineId.value = "";
    prevScrollY.value = null;
  }

  function updateActiveOutline() {
    rafId = 0;
    const container = articleEl.value;
    const entries = tocRef.value || [];
    if (!container || !entries.length) return;
    let current = "";
    const threshold = 130;
    for (const entry of entries) {
      if (entry.matched === false) continue;
      const el = document.getElementById(entry.id);
      if (!el || el.classList.contains("is-filtered-out")) continue;
      const top = el.getBoundingClientRect().top;
      if (top <= threshold) {
        current = entry.id;
      } else if (!current) {
        current = entry.id;
        break;
      } else {
        break;
      }
    }
    if (current) activeOutlineId.value = current;
  }

  function onScroll() {
    if (rafId) return;
    rafId = window.requestAnimationFrame(updateActiveOutline);
  }

  function scrollToAnchor(id) {
    const target = document.getElementById(id);
    if (!target) return;
    prevScrollY.value = window.scrollY;
    for (let node = target; node && node !== articleEl.value; node = node.parentElement) {
      if (node.tagName === "DETAILS") node.open = true;
    }
    if (target.tagName === "DETAILS") target.open = true;
    activeOutlineId.value = id;
    target.scrollIntoView({ behavior: "smooth", block: "start" });
    target.classList.remove("reader-jump-flash");
    void target.offsetWidth;
    target.classList.add("reader-jump-flash");
    setTimeout(() => target.classList.remove("reader-jump-flash"), 1400);
  }

  function jumpBack() {
    if (prevScrollY.value === null) return;
    const dest = prevScrollY.value;
    prevScrollY.value = window.scrollY;
    window.scrollTo({ top: dest, behavior: "smooth" });
  }

  function toggleAllCollapse() {
    const container = articleEl.value;
    if (!container) return;
    const nextCollapsed = !allCollapsed.value;
    allCollapsed.value = nextCollapsed;

    const topicCards = container.querySelectorAll("details.topic-card");
    if (topicCards.length) {
      // 保留外层章节展开，让所有话题标题收成一屏紧凑清单
      container.querySelectorAll("details.digest-section").forEach((sec) => {
        sec.open = true;
      });
      topicCards.forEach((card) => {
        card.open = !nextCollapsed;
      });
    } else {
      container.querySelectorAll("details").forEach((el) => {
        el.open = !nextCollapsed;
      });
    }
    nextTick(updateActiveOutline);
  }

  onMounted(() => {
    window.addEventListener("scroll", onScroll, { passive: true });
    nextTick(updateActiveOutline);
  });

  onBeforeUnmount(() => {
    window.removeEventListener("scroll", onScroll);
    if (rafId) window.cancelAnimationFrame(rafId);
  });

  return {
    inPageFilter,
    allCollapsed,
    activeOutlineId,
    prevScrollY,
    resetReadingState,
    scrollToAnchor,
    jumpBack,
    toggleAllCollapse,
  };
}
