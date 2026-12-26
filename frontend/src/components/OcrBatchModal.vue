<script setup>
import { computed, inject, ref, watch } from "vue";
import { batchKey, modes, periods, reason, statuses } from "@/core/ocrBatch";

defineProps({ timezone: String });
const batch = inject(batchKey);
const dialog = ref(null);
const job = computed(() => batch.job);
const form = computed(() => batch.form);
const preview = computed(() => batch.preview);
const locked = computed(() => !batch.ready || !!batch.pending);
const period = computed(() => job.value.start_date
  ? job.value.start_date + " 至 " + job.value.end_date
  : periods.find(([hours]) => hours === job.value.hours)?.[1]);

watch(() => batch.visible, visible => {
  if (visible) dialog.value.showModal();
  else dialog.value.close();
}, { flush: "post" });
</script>

<template>
  <dialog ref="dialog" aria-labelledby="batch-title" @cancel.prevent="batch.visible = false">
    <header>
      <h2 id="batch-title">历史图片识字</h2>
      <span class="pill pill-safe">本机处理 · 0 Token</span>
      <button type="button" class="btn btn-ghost btn-sm" @click="batch.visible = false">关闭</button>
    </header>
    <div v-if="batch.visible" class="body">
      <div v-if="batch.syncError" class="warning" role="alert">
        {{ batch.syncError }}
        <button type="button" class="btn btn-ghost btn-sm" @click="batch.sync()">重新连接</button>
      </div>
      <div v-else-if="!batch.ready && !batch.pending" role="status">正在同步任务…</div>
      <div v-if="batch.actionError" role="alert" class="warning">{{ batch.actionError }}</div>

      <template v-if="batch.details && job">
        <div>
          <strong>{{ job.group_name || job.group_id || "全部群" }}</strong>
          <div class="muted small">{{ period }} · {{ modes[job.mode] }}</div>
        </div>
        <section>
          <div class="row" role="status">
            <strong>{{ statuses[job.status] }}</strong>
            <span>{{ job.current }} / {{ job.total }} 张</span>
          </div>
          <progress aria-label="批次进度" :value="job.current" :max="job.total || 1" />
          <div class="counts">
            <span>已识别 {{ job.done }}</span><span>无文字 {{ job.empty }}</span>
            <span>失败 {{ job.failed }}</span><span>跳过 {{ job.skipped }}</span>
          </div>
          <div class="muted small">
            其中 {{ job.cached }} 张复用了已有结果
            <template v-if="job.status === 'running' && job.eta_seconds != null">
              · 预计还需 {{ job.eta_seconds < 60 ? Math.max(1, job.eta_seconds) + " 秒" : Math.ceil(job.eta_seconds / 60) + " 分钟" }}
            </template>
          </div>
        </section>
        <div v-if="job.error || job.errors?.length || job.status === 'failed'" class="warning">
          <div v-if="job.error || !job.errors?.length">{{ reason(job.error || job.message) }}</div>
          <div v-for="item in job.errors?.slice(0, 5)" :key="item.media_id">图片 #{{ item.media_id }} · {{ reason(item.reason) }}</div>
        </div>
        <template v-if="batch.active">
          <div class="small muted">关闭窗口不影响任务。暂停或取消会等当前图片处理完，已完成的结果保留。重启后运行中的任务自动恢复，暂停的任务保持暂停。</div>
          <footer>
            <button type="button" class="btn btn-danger" :disabled="locked || job.status === 'cancelling'" @click="batch.submit('cancel')">取消任务</button>
            <button v-if="job.status === 'running'" type="button" class="btn btn-secondary" :disabled="locked" @click="batch.submit('pause')">暂停</button>
            <button v-if="job.status === 'paused'" type="button" class="btn btn-primary" :disabled="locked" @click="batch.submit('resume')">继续识别</button>
          </footer>
        </template>
        <footer v-else>
          <button type="button" class="btn btn-secondary" :disabled="locked" @click="batch.details = false">新建批次</button>
          <button v-if="job.failed" type="button" class="btn btn-primary" :disabled="locked" @click="batch.retry()">同范围重试失败</button>
        </footer>
      </template>

      <template v-else>
        <div class="small muted">只读取本机已收纳的图片，无需连接 QQ 或开启自动识别，不会自动生成日报。每次只运行一个批次。</div>
        <fieldset :disabled="!!batch.pending">
          <label>目标群
            <select v-model="form.group_id">
              <option :value="null">全部已开启采集和图片收纳的群</option>
              <option v-for="g in batch.groups" :key="g.group_id" :value="String(g.group_id)">{{ g.name }}（{{ g.group_id }}）</option>
            </select>
          </label>
          <div class="pair">
            <label>原消息时间
              <select v-model="form.hours">
                <option v-for="[key, label] in periods" :key="key" :value="key">{{ label }}</option>
              </select>
            </label>
            <label>识别范围
              <select v-model="form.mode">
                <option v-for="(label, key) in modes" :key="key" :value="key">{{ label }}</option>
              </select>
            </label>
          </div>
          <div v-if="form.hours === 'custom'" class="pair">
            <label>开始日期<input v-model="form.start_date" type="date" :max="form.end_date" /></label>
            <label>结束日期<input v-model="form.end_date" type="date" :min="form.start_date" /></label>
          </div>
          <div class="muted small">按系统设置时区（{{ timezone }}）筛选，跳过已识别、无文字及已排队的图片。<template v-if="form.mode === 'failed'">仅重试当前筛选范围内的失败图片。</template></div>
        </fieldset>
        <div aria-live="polite">
          <div v-if="batch.validation" class="warning">{{ batch.validation }}</div>
          <div v-else-if="batch.previewError" class="warning">{{ batch.previewError }}</div>
          <section v-else-if="preview">
            <div class="row">
              <strong>本次待处理 <b>{{ preview.selected }}</b> 张</strong>
              <span>按内容去重 {{ preview.unique_images }} 张</span>
            </div>
            <div class="counts">
              <span>共收纳 {{ preview.total }}</span><span>未识别 {{ preview.missing }}</span>
              <span>已识别 {{ preview.done }}</span><span>无文字 {{ preview.empty }}</span>
              <span>排队 {{ preview.queued }}</span><span>失败 {{ preview.failed }}</span>
            </div>
            <div class="muted small">预检按图片条数统计，开始后逐张检查本地文件。重复图片会复用已有的识别结果。</div>
            <div v-if="!preview.available" class="warning">本地识字不可用，请在设置页检查 OCR 依赖后刷新预检。</div>
            <div v-else-if="!preview.selected && form.mode === 'missing' && preview.failed" class="warning">
              此范围只剩 {{ preview.failed }} 张失败图片。
              <button type="button" class="btn btn-ghost btn-sm" @click="form.mode = 'failed'">仅重试失败</button>
            </div>
            <div v-else-if="!preview.selected" class="muted small">当前范围没有待处理图片，可以调整时段或识别范围。</div>
          </section>
          <span v-else-if="batch.ready">正在预检…</span>
        </div>
        <footer>
          <button v-if="job" type="button" class="btn btn-ghost" :disabled="locked" @click="batch.details = true">上次结果</button>
          <button type="button" class="btn btn-secondary" :disabled="locked || !!batch.validation || (!preview && !batch.previewError)" @click="batch.previewAgain()">刷新预检</button>
          <button type="button" class="btn btn-primary" :disabled="!batch.canStart" @click="batch.submit('start')">{{ batch.pending ? "启动中…" : "开始识别" }}</button>
        </footer>
      </template>
    </div>
  </dialog>
</template>

<style scoped>
dialog { width: min(540px, 94vw); max-height: 90dvh; padding: 0; color: var(--text); border: none; border-radius: var(--radius); font-size: 14px; overflow-wrap: anywhere; overscroll-behavior: contain; }
dialog::backdrop { background: rgba(15, 23, 42, .45); }
header, footer, .row, .counts { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
header { padding: 14px 18px; border-bottom: 1px solid var(--border); position: sticky; top: 0; background: var(--surface); }
header button { margin-left: auto; }
h2 { margin: 0; font-size: 17px; }
.body, fieldset, section { display: grid; gap: 12px; grid-template-columns: minmax(0, 1fr); }
.body { padding: 18px; }
fieldset { min-width: 0; border: 0; margin: 0; padding: 0; font-size: 13px; }
.pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(165px, 100%), 1fr)); gap: 10px; }
label, input, select { min-width: 0; }
select, input { display: block; margin-top: 4px; }
section { background: var(--bg); padding: 14px; border-radius: 10px; gap: 8px; }
.row { justify-content: space-between; color: var(--primary-hover); }
b { font-size: 22px; }
.counts { column-gap: 16px; font-size: 13px; }
progress { width: 100%; accent-color: var(--primary); }
.warning { background: var(--warn-bg); color: var(--warn-text); border-radius: 8px; padding: 8px 10px; font-size: 13px; }
footer { justify-content: flex-end; }
</style>
