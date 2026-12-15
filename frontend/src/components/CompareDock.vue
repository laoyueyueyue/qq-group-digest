<script setup>
import { nextTick, watch } from "vue";
import {
  clearCompareItems,
  compareStore,
  jumpToCompareSource,
  setCompareOpen,
  toggleCompareItemCollapsed,
  unpinCompareItem,
} from "@/core/reading";
import { showToast, store } from "@/core/store";
import { copyToClipboard } from "@/core/utils";

function focusCard(key) {
  compareStore.activeKey = key;
  const hit = compareStore.items.find((x) => x.key === key);
  if (hit) hit.collapsed = false;
  nextTick(() => {
    const el = document.getElementById(`cmp-card-${encodeKey(key)}`);
    el?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  });
}

function encodeKey(key) {
  return String(key || "").replace(/[^a-zA-Z0-9_-]/g, "_");
}

async function copyCard(item) {
  const text = item.plainText || item.title || "";
  const ok = await copyToClipboard(text);
  showToast(ok ? "已复制该条内容" : "复制失败", ok ? "success" : "error");
}

function onBodyClick(item, ev) {
  if (typeof item.onContentClick === "function") {
    item.onContentClick(ev);
  }
}

watch(
  () => compareStore.activeKey,
  (key) => {
    if (!key || !compareStore.open) return;
    nextTick(() => {
      const el = document.getElementById(`cmp-card-${encodeKey(key)}`);
      el?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    });
  }
);
</script>

<template>
  <!-- 收起态悬浮胶囊：保留已钉条目，随时一键恢复并排对照 -->
  <button
    v-if="compareStore.items.length && !compareStore.open"
    type="button"
    class="compare-reopen-fab"
    title="展开右侧并排对照栏"
    @click="setCompareOpen(true)"
  >
    📌 对照栏 ({{ compareStore.items.length }})
  </button>

  <!-- 展开态：右侧真分屏并排对照栏 -->
  <aside
    v-if="compareStore.open && compareStore.items.length"
    class="compare-dock"
    aria-label="并排对照栏"
  >
    <div class="compare-dock-head">
      <div class="compare-dock-title">
        <strong>📌 并排对照</strong>
        <span class="pill pill-info pill-compact">{{ compareStore.items.length }} 条</span>
      </div>
      <div class="compare-dock-head-actions">
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :title="store.zenMode ? '显示左侧导航栏' : '隐藏左侧导航栏，获得更大双栏空间'"
          @click="store.zenMode = !store.zenMode"
        >
          {{ store.zenMode ? "显示侧栏" : "宽屏双栏" }}
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          title="收起对照栏（保留已钉条目）"
          @click="setCompareOpen(false)"
        >
          收起
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          title="清空全部已钉对照"
          @click="clearCompareItems"
        >
          清空
        </button>
      </div>
    </div>

    <!-- 多条速切条 -->
    <div v-if="compareStore.items.length > 1" class="compare-dock-pills">
      <button
        v-for="item in compareStore.items"
        :key="item.key"
        type="button"
        class="compare-dock-pill"
        :class="{ active: compareStore.activeKey === item.key }"
        :title="item.title"
        @click="focusCard(item.key)"
      >
        <span v-if="item.badge" class="compare-pill-badge">{{ item.badge }}</span>
        <span class="compare-pill-label">{{ item.title }}</span>
      </button>
    </div>

    <div class="compare-dock-body">
      <article
        v-for="item in compareStore.items"
        :id="'cmp-card-' + encodeKey(item.key)"
        :key="item.key"
        class="compare-card"
        :class="{ 'is-active': compareStore.activeKey === item.key }"
      >
        <header class="compare-card-head">
          <div class="compare-card-meta-wrap">
            <div class="kb-line" style="gap: 6px;">
              <span v-if="item.badge" class="pill pill-info pill-compact">{{ item.badge }}</span>
              <span v-if="item.meta" class="small muted">{{ item.meta }}</span>
            </div>
            <h4 class="compare-card-title">{{ item.title }}</h4>
          </div>
          <div class="compare-card-actions">
            <button
              v-if="item.sourceAction"
              type="button"
              class="kb-link"
              title="跳回原文位置"
              @click="jumpToCompareSource(item)"
            >
              定位 ↗
            </button>
            <button
              type="button"
              class="kb-link"
              title="复制纯文本"
              @click="copyCard(item)"
            >
              复制
            </button>
            <button
              type="button"
              class="kb-link"
              @click="toggleCompareItemCollapsed(item.key)"
            >
              {{ item.collapsed ? "展开" : "收起" }}
            </button>
            <button
              type="button"
              class="kb-link kb-error"
              title="从对照栏移除"
              @click="unpinCompareItem(item.key)"
            >
              ✕
            </button>
          </div>
        </header>

        <div
          v-if="!item.collapsed"
          class="compare-card-content digest-body"
          @click="onBodyClick(item, $event)"
          v-html="item.html"
        />
      </article>
    </div>
  </aside>
</template>
