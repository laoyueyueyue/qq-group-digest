<script setup>
import { computed, ref, watch } from "vue";
import { api, apiJson } from "@/core/api";
import { loadDashboard, showToast, store } from "@/core/store";
import { formatTime } from "@/core/time";
import { getAvatarStyle, parseSenderList } from "@/core/utils";

const mp = computed(() => store.memberPicker);

const loading = ref(false);
const saving = ref(false);
const errorMsg = ref("");
const members = ref([]);
const selected = ref(new Set());
const searchKw = ref("");
const manualInput = ref("");
const failedAvatars = ref(new Set());

watch(
  () => mp.value.open,
  async (isOpen) => {
    if (!isOpen) return;
    searchKw.value = "";
    manualInput.value = "";
    errorMsg.value = "";
    members.value = [];
    selected.value = new Set(mp.value.initialSelected || []);
    loading.value = true;
    try {
      const res = await api(`/api/groups/${encodeURIComponent(mp.value.groupId)}/members`);
      members.value = res.members || [];
      if (
        mp.value.mode === "dashboard" &&
        (!mp.value.initialSelected || mp.value.initialSelected.length === 0) &&
        res.allowed_senders
      ) {
        selected.value = new Set(res.allowed_senders);
      }
    } catch (err) {
      errorMsg.value = err.message;
    } finally {
      loading.value = false;
    }
  }
);

const nameById = computed(() => {
  const map = new Map();
  for (const m of members.value) {
    if (m.sender_id) map.set(m.sender_id, m.sender_name);
  }
  return map;
});

const selectedList = computed(() => Array.from(selected.value));

const filteredMembers = computed(() => {
  const kw = searchKw.value.trim().toLowerCase();
  if (!kw) return members.value;
  return members.value.filter(
    (m) =>
      String(m.sender_name || "").toLowerCase().includes(kw) ||
      String(m.sender_id || "").toLowerCase().includes(kw)
  );
});

function isChecked(m) {
  if (m.sender_id && selected.value.has(m.sender_id)) return true;
  if (m.sender_name && selected.value.has(m.sender_name)) return true;
  return false;
}

function toggleMember(m, checked) {
  const next = new Set(selected.value);
  const primary = m.sender_id || m.sender_name;
  if (checked) {
    if (m.sender_id && next.has(m.sender_name)) next.delete(m.sender_name);
    next.add(primary);
  } else {
    if (m.sender_id) next.delete(m.sender_id);
    if (m.sender_name) next.delete(m.sender_name);
  }
  selected.value = next;
}

function removeSelected(val) {
  const next = new Set(selected.value);
  next.delete(val);
  selected.value = next;
}

function addManual() {
  const vals = parseSenderList(manualInput.value);
  if (!vals.length) return;
  const next = new Set(selected.value);
  for (const v of vals) next.add(v);
  selected.value = next;
  manualInput.value = "";
}

function clearAll() {
  selected.value = new Set();
}

function close() {
  store.memberPicker.open = false;
}

async function confirmSelection() {
  const list = Array.from(selected.value);
  if (mp.value.mode === "settings") {
    if (typeof mp.value.onConfirm === "function") mp.value.onConfirm(list);
    close();
    showToast(
      list.length
        ? `已填入 ${list.length} 位白名单成员，记得点击右上角「保存全部设置」生效`
        : "已清空成员白名单（接收全员），记得点击右上角「保存全部设置」生效",
      "info"
    );
    return;
  }

  saving.value = true;
  try {
    const res = await apiJson(
      `/api/groups/${encodeURIComponent(mp.value.groupId)}/allowed-senders`,
      "PUT",
      { allowed_senders: list }
    );
    const gname = mp.value.groupName;
    close();
    showToast(
      res.allowed_senders.length
        ? `「${gname}」已启用成员白名单（仅看 ${res.allowed_senders.length} 人，含引用摘要）`
        : `「${gname}」已恢复接收全员消息`,
      "success"
    );
    await loadDashboard();
  } catch (err) {
    showToast(`保存成员白名单失败: ${err.message}`, "error");
  } finally {
    saving.value = false;
  }
}

function onAvatarError(qq) {
  const next = new Set(failedAvatars.value);
  next.add(qq);
  failedAvatars.value = next;
}
</script>

<template>
  <div v-if="mp.open" class="modal">
    <div class="modal-backdrop" @click="close"></div>
    <div class="modal-dialog modal-dialog-mp">
      <div class="modal-header">
        <h3>👤 成员白名单 · {{ mp.groupName }}</h3>
        <button type="button" class="btn btn-ghost btn-sm" @click="close">✕ 关闭</button>
      </div>
      <div class="mp-hint">
        🛡️ 勾选后，该群在<strong>统计、原消息预览、AI 总结、问答与导出</strong>中仅保留所选成员的消息；当白名单成员<strong>引用回复</strong>其他人时，会自动保留被回复的原文摘要。留空则默认接收全员。
      </div>
      <div class="mp-toolbar">
        <input
          v-model="searchKw"
          type="text"
          placeholder="🔍 搜索群友昵称或 QQ 号..."
          style="flex: 1; min-width: 170px;"
        />
        <div class="mp-manual-add">
          <input
            v-model="manualInput"
            type="text"
            placeholder="手动添加 QQ 号或昵称"
            @keydown.enter.prevent="addManual"
          />
          <button type="button" class="btn btn-secondary btn-sm" @click="addManual">+ 添加</button>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" @click="clearAll">清空（接收全员）</button>
      </div>

      <div v-if="selectedList.length" class="mp-selected-chips">
        <span class="muted small" style="margin-right: 4px;">已选 ({{ selectedList.length }})：</span>
        <span v-for="val in selectedList" :key="val" class="mp-chip">
          {{ nameById.get(val) ? `${nameById.get(val)} (${val})` : val }}
          <button type="button" title="移除" @click="removeSelected(val)">×</button>
        </span>
      </div>

      <div class="modal-body mp-member-list">
        <div v-if="loading" class="empty-state" style="padding: 36px 0;">
          ⏳ 正在读取该群历史发言成员...
        </div>
        <div v-else-if="errorMsg" class="empty-state" style="padding: 36px 0;">
          ❌ 读取成员列表失败：{{ errorMsg }}
        </div>
        <div v-else-if="!filteredMembers.length" class="empty-state" style="padding: 36px 16px;">
          <div style="font-size: 28px; margin-bottom: 6px;">👥</div>
          <div>
            {{
              members.length
                ? "没有匹配该关键词的群友"
                : "该群暂无已采集的发言记录，你可以先在上方手动添加 QQ 号或昵称"
            }}
          </div>
        </div>
        <label
          v-for="m in filteredMembers"
          v-else
          :key="m.identifier"
          class="mp-member-item"
          :class="{ selected: isChecked(m) }"
        >
          <input
            type="checkbox"
            :checked="isChecked(m)"
            @change="toggleMember(m, $event.target.checked)"
          />
          <div
            class="chat-avatar"
            :style="{
              background: getAvatarStyle(m.sender_name).bg,
              color: getAvatarStyle(m.sender_name).fg,
              width: '34px',
              height: '34px',
              fontSize: '13px',
            }"
          >
            {{ Array.from(String(m.sender_name || "群"))[0] }}
            <img
              v-if="/^\d{5,13}$/.test(m.sender_id || '') && !failedAvatars.has(m.sender_id)"
              class="chat-avatar-img"
              :src="`/api/avatar/${m.sender_id}`"
              loading="lazy"
              alt=""
              @error="onAvatarError(m.sender_id)"
            />
          </div>
          <div class="mp-member-info">
            <div class="mp-member-name">{{ m.sender_name }}</div>
            <div class="mp-member-sub">
              {{ m.sender_id ? `QQ: ${m.sender_id}` : "无 QQ 号（按昵称匹配）" }}
            </div>
          </div>
          <div class="mp-member-stats">
            <div><strong>{{ m.msg_count }}</strong> 条消息</div>
            <div class="muted" style="font-size: 11px;">
              最近 {{ formatTime(m.last_ts, store.activeTimeZone) }}
            </div>
          </div>
        </label>
      </div>

      <div class="mp-footer">
        <span class="muted small">
          {{
            selectedList.length
              ? `已选 ${selectedList.length} 位白名单成员（其余人将自动屏蔽，引用摘要保留）`
              : "当前未选任何人（将接收群内所有人的消息）"
          }}
        </span>
        <div class="reader-actions">
          <button type="button" class="btn btn-ghost btn-sm" @click="close">取消</button>
          <button
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="saving"
            @click="confirmSelection"
          >
            {{ mp.mode === "dashboard" ? "💾 保存并立即生效" : "✅ 确认填入设置" }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
