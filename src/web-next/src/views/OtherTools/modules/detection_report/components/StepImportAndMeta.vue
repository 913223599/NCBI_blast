<script setup lang="ts">
import { ref, watch } from 'vue'
import CopyAboveButton from '../../../../../components/common/CopyAboveButton.vue'
import type { DetectionReportSnapshot, ReportMeta, SheetOption } from '../detectionReportTypes'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  categories: string[]
  busy: boolean
  pendingFile: File | null
  sheetChoices: SheetOption[]
}>()

const emit = defineEmits<{
  (e: 'import-file', file: File, sheet?: string): void
  (e: 'import-annotations', file: File): void
  (e: 'save-meta', meta: ReportMeta): void
}>()

const tableInputRef = ref<HTMLInputElement | null>(null)
const annInputRef = ref<HTMLInputElement | null>(null)
const metaDraft = ref<ReportMeta | null>(
  props.snapshot.project ? { ...props.snapshot.project.meta } : null
)

watch(
  () => [props.snapshot.project?.project_id, props.snapshot.project?.modified] as const,
  () => {
    metaDraft.value = props.snapshot.project ? { ...props.snapshot.project.meta } : null
  }
)

function onTableSelected(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) emit('import-file', file)
  input.value = ''
}

function onTableDrop(ev: DragEvent): void {
  const file = ev.dataTransfer?.files?.[0]
  if (file) emit('import-file', file)
}

function onAnnSelected(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) emit('import-annotations', file)
  input.value = ''
}

function pickSheet(name: string): void {
  if (props.pendingFile) emit('import-file', props.pendingFile, name)
}

function saveMeta(): void {
  if (metaDraft.value) {
    emit('save-meta', { ...metaDraft.value })
  }
}
</script>

<template>
  <div class="dr-root">
    <section class="dr-panel" aria-labelledby="dr-import-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-import-heading">1. 导入原始检测结果表</h4>
          <p class="dr-section-sub">支持直接导入生工 16S 汇总 CSV（含「原始编号」列）或 Excel 报表，单文件上限 18MB。</p>
        </div>
      </div>

      <div
        class="dr-drop-zone"
        role="button"
        tabindex="0"
        @dragover.prevent
        @drop.prevent="onTableDrop"
        @click="tableInputRef?.click()"
        @keydown.enter.prevent="tableInputRef?.click()"
        @keydown.space.prevent="tableInputRef?.click()"
      >
        <svg class="dr-drop-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
          <polyline points="17 8 12 3 7 8" />
          <line x1="12" y1="3" x2="12" y2="15" />
        </svg>
        <p class="dr-drop-title">拖拽或点击上传测序结果表（.csv / .tsv / .xlsx / .xls）</p>
        <p class="dr-drop-desc">也可从「生工 16S 比对」订单结果页一键发送到此处</p>
        <input
          ref="tableInputRef"
          type="file"
          accept=".csv,.tsv,.xlsx,.xls"
          hidden
          @change="onTableSelected"
        />
      </div>

      <div v-if="sheetChoices.length > 0" class="dr-banner warn">
        <div style="font-weight: 600; margin-bottom: 8px">检测到多个包含检测结果的工作表，请选择一个导入：</div>
        <div class="dr-bar-left">
          <button
            v-for="s in sheetChoices"
            :key="s.name"
            type="button"
            class="dr-btn sm"
            :disabled="busy"
            @click="pickSheet(s.name)"
          >
            {{ s.name }}（表头第 {{ s.header_row }} 行）
          </button>
        </div>
      </div>

      <div v-if="snapshot.project" class="dr-meta-strip">
        <span>
          当前文件：<strong>{{ snapshot.project.source_name }}</strong>
          · 共 <strong>{{ snapshot.project.rows.length }}</strong> 条记录
          <template v-if="snapshot.project.source_sangon_order">
            · 来源生工订单 <code>{{ snapshot.project.source_sangon_order }}</code>
          </template>
        </span>
        <div class="dr-bar-right">
          <input ref="annInputRef" type="file" accept=".xlsx" hidden @change="onAnnSelected" />
          <button type="button" class="dr-btn sm" :disabled="busy" @click="annInputRef?.click()">
            回灌历史标注 Excel (.xlsx)
          </button>
        </div>
      </div>
    </section>

    <section v-if="metaDraft && snapshot.stats" class="dr-panel" aria-labelledby="dr-meta-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-meta-heading">2. 报告元信息与宿主设置</h4>
          <p class="dr-section-sub">填写宿主物种与审核信息，签发正式确认稿前必须填写审核人。</p>
        </div>
        <button type="button" class="dr-btn primary" :disabled="busy" @click="saveMeta">保存元信息</button>
      </div>

      <div
        v-if="snapshot.stats.pathogen.category.conflict"
        class="dr-banner error"
      >
        {{ snapshot.stats.pathogen.category.message }}
      </div>
      <div v-else-if="snapshot.stats.pathogen.category.message" class="dr-banner warn">
        {{ snapshot.stats.pathogen.category.message }}
      </div>

      <div class="dr-grid-3">
        <div class="dr-field" style="grid-column: span 2">
          <label for="dr-meta-title">报告标题</label>
          <input id="dr-meta-title" v-model="metaDraft.title" type="text" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-number">报告编号（留空自动生成）</label>
          <input id="dr-meta-number" v-model="metaDraft.report_number" type="text" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-species">检测对象（宿主物种）</label>
          <input id="dr-meta-species" v-model="metaDraft.species" type="text" class="dr-input" placeholder="如：鳜鱼、牛蛙、中华鳖" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-category">养殖类别</label>
          <select id="dr-meta-category" v-model="metaDraft.animal_category" class="dr-input">
            <option value="">自动识别（当前：{{ snapshot.stats.pathogen.category.label }}）</option>
            <option v-for="cat in categories" :key="cat" :value="cat">{{ cat }}</option>
          </select>
        </div>
        <div class="dr-field">
          <label for="dr-meta-client">委托方</label>
          <input id="dr-meta-client" v-model="metaDraft.client" type="text" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-reviewer">审核人（签发确认稿必填）</label>
          <input id="dr-meta-reviewer" v-model="metaDraft.reviewer" type="text" class="dr-input" placeholder="请填写审核人姓名" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-cdate">采样日期</label>
          <input id="dr-meta-cdate" v-model="metaDraft.collection_date" type="date" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-rdate">收样日期</label>
          <div class="dr-inline-copy">
            <input id="dr-meta-rdate" v-model="metaDraft.received_date" type="date" class="dr-input" />
            <CopyAboveButton
              label="同采样"
              title="复制采样日期到收样日期"
              :disabled="!metaDraft.collection_date"
              @click="metaDraft && (metaDraft.received_date = metaDraft.collection_date)"
            />
          </div>
        </div>
        <div class="dr-field">
          <label for="dr-meta-method">检测方法</label>
          <input id="dr-meta-method" v-model="metaDraft.method" type="text" class="dr-input" />
        </div>
        <div class="dr-field" style="grid-column: span 2">
          <label for="dr-meta-db">比对数据库</label>
          <input id="dr-meta-db" v-model="metaDraft.database" type="text" class="dr-input" />
        </div>
      </div>

      <div class="dr-bar-right" style="justify-content: flex-end">
        <button type="button" class="dr-btn primary" :disabled="busy" @click="saveMeta">保存元信息</button>
      </div>
    </section>
  </div>
</template>
