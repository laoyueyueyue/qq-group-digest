<script setup>
import { computed } from "vue";
import { store, switchTab } from "@/core/store";
import { getTimezoneBadgeLabel } from "@/core/time";

const navItems = [
  { key: "dashboard", label: "📊 控制台 & 总结" },
  { key: "archives", label: "📚 日报归档阅读" },
  { key: "favorites", label: "⭐ 知识收藏" },
  { key: "syntheses", label: "🧩 知识整合" },
  { key: "profiles", label: "👤 群友画像" },
  { key: "qa_history", label: "🗂️ 历史提问库" },
  { key: "qa", label: "🔍 跨群搜索 & 问答" },
  { key: "import", label: "📋 零风控手动导入" },
  { key: "monitor", label: "📈 模型监控与诊断" },
  { key: "settings", label: "⚙️ 系统与白名单设置" },
];

const onebot = computed(() => store.dashboard?.onebot || null);
const tzBadge = computed(() => getTimezoneBadgeLabel(store.activeTimeZone));
</script>

<template>
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-logo">💬</div>
      <div>
        <div class="brand-title">QQ 群聊总结助手</div>
        <div class="brand-sub">Magpie · DeepSeek 本地版</div>
      </div>
    </div>

    <nav class="nav-list">
      <button
        v-for="item in navItems"
        :key="item.key"
        type="button"
        class="nav-item"
        :class="{ active: store.activeTab === item.key }"
        @click="switchTab(item.key)"
      >
        {{ item.label }}
      </button>
    </nav>

    <div class="sidebar-footer">
      <div class="pill" :class="onebot?.connected ? 'pill-safe' : 'pill-muted'">
        {{ onebot ? (onebot.connected ? "🟢 OneBot: 已连接" : "⚪ OneBot: 未连接") : "OneBot: 检测中..." }}
      </div>
      <div
        class="pill"
        :class="onebot && !onebot.safe_readonly_mode ? 'pill-warn' : 'pill-safe'"
      >
        {{ onebot && !onebot.safe_readonly_mode ? "💬 私聊自动回复: 开启" : "🛡️ 大号只读保护: 开启" }}
      </div>
      <div
        class="pill pill-info"
        title="可在「系统设置」中切换工作时区，无需修改电脑系统时间"
      >
        {{ tzBadge }}
      </div>
    </div>
  </aside>
</template>
