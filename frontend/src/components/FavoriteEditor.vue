<script setup>
import { ref, onMounted } from "vue";
import { editor, favoritesVersion, kinds } from "@/core/knowledge";
import { markMediaKept } from "@/core/lightbox";
import { apiJson } from "@/core/api";
import { showToast } from "@/core/store";

const draft = editor.value;
const title = ref(draft.title);
const category = ref(draft.category);
const tags = ref(draft.tags.join("，"));
const note = ref(draft.note);
const busy = ref(false);
const error = ref("");
const dialog = ref(null);
onMounted(() => dialog.value.showModal());

async function save() {
  if (busy.value || !title.value.trim()) return;
  busy.value = true;
  error.value = "";
  try {
    const fields = {
      title: title.value.trim(), category: category.value.trim(), note: note.value.trim(),
      tags: [...new Set(tags.value.split(/[,，、\n]/).map(t => t.trim()).filter(Boolean))],
    };
    const result = draft.id
      ? await apiJson(`/api/favorites/${draft.id}`, "PUT", fields)
      : await apiJson("/api/favorites", "POST", {
          ...fields, kind: draft.kind, source_id: draft.source_id,
          excerpt: draft.excerpt, summary_revision: draft.summary_revision,
        });
    if (result.duplicate) {
      if (draft.kind === "media" && draft.source_id) markMediaKept(draft.source_id);
      error.value = "这条内容已收藏。可在知识收藏中编辑原有备注和标签。";
      return;
    }
    if (draft.kind === "media" && draft.source_id) markMediaKept(draft.source_id);
    favoritesVersion.value++;
    editor.value = null;
    showToast(draft.id ? "收藏已更新" : "已保存到知识收藏", "success");
  } catch (err) {
    error.value = err.message;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <dialog ref="dialog" class="kb-dialog kb-editor" aria-labelledby="favorite-title"
    @cancel.prevent="!busy && (editor = null)">
    <form @submit.prevent="save">
      <header class="modal-header">
        <h3 id="favorite-title">{{ draft.id ? "编辑收藏" : "收藏到知识库" }}</h3>
        <span class="pill pill-info pill-compact">{{ kinds[draft.kind] }}</span>
      </header>
      <div class="kb-form">
        <div v-if="draft.kind === 'media' && draft.mediaUrl" class="kb-media-preview">
          <img :src="draft.mediaUrl" alt="待收藏图片预览" />
          <div class="small muted">{{ draft.preview || "收藏后将标记为永久保留，不随消息过期清理。" }}</div>
        </div>
        <div v-else class="kb-preview">{{ draft.preview || draft.content }}</div>
        <label>标题<input v-model="title" type="text" maxlength="160" required autofocus /></label>
        <div class="kb-row">
          <label>分类<input v-model="category" type="text" placeholder="如 实操经验" maxlength="64" /></label>
          <label>标签<input v-model="tags" type="text" placeholder="多个标签用逗号分隔" /></label>
        </div>
        <label>备注<textarea v-model="note" rows="3" maxlength="10000" placeholder="记下用途、结论或待验证的问题"></textarea></label>
        <div v-if="error" role="alert" class="kb-error">{{ error }}</div>
        <div v-else class="small muted">独立保留在本地。即使来源被清理，收藏也会保留。</div>
      </div>
      <footer class="kb-actions">
        <button class="btn btn-ghost" type="button" :disabled="busy" @click="editor = null">取消</button>
        <button class="btn btn-primary" :disabled="busy || !title.trim()">{{ busy ? "保存中…" : "保存收藏" }}</button>
      </footer>
    </form>
  </dialog>
</template>
