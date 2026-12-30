<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import CopyAboveButton from '../../../../../components/common/CopyAboveButton.vue'
import { BioAlertBanner } from '../../../../../components/ui'
import type { DetectionReportSnapshot, HostDefinition, ReportMeta, SheetOption } from '../detectionReportTypes'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  categories: string[]
  hosts?: HostDefinition[]
  busy: boolean
  pendingFile: File | null
  sheetChoices: SheetOption[]
}>()

function normHostText(val: string): string {
  return val.trim().replace(/\s+/g, ' ').toLowerCase()
}

const AUTO_FIRST_GROUPS = new Set(['鸽', '鹌鹑', '蛙', '龟鳖'])

const emit = defineEmits<{
  (e: 'import-file', file: File, sheet?: string): void
  (e: 'import-annotations', file: File): void
  (e: 'save-meta', meta: ReportMeta): void
}>()

function buildMetaDraft(meta?: ReportMeta | null): ReportMeta | null {
  if (!meta) return null
  return {
    ...meta,
    report_date: meta.report_date ?? '',
    collection_date: meta.collection_date ?? '',
    received_date: meta.received_date ?? '',
    logistics: meta.logistics ?? '',
    received: meta.received ?? '',
  }
}

const tableInputRef = ref<HTMLInputElement | null>(null)
const annInputRef = ref<HTMLInputElement | null>(null)
const metaDraft = ref<ReportMeta | null>(buildMetaDraft(props.snapshot.project?.meta))

watch(
  () => [props.snapshot.project?.project_id, props.snapshot.project?.modified] as const,
  () => {
    metaDraft.value = buildMetaDraft(props.snapshot.project?.meta)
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

const liveCategory = computed(() => {
  const fallback = props.snapshot.stats?.pathogen.category ?? {
    value: '',
    label: '待选择',
    source: '待选择',
    host: '',
    host_group: '',
    conflict: false,
    message: '请填写具体检测对象并选择养殖类别',
  }
  const draft = metaDraft.value
  if (!draft) return fallback
  const hostList = props.hosts || []
  const speciesText = normHostText(draft.species || '')
  const selected = (draft.animal_category || '').trim()

  if (hostList.length === 0) {
    return fallback
  }

  let bestLen = 0
  const bestMatches = new Map<string, HostDefinition>()
  if (speciesText) {
    for (const h of hostList) {
      for (const alias of h.aliases) {
        const normAlias = normHostText(alias)
        if (!normAlias || !speciesText.includes(normAlias)) continue
        if (normAlias.length > bestLen) {
          bestLen = normAlias.length
          bestMatches.clear()
          bestMatches.set(h.name, h)
        } else if (normAlias.length === bestLen) {
          bestMatches.set(h.name, h)
        }
      }
    }
  }
  const matchedHost = bestMatches.size === 1 ? Array.from(bestMatches.values())[0] ?? null : null
  let auto = ''
  if (matchedHost) {
    if (matchedHost.categories.length === 1 || AUTO_FIRST_GROUPS.has(matchedHost.group)) {
      auto = matchedHost.categories[0] || ''
    }
  }
  const chosen = selected || auto
  const conflict = Boolean(selected && matchedHost && !matchedHost.categories.includes(selected))
  const message = conflict
    ? '养殖类别与检测对象不一致，请核实后更新建议'
    : !chosen || !matchedHost
      ? '请填写具体检测对象并选择养殖类别'
      : ''
  return {
    value: chosen,
    label: chosen || '待选择',
    source: selected ? '手动设置' : auto ? '按检测对象识别' : '待选择',
    host: matchedHost?.name || '',
    host_group: matchedHost?.group || '',
    conflict,
    message,
  }
})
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

      <BioAlertBanner v-if="sheetChoices.length > 0" tone="warning" compact>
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
      </BioAlertBanner>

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
          <p class="dr-section-sub">填写宿主物种、送检物流、样本状态与审核信息，签发正式确认稿前必须填写审核人。</p>
        </div>
        <button type="button" class="dr-btn primary" :disabled="busy" data-testid="save-meta-btn" @click="saveMeta">保存</button>
      </div>

      <BioAlertBanner
        v-if="liveCategory.conflict"
        tone="error"
        compact
        data-testid="live-category-banner"
      >
        {{ liveCategory.message }}
      </BioAlertBanner>
      <BioAlertBanner
        v-else-if="liveCategory.message"
        tone="warning"
        compact
        data-testid="live-category-banner"
      >
        {{ liveCategory.message }}
      </BioAlertBanner>
      <BioAlertBanner
        v-else-if="liveCategory.host && liveCategory.value"
        tone="success"
        compact
        data-testid="live-category-banner"
      >
        已自动识别宿主「{{ liveCategory.host }}」（养殖类别：{{ liveCategory.label }}），点击「保存」生效。
      </BioAlertBanner>

      <div class="dr-grid-3">
        <div class="dr-field dr-field-span-2">
          <label for="dr-meta-title">报告标题</label>
          <input id="dr-meta-title" v-model="metaDraft.title" name="title" type="text" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-number">报告编号（留空自动生成）</label>
          <input
            id="dr-meta-number"
            v-model="metaDraft.report_number"
            name="report_number"
            type="text"
            class="dr-input"
            autocorrect="off"
            autocapitalize="none"
            spellcheck="false"
          />
        </div>
        <div class="dr-field">
          <label for="dr-meta-species">检测对象（宿主物种）</label>
          <input id="dr-meta-species" v-model="metaDraft.species" name="species" type="text" class="dr-input" placeholder="如：鳜鱼、牛蛙、中华鳖" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-category">养殖类别</label>
          <select id="dr-meta-category" v-model="metaDraft.animal_category" name="animal_category" class="dr-input" data-testid="meta-category-select">
            <option value="">自动识别（当前：{{ liveCategory.label }}）</option>
            <option v-for="cat in categories" :key="cat" :value="cat">{{ cat }}</option>
          </select>
        </div>
        <div class="dr-field">
          <label for="dr-meta-client">委托方</label>
          <input id="dr-meta-client" v-model="metaDraft.client" name="client" type="text" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-cdate">采样日期</label>
          <input id="dr-meta-cdate" v-model="metaDraft.collection_date" name="collection_date" type="date" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-rdate">收样日期</label>
          <div class="dr-inline-copy">
            <input id="dr-meta-rdate" v-model="metaDraft.received_date" name="received_date" type="date" class="dr-input" />
            <CopyAboveButton
              label="同采样"
              title="复制采样日期到收样日期"
              :disabled="!metaDraft.collection_date"
              @click="metaDraft && (metaDraft.received_date = metaDraft.collection_date)"
            />
          </div>
        </div>
        <div class="dr-field">
          <label for="dr-meta-report-date">报告日期</label>
          <input id="dr-meta-report-date" v-model="metaDraft.report_date" name="report_date" type="date" class="dr-input" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-logistics">物流信息</label>
          <input
            id="dr-meta-logistics"
            v-model="metaDraft.logistics"
            name="logistics"
            type="text"
            maxlength="500"
            class="dr-input"
            placeholder="如：顺丰冷链、快递单号、现场送样"
          />
        </div>
        <div class="dr-field">
          <label for="dr-meta-received">样本状态（收样状态）</label>
          <input
            id="dr-meta-received"
            v-model="metaDraft.received"
            name="received"
            type="text"
            maxlength="500"
            class="dr-input"
            placeholder="如：冰袋冷链完好、包装无破损、活体送检"
          />
        </div>
        <div class="dr-field">
          <label for="dr-meta-reviewer">审核人（签发确认稿必填）</label>
          <input id="dr-meta-reviewer" v-model="metaDraft.reviewer" name="reviewer" type="text" class="dr-input" placeholder="请填写审核人姓名" />
        </div>
        <div class="dr-field">
          <label for="dr-meta-method">检测方法</label>
          <input id="dr-meta-method" v-model="metaDraft.method" name="method" type="text" class="dr-input" />
        </div>
        <div class="dr-field dr-field-span-2">
          <label for="dr-meta-db">比对数据库</label>
          <input id="dr-meta-db" v-model="metaDraft.database" name="database" type="text" class="dr-input" />
        </div>
      </div>
    </section>
  </div>
</template>
