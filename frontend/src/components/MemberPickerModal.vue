<script setup>
import { computed, ref, watch } from "vue";
import { api, apiJson } from "@/core/api";
import { loadDashboard, showToast, store } from "@/core/store";
import { formatTime } from "@/core/time";
import { getAvatarStyle, parseSenderList } from "@/core/utils";

const mp = computed(() => store.memberPicker);

const loading = ref(false);
const syncing = ref(false);
const saving = ref(false);
const errorMsg = ref("");
const members = ref([]);
const selected = ref(new Set());
const searchKw = ref("");
const manualInput = ref("");
const failedAvatars = ref(new Set());
const qqRosterSynced = ref(false);
const qqMemberCount = ref(0);
const localMemberCount = ref(0);

watch(
  () => mp.value.open,
  async (isOpen) => {
    if (!isOpen) return;
    searchKw.value = "";
    manualInput.value = "";
    errorMsg.value = "";
    members.value = [];
    qqRosterSynced.value = false;
    qqMemberCount.value = 0;
    localMemberCount.value = 0;
    selected.value = new Set(mp.value.initialSelected || []);
    loading.value = true;
    try {
      const res = await api(`/api/groups/${encodeURIComponent(mp.value.groupId)}/members`);
      members.value = res.members || [];
      qqRosterSynced.value = !!res.qq_roster_synced;
      qqMemberCount.value = Number(res.qq_member_count || 0);
      localMemberCount.value = Number(res.local_member_count || members.value.length);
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
      String(m.sender_id || "").toLowerCase().includes(kw) ||
      String(m.nickname || "").toLowerCase().includes(kw) ||
      String(m.card || "").toLowerCase().includes(kw)
  );
});

async function syncFromQQ(forceRefresh = false) {
  if (syncing.value) return;
  syncing.value = true;
  try {
    const query = forceRefresh ? "?no_cache=true" : "";
    const res = await apiJson(
      `/api/groups/${encodeURIComponent(mp.value.groupId)}/members/sync${query}`,
      "POST",
      {}
    );
    members.value = res.members || [];
    qqRosterSynced.value = !!res.qq_roster_synced;
    qqMemberCount.value = Number(res.qq_member_count || 0);
    localMemberCount.value = Number(res.local_member_count || 0);
    showToast(
      `已同步 QQ 完整群成员（共 ${qqMemberCount.value} 人），现在可直接搜索未发过言的群友`,
      "success"
    );
  } catch (err) {
    showToast(err.message || "同步 QQ 群成员失败", "error");
  } finally {
    syncing.value = false;
  }
}

function addKeywordDirectly() {
  const vals = parseSenderList(searchKw.value);
  if (!vals.length) return;
  const next = new Set(selected.value);
  for (const v of vals) next.add(v);
  selected.value = next;
  showToast(`已将「${vals.join("、")}」加入待保存白名单`, "success");
  searchKw.value = "";
}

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
        🛡️ 勾选后，该群在<strong>统计、原消息预览、AI 总结、问答与导出</strong>中仅保留所选成员的消息；当白名单成员<strong>引用回复</strong>其他人时，会自动保留被回复的原文摘要。列表默认展示本地已有发言记录的群友，如需查找未发过言的群友，可直接手动输入 QQ 号添加，或点击「同步 QQ 完整群成员」。
      </div>
      <div class="mp-toolbar">
        <input
          v-model="searchKw"
          type="text"
          placeholder="🔍 搜索群名片 / QQ 昵称 / QQ 号..."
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
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="syncing || loading"
          :title="qqRosterSynced ? '强制刷新最新 QQ 群成员名册' : '通过 OneBot 只读接口拉取当前 QQ 群完整成员名册'"
          @click="syncFromQQ(qqRosterSynced)"
        >
          {{
            syncing
              ? "⏳ 同步中..."
              : qqRosterSynced
                ? `🔄 刷新 QQ 成员 (${qqMemberCount}人)`
                : "🔄 同步 QQ 完整群成员"
          }}
        </button>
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
        <div v-else-if="!filteredMembers.length" class="empty-state mp-empty-box">
          <div style="font-size: 28px; margin-bottom: 6px;">👥</div>
          <div v-if="searchKw.trim()">
            <div>
              {{
                qqRosterSynced
                  ? `已同步的 QQ 群成员（共 ${qqMemberCount} 人）中未找到「${searchKw.trim()}」`
                  : `本地已有发言记录中未找到「${searchKw.trim()}」（可能近期未发言或尚未补抓历史消息）`
              }}
            </div>
            <div class="mp-empty-actions">
              <button
                type="button"
                class="btn btn-primary btn-sm"
                @click="addKeywordDirectly"
              >
                ➕ 将「{{ searchKw.trim() }}」直接加入白名单
              </button>
              <button
                v-if="!qqRosterSynced"
                type="button"
                class="btn btn-secondary btn-sm"
                :disabled="syncing"
                @click="syncFromQQ(false)"
              >
                {{ syncing ? "⏳ 同步中..." : "🔄 同步 QQ 完整群成员再找" }}
              </button>
            </div>
          </div>
          <div v-else>
            <div>该群暂无已采集的发言记录，你可以手动添加 QQ 号或直接从 QQ 同步完整群成员</div>
            <div class="mp-empty-actions">
              <button
                type="button"
                class="btn btn-secondary btn-sm"
                :disabled="syncing"
                @click="syncFromQQ(false)"
              >
                {{ syncing ? "⏳ 同步中..." : "🔄 同步 QQ 完整群成员" }}
              </button>
            </div>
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
            <div class="mp-member-name">
              <span>{{ m.sender_name }}</span>
              <span v-if="m.role === 'owner'" class="mp-role-tag owner">群主</span>
              <span v-else-if="m.role === 'admin'" class="mp-role-tag admin">管理员</span>
            </div>
            <div class="mp-member-sub">
              {{
                m.sender_id
                  ? m.nickname && m.card && m.nickname !== m.card
                    ? `QQ: ${m.sender_id} · 昵称: ${m.nickname}`
                    : `QQ: ${m.sender_id}`
                  : "无 QQ 号（按昵称匹配）"
              }}
            </div>
          </div>
          <div class="mp-member-stats">
            <template v-if="m.msg_count > 0">
              <div><strong>{{ m.msg_count }}</strong> 条消息</div>
              <div class="muted" style="font-size: 11px;">
                最近 {{ formatTime(m.last_ts, store.activeTimeZone) }}
              </div>
            </template>
            <template v-else>
              <div class="muted">QQ 群名册</div>
              <div class="muted" style="font-size: 11px;">
                {{ m.last_ts > 0 ? `上次 ${formatTime(m.last_ts, store.activeTimeZone)}` : "本地暂无发言" }}
              </div>
            </template>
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
