<script setup lang="ts">
/**
 * SyncPreviewDrawer - 3 步向导式数据同步与差异预览抽屉
 * Step 1: 目标模型 / 工作表或剪贴板粘贴 / 宽窄表结构 / 配型面板
 * Step 2: 拉取并预览差异、自动识别表头与列映射微调、增改冲突统计
 * Step 3: 冲突策略选择并事务写入本地库 + 落盘离线快照
 */
import { computed, nextTick, onActivated, onMounted, reactive, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  BiobankConnectorRecord,
  SheetMetaItem,
  SyncCleanedStats,
  SyncDiffItem,
  SyncPreviewResponse,
} from '../../../../../bridge/domains/biobankConnectors'
import type { MatchingPanel } from '../../../../../bridge/domains/biobankMatching'
import { useAppStore } from '../../../../../stores/app'
import { safeCloseDialog, safeShowModal } from '../../../../../utils/dialogHelper'
import { hasBridgeError } from '../composables/useConnectorsWorkspace'

type TargetType = 'matching_assays' | 'strain_records'
type LayoutMode = 'long_table' | 'wide_matrix'
type ConflictStrategy = 'overwrite_remote' | 'keep_local' | 'append_only'
type DiffAction = 'insert' | 'update' | 'conflict' | 'skip' | 'delete' | 'missing_protected'

interface NormalizedPreviewRow {
  action: DiffAction
  keyLabel: string
  data: Record<string, unknown>
}

interface BackendPreviewExtension {
  headers?: string[]
  normalized_preview?: Array<Record<string, unknown>>
  cleaned_stats?: SyncCleanedStats
  fingerprint?: string
  counts?: {
    insert?: number
    new?: number
    update?: number
    conflict?: number
    skip?: number
    unchanged?: number
    field_changed?: number
    deleted?: number
    missing_protected?: number
    deletion_guard_triggered?: number
  }
}

interface MappingFieldDef {
  key: string
  label: string
}

const LONG_ASSAY_MAPPING_FIELDS: MappingFieldDef[] = [
  { key: 'phage_name', label: '噬菌体名称 (phage_name)' },
  { key: 'host_name', label: '宿主菌名称 (host_name)' },
  { key: 'spot_grade', label: '点滴等级 (spot_grade)' },
  { key: 'eop', label: '成斑率 (eop)' },
  { key: 'plaque_diameter_mm', label: '噬斑直径 mm (plaque_diameter_mm)' },
  { key: 'lysis_score', label: '裂解评分 (lysis_score)' },
  { key: 'host_species', label: '宿主物种 (host_species)' },
]

const STRAIN_MAPPING_FIELDS: MappingFieldDef[] = [
  { key: 'sample_code', label: '菌株编号 (sample_code)' },
  { key: 'name', label: '样本名称 (name)' },
  { key: 'species', label: '物种名称 (species)' },
  { key: 'strain', label: '菌株(原编号) (strain)' },
  { key: 'original_code', label: '原编号 (original_code)' },
  { key: 'sample_type', label: '样本类型 (sample_type)' },
  { key: 'country', label: '采集地区 (country)' },
  { key: 'source', label: '分离来源 (source)' },
  { key: 'host', label: '宿主样本 (host)' },
  { key: 'collection_date', label: '入库时间 (collection_date)' },
  { key: 'storage_location', label: '保存位置 (storage_location)' },
  { key: 'accession', label: 'NCBI 登录号 (accession)' },
]

const props = defineProps<{
  open: boolean
  connector: BiobankConnectorRecord | null
  panels: MatchingPanel[]
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'committed'): void
}>()

const appStore = useAppStore()
const dialogRef = ref<HTMLDialogElement | null>(null)

const currentStep = ref<1 | 2 | 3>(1)
const targetType = ref<TargetType>('matching_assays')
const layoutMode = ref<LayoutMode>('long_table')
const panelId = ref<string>('')
const sheetId = ref<string>('')
const rawText = ref<string>('')
const conflictStrategy = ref<ConflictStrategy>('overwrite_remote')

const sheets = ref<SheetMetaItem[]>([])
const sheetsLoading = ref(false)
const previewLoading = ref(false)
const commitLoading = ref(false)

const detectedHeaders = ref<string[]>([])
const previewRows = ref<NormalizedPreviewRow[]>([])
const diffCounts = reactive({
  insert: 0,
  update: 0,
  conflict: 0,
  skip: 0,
  deleted: 0,
  missingProtected: 0,
})
const cleanedStats = ref<SyncCleanedStats | null>(null)
const totalRows = ref(0)
const hasPreviewed = ref(false)

const columnMapping = reactive<Record<string, string>>({})
const widePhageCol = ref('')
const wideMetricMode = ref<'auto' | 'eop' | 'spot'>('auto')
const wideAssayType = ref('spot')

const isClipboardConnector = computed(() => props.connector?.plugin_id === 'clipboard_tabular')

const activeMappingFields = computed<MappingFieldDef[]>(() => {
  if (targetType.value === 'strain_records') return STRAIN_MAPPING_FIELDS
  return LONG_ASSAY_MAPPING_FIELDS
})

function resetPreviewState(): void {
  hasPreviewed.value = false
  detectedHeaders.value = []
  previewRows.value = []
  cleanedStats.value = null
  totalRows.value = 0
  diffCounts.insert = 0
  diffCounts.update = 0
  diffCounts.conflict = 0
  diffCounts.skip = 0
  diffCounts.deleted = 0
  diffCounts.missingProtected = 0
}

function clearColumnMapping(): void {
  for (const key of Object.keys(columnMapping)) {
    delete columnMapping[key]
  }
  widePhageCol.value = ''
  wideMetricMode.value = 'auto'
  wideAssayType.value = 'spot'
}

function syncDialogVisibility(open: boolean): void {
  if (open) {
    safeShowModal(dialogRef.value)
  } else {
    safeCloseDialog(dialogRef.value, 'cancel')
  }
}

async function loadSheets(forceRefresh = true): Promise<void> {
  if (!props.connector || isClipboardConnector.value) return
  sheetsLoading.value = true
  try {
    const res = await getBridge().listConnectorSheets(props.connector.id, forceRefresh)
    const err = hasBridgeError(res)
    if (err) {
      appStore.showNotification(`获取工作表列表失败: ${err}`, 'warning')
      sheets.value = []
      return
    }
    sheets.value = Array.isArray(res.sheets) ? res.sheets : []
    if (
      sheets.value.length > 0 &&
      (!sheetId.value || sheetId.value === '__all_strain_sheets__' || sheetId.value === '__all_matching_sheets__')
    ) {
      const targetVirtualId =
        targetType.value === 'strain_records' ? '__all_strain_sheets__' : '__all_matching_sheets__'
      const mergedSheet = sheets.value.find((item) => item.sheet_id === targetVirtualId)
      sheetId.value = mergedSheet?.sheet_id ?? sheets.value[0]!.sheet_id
    }
  } finally {
    sheetsLoading.value = false
  }
}

function initFromConnector(): void {
  currentStep.value = 1
  resetPreviewState()
  clearColumnMapping()
  sheets.value = []
  rawText.value = ''
  conflictStrategy.value = 'overwrite_remote'

  const conn = props.connector
  if (!conn) {
    sheetId.value = ''
    return
  }
  targetType.value = conn.target_type === 'strain_records' ? 'strain_records' : 'matching_assays'
  sheetId.value =
    targetType.value === 'strain_records' ? '__all_strain_sheets__' : '__all_matching_sheets__'
  layoutMode.value = 'long_table'
  panelId.value = props.panels[0]?.id ?? ''

  if (conn.plugin_id === 'clipboard_tabular') {
    sheetId.value = ''
    const cached = conn.config?.cached_text
    rawText.value = typeof cached === 'string' ? cached : ''
  } else {
    void loadSheets(true)
  }
}

watch(
  () => [props.open, props.connector?.id] as const,
  async ([open]) => {
    if (open) {
      initFromConnector()
    }
    await nextTick()
    syncDialogVisibility(open)
  },
  { immediate: true }
)

onMounted(() => {
  void nextTick(() => {
    if (props.open && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

onActivated(() => {
  void nextTick(() => {
    if (props.open && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

function buildMappingPayload(): Record<string, unknown> | undefined {
  if (targetType.value === 'matching_assays' && layoutMode.value === 'wide_matrix') {
    const wide: Record<string, unknown> = {
      metric_mode: wideMetricMode.value,
      assay_type: wideAssayType.value,
    }
    if (widePhageCol.value.trim()) {
      wide.phage_col = widePhageCol.value.trim()
    }
    return wide
  }
  const custom: Record<string, string> = {}
  for (const [key, val] of Object.entries(columnMapping)) {
    if (val.trim()) custom[key] = val.trim()
  }
  return Object.keys(custom).length > 0 ? custom : undefined
}

function normalizeDiffAction(rawStatus: unknown): DiffAction {
  const s = String(rawStatus || '').toLowerCase()
  if (s === 'new' || s === 'insert') return 'insert'
  if (s === 'update') return 'update'
  if (s === 'conflict') return 'conflict'
  if (s === 'delete') return 'delete'
  if (s === 'missing_protected') return 'missing_protected'
  return 'skip'
}

function normalizePreviewItems(res: SyncPreviewResponse & BackendPreviewExtension): NormalizedPreviewRow[] {
  if (Array.isArray(res.preview_items)) {
    return res.preview_items.map((item: SyncDiffItem) => ({
      action: normalizeDiffAction(item.action),
      keyLabel: item.external_row_key || item.summary || '-',
      data: item.data ?? {},
    }))
  }
  if (Array.isArray(res.normalized_preview)) {
    return res.normalized_preview.map((row) => {
      const action = normalizeDiffAction(row.status)
      const data: Record<string, unknown> = { ...row }
      delete data.status
      delete data.matched_id
      const keyLabel = String(
        row.external_row_key ||
          (row.phage_name && row.host_name ? `${row.phage_name} x ${row.host_name}` : '') ||
          row.sample_code ||
          row.name ||
          '-'
      )
      return { action, keyLabel, data }
    })
  }
  return []
}

function applyPreviewResponse(res: SyncPreviewResponse & BackendPreviewExtension): void {
  detectedHeaders.value = Array.isArray(res.detected_headers)
    ? res.detected_headers
    : Array.isArray(res.headers)
      ? res.headers
      : []
  previewRows.value = normalizePreviewItems(res)
  cleanedStats.value = res.cleaned_stats ?? null
  totalRows.value = Number(res.total_rows ?? previewRows.value.length)
  diffCounts.insert = Number(res.counts?.insert ?? res.counts?.new ?? 0)
  diffCounts.update = Number(res.counts?.update ?? 0)
  diffCounts.conflict = Number(res.counts?.conflict ?? 0)
  diffCounts.skip = Number(res.counts?.skip ?? 0)
  diffCounts.deleted = Number(res.counts?.deleted ?? 0)
  diffCounts.missingProtected = Number(res.counts?.missing_protected ?? 0)
  hasPreviewed.value = true
  currentStep.value = 2
}

async function runPreview(): Promise<void> {
  if (!props.connector) return
  if (isClipboardConnector.value && !rawText.value.trim()) {
    appStore.showNotification('请先在文本框中粘贴需要同步的表格内容', 'warning')
    return
  }

  previewLoading.value = true
  try {
    const res = await getBridge().previewBiobankSync({
      connector_id: props.connector.id,
      sheet_id: isClipboardConnector.value ? undefined : sheetId.value || null,
      target_type: targetType.value,
      layout_mode: targetType.value === 'matching_assays' ? layoutMode.value : 'long_table',
      mapping: buildMappingPayload(),
      conflict_strategy: conflictStrategy.value,
      panel_id: targetType.value === 'matching_assays' ? panelId.value || null : null,
      raw_text: isClipboardConnector.value ? rawText.value : null,
      limit: 200,
      force_refresh: !isClipboardConnector.value,
    })
    const err = hasBridgeError(res)
    if (err) {
      appStore.showNotification(`差异预览失败: ${err}`, 'error')
      return
    }
    applyPreviewResponse(res as SyncPreviewResponse & BackendPreviewExtension)
  } finally {
    previewLoading.value = false
  }
}

async function commitSync(): Promise<void> {
  if (!props.connector) return
  commitLoading.value = true
  try {
    const res = await getBridge().commitBiobankSync({
      connector_id: props.connector.id,
      sheet_id: isClipboardConnector.value ? undefined : sheetId.value || null,
      target_type: targetType.value,
      layout_mode: targetType.value === 'matching_assays' ? layoutMode.value : 'long_table',
      mapping: buildMappingPayload(),
      conflict_strategy: conflictStrategy.value,
      panel_id: targetType.value === 'matching_assays' ? panelId.value || null : null,
      raw_text: isClipboardConnector.value ? rawText.value : null,
      force_refresh: !isClipboardConnector.value,
      delete_missing_mode: 'prune_unreferenced',
    })
    const err = hasBridgeError(res)
    if (err || !res.run) {
      appStore.showNotification(`同步提交失败: ${err || '未知错误'}`, 'error')
      return
    }
    const r = res.run
    const delCount = (r.deleted_count ?? 0) + (r.pruned_empty_count ?? 0)
    const missingMarked = r.missing_marked_count ?? 0
    if (r.deletion_guard_triggered) {
      appStore.showNotification(
        `同步完成：新增 ${r.inserted_count} 条，更新 ${r.updated_count} 条（远端返回 0 条有效行，已触发防误删保护）。`,
        'warning'
      )
    } else {
      const delText = delCount > 0 ? `，清理已删 ${delCount} 条` : ''
      const protText = missingMarked > 0 ? `，受保护标记 ${missingMarked} 条` : ''
      appStore.showNotification(
        `同步完成：新增 ${r.inserted_count} 条，更新 ${r.updated_count} 条${delText}${protText}，跳过 ${r.skipped_count} 条，已归档快照。`,
        missingMarked > 0 ? 'warning' : 'success'
      )
    }
    emit('committed')
  } finally {
    commitLoading.value = false
  }
}

function actionLabel(action: DiffAction): string {
  if (action === 'insert') return '新增'
  if (action === 'update') return '更新'
  if (action === 'conflict') return '冲突'
  if (action === 'delete') return '远端已删'
  if (action === 'missing_protected') return '远端已删(保护)'
  return '跳过'
}

function actionChipClass(action: DiffAction): string {
  if (action === 'insert') return 'ok'
  if (action === 'update') return 'info'
  if (action === 'conflict' || action === 'delete' || action === 'missing_protected') return 'warn'
  return ''
}

function formatCell(value: unknown): string {
  if (value === null || value === undefined || value === '') return '-'
  return String(value)
}

function handleDialogClose(): void {
  if (props.open) {
    emit('close')
  }
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="sync-wizard-dialog"
    closedby="any"
    aria-labelledby="sync-wizard-title"
    @close="handleDialogClose"
  >
    <div v-if="open && connector" class="wizard-shell">
      <header class="wb-dialog-header">
        <div>
          <h3 id="sync-wizard-title" class="wizard-title">
            向导同步：{{ connector.name }}
          </h3>
          <p class="wizard-subtitle">
            支持差异预检、长表/宽表转换与本地备份
          </p>
        </div>
        <button type="button" class="wb-btn-outline" @click="emit('close')">关闭</button>
      </header>

      <div class="step-indicator-bar">
        <button
          type="button"
          class="step-pill"
          :class="{ active: currentStep === 1 }"
          @click="currentStep = 1"
        >
          1. 数据源与结构配置
        </button>
        <button
          type="button"
          class="step-pill"
          :class="{ active: currentStep === 2 }"
          @click="currentStep = 2"
        >
          2. 列映射与差异预览
        </button>
        <button
          type="button"
          class="step-pill"
          :class="{ active: currentStep === 3 }"
          @click="currentStep = 3"
        >
          3. 冲突策略与写入
        </button>
      </div>

      <div class="wb-dialog-body wizard-body">
        <!-- Step 1 -->
        <section class="wizard-section">
          <h4 class="section-heading">Step 1：目标模型与源表设置</h4>
          <div class="step1-grid">
            <div class="field-group">
              <label for="sync-target-select" class="field-label">目标数据模型</label>
              <select
                id="sync-target-select"
                v-model="targetType"
                class="wb-select"
                data-testid="sync-target-select"
              >
                <option value="matching_assays">配型谱</option>
                <option value="strain_records">菌毒种台账</option>
              </select>
            </div>

            <div v-if="targetType === 'matching_assays'" class="field-group">
              <label for="sync-layout-select" class="field-label">表格布局结构</label>
              <select
                id="sync-layout-select"
                v-model="layoutMode"
                class="wb-select"
                data-testid="sync-layout-select"
              >
                <option value="long_table">长表 (每行一条测定记录)</option>
                <option value="wide_matrix">宽表矩阵 (行=噬菌体 / 列=宿主)</option>
              </select>
            </div>

            <div v-if="targetType === 'matching_assays'" class="field-group">
              <label for="sync-panel-select" class="field-label">关联配型面板</label>
              <select
                id="sync-panel-select"
                v-model="panelId"
                class="wb-select"
                data-testid="sync-panel-select"
              >
                <option value="">不关联特定面板（归入默认库）</option>
                <option v-for="panel in panels" :key="panel.id" :value="panel.id">
                  {{ panel.name }}
                </option>
              </select>
            </div>

            <div v-if="!isClipboardConnector" class="field-group">
              <label for="sync-sheet-select" class="field-label">选择工作表 / 文件</label>
              <div class="sheet-select-row">
                <select
                  id="sync-sheet-select"
                  v-model="sheetId"
                  class="wb-select sheet-select"
                  data-testid="sync-sheet-select"
                >
                  <option value="">默认首个工作表</option>
                  <option v-for="sheet in sheets" :key="sheet.sheet_id" :value="sheet.sheet_id">
                    {{ sheet.title }}{{ sheet.row_count ? ` (${sheet.row_count} 行)` : '' }}
                  </option>
                </select>
                <button
                  type="button"
                  class="wb-btn-outline"
                  :disabled="sheetsLoading"
                  @click="loadSheets(true)"
                >
                  {{ sheetsLoading ? '加载中...' : '刷新列表' }}
                </button>
              </div>
            </div>
          </div>

          <div v-if="isClipboardConnector" class="field-group clipboard-box">
            <label for="sync-clipboard-textarea" class="field-label">
              粘贴表格文本（支持从腾讯文档 / WPS / Excel 直接复制 TSV、CSV 或 Markdown 表格）
            </label>
            <textarea
              id="sync-clipboard-textarea"
              v-model="rawText"
              rows="7"
              class="wb-textarea"
              placeholder="例如：&#10;Phage&#9;PAO1&#9;PA14&#10;Phage_A&#9;CL&#9;++"
              data-testid="sync-clipboard-textarea"
            ></textarea>
          </div>

          <div class="step-actions">
            <button
              type="button"
              class="wb-btn-primary"
              :disabled="previewLoading"
              data-testid="sync-preview-btn"
              @click="runPreview"
            >
              {{ previewLoading ? '正在拉取并比对...' : '拉取并预览差异' }}
            </button>
          </div>
        </section>

        <!-- Step 2 -->
        <section v-if="hasPreviewed" class="wizard-section" data-testid="sync-preview-section">
          <h4 class="section-heading">Step 2：字段识别与差异预览（共 {{ totalRows }} 条整理后记录）</h4>

          <div v-if="detectedHeaders.length > 0" class="headers-strip">
            <span class="strip-label">识别到的原始表头：</span>
            <span v-for="hdr in detectedHeaders" :key="hdr" class="wb-chip info">{{ hdr }}</span>
          </div>

          <div class="mapping-card wb-surface-muted">
            <div class="mapping-header">
              <span class="mapping-title">列映射调整（留空则使用自动别名匹配）</span>
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="previewLoading"
                @click="runPreview"
              >
                应用映射重新预览
              </button>
            </div>

            <div v-if="targetType === 'matching_assays' && layoutMode === 'wide_matrix'" class="mapping-grid">
              <div class="field-group">
                <label for="map-phage-col" class="field-label">噬菌体名称列</label>
                <select id="map-phage-col" v-model="widePhageCol" class="wb-select">
                  <option value="">默认第 1 列</option>
                  <option v-for="hdr in detectedHeaders" :key="hdr" :value="hdr">{{ hdr }}</option>
                </select>
              </div>
              <div class="field-group">
                <label for="map-metric-mode" class="field-label">矩阵数值类型</label>
                <select id="map-metric-mode" v-model="wideMetricMode" class="wb-select">
                  <option value="auto">自动识别 (CL/+++/EOP)</option>
                  <option value="spot">点滴等级 (CL / +++ / ++ / + / -)</option>
                  <option value="eop">成斑率 (EOP 数值)</option>
                </select>
              </div>
              <div class="field-group">
                <label for="map-assay-type" class="field-label">测定方法</label>
                <select id="map-assay-type" v-model="wideAssayType" class="wb-select">
                  <option value="spot">点滴法 (spot)</option>
                  <option value="eop">EOP</option>
                  <option value="plaque">噬斑法 (plaque)</option>
                </select>
              </div>
            </div>

            <div v-else class="mapping-grid">
              <div v-for="fld in activeMappingFields" :key="fld.key" class="field-group">
                <label :for="`map-${fld.key}`" class="field-label">{{ fld.label }}</label>
                <select :id="`map-${fld.key}`" v-model="columnMapping[fld.key]" class="wb-select">
                  <option value="">自动匹配</option>
                  <option v-for="hdr in detectedHeaders" :key="hdr" :value="hdr">{{ hdr }}</option>
                </select>
              </div>
            </div>
          </div>

          <div class="wb-kpi-grid">
            <div class="wb-kpi-card success">
              <div class="kpi-label">新增 (Insert)</div>
              <div class="kpi-value">{{ diffCounts.insert }}</div>
            </div>
            <div class="wb-kpi-card primary">
              <div class="kpi-label">更新 (Update)</div>
              <div class="kpi-value">{{ diffCounts.update }}</div>
            </div>
            <div class="wb-kpi-card">
              <div class="kpi-label">冲突 (Conflict)</div>
              <div class="kpi-value warn-text">{{ diffCounts.conflict }}</div>
            </div>
            <div class="wb-kpi-card">
              <div class="kpi-label">跳过 (Skip)</div>
              <div class="kpi-value">{{ diffCounts.skip }}</div>
            </div>
            <div v-if="targetType === 'strain_records' || diffCounts.deleted > 0 || diffCounts.missingProtected > 0" class="wb-kpi-card">
              <div class="kpi-label">远端已删 (待清理)</div>
              <div class="kpi-value warn-text">{{ diffCounts.deleted }}</div>
            </div>
            <div v-if="diffCounts.missingProtected > 0" class="wb-kpi-card">
              <div class="kpi-label">受保护保留</div>
              <div class="kpi-value warn-text">{{ diffCounts.missingProtected }}</div>
            </div>
          </div>

          <div v-if="cleanedStats" class="cleaned-summary-bar wb-surface-muted" data-testid="sync-cleaned-summary">
            <div class="cleaned-metrics">
              <span>已跳过示例行：<strong>{{ cleanedStats.skipped_example_rows ?? 0 }}</strong></span>
              <span>已跳过空白预留孔行：<strong>{{ cleanedStats.skipped_placeholder_rows ?? 0 }}</strong></span>
              <span v-if="cleanedStats.warning_count" class="warn-text">
                属码位置告警：<strong>{{ cleanedStats.warning_count }}</strong> 条
              </span>
            </div>
            <ul v-if="cleanedStats.warnings && cleanedStats.warnings.length > 0" class="cleaned-warnings-list">
              <li v-for="(warn, wIdx) in cleanedStats.warnings.slice(0, 5)" :key="wIdx">{{ warn }}</li>
            </ul>
          </div>

          <div v-if="previewRows.length === 0" class="empty-preview">
            未解析出可入库的数据行，请检查工作表内容、粘贴文本或列映射。
          </div>

          <div v-else class="preview-table-wrap">
            <table class="preview-table">
              <thead>
                <tr v-if="targetType === 'matching_assays'">
                  <th>状态</th>
                  <th>噬菌体</th>
                  <th>宿主菌</th>
                  <th>点滴等级</th>
                  <th>裂解评分</th>
                  <th>EOP</th>
                  <th>噬斑直径 (mm)</th>
                </tr>
                <tr v-else>
                  <th>状态</th>
                  <th>菌株编号</th>
                  <th>物种</th>
                  <th>原编号</th>
                  <th>类型</th>
                  <th>地区</th>
                  <th>来源</th>
                  <th>宿主</th>
                  <th>入库时间</th>
                  <th>保存位置</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(item, idx) in previewRows.slice(0, 50)" :key="`${item.keyLabel}-${idx}`">
                  <td>
                    <span class="wb-chip" :class="actionChipClass(item.action)">
                      {{ actionLabel(item.action) }}
                    </span>
                  </td>
                  <template v-if="targetType === 'matching_assays'">
                    <td>{{ formatCell(item.data.phage_name) }}</td>
                    <td>{{ formatCell(item.data.host_name) }}</td>
                    <td>{{ formatCell(item.data.spot_grade) }}</td>
                    <td>{{ formatCell(item.data.lysis_score) }}</td>
                    <td>{{ formatCell(item.data.eop) }}</td>
                    <td>{{ formatCell(item.data.plaque_diameter_mm) }}</td>
                  </template>
                  <template v-else>
                    <td>{{ formatCell(item.data.sample_code) }}</td>
                    <td>{{ formatCell(item.data.species || item.data.name) }}</td>
                    <td>{{ formatCell(item.data.strain || item.data.original_code) }}</td>
                    <td>{{ formatCell(item.data.sample_type) }}</td>
                    <td>{{ formatCell(item.data.country) }}</td>
                    <td>{{ formatCell(item.data.source) }}</td>
                    <td>{{ formatCell(item.data.host) }}</td>
                    <td>{{ formatCell(item.data.collection_date) }}</td>
                    <td>{{ formatCell(item.data.storage_location || item.data.position) }}</td>
                  </template>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- Step 3 -->
        <section class="wizard-section">
          <h4 class="section-heading">Step 3：冲突解决策略与确认写入</h4>
          <div class="step3-row">
            <div class="field-group strategy-field">
              <label for="sync-strategy-select" class="field-label">本地记录冲突策略</label>
              <select
                id="sync-strategy-select"
                v-model="conflictStrategy"
                class="wb-select"
                data-testid="sync-strategy-select"
              >
                <option value="overwrite_remote">覆盖更新已有记录</option>
                <option value="keep_local">保留本地记录并跳过冲突</option>
                <option value="append_only">仅追加新记录</option>
              </select>
            </div>
            <button
              type="button"
              class="wb-btn-primary"
              :disabled="commitLoading || (isClipboardConnector && !rawText.trim())"
              data-testid="sync-commit-btn"
              @click="commitSync"
            >
              {{ commitLoading ? '正在写入本地库...' : '确认写入并保存本地备份' }}
            </button>
          </div>
        </section>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.sync-wizard-dialog {
  margin: auto 0 auto auto;
  padding: 0;
  border: none;
  border-left: 1px solid #cbd5e1;
  background: #ffffff;
  color: #0f172a;
  width: min(920px, 95vw);
  height: 100vh;
  max-height: 100vh;
  box-shadow: -12px 0 36px rgba(15, 23, 42, 0.16);
}

.sync-wizard-dialog::backdrop {
  background: rgba(15, 23, 42, 0.45);
}

.wizard-shell {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.wizard-title {
  margin: 0;
  font-size: 1.02rem;
  font-weight: 700;
}

.wizard-subtitle {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.step-indicator-bar {
  display: flex;
  gap: 8px;
  padding: 10px 24px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  flex-wrap: wrap;
}

.step-pill {
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #475569;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
}

.step-pill.active {
  background: #eff6ff;
  border-color: #3b82f6;
  color: #1d4ed8;
}

.wizard-body {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.wizard-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
  border-bottom: 1px solid #e2e8f0;
  padding-bottom: 16px;
}

.wizard-section:last-child {
  border-bottom: none;
}

.section-heading {
  margin: 0;
  font-size: 0.88rem;
  font-weight: 700;
  color: #1e293b;
}

.step1-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 12px;
}

.field-group {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field-label {
  font-size: 0.78rem;
  font-weight: 600;
  color: #334155;
}

.sheet-select-row {
  display: flex;
  gap: 6px;
}

.sheet-select {
  flex: 1;
}

.clipboard-box {
  margin-top: 4px;
}

.step-actions {
  display: flex;
  justify-content: flex-end;
}

.headers-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.strip-label {
  font-size: 0.78rem;
  font-weight: 600;
  color: #475569;
}

.mapping-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.mapping-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.mapping-title {
  font-size: 0.8rem;
  font-weight: 700;
  color: #334155;
}

.mapping-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 10px;
}

.kpi-label {
  font-size: 0.76rem;
  color: #64748b;
}

.kpi-value {
  font-size: 1.25rem;
  font-weight: 700;
  color: #0f172a;
}

.warn-text {
  color: #b91c1c;
}

.cleaned-summary-bar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  font-size: 0.78rem;
  color: #475569;
}

.cleaned-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}

.cleaned-warnings-list {
  margin: 0;
  padding-left: 18px;
  color: #b91c1c;
  font-size: 0.75rem;
}

.empty-preview {
  padding: 20px;
  text-align: center;
  border: 1px dashed #cbd5e1;
  border-radius: 10px;
  color: #64748b;
  font-size: 0.84rem;
}

.preview-table-wrap {
  max-height: 280px;
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.preview-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.preview-table th,
.preview-table td {
  padding: 8px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  white-space: nowrap;
}

.preview-table th {
  position: sticky;
  top: 0;
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.step3-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
}

.strategy-field {
  min-width: 280px;
  flex: 1;
}
</style>
