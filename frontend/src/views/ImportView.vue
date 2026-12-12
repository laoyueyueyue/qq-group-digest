<script setup>
import { ref } from "vue";
import { api, apiJson } from "@/core/api";
import { loadDashboard, showToast, startSummaryWithGuard, store, switchTab } from "@/core/store";
import { getDateOffsetStr } from "@/core/time";

const groupId = ref("");
const groupName = ref("");
const defaultDate = ref(getDateOffsetStr(0, store.activeTimeZone));
const rawText = ref("");
const fileInputRef = ref(null);
const busy = ref(false);

async function doImport(autoSummarize) {
  const gid = groupId.value.trim() || "manual_group";
  const gname = groupName.value.trim() || `手动导入群_${gid}`;
  const files = fileInputRef.value?.files;
  const textVal = rawText.value.trim();

  busy.value = true;
  try {
    let res;
    if (files && files.length > 0) {
      const fd = new FormData();
      fd.append("group_id", gid);
      fd.append("group_name", gname);
      if (defaultDate.value) fd.append("default_date", defaultDate.value);
      fd.append("file", files[0]);
      res = await api("/api/import/file", { method: "POST", body: fd });
    } else if (textVal) {
      res = await apiJson("/api/import/text", "POST", {
        group_id: gid,
        group_name: gname,
        raw_text: textVal,
        default_date: defaultDate.value || null,
      });
    } else {
      showToast("请选择 .txt 文件或粘贴聊天记录内容", "error");
      return;
    }

    showToast(
      `导入成功：解析 ${res.parsed_count} 条，新增入库 ${res.inserted_count} 条（跳过重复 ${res.skipped_duplicate} 条）`,
      "success"
    );
    await loadDashboard();
    if (autoSummarize) {
      switchTab("dashboard");
      await startSummaryWithGuard(res.group_id, "7days");
    }
  } catch (err) {
    showToast(`导入失败: ${err.message}`, "error");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="tab-panel active">
    <div class="page-header">
      <div>
        <h1>零风控手动导入聊天记录（方案 B）</h1>
        <p class="muted">
          不想给 QQ 大号挂任何插件时，可直接把 QQ 导出的 <code>.txt</code> 文件或复制的聊天内容导入这里，一键清洗、总结并永久归档。
        </p>
      </div>
    </div>

    <div class="card">
      <div class="form-row">
        <div class="field">
          <label>群聊标识（群号或自定义英文/数字 ID）</label>
          <input v-model="groupId" type="text" placeholder="例如：888123456 或 my_study_group" />
        </div>
        <div class="field">
          <label>群聊显示名称</label>
          <input v-model="groupName" type="text" placeholder="例如：AI 实战交流群" />
        </div>
        <div class="field" style="max-width: 180px;">
          <label>默认日期（无日期时使用）</label>
          <input v-model="defaultDate" type="date" />
        </div>
      </div>

      <div class="form-row">
        <div class="field flex-1">
          <label>方式 1：上传 QQ 导出的 .txt 文件（支持 UTF-8 / GBK）</label>
          <input ref="fileInputRef" type="file" accept=".txt,.log,.md" />
        </div>
      </div>

      <div class="field">
        <label>方式 2：直接粘贴聊天记录（支持 QQ 导出格式、`[09:15] 昵称: 内容` 或纯文本）</label>
        <textarea
          v-model="rawText"
          rows="10"
          placeholder="2026-12-10 09:15:30 张三(123456)&#10;今天分享一个很好用的工具..."
        ></textarea>
      </div>

      <div class="form-actions">
        <button type="button" class="btn btn-secondary" :disabled="busy" @click="doImport(false)">
          📥 仅导入本地消息库
        </button>
        <button type="button" class="btn btn-primary" :disabled="busy" @click="doImport(true)">
          ⚡ 导入并立即生成今日总结
        </button>
      </div>
    </div>
  </section>
</template>
