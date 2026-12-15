import { reactive } from "vue";
import { openArchiveInTab, openQaHistorySession, openSynthesisInTab, showToast } from "./store";

const MAX_COMPARE_ITEMS = 8;

export const compareStore = reactive({
  open: false,
  items: [],
  activeKey: "", // 留空表示纵向并排展示全部已钉卡片；设为某 key 可快速滚动聚焦
});

export function isComparePinned(key) {
  return compareStore.items.some((item) => item.key === key);
}

export function pinCompareItem(item) {
  if (!item || !item.key) return false;
  const idx = compareStore.items.findIndex((x) => x.key === item.key);
  if (idx >= 0) {
    // 已经钉住：更新内容并展开对照栏聚焦该项
    compareStore.items[idx] = { ...compareStore.items[idx], ...item };
    compareStore.open = true;
    compareStore.activeKey = item.key;
    showToast("该条已在右侧对照栏中，已为你定位", "info");
    return false;
  }
  if (compareStore.items.length >= MAX_COMPARE_ITEMS) {
    compareStore.items.pop();
  }
  compareStore.items.unshift({
    collapsed: false,
    ...item,
  });
  compareStore.open = true;
  compareStore.activeKey = item.key;
  showToast(`已钉住「${item.title || item.badge || "条目"}」到右侧对照栏`, "success");
  return true;
}

export function togglePinCompareItem(item) {
  if (!item || !item.key) return false;
  if (isComparePinned(item.key)) {
    unpinCompareItem(item.key);
    return false;
  }
  return pinCompareItem(item);
}

export function unpinCompareItem(key) {
  const idx = compareStore.items.findIndex((x) => x.key === key);
  if (idx >= 0) {
    compareStore.items.splice(idx, 1);
  }
  if (compareStore.activeKey === key) {
    compareStore.activeKey = compareStore.items[0]?.key || "";
  }
  if (!compareStore.items.length) {
    compareStore.open = false;
  }
}

export function updateCompareItem(key, patch) {
  const idx = compareStore.items.findIndex((x) => x.key === key);
  if (idx < 0) return false;
  compareStore.items[idx] = { ...compareStore.items[idx], ...patch };
  return true;
}

export function toggleCompareItemCollapsed(key) {
  const hit = compareStore.items.find((x) => x.key === key);
  if (hit) hit.collapsed = !hit.collapsed;
}

export function clearCompareItems() {
  compareStore.items.splice(0, compareStore.items.length);
  compareStore.activeKey = "";
  compareStore.open = false;
}

export function setCompareOpen(open) {
  compareStore.open = Boolean(open) && compareStore.items.length > 0;
}

export function jumpToCompareSource(item) {
  const src = item?.sourceAction;
  if (!src) return;
  if (src.type === "archive" && src.id) {
    openArchiveInTab(src.id);
  } else if (src.type === "synthesis" && src.id) {
    openSynthesisInTab(src.id);
  } else if (src.type === "qa" && src.id) {
    openQaHistorySession(src.id);
  }
  if (src.anchorId) {
    setTimeout(() => {
      const el = document.getElementById(src.anchorId);
      if (!el) return;
      for (let node = el; node && node !== document.body; node = node.parentElement) {
        if (node.tagName === "DETAILS") node.open = true;
      }
      el.scrollIntoView({ behavior: "smooth", block: "start" });
      el.classList.add("reader-jump-flash");
      setTimeout(() => el.classList.remove("reader-jump-flash"), 1400);
    }, 260);
  }
}
