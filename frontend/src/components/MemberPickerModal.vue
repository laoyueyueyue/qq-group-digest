<script setup>
import { computed, ref, watch } from "vue";
import { api, apiJson } from "@/core/api";
import { loadDashboard, showToast, store } from "@/core/store";
import { formatTime } from "@/core/time";
import { getAvatarStyle, parseSenderList } from "@/core/utils";

const mp = computed(() => store.memberPicker);
const blockTab = ref(false);
const primary = ref(new Set());
const blocked = ref(new Set());
const selected = computed({
  get: () => blockTab.value ? blocked.value : primary.value,
  set: value => {
    if (blockTab.value) blocked.value = value;
    else primary.value = value;
  },
});
const listName = computed(() => mp.value.featured ? "精选群友" : blockTab.value ? "黑名单" : "白名单");
const listField = computed(() => mp.value.featured ? "featured_senders" : "allowed_senders");

function switchFilter(useBlocklist) {
  blockTab.value = useBlocklist;
  manualInput.value = "";
}

const loading = ref(false);
const syncing = ref(false);
const saving = ref(false);
const errorMsg = ref("");
const members = ref([]);
const searchKw = ref("");
const manualInput = ref("");
const failedAvatars = ref(new Set());
const qqRosterSynced = ref(false);
const qqMemberCount = ref(0);
const localMemberCount = ref(0);

// 每次切群或重开弹窗都使上一轮异步响应失效。
let session = 0;
watch(
  [() => mp.value.open, () => mp.value.groupId, () => mp.value.mode, () => mp.value.featured],
  async ([isOpen, groupId]) => {
    const current = ++session;
    syncing.value = false;
    saving.value = false;
    if (!isOpen) return;
    searchKw.value = "";
    manualInput.value = "";
    errorMsg.value = "";
    members.value = [];
    qqRosterSynced.value = false;
    qqMemberCount.value = 0;
    localMemberCount.value = 0;
    blockTab.value = !mp.value.featured && !!mp.value.blockTab;
    primary.value = new Set(mp.value.initialSelected || []);
    blocked.value = new Set(mp.value.initialBlocked || []);
    loading.value = true;
    try {
      const res = await api(`/api/groups/${encodeURIComponent(groupId)}/members${mp.value.featured ? "?limit=2000" : ""}`);
      if (current !== session) return;
      members.value = res.members || [];
      qqRosterSynced.value = !!res.qq_roster_synced;
      qqMemberCount.value = Number(res.qq_member_count || 0);
      localMemberCount.value = Number(res.local_member_count || members.value.length);
      if (mp.value.mode === "dashboard") {
        if (!primary.value.size && !mp.value.initialSelected?.length) {
          primary.value = new Set(res[listField.value] || []);
        }
        if (!blocked.value.size && !mp.value.initialBlocked?.length) {
          blocked.value = new Set(res.blocked_senders || []);
        }
      }
    } catch (err) {
      if (current === session) errorMsg.value = err.message;
    } finally {
      if (current === session) loading.value = false;
    }
  },
  { immediate: true }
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
  if (syncing.value || loading.value) return;
  const current = session;
  syncing.value = true;
  try {
    const query = forceRefresh ? "?no_cache=true" : "";
    const res = await apiJson(
      `/api/groups/${encodeURIComponent(mp.value.groupId)}/members/sync${query}`,
      "POST",
      {}
    );
    if (current !== session) return;
    errorMsg.value = "";
    members.value = res.members || [];
    qqRosterSynced.value = !!res.qq_roster_synced;
    qqMemberCount.value = Number(res.qq_member_count || 0);
    localMemberCount.value = Number(res.local_member_count || 0);
    showToast(
      `已同步 QQ 完整群成员（共 ${qqMemberCount.value} 人），现在可直接搜索未发过言的群友`,
      "success"
    );
  } catch (err) {
    if (current !== session) return;
    showToast(err.message || "同步 QQ 群成员失败", "error");
  } finally {
    if (current === session) syncing.value = false;
  }
}

function addKeywordDirectly() {
  const vals = parseSenderList(searchKw.value);
  if (!vals.length) return;
  const next = new Set(selected.value);
  for (const v of vals) next.add(v);
  selected.value = next;
  showToast(`已将「${vals.join("、")}」加入待保存的${listName.value}`, "success");
  searchKw.value = "";
}

function canMatchName(m) {
  return m.sender_name && (!m.sender_id || !/^[0-9]+$/.test(m.sender_name));
}

function isChecked(m) {
  if (m.sender_id && selected.value.has(m.sender_id)) return true;
  if (canMatchName(m) && selected.value.has(m.sender_name)) return true;
  return false;
}

function toggleMember(m, checked) {
  const next = new Set(selected.value);
  const primary = m.sender_id || m.sender_name;
  if (checked) {
    if (m.sender_id && canMatchName(m)) next.delete(m.sender_name);
    next.add(primary);
  } else {
    if (m.sender_id) next.delete(m.sender_id);
    if (canMatchName(m)) next.delete(m.sender_name);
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
  const list = Array.from(primary.value);
  const exclusions = Array.from(blocked.value);
  if (mp.value.mode === "settings") {
    if (typeof mp.value.onConfirm === "function") mp.value.onConfirm(list, exclusions);
    close();
    showToast(`${mp.value.featured ? "精选群友" : "成员筛选"}已填入，点击「保存全部设置」生效`, "info");
    return;
  }

  const current = session;
  saving.value = true;
  try {
    const path = mp.value.featured ? "featured-senders" : "allowed-senders";
    const res = await apiJson(
      `/api/groups/${encodeURIComponent(mp.value.groupId)}/${path}`,
      "PUT",
      mp.value.featured ? { featured_senders: list } : { allowed_senders: list, blocked_senders: exclusions }
    );
    if (current !== session) return loadDashboard();
    const gname = mp.value.groupName;
    store.memberPicker.open = false;
    const count = res[listField.value].length;
    if (mp.value.featured) {
      showToast(count ? `「${gname}」已精选 ${count} 人，点击「精选群友」查看发言和深度报告` : `「${gname}」已清空精选群友`, "success");
    } else {
      const countBlocked = res.blocked_senders?.length || 0;
      const scope = count ? `白名单 ${count} 人` : "不限白名单";
      showToast(`「${gname}」成员筛选已生效 · ${scope} · 屏蔽 ${countBlocked} 人`, "success");
    }
    await loadDashboard();
  } catch (err) {
    if (current !== session) return;
    showToast(`保存${listName.value}失败: ${err.message}`, "error");
  } finally {
    if (current === session) saving.value = false;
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
    <div class="modal-dialog modal-dialog-mp" :class="{ 'blocking-mode': blockTab }">
      <div class="modal-header">
        <h3>{{ mp.featured ? "⭐ 精选群友" : "👤 成员筛选" }} · {{ mp.groupName }}</h3>
        <button type="button" class="btn btn-ghost btn-sm" @click="close">✕ 关闭</button>
      </div>
      <div v-if="mp.featured" class="mp-hint featured-hint">
        可选多人。保存后，点击群卡片上的「精选群友」查看<strong>个人历史发言和深度报告</strong>。当他们在总结时段内表达观点，日报会单列<strong>观点、预期和群友讨论</strong>。精选不会屏蔽其他人，成员筛选仍限制日报范围，已屏蔽的发言不会进入个人分析。为避免同名，优先选择 QQ 号。
      </div>
      <template v-else>
        <div class="mp-filter-tabs">
          <button type="button" :aria-pressed="blockTab" @click="switchFilter(true)">
            黑名单 · 屏蔽 {{ blocked.size }} 人
          </button>
          <button type="button" :aria-pressed="!blockTab" @click="switchFilter(false)">
            白名单 · {{ primary.size ? `仅看 ${primary.size} 人` : "不限" }}
          </button>
        </div>
        <div class="mp-hint" v-if="blockTab">
          勾选后，<strong>原消息和新总结</strong>会排除这些人的发言和引用摘要。仅本群生效，取消勾选并保存即可恢复查看保留的消息。
        </div>
        <div class="mp-hint" v-else>
          只看勾选成员，留空则不限制。保留他们回复其他人的引用摘要，<strong>黑名单始终优先</strong>。
        </div>
      </template>
      <div class="mp-toolbar">
        <input
          v-model="searchKw"
          type="text"
          placeholder="搜索名片、昵称或 QQ 号"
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
        <button type="button" class="btn btn-ghost btn-sm" @click="clearAll">
          {{ mp.featured ? "清空精选" : blockTab ? "清空黑名单" : "清空白名单" }}
        </button>
      </div>

      <div v-if="selectedList.length" class="mp-selected-chips">
        <span class="muted small" style="margin-right: 4px;">已选 ({{ selectedList.length }})：</span>
        <span
          v-for="val in selectedList"
          :key="val"
          class="mp-chip"
          :title="nameById.get(val) ? `${nameById.get(val)} (${val})` : val"
        >
          <span class="mp-chip-label">{{ nameById.get(val) ? `${nameById.get(val)} (${val})` : val }}</span>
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
                ➕ 将「{{ searchKw.trim() }}」直接加入{{ listName }}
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
              <span v-if="!blockTab && (blocked.has(m.sender_id) || (canMatchName(m) && blocked.has(m.sender_name)))"
                class="blocked-count">已屏蔽</span>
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
        <span v-if="mp.featured" class="muted small">
          已精选 {{ selectedList.length }} 人 · 不改变消息范围
        </span>
        <span v-else class="muted small">
          同时保存两份名单 · 黑名单优先
        </span>
        <div class="reader-actions">
          <button type="button" class="btn btn-ghost btn-sm" @click="close">取消</button>
          <button
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="saving || syncing || loading"
            @click="confirmSelection"
          >
            {{ mp.mode === "dashboard" ? "💾 保存并立即生效" : "✅ 确认填入设置" }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
