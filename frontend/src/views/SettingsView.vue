<script setup>
import { computed, inject, onMounted, reactive, ref } from "vue";
import { batchKey } from "@/core/ocrBatch";
import { invalidateMiniIndex } from "@/core/profileMini";
import { useProfileTask } from "@/core/useProfileTask";
import { api, apiJson } from "@/core/api";
import { loadDashboard, openMemberPicker, showToast, store } from "@/core/store";
import { copyToClipboard, parseNumberOr, parseSenderList } from "@/core/utils";

const profileDefaults = {
  auto_profile_enabled: false, auto_profile_frequency: "weekly", auto_profile_weekday: 6,
  auto_profile_hour: 2, auto_profile_minute: 30, auto_profile_min_new_msgs: 15,
  auto_profile_max_members_per_run: 10, auto_profile_model: "workbuddy/deepseek-v4.1-flash",
};
const refreshSummary = ref("");
const { task: refreshTask, start: startRefresh, cancel: cancelRefresh } = useProfileTask(t => {
  refreshSummary.value = t.message + " · " + (t.result?.tokens_used || 0).toLocaleString() + " Token";
});
const loading = ref(false);
const saving = ref(false);
const fetchingModels = ref(false);
const testingLlm = ref(false);
const testingAsr = ref(false);
const loadingAsrStatus = ref(false);
const asrStatus = ref(null);
const batch = inject(batchKey, null);
const ocrStatus = ref(null);
const loadingOcrStatus = ref(false);
const ocrInstallCmd = ".venv\\Scripts\\python.exe -m pip install -r requirements-ocr.txt";
const fetchedModels = ref([]);
const pendingMapPromptReset = ref(null);

const asrDefaults = {
  mode: "disabled",
  local_engine: "faster_whisper",
  local_model: "small",
  local_device: "auto",
  local_compute_type: "int8",
  language: "zh",
  api_base_url: "",
  api_key: "",
  api_model: "FunAudioLLM/SenseVoiceSmall",
  timeout_seconds: 60,
  max_concurrency: 1,
  max_audio_duration_sec: 600,
};

const form = reactive({
  timezone: "Asia/Shanghai",
  llm: {
    base_url: "http://127.0.0.1:3425/v1",
    api_key: "magpie-local",
    model: "deepseek-chat",
    map_model: "",
    chunk_max_chars: 12000,
    silence_split_minutes: 20,
    temperature: 0.3,
    timeout_seconds: 300,
    max_retries: 3,
  },
  onebot: {
    safe_readonly_mode: true,
    mode: "reverse_ws",
    forward_ws_url: "ws://127.0.0.1:3001",
    access_token: "",
    admins_text: "",
    pull_history_count: 80,
    pull_max_count: 10000,
    pull_page_delay_sec: 1.2,
    auto_pull_history_on_connect: false,
  },
  schedule: {
    ...profileDefaults,
    retention_days: 15,
    backup_reminder_days: 15,
    backup_reminder_enabled: true,
    cleanup_hour: 3,
    auto_summary_enabled: false,
    auto_summary_hour: 23,
    auto_summary_minute: 0,
  },
  asr: { ...asrDefaults },
  ocr: { enabled: false, include_in_summary: false },
  whitelist_groups: [],
  summary_prompt: "",
});

const stylePresets = computed(() => store.meta.style_presets || []);
const timezonePresets = computed(() => store.meta.timezone_presets || []);

async function loadSettings() {
  loading.value = true;
  try {
    const cfg = await api("/api/config");
    pendingMapPromptReset.value = null;
    store.activeTimeZone = cfg.timezone || "Asia/Shanghai";

    form.timezone = cfg.timezone || "Asia/Shanghai";
    Object.assign(form.llm, {
      base_url: cfg.llm.base_url,
      api_key: cfg.llm.api_key,
      model: cfg.llm.model,
      map_model: cfg.llm.map_model || "",
      chunk_max_chars: cfg.llm.chunk_max_chars,
      silence_split_minutes: cfg.llm.silence_split_minutes,
      temperature: cfg.llm.temperature,
      timeout_seconds: cfg.llm.timeout_seconds ?? 300,
      max_retries: cfg.llm.max_retries,
    });
    Object.assign(form.onebot, {
      safe_readonly_mode: cfg.onebot.safe_readonly_mode,
      mode: cfg.onebot.mode,
      forward_ws_url: cfg.onebot.forward_ws_url,
      access_token: cfg.onebot.access_token,
      admins_text: (cfg.onebot.admin_qqs || []).join(","),
      pull_history_count: cfg.onebot.pull_history_count,
      pull_max_count: cfg.onebot.pull_max_count ?? 10000,
      pull_page_delay_sec: cfg.onebot.pull_page_delay_sec ?? 1.2,
      auto_pull_history_on_connect: cfg.onebot.auto_pull_history_on_connect,
    });
    for (const [key, fallback] of Object.entries(profileDefaults)) {
      form.schedule[key] = cfg.schedule[key] ?? fallback;
    }
    Object.assign(form.schedule, {
      retention_days: cfg.schedule.retention_days,
      backup_reminder_days: cfg.schedule.backup_reminder_days ?? 15,
      backup_reminder_enabled: cfg.schedule.backup_reminder_enabled ?? true,
      cleanup_hour: cfg.schedule.cleanup_hour,
      auto_summary_enabled: cfg.schedule.auto_summary_enabled,
      auto_summary_hour: cfg.schedule.auto_summary_hour,
      auto_summary_minute: cfg.schedule.auto_summary_minute,
    });
    Object.assign(form.asr, asrDefaults, cfg.asr || {});
    form.ocr.enabled = cfg.ocr?.enabled === true;
    form.ocr.include_in_summary = cfg.ocr?.include_in_summary === true;
    form.whitelist_groups = (cfg.whitelist_groups || []).map((g) => ({
      group_id: g.group_id || "",
      name: g.name || "",
      custom_focus: g.custom_focus || "",
      summary_style: g.summary_style || "auto",
      enabled: g.enabled !== false,
      save_images: g.save_images !== false,
      save_audio: g.save_audio !== false,
      auto_profile: Boolean(g.auto_profile),
      auto_summary: g.auto_summary !== false,
      senders_text: (g.allowed_senders || []).join(", "),
      blocked_text: (g.blocked_senders || []).join(", "),
      featured_text: (g.featured_senders || []).join(", "),
    }));
    form.summary_prompt = cfg.summary_prompt || "";
  } catch (err) {
    showToast(`加载配置失败: ${err.message}`, "error");
  } finally {
    loading.value = false;
  }
}

function addGroupRow() {
  form.whitelist_groups.push({
    group_id: "",
    name: "",
    custom_focus: "",
    summary_style: "auto",
    enabled: true,
    save_images: true,
    save_audio: true,
    auto_profile: false,
    auto_summary: true,
    senders_text: "",
    blocked_text: "",
    featured_text: "",
  });
}

function removeGroupRow(idx) {
  form.whitelist_groups.splice(idx, 1);
}

function openPickerForRow(row, featured = false, blockTab = false) {
  const gid = row.group_id.trim();
  if (!gid) {
    showToast("请先填写 QQ 群号再勾选成员", "error");
    return;
  }
  const field = featured ? "featured_text" : "senders_text";
  openMemberPicker({
    mode: "settings",
    featured,
    groupId: gid,
    groupName: row.name.trim() || `群${gid}`,
    initialSelected: parseSenderList(row[field]),
    initialBlocked: parseSenderList(row.blocked_text),
    blockTab,
    onConfirm: (list, blocked) => {
      row[field] = list.join(", ");
      if (!featured) row.blocked_text = blocked.join(", ");
    },
  });
}

async function copyReverseUrl() {
  const ok = await copyToClipboard("ws://127.0.0.1:8000/onebot/v11/ws");
  showToast(ok ? "已复制到剪贴板" : "复制失败", ok ? "success" : "error");
}

async function fetchModels() {
  fetchingModels.value = true;
  try {
    const res = await apiJson("/api/llm/models", "POST", {
      base_url: form.llm.base_url.trim(),
      api_key: form.llm.api_key,
    });
    fetchedModels.value = res.models || [];
    showToast(
      `成功拉取 ${fetchedModels.value.length} 个可用模型，点击下方标签可分别选用主模型与 Map 提炼模型`,
      "success"
    );
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    fetchingModels.value = false;
  }
}

async function testLlm() {
  testingLlm.value = true;
  try {
    const res = await apiJson("/api/llm/test", "POST", {
      base_url: form.llm.base_url.trim(),
      api_key: form.llm.api_key,
      model: form.llm.model.trim(),
    });
    showToast(`连接成功！模型 ${res.model} 回复「${res.reply}」，耗时 ${res.duration_ms}ms`, "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    testingLlm.value = false;
  }
}

async function loadOcrStatus() {
  if (loadingOcrStatus.value) return;
  loadingOcrStatus.value = true;
  try {
    ocrStatus.value = await api("/api/ocr/status");
  } catch {
    ocrStatus.value = null;
  } finally {
    loadingOcrStatus.value = false;
  }
}

async function loadAsrStatus() {
  loadingAsrStatus.value = true;
  try {
    asrStatus.value = await api("/api/asr/status");
  } catch (_) {
    asrStatus.value = null;
  } finally {
    loadingAsrStatus.value = false;
  }
}

async function copyInstallCmd(cmd) {
  const ok = await copyToClipboard(cmd);
  showToast(ok ? `已复制安装命令：${cmd}` : "复制失败", ok ? "success" : "error");
}

async function testAsr() {
  testingAsr.value = true;
  try {
    const res = await apiJson("/api/asr/test", "POST", {
      mode: form.asr.mode,
      local_engine: form.asr.local_engine,
      local_model: form.asr.local_model.trim() || "small",
      local_device: form.asr.local_device,
      local_compute_type: form.asr.local_compute_type,
      language: form.asr.language.trim(),
      api_base_url: form.asr.api_base_url.trim(),
      api_key: form.asr.api_key,
      api_model: form.asr.api_model.trim() || "FunAudioLLM/SenseVoiceSmall",
      timeout_seconds: parseNumberOr(form.asr.timeout_seconds, 60),
    });
    showToast(res.message || `语音转写测试成功（耗时 ${res.duration_ms}ms）`, "success");
    await loadAsrStatus();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    testingAsr.value = false;
  }
}

async function resetPrompt() {
  try {
    const res = await api("/api/config/default-prompt");
    form.summary_prompt = res.summary_prompt;
    if (res.map_prompt) pendingMapPromptReset.value = res.map_prompt;
    showToast("已填入最新推荐内参模板（含分段提炼 Prompt），记得点击右上角「保存全部设置」生效！", "success");
  } catch (err) {
    showToast(`获取默认模板失败: ${err.message}`, "error");
  }
}

async function saveConfig() {
  saving.value = true;
  try {
    const groups = [];
    for (const r of form.whitelist_groups) {
      const gid = r.group_id.trim();
      if (!gid) continue;
      groups.push({
        group_id: gid,
        name: r.name.trim() || `群${gid}`,
        custom_focus: r.custom_focus.trim(),
        summary_style: r.summary_style || "auto",
        enabled: Boolean(r.enabled),
        save_images: Boolean(r.save_images),
        save_audio: Boolean(r.save_audio),
        auto_summary: Boolean(r.auto_summary),
        auto_profile: Boolean(r.auto_profile),
        allowed_senders: parseSenderList(r.senders_text),
        blocked_senders: parseSenderList(r.blocked_text),
        featured_senders: parseSenderList(r.featured_text),
      });
    }

    const adminList = form.onebot.admins_text
      .split(/[,，\s]+/)
      .map((s) => s.trim())
      .filter(Boolean);

    const payload = {
      timezone: form.timezone || "Asia/Shanghai",
      llm: {
        base_url: form.llm.base_url.trim(),
        api_key: form.llm.api_key,
        model: form.llm.model.trim(),
        map_model: form.llm.map_model.trim(),
        chunk_max_chars: parseNumberOr(form.llm.chunk_max_chars, 12000),
        silence_split_minutes: parseNumberOr(form.llm.silence_split_minutes, 20),
        temperature: parseNumberOr(form.llm.temperature, 0.3),
        timeout_seconds: parseNumberOr(form.llm.timeout_seconds, 300),
        max_retries: parseNumberOr(form.llm.max_retries, 3),
      },
      onebot: {
        safe_readonly_mode: Boolean(form.onebot.safe_readonly_mode),
        mode: form.onebot.mode,
        forward_ws_url: form.onebot.forward_ws_url.trim(),
        access_token: form.onebot.access_token.trim(),
        admin_qqs: adminList,
        pull_history_count: parseNumberOr(form.onebot.pull_history_count, 80),
        pull_max_count: parseNumberOr(form.onebot.pull_max_count, 10000),
        pull_page_delay_sec: parseNumberOr(form.onebot.pull_page_delay_sec, 1.2),
        auto_pull_history_on_connect: Boolean(form.onebot.auto_pull_history_on_connect),
      },
      schedule: {
        ...Object.fromEntries(Object.keys(profileDefaults).map(key => [key, form.schedule[key]])),
        retention_days: parseNumberOr(form.schedule.retention_days, 15),
        backup_reminder_days: parseNumberOr(form.schedule.backup_reminder_days, 15),
        backup_reminder_enabled: Boolean(form.schedule.backup_reminder_enabled),
        cleanup_hour: parseNumberOr(form.schedule.cleanup_hour, 3),
        auto_summary_enabled: Boolean(form.schedule.auto_summary_enabled),
        auto_summary_hour: parseNumberOr(form.schedule.auto_summary_hour, 23),
        auto_summary_minute: parseNumberOr(form.schedule.auto_summary_minute, 0),
      },
      ocr: { ...form.ocr },
      asr: {
        mode: form.asr.mode || "disabled",
        local_engine: form.asr.local_engine || "faster_whisper",
        local_model: form.asr.local_model.trim() || "small",
        local_device: form.asr.local_device || "auto",
        local_compute_type: form.asr.local_compute_type || "int8",
        language: form.asr.language.trim(),
        api_base_url: form.asr.api_base_url.trim(),
        api_key: form.asr.api_key,
        api_model: form.asr.api_model.trim() || "FunAudioLLM/SenseVoiceSmall",
        timeout_seconds: parseNumberOr(form.asr.timeout_seconds, 60),
        max_concurrency: parseNumberOr(form.asr.max_concurrency, 1),
        max_audio_duration_sec: parseNumberOr(form.asr.max_audio_duration_sec, 600),
      },
      whitelist_groups: groups,
      summary_prompt: form.summary_prompt,
    };
    if (pendingMapPromptReset.value !== null) {
      payload.map_prompt = pendingMapPromptReset.value;
    }

    await apiJson("/api/config", "PATCH", payload);
    invalidateMiniIndex();
    pendingMapPromptReset.value = null;
    showToast("设置已保存并立即生效！", "success");
    await loadSettings();
    loadOcrStatus();
    await loadAsrStatus();
    await loadDashboard();
  } catch (err) {
    showToast(`保存失败: ${err.message}`, "error");
  } finally {
    saving.value = false;
  }
}

onMounted(() => {
  loadSettings();
  loadOcrStatus();
  loadAsrStatus();
});
</script>

<template>
  <section class="tab-panel active">
    <div class="page-header">
      <div>
        <h1>系统配置与白名单管理</h1>
        <p class="muted">修改后点击右上角「保存全部设置」立即生效，无需重启程序。</p>
      </div>
      <button type="button" class="btn btn-primary" :disabled="saving || loading" @click="saveConfig">
        {{ saving ? "⏳ 保存中..." : "💾 保存全部设置" }}
      </button>
    </div>

    <!-- 1. Magpie / LLM -->
    <div class="card">
      <h3>1. Magpie / DeepSeek 模型接口</h3>
      <div class="form-row">
        <div class="field flex-1">
          <label>API Base URL（Magpie 本地默认 <code>http://127.0.0.1:3425/v1</code>）</label>
          <input v-model="form.llm.base_url" type="text" />
        </div>
        <div class="field flex-1">
          <label>API Key（本地 Magpie 无鉴权时可保留默认）</label>
          <input v-model="form.llm.api_key" type="password" />
        </div>
      </div>

      <div class="form-row">
        <div class="field flex-1">
          <label>主模型 / 终稿模型（负责单段总结、Reduce 合并终稿与历史记录问答）</label>
          <div class="input-with-btn">
            <input v-model="form.llm.model" type="text" list="fetched-models-datalist" />
            <datalist id="fetched-models-datalist">
              <option v-for="m in fetchedModels" :key="m" :value="m"></option>
            </datalist>
            <button
              type="button"
              class="btn btn-secondary"
              :disabled="fetchingModels"
              @click="fetchModels"
            >
              {{ fetchingModels ? "拉取中..." : "🔄 拉取模型" }}
            </button>
            <button type="button" class="btn btn-ghost" :disabled="testingLlm" @click="testLlm">
              {{ testingLlm ? "测试中..." : "⚡ 测试连接" }}
            </button>
          </div>
          <div v-if="fetchedModels.length" class="chips-wrap">
            <span
              v-for="m in fetchedModels.slice(0, 24)"
              :key="`main_${m}`"
              class="model-chip"
              @click="form.llm.model = m"
            >
              {{ m }}
            </span>
          </div>
        </div>
      </div>

      <div class="form-row">
        <div class="field flex-1">
          <label>
            Map 分段提炼模型（可选，留空 = 与主模型一致；推荐填 <code>deepseek-chat</code> 等便宜快模型，长群聊可省 80%+ 旗舰额度）
          </label>
          <div class="input-with-btn">
            <input
              v-model="form.llm.map_model"
              type="text"
              list="fetched-models-datalist"
              placeholder="留空表示与主模型相同（推荐填入 DeepSeek 等快模型负责分段提炼）"
            />
            <button type="button" class="btn btn-ghost btn-sm" @click="form.llm.map_model = ''">
              清空
            </button>
          </div>
          <div v-if="fetchedModels.length" class="chips-wrap">
            <span
              v-for="m in fetchedModels.slice(0, 24)"
              :key="`map_${m}`"
              class="model-chip"
              @click="form.llm.map_model = m"
            >
              {{ m }}
            </span>
          </div>
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label>单段最大字符数（超出自动分段 Map-Reduce）</label>
          <input v-model.number="form.llm.chunk_max_chars" type="number" min="3000" max="60000" />
        </div>
        <div class="field">
          <label>冷场切段阈值（分钟）</label>
          <input v-model.number="form.llm.silence_split_minutes" type="number" min="5" max="180" />
        </div>
        <div class="field">
          <label>温度 (Temperature)</label>
          <input v-model.number="form.llm.temperature" type="number" step="0.1" min="0" max="2" />
        </div>
        <div class="field">
          <label>单次请求超时（秒）</label>
          <input v-model.number="form.llm.timeout_seconds" type="number" min="15" max="900" />
        </div>
        <div class="field">
          <label>失败重试次数</label>
          <input v-model.number="form.llm.max_retries" type="number" min="1" max="6" />
        </div>
      </div>
    </div>

    <!-- 2. OneBot / 安全模式 -->
    <div class="card">
      <h3>2. QQ / NapCatQQ (OneBot v11) 接入与大号保护</h3>
      <div class="safe-box">
        <label class="checkbox-label">
          <input v-model="form.onebot.safe_readonly_mode" type="checkbox" />
          <span><strong>🛡️ 开启「大号安全只读模式」（强烈推荐大号保持开启）</strong></span>
        </label>
        <p class="muted small">
          开启后，程序<strong>绝不调用任何 QQ 发消息接口</strong>，只在后台静默收集白名单群消息，最大程度降低大号风控风险；
          所有总结与问答直接在当前本地网页操作查看。仅当你使用小号或确认需要 QQ 私聊回复时，再关闭此项。
        </p>
      </div>

      <div class="form-row" style="margin-top: 14px;">
        <div class="field">
          <label>WebSocket 连接模式</label>
          <select v-model="form.onebot.mode">
            <option value="reverse_ws">反向 WS（推荐：NapCat 连本程序）</option>
            <option value="forward_ws">正向 WS（本程序主动连 NapCat）</option>
          </select>
        </div>
        <div class="field flex-1">
          <label>反向 WS 接入地址（填到 NapCatQQ WebSocket 客户端）</label>
          <div class="input-with-btn">
            <input type="text" readonly value="ws://127.0.0.1:8000/onebot/v11/ws" />
            <button type="button" class="btn btn-ghost btn-sm" @click="copyReverseUrl">复制</button>
          </div>
        </div>
      </div>

      <div class="form-row">
        <div class="field flex-1">
          <label>正向 WS 地址（仅正向模式生效）</label>
          <input v-model="form.onebot.forward_ws_url" type="text" />
        </div>
        <div class="field flex-1">
          <label>Access Token（可选，与 NapCat 保持一致）</label>
          <input v-model="form.onebot.access_token" type="text" placeholder="留空表示不校验" />
        </div>
      </div>

      <div class="form-row">
        <div class="field flex-1">
          <label>管理员 QQ 号（多个用英文逗号隔开，仅允许这些人私聊发指令）</label>
          <input v-model="form.onebot.admins_text" type="text" placeholder="例如：12345678,87654321" />
        </div>
        <div class="field" style="max-width: 155px;">
          <label>分页每页条数</label>
          <input v-model.number="form.onebot.pull_history_count" type="number" min="20" max="200" />
        </div>
        <div class="field" style="max-width: 175px;">
          <label>单次补抓上限（条）</label>
          <input v-model.number="form.onebot.pull_max_count" type="number" min="80" max="10000" />
        </div>
        <div class="field" style="max-width: 155px;">
          <label>每页节流间隔（秒）</label>
          <input
            v-model.number="form.onebot.pull_page_delay_sec"
            type="number"
            step="0.1"
            min="0.5"
            max="10"
          />
        </div>
      </div>

      <label class="checkbox-label">
        <input v-model="form.onebot.auto_pull_history_on_connect" type="checkbox" />
        <span>连接上 LLBot / NapCatQQ 时自动分页补抓离线消息（温和节流，撞上已有记录自动停止）</span>
      </label>
    </div>

    <!-- 3. 白名单群管理 -->
    <div class="card">
      <div class="section-head" style="margin-top: 0;">
        <h3>3. 白名单群聊列表</h3>
        <button type="button" class="btn btn-secondary btn-sm" @click="addGroupRow">
          + 添加白名单群
        </button>
      </div>
      <div class="whitelist-editor">
        <div v-if="!form.whitelist_groups.length" class="muted small">
          当前白名单为空，点击右上角「+ 添加白名单群」填入 QQ 群号和名称。
        </div>
        <div v-for="(row, idx) in form.whitelist_groups" :key="idx" class="wl-row">
          <div class="wl-row-main">
            <input v-model="row.group_id" type="text" placeholder="QQ 群号" />
            <input v-model="row.name" type="text" placeholder="群聊显示名称" />
            <input
              v-model="row.custom_focus"
              type="text"
              placeholder="专属关注点（可选，如：AI工具、股市干货）"
            />
            <label class="checkbox-label"><input v-model="row.enabled" type="checkbox" /> 采集</label>
            <label class="checkbox-label"><input v-model="row.auto_summary" type="checkbox" /> 定时</label>
            <button type="button" class="btn btn-danger btn-sm" @click="removeGroupRow(idx)">删除</button>
          </div>
          <div class="wl-row-senders">
            <label class="checkbox-label" title="开启后自动收纳正经聊天图片并自动过滤表情包，关闭后不再下载落盘">
              <input v-model="row.save_images" type="checkbox" /> 收纳群聊图片（自动过滤表情包）
            </label>
            <label class="checkbox-label" title="开启后后台异步收纳该群语音消息并支持浏览器播放与自动转文字">
              <input v-model="row.save_audio" type="checkbox" /> 收纳群聊语音
            </label>
            <label class="checkbox-label"><input v-model="row.auto_profile" type="checkbox" /> 自动画像</label>
            <span class="wl-senders-label">🎨 风格：</span>
            <select v-model="row.summary_style" class="wl-style">
              <option v-for="opt in stylePresets" :key="opt.key" :value="opt.key">{{ opt.label }}</option>
            </select>
            <span class="wl-senders-label">👤 成员白名单：</span>
            <input
              v-model="row.senders_text"
              type="text"
              class="wl-senders"
              placeholder="留空不限发言人，填写后只看指定成员。黑名单优先"
            />
            <button type="button" class="btn btn-secondary btn-sm" @click="openPickerForRow(row)">
              👥 从群成员勾选
            </button>
          </div>
          <div class="wl-row-senders">
            <span class="wl-senders-label">🚫 成员黑名单：</span>
            <input v-model="row.blocked_text" type="text" class="wl-senders"
              placeholder="填 QQ 号或昵称（逗号隔开），原消息和新总结排除这些人" />
            <button type="button" class="btn btn-secondary btn-sm" @click="openPickerForRow(row, false, true)">
              🚫 选择屏蔽成员
            </button>
          </div>
          <div class="wl-row-senders">
            <span class="wl-senders-label">⭐ 精选群友：</span>
            <input
              v-model="row.featured_text"
              type="text"
              class="wl-senders"
              placeholder="填 QQ 号或昵称（逗号隔开），单独看历史与观点，不屏蔽其他人"
            />
            <button type="button" class="btn btn-secondary btn-sm" @click="openPickerForRow(row, true)">
              ⭐ 选择精选群友
            </button>
          </div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="section-head" style="margin-top: 0; flex-wrap: wrap;">
        <h3>本地图片识字（OCR）</h3>
        <div class="media-ocr-actions">
          <span v-if="ocrStatus" class="pill pill-compact" :class="ocrStatus.available ? 'status-ok' : 'pill-warn'">
            {{ ocrStatus.engine || "RapidOCR" }} · {{ ocrStatus.available ? "可用" : "不可用" }}
            <template v-if="ocrStatus.queue_size"> · 排队 {{ ocrStatus.queue_size }}</template>
          </span>
          <span v-else-if="!loadingOcrStatus" class="muted small">无法获取引擎状态</span>
          <button type="button" class="btn btn-secondary btn-sm" @click="batch.open()">历史图片识字</button>
          <button type="button" class="btn btn-ghost btn-sm" :disabled="loadingOcrStatus" @click="loadOcrStatus">
            {{ loadingOcrStatus ? "检测中…" : "刷新状态" }}
          </button>
        </div>
      </div>
      <div class="media-ocr-actions">
        <label class="checkbox-label"><input v-model="form.ocr.enabled" type="checkbox" /> 自动识别新收纳的图片</label>
        <label class="checkbox-label"><input v-model="form.ocr.include_in_summary" type="checkbox" /> 将已识别文字纳入日报</label>
      </div>
      <p class="muted small">
        本地离线识别免费，不消耗模型 Token。关闭自动识别后，仍可在图片预览中手动识别，或通过「历史图片识字」批量处理。
        已识别文字始终可搜索。只有勾选「纳入日报」后，生成日报时才会将文字发送给配置的日报模型，消耗文本 Token。
      </p>
      <div v-if="ocrStatus && !ocrStatus.available" class="asr-env-bar small">
        若缺少依赖，请在项目根目录运行
        <code style="overflow-wrap: anywhere;">{{ ocrInstallCmd }}</code>
        <button type="button" class="btn btn-secondary btn-sm" @click="copyInstallCmd(ocrInstallCmd)">复制安装命令</button>
      </div>
    </div>

    <!-- 3.5 语音转文字（ASR）配置 -->
    <div class="card">
      <div class="section-head" style="margin-top: 0;">
        <h3>🎙️ 语音转文字（ASR · 收到语音后台静默转写）</h3>
        <button type="button" class="btn btn-ghost btn-sm" :disabled="loadingAsrStatus" @click="loadAsrStatus">
          {{ loadingAsrStatus ? "检测中..." : "🔄 刷新环境状态" }}
        </button>
      </div>
      <p class="muted small" style="margin-top: 0;">
        语音落盘后自动进入后台低并发队列静默转文字，转写内容会自动融入日报总结、群友画像、个人深度报告与跨群搜索；任意单条语音也可在聊天记录里随时手动点击「转文字 / 重转」。
      </p>

      <div class="asr-mode-grid">
        <label class="asr-mode-card" :class="{ active: form.asr.mode === 'local' }">
          <input v-model="form.asr.mode" type="radio" value="local" />
          <div>
            <strong>🖥️ 本地离线免费模型</strong>
            <div class="small muted">0 费用、数据不出本机，支持 faster-whisper / sherpa-onnx（模型存 data/models/）</div>
          </div>
        </label>
        <label class="asr-mode-card" :class="{ active: form.asr.mode === 'openai_api' }">
          <input v-model="form.asr.mode" type="radio" value="openai_api" />
          <div>
            <strong>☁️ OpenAI 兼容语音 API</strong>
            <div class="small muted">标准 /audio/transcriptions 接口（支持硅基流动 SenseVoiceSmall / Whisper 等）</div>
          </div>
        </label>
        <label class="asr-mode-card" :class="{ active: form.asr.mode === 'disabled' }">
          <input v-model="form.asr.mode" type="radio" value="disabled" />
          <div>
            <strong>🔇 关闭自动转写</strong>
            <div class="small muted">仅收纳并支持浏览器播放微信式语音条，不触发自动转文字</div>
          </div>
        </label>
      </div>

      <!-- 环境依赖提示条 -->
      <div v-if="asrStatus" class="asr-env-bar">
        <span class="pill pill-compact" :class="asrStatus.engines?.faster_whisper?.installed ? 'status-ok' : 'pill-warn'">
          faster-whisper：{{ asrStatus.engines?.faster_whisper?.installed ? "已就绪" : "未安装" }}
        </span>
        <span
          v-if="asrStatus.cuda"
          class="pill pill-compact"
          :class="asrStatus.cuda.available ? 'status-ok' : 'pill-info'"
        >
          CUDA GPU：{{ asrStatus.cuda.available ? `已就绪 (${asrStatus.cuda.active_device === 'cpu' ? '当前选 CPU' : 'GPU 加速'})` : "未检测到(自动用 CPU)" }}
        </span>
        <span class="pill pill-compact" :class="asrStatus.engines?.sherpa_onnx?.ready ? 'status-ok' : 'pill-info'">
          sherpa-onnx：{{ asrStatus.engines?.sherpa_onnx?.installed ? (asrStatus.engines?.sherpa_onnx?.model_ready ? "已就绪" : "已装包·待放模型") : "未安装" }}
        </span>
        <span class="pill pill-compact" :class="asrStatus.transcoders?.ffmpeg ? 'status-ok' : 'pill-info'">
          ffmpeg：{{ asrStatus.transcoders?.ffmpeg ? "可用" : "未检测到" }}
        </span>
        <span class="pill pill-compact" :class="asrStatus.transcoders?.pilk ? 'status-ok' : 'pill-info'">
          pilk(SILK)：{{ asrStatus.transcoders?.pilk ? "可用" : "未安装" }}
        </span>
        <button
          v-if="form.asr.mode === 'local' && !asrStatus.engines?.[form.asr.local_engine]?.installed"
          type="button"
          class="btn btn-secondary btn-sm"
          @click="copyInstallCmd(asrStatus.engines?.[form.asr.local_engine]?.install_cmd || 'pip install faster-whisper')"
        >
          📋 复制安装命令：{{ asrStatus.engines?.[form.asr.local_engine]?.install_cmd || "pip install faster-whisper" }}
        </button>
      </div>

      <!-- 本地离线引擎参数 -->
      <div v-if="form.asr.mode === 'local'" class="asr-subpanel">
        <div class="form-row">
          <div class="field">
            <label>本地引擎</label>
            <select v-model="form.asr.local_engine">
              <option value="faster_whisper">faster-whisper（推荐 · 一行安装自动下模型）</option>
              <option value="sherpa_onnx">sherpa-onnx（SenseVoice-Small 极速离线）</option>
            </select>
          </div>
          <div class="field flex-1">
            <label>模型规格（faster-whisper 填 tiny/base/small/medium/large-v3-turbo；sherpa 填 data/models/ 子目录名）</label>
            <input v-model="form.asr.local_model" type="text" placeholder="small" />
          </div>
          <div class="field" style="max-width: 130px;">
            <label>推理设备</label>
            <select v-model="form.asr.local_device">
              <option value="auto">自动 (auto)</option>
              <option value="cpu">CPU</option>
              <option value="cuda">CUDA GPU</option>
            </select>
          </div>
          <div class="field" style="max-width: 145px;">
            <label>计算精度</label>
            <select v-model="form.asr.local_compute_type">
              <option value="int8">int8（CPU 推荐）</option>
              <option value="float16">float16（GPU 推荐）</option>
              <option value="float32">float32</option>
            </select>
          </div>
        </div>
        <div class="form-row" style="margin-bottom: 0;">
          <div class="field" style="max-width: 150px;">
            <label>识别语言（zh / 留空自动）</label>
            <input v-model="form.asr.language" type="text" placeholder="zh" />
          </div>
          <div class="field" style="max-width: 150px;">
            <label>后台并发数（1-4）</label>
            <input v-model.number="form.asr.max_concurrency" type="number" min="1" max="4" />
          </div>
          <div class="field" style="max-width: 170px;">
            <label>单条语音最长（秒）</label>
            <input v-model.number="form.asr.max_audio_duration_sec" type="number" min="30" max="3600" />
          </div>
          <div class="field field-btn">
            <button type="button" class="btn btn-secondary" :disabled="testingAsr" @click="testAsr">
              {{ testingAsr ? "⏳ 测试中（首次会下载模型）..." : "⚡ 测试本地引擎" }}
            </button>
          </div>
        </div>
      </div>

      <!-- OpenAI 兼容 API 参数 -->
      <div v-if="form.asr.mode === 'openai_api'" class="asr-subpanel">
        <div class="form-row">
          <div class="field flex-1">
            <label>API Base URL（例如 <code>https://api.siliconflow.cn/v1</code> 或 <code>https://api.openai.com/v1</code>）</label>
            <input v-model="form.asr.api_base_url" type="text" placeholder="https://api.siliconflow.cn/v1" />
          </div>
          <div class="field flex-1">
            <label>API Key（独立配置，不与上方主模型冲突）</label>
            <input v-model="form.asr.api_key" type="password" placeholder="sk-..." />
          </div>
        </div>
        <div class="form-row" style="margin-bottom: 0;">
          <div class="field flex-1">
            <label>语音转写模型（如 <code>FunAudioLLM/SenseVoiceSmall</code> / <code>whisper-1</code>）</label>
            <input v-model="form.asr.api_model" type="text" placeholder="FunAudioLLM/SenseVoiceSmall" />
          </div>
          <div class="field" style="max-width: 120px;">
            <label>语种</label>
            <input v-model="form.asr.language" type="text" placeholder="zh" />
          </div>
          <div class="field" style="max-width: 120px;">
            <label>超时（秒）</label>
            <input v-model.number="form.asr.timeout_seconds" type="number" min="10" max="300" />
          </div>
          <div class="field" style="max-width: 115px;">
            <label>并发（1-4）</label>
            <input v-model.number="form.asr.max_concurrency" type="number" min="1" max="4" />
          </div>
          <div class="field field-btn">
            <button type="button" class="btn btn-secondary" :disabled="testingAsr" @click="testAsr">
              {{ testingAsr ? "⏳ 测试中..." : "⚡ 测试连通" }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 4. 时区、保留策略与定时 -->
    <div class="card">
      <h3>4. 工作时区、数据保留期、定时总结与网盘备份提醒</h3>
      <div class="form-row">
        <div class="field flex-1">
          <label>独立工作与显示时区（电脑在美区/海外办公时，选北京时间即可，无需修改系统时间）</label>
          <select v-model="form.timezone">
            <option v-for="tz in timezonePresets" :key="tz.key" :value="tz.key">{{ tz.label }}</option>
          </select>
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label>原始聊天记录保留天数（建议与备份周期一致）</label>
          <input v-model.number="form.schedule.retention_days" type="number" min="1" max="90" />
        </div>
        <div class="field">
          <label>网盘备份提醒周期（每隔多少天提醒）</label>
          <input v-model.number="form.schedule.backup_reminder_days" type="number" min="1" max="180" />
        </div>
        <div class="field">
          <label>每日自动清理时间（小时 0-23）</label>
          <input v-model.number="form.schedule.cleanup_hour" type="number" min="0" max="23" />
        </div>
        <div class="field">
          <label>每日自动总结时间</label>
          <div class="input-with-btn">
            <input
              v-model.number="form.schedule.auto_summary_hour"
              type="number"
              min="0"
              max="23"
              style="width: 72px;"
            />
            <span>:</span>
            <input
              v-model.number="form.schedule.auto_summary_minute"
              type="number"
              min="0"
              max="59"
              style="width: 72px;"
            />
          </div>
        </div>
      </div>

      <div style="display: flex; flex-direction: column; gap: 8px;">
        <label class="checkbox-label">
          <input v-model="form.schedule.backup_reminder_enabled" type="checkbox" />
          <span>开启定时提醒打包上传网盘（到期在控制台弹出提醒，支持一键打包下载 .zip）</span>
        </label>
        <label class="checkbox-label">
          <input v-model="form.schedule.auto_summary_enabled" type="checkbox" />
          <span>开启每日定时自动总结（对勾选了“定时总结”的白名单群自动生成日报存档）</span>
        </label>
      </div>
    </div>

    <section class="card">
      <div class="prof-row">
        <h3 style="margin:0">群友画像 · 定时增量刷新</h3>
        <label class="checkbox-label"><input v-model="form.schedule.auto_profile_enabled" type="checkbox"> 启用自动画像</label>
      </div>
      <p class="small muted">只更新启用采集并勾选「自动画像」的群中已有的档案。全程使用专用 DeepSeek，整轮 Token 不限额，用量可在监控查看。模型不可用时保留原档案。</p>
      <div class="prof-schedule">
        <label>执行频率<select v-model="form.schedule.auto_profile_frequency">
          <option value="daily">每天</option><option value="weekly">每周</option>
        </select></label>
        <label v-if="form.schedule.auto_profile_frequency === 'weekly'">星期
          <select v-model.number="form.schedule.auto_profile_weekday">
            <option v-for="(d,i) in '一二三四五六日'" :key="i" :value="i">周{{ d }}</option>
          </select>
        </label>
        <label>小时<input type="number" v-model.number="form.schedule.auto_profile_hour" min="0" max="23"></label>
        <label>分钟<input type="number" v-model.number="form.schedule.auto_profile_minute" min="0" max="59"></label>
        <label>新增有效发言至少（条）<input type="number" v-model.number="form.schedule.auto_profile_min_new_msgs" min="1" max="5000"></label>
        <label>单轮最多（人）<input type="number" v-model.number="form.schedule.auto_profile_max_members_per_run" min="1" max="500"></label>
        <label class="prof-model">专用 DeepSeek 模型<input type="text" v-model.trim="form.schedule.auto_profile_model" list="prof-models"></label>
        <datalist id="prof-models">
          <option v-for="m in fetchedModels.filter(m => /deepseek/i.test(m))" :key="m" :value="m"></option>
        </datalist>
      </div>
      <div class="prof-row">
        <button v-if="!refreshTask" class="btn btn-secondary btn-sm" :disabled="!form.schedule.auto_profile_enabled || saving"
          @click="startRefresh('/api/profiles/auto-refresh/run-now')">按已保存设置立即执行</button>
        <button v-else class="btn btn-danger btn-sm" @click="cancelRefresh">停止本轮</button>
        <span role="status" class="muted small">{{ refreshTask?.message || refreshSummary || "修改后请先保存全部设置" }}</span>
      </div>
    </section>

    <!-- 5. Prompt 编辑 -->
    <div class="card">
      <div class="section-head" style="margin-top: 0;">
        <h3>5. 总结风格 Prompt 自定义</h3>
        <button type="button" class="btn btn-secondary btn-sm" @click="resetPrompt">
          ✨ 恢复最新推荐内参排版模板
        </button>
      </div>
      <div class="field">
        <label>最终总结系统提示词（决定总结的结构、详略与原话引用风格）</label>
        <textarea v-model="form.summary_prompt" rows="12"></textarea>
      </div>
    </div>
  </section>
</template>
