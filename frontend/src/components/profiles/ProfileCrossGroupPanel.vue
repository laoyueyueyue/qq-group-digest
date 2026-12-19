<script setup>
import { computed, onMounted, ref, watch } from "vue";
import { api, apiJson } from "@/core/api";
import { renderMarkdown } from "@/core/markdown";
import { invalidateMiniIndex } from "@/core/profileMini";
import { parseCustomTagsInput } from "@/core/profiles";
import { openProfileInTab, showToast, store } from "@/core/store";
import { useProfileTask } from "@/core/useProfileTask";
import { formatTime } from "@/core/time";
import ProfileStructuredCard from "./ProfileStructuredCard.vue";

const props = defineProps({ senderId: String });
const root = "/api/profiles/cross-group";
const members = ref([]), selected = ref(null), chosen = ref([]), profile = ref(null);
const note = ref(""), tags = ref(""), query = ref(""), pinnedOnly = ref(false);
const busy = ref(false), saving = ref(false), error = ref("");
let seq = 0;
const filtered = computed(() => members.value.filter(m => (!pinnedOnly.value || m.pinned) &&
  [m.sender_id, m.display_name, ...m.groups.flatMap(g => [g.display_name,g.group_name,g.one_liner])]
    .join(" ").toLowerCase().includes(query.value.toLowerCase().trim())));
const { task, start, cancel } = useProfileTask(async (t) => {
  if (t.status === "done") await load(t.group_id);
});

async function load(sid) {
  busy.value = true;
  error.value = "";
  try {
    members.value = (await api(root + "/candidates")).items;
    const member = members.value.find(p => p.sender_id === sid);
    if (sid && !member) error.value = "该成员目前没有可见的跨群档案。";
    await select(member || (sid ? null : members.value[0]));
  } catch (err) { error.value = err.message; }
  finally { busy.value = false; }
}

async function select(member) {
  const req = ++seq;
  selected.value = member;
  profile.value = null;
  chosen.value = member?.groups.filter(g => g.has_profile).map(g => g.group_id) || [];
  if (!member) return;
  error.value = "";
  if (!member.cross_id) return;
  try {
    const data = await api(root + "/" + member.cross_id);
    if (seq !== req) return;
    profile.value = data;
    note.value = data.user_note;
    tags.value = data.user_tags.join(", ");
    chosen.value = chosen.value.filter(id => data.source_group_ids.includes(id));
  } catch (err) { if (seq === req) error.value = err.message; }
}

async function save(pinning = false) {
  const p = profile.value;
  saving.value = true;
  try {
    const data = await apiJson(root + "/" + p.id, "PATCH", pinning
      ? { pinned: !p.pinned }
      : { user_note: note.value, user_tags: parseCustomTagsInput(tags.value) });
    if (profile.value?.id === p.id) {
      profile.value = data;
      selected.value.pinned = data.pinned;
    }
    invalidateMiniIndex();
    showToast("已保存跨群总档案", "success");
  } catch (err) { showToast(err.message, "error"); }
  finally { saving.value = false; }
}
async function remove() {
  const p = profile.value;
  if (!confirm("删除 " + p.display_name + " 的跨群总档案及其归档？各群画像会保留。")) return;
  try {
    await api(root + "/" + p.id, { method: "DELETE" });
    invalidateMiniIndex();
    await load(p.sender_id);
  } catch (err) { showToast(err.message, "error"); }
}
watch(() => props.senderId, sid => load(sid));
onMounted(() => load(props.senderId));
</script>

<template>
  <div class="prof-layout">
    <aside class="card prof-sidebar">
      <strong>同一 QQ · {{ filtered.length }} 人</strong>
      <input v-model="query" type="text" placeholder="昵称、群名或 QQ 号" aria-label="筛选跨群成员">
      <label class="small"><input type="checkbox" v-model="pinnedOnly"> 只看置顶</label>
      <div class="prof-cross-list">
        <button v-for="m in filtered" :key="m.sender_id" :class="{ active: selected?.sender_id === m.sender_id }"
          @click="select(m)">
          <strong>{{ m.pinned ? '★ ' : '' }}{{ m.display_name }}</strong>
          <span v-if="m.cross_id" class="pill pill-safe pill-compact">已融合</span>
          <div class="muted small">{{ m.sender_id }} · {{ m.profile_count }}/{{ m.groups.length }} 群已建档</div>
        </button>
        <p v-if="!busy && !filtered.length" class="small muted">暂无匹配成员</p>
      </div>
    </aside>
    <main class="prof-cross-main">
      <p v-if="error" role="alert" class="card">{{ error }}</p>
      <div v-if="task" class="card prof-row" role="status">
        {{ task.message }} <button class="btn btn-danger btn-sm" @click="cancel">停止融合</button>
      </div>
      <div v-if="!selected" class="card empty-state">{{ busy ? "正在汇总…" : "同一个 QQ 号出现在至少两个启用的群中，才能创建跨群档案。" }}</div>
      <template v-else>
        <section class="card">
          <div class="prof-section-head">
            <h3>{{ selected.display_name }} · {{ selected.total_msgs }} 条发言</h3>
            <span class="pill pill-safe pill-compact">来源总览 · 0 Token</span>
          </div>
          <div class="prof-sources">
            <div v-for="g in selected.groups" :key="g.group_id">
              <label><input v-model="chosen" type="checkbox" :value="g.group_id" :disabled="!g.has_profile || !!task"> <strong>{{ g.group_name }}</strong></label>
              <p class="muted small">{{ g.display_name }} · {{ g.total_msgs }} 条</p>
              <p>{{ g.one_liner || "尚未建档" }}</p>
              <button class="btn btn-ghost btn-sm" @click="openProfileInTab(g.group_id,selected.sender_id)">{{ g.has_profile ? "查看单群档案" : "前往建档" }} ↗</button>
            </div>
          </div>
          <div class="prof-row">
            <button class="btn btn-primary" :disabled="chosen.length < 2 || !!task || saving"
              @click="start(root + '/generate', { sender_id: selected.sender_id, group_ids: chosen })">
              {{ profile ? "重新融合" : "AI 融合生成总档案" }} · {{ chosen.length }} 群
            </button>
            <span class="small muted">至少勾选两份单群档案，使用主模型。各群手动备注和标签留在本地。</span>
          </div>
        </section>
        <template v-if="profile">
          <section class="card">
            <div class="prof-row">
              <h3>各群表现与身份差异 · v{{ profile.version }}</h3>
              <span class="small muted">{{ formatTime(profile.updated_at,store.activeTimeZone) }} · {{ profile.model }}</span>
            </div>
            <p v-for="d in profile.group_differences" :key="d.group_id"><strong>{{ d.group_name }}</strong>　{{ d.summary }}</p>
            <div class="prof-row">
              <button class="btn btn-ghost btn-sm" @click="save(true)" :disabled="saving">{{ profile.pinned ? "取消置顶" : "置顶" }}</button>
              <a class="btn btn-secondary btn-sm" :href="root + '/' + profile.id + '/download'" download>下载 Markdown</a>
              <button class="btn btn-danger btn-sm" :disabled="!!task || saving" @click="remove">删除总档案</button>
            </div>
          </section>
          <ProfileStructuredCard :profile="profile" />
          <section class="card">
            <h3>跨群人物志</h3>
            <article class="digest-article prof-bio-article" v-html="renderMarkdown(profile.biography_md)" />
          </section>
          <details class="card">
            <summary>原话证据与变更记录（{{ profile.evidences.length + profile.change_log.length }}）</summary>
            <p v-for="(ev,i) in profile.evidences" :key="'e'+i">{{ ev.date }} · {{ ev.dimension }} 「{{ ev.quote }}」 {{ ev.note }}</p>
            <p v-for="(ch,i) in profile.change_log" :key="'c'+i">{{ ch.date }} · {{ ch.previous }} → {{ ch.current }}　{{ ch.evidence }}</p>
          </details>
          <section class="card prof-cross-note">
            <h3>我的跨群备注与标签</h3>
            <textarea v-model="note" rows="4" maxlength="4000" aria-label="跨群备注" placeholder="重新融合后保留手动备注"></textarea>
            <input v-model="tags" placeholder="自定义标签，用逗号分隔" aria-label="跨群自定义标签">
            <button class="btn btn-primary btn-sm" @click="save(false)" :disabled="saving">保存备注与标签</button>
          </section>
        </template>
      </template>
    </main>
  </div>
</template>
