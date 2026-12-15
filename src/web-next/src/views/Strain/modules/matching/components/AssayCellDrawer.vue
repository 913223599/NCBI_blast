<script setup lang="ts">
/**
 * AssayCellDrawer - 单格/单条配型测定记录编辑抽屉
 * 基于原生 <dialog> 实现侧滑抽屉，包含：
 * - 区块 A：点滴法与双层琼脂指标（点滴等级自动联动裂解分 0-5）
 * - 区块 B：液体生长曲线 OD600（CSV 批量解析 / 逐行编辑 / 内联 SVG 曲线绘图 / AUC 与抑制率回写）
 * - 区块 C：本地实验原始资料归档（上传 / 缩略图预览 / 下载 / 确认删除）
 */
import { computed, nextTick, onActivated, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  BiobankAttachmentItem,
  OdCurvePoint,
} from '../../../../../bridge/domains/biobankMatching'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { safeCloseDialog, safeShowModal } from '../../../../../utils/dialogHelper'
import { createLogger } from '../../../../../utils/logger'
import { SPOT_GRADE_OPTIONS } from '../../../../../utils/lysisGrading'
import { mapSpotGradeToScore, type EditingCellDraft } from '../composables/useMatchingWorkspace'

const logger = createLogger('BiobankMatchingDrawer')

interface Props {
  modelValue: EditingCellDraft | null
  saving?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  saving: false,
})

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'save', draft: EditingCellDraft): void
  (e: 'save-od-curve', payload: { draft: EditingCellDraft; points: OdCurvePoint[] }): void
}>()

interface EditableOdRow {
  time_h: number
  treated_od: number
  control_od: number | null
}

const ASSAY_METHODS: Array<{ value: EditingCellDraft['assay_type']; label: string }> = [
  { value: 'spot', label: '点滴法 (Spot Test)' },
  { value: 'eop', label: '成斑效率 (EOP)' },
  { value: 'liquid_od', label: '液体裂解动力学 (OD600)' },
  { value: 'plaque', label: '双层琼脂噬斑法 (Plaque)' },
]

const dialogRef = ref<HTMLDialogElement | null>(null)
const draft = ref<EditingCellDraft | null>(null)
const odRows = ref<EditableOdRow[]>([])
const odCsvText = ref('')
const attachments = ref<BiobankAttachmentItem[]>([])
const attachmentsLoading = ref(false)
const uploadingAttachment = ref(false)
const attachmentNotes = ref('')

const confirmDialog = useConfirmDialog()
const appStore = useAppStore()

function cloneDraft(source: EditingCellDraft): EditingCellDraft {
  return {
    ...source,
    od_curve: source.od_curve ? source.od_curve.map((pt) => ({ ...pt })) : [],
  }
}

function normalizeOdPoint(pt: OdCurvePoint): EditableOdRow | null {
  const timeVal = pt.time_h ?? pt.t
  const treatedVal = pt.treated_od ?? pt.od
  if (typeof timeVal !== 'number' || !Number.isFinite(timeVal)) return null
  if (typeof treatedVal !== 'number' || !Number.isFinite(treatedVal)) return null
  const ctrlVal =
    typeof pt.control_od === 'number' && Number.isFinite(pt.control_od) ? pt.control_od : null
  return {
    time_h: timeVal,
    treated_od: treatedVal,
    control_od: ctrlVal,
  }
}

function syncOdRowsFromDraft(source: EditingCellDraft): void {
  const normalized = (source.od_curve || [])
    .map((pt) => normalizeOdPoint(pt))
    .filter((pt): pt is EditableOdRow => pt !== null)
    .sort((a, b) => a.time_h - b.time_h)

  odRows.value = normalized
  odCsvText.value = normalized
    .map((row) =>
      row.control_od !== null
        ? `${row.time_h},${row.treated_od},${row.control_od}`
        : `${row.time_h},${row.treated_od}`
    )
    .join('\n')
}

let attachReqSeq = 0

async function loadAttachments(assayId: string | undefined): Promise<void> {
  const seq = ++attachReqSeq
  if (!assayId) {
    attachments.value = []
    return
  }
  attachmentsLoading.value = true
  try {
    const res = await getBridge().listBiobankAttachments({
      entity_type: 'assay',
      entity_id: assayId,
    })
    if (seq !== attachReqSeq) return
    attachments.value = Array.isArray(res?.items) ? res.items : []
  } catch (err) {
    if (seq !== attachReqSeq) return
    logger.error('加载测定附件列表失败', err)
    attachments.value = []
  } finally {
    if (seq === attachReqSeq) {
      attachmentsLoading.value = false
    }
  }
}

watch(
  () => props.modelValue,
  async (val) => {
    if (val) {
      draft.value = cloneDraft(val)
      syncOdRowsFromDraft(val)
      void loadAttachments(val.id)
    } else {
      draft.value = null
      odRows.value = []
      odCsvText.value = ''
      attachments.value = []
    }

    await nextTick()
    if (val) {
      safeShowModal(dialogRef.value)
    } else {
      safeCloseDialog(dialogRef.value)
    }
  },
  { immediate: true }
)

onMounted(() => {
  void nextTick(() => {
    if (props.modelValue && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

onActivated(() => {
  void nextTick(() => {
    if (props.modelValue && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

function handleDialogClose(): void {
  if (props.modelValue) {
    emit('close')
  }
}

function handleSpotGradeChange(event: Event): void {
  if (!draft.value) return
  const target = event.target as HTMLSelectElement
  const grade = target.value
  draft.value.spot_grade = grade
  const mappedScore = mapSpotGradeToScore(grade)
  if (mappedScore !== null) {
    draft.value.lysis_score = mappedScore
  }
}

function parseNullableNumber(raw: string): number | null {
  const trimmed = raw.trim()
  if (!trimmed) return null
  const num = Number(trimmed)
  return Number.isFinite(num) ? num : null
}

function addOdRow(): void {
  const lastTime = odRows.value.length > 0 ? (odRows.value[odRows.value.length - 1]?.time_h ?? 0) : -2
  odRows.value = [
    ...odRows.value,
    {
      time_h: Math.max(0, lastTime + 2),
      treated_od: 0.1,
      control_od: 0.1,
    },
  ]
}

function removeOdRow(idx: number): void {
  odRows.value = odRows.value.filter((_, i) => i !== idx)
}

function parseOdCsv(): void {
  const lines = odCsvText.value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0)

  const parsed: EditableOdRow[] = []
  for (const line of lines) {
    const parts = line.split(/[,\t;\s]+/).map((p) => p.trim())
    if (parts.length < 2) continue
    const tVal = Number(parts[0])
    const treatedVal = Number(parts[1])
    if (!Number.isFinite(tVal) || !Number.isFinite(treatedVal)) {
      // 跳过表头等非数字行
      continue
    }
    const ctrlRaw = parts[2] !== undefined ? Number(parts[2]) : NaN
    parsed.push({
      time_h: tVal,
      treated_od: treatedVal,
      control_od: Number.isFinite(ctrlRaw) ? ctrlRaw : null,
    })
  }

  if (parsed.length === 0) {
    appStore.showNotification('未解析出有效时间点，请使用 "time_h, treated_od, control_od" 格式', 'warning')
    return
  }
  parsed.sort((a, b) => a.time_h - b.time_h)
  odRows.value = parsed
}

const SVG_WIDTH = 420
const SVG_HEIGHT = 180
const PAD_LEFT = 42
const PAD_RIGHT = 16
const PAD_TOP = 14
const PAD_BOTTOM = 28

const svgChart = computed(() => {
  if (odRows.value.length < 2) return null
  const sorted = [...odRows.value].sort((a, b) => a.time_h - b.time_h)
  const minT = sorted[0]?.time_h ?? 0
  const maxT = sorted[sorted.length - 1]?.time_h ?? 1
  const tSpan = maxT > minT ? maxT - minT : 1

  const allY: number[] = []
  for (const row of sorted) {
    allY.push(row.treated_od)
    if (row.control_od !== null) allY.push(row.control_od)
  }
  const maxY = Math.max(0.2, ...allY) * 1.1
  const plotW = SVG_WIDTH - PAD_LEFT - PAD_RIGHT
  const plotH = SVG_HEIGHT - PAD_TOP - PAD_BOTTOM

  const toX = (t: number) => PAD_LEFT + ((t - minT) / tSpan) * plotW
  const toY = (y: number) => PAD_TOP + plotH - (Math.max(0, y) / maxY) * plotH

  const treatedPoints = sorted.map((r) => `${toX(r.time_h).toFixed(1)},${toY(r.treated_od).toFixed(1)}`).join(' ')
  const controlRows = sorted.filter((r) => r.control_od !== null)
  const controlPoints =
    controlRows.length >= 2
      ? controlRows
          .map((r) => `${toX(r.time_h).toFixed(1)},${toY(r.control_od ?? 0).toFixed(1)}`)
          .join(' ')
      : ''

  return {
    treatedPoints,
    controlPoints,
    minT: minT.toFixed(1),
    maxT: maxT.toFixed(1),
    maxY: maxY.toFixed(2),
  }
})

function submitAssayForm(): void {
  if (!draft.value) return
  emit('save', cloneDraft(draft.value))
}

function submitOdCurve(): void {
  if (!draft.value) return
  const points: OdCurvePoint[] = odRows.value
    .slice()
    .sort((a, b) => a.time_h - b.time_h)
    .map((row) => ({
      time_h: row.time_h,
      treated_od: row.treated_od,
      ...(row.control_od !== null ? { control_od: row.control_od } : {}),
    }))
  emit('save-od-curve', { draft: cloneDraft(draft.value), points })
}

async function handleAttachmentUpload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || !draft.value?.id) return

  uploadingAttachment.value = true
  try {
    const res = await getBridge().uploadBiobankAttachment({
      entity_type: 'assay',
      entity_id: draft.value.id,
      file,
      notes: attachmentNotes.value.trim() || undefined,
    })
    if (res?.success !== false && res?.item) {
      attachments.value = [res.item, ...attachments.value]
      attachmentNotes.value = ''
      appStore.showNotification(`已上传实验附件「${res.item.file_name}」`, 'success')
    } else {
      appStore.showNotification(res?.error || '附件上传失败', 'error')
    }
  } catch (err) {
    logger.error('附件上传异常', err)
    appStore.showNotification('附件上传失败', 'error')
  } finally {
    uploadingAttachment.value = false
    input.value = ''
  }
}

function isImageAttachment(item: BiobankAttachmentItem): boolean {
  if (item.mime_type && item.mime_type.startsWith('image/')) return true
  const ext = (item.file_ext || '').toLowerCase()
  return ext === '.png' || ext === '.jpg' || ext === '.jpeg' || ext === '.webp' || ext === '.gif'
}

function getAttachmentDownloadUrl(id: string): string {
  return getBridge().getBiobankAttachmentUrl(id)
}

async function handleDeleteAttachment(item: BiobankAttachmentItem): Promise<void> {
  const confirmed = await confirmDialog.confirm({
    title: '删除实验附件',
    message: `确定要删除附件「${item.file_name}」吗？该操作不可撤销。`,
    danger: true,
  })
  if (!confirmed) return

  try {
    const res = await getBridge().deleteBiobankAttachment(item.id)
    if (res?.success === false) {
      appStore.showNotification(res.error || '删除附件失败', 'error')
      return
    }
    attachments.value = attachments.value.filter((a) => a.id !== item.id)
    appStore.showNotification(`已删除附件「${item.file_name}」`, 'success')
  } catch (err) {
    logger.error('删除附件异常', err)
    appStore.showNotification('删除附件失败', 'error')
  }
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="assay-drawer-dialog"
    data-testid="assay-cell-drawer"
    @close="handleDialogClose"
  >
    <div v-if="draft" class="drawer-shell">
      <div class="wb-dialog-header drawer-header">
        <div>
          <h3 class="drawer-title">
            {{ draft.id ? '编辑配型测定记录' : '新增配型测定记录' }}
          </h3>
          <p class="drawer-subtitle">
            {{ draft.phage_name || '未命名噬菌体' }} × {{ draft.host_name || '未命名宿主' }}
          </p>
        </div>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="close-drawer-btn"
          @click="emit('close')"
        >
          关闭
        </button>
      </div>

      <div class="wb-dialog-body drawer-body">
        <!-- 区块 A：点滴法与双层琼脂指标 -->
        <section class="wb-card">
          <div class="block-header">
            <h4 class="block-title">A. 点滴法与双层琼脂指标</h4>
            <button
              type="button"
              class="wb-btn-primary"
              data-testid="save-assay-btn"
              :disabled="saving"
              @click="submitAssayForm"
            >
              {{ saving ? '保存中...' : '保存测定记录' }}
            </button>
          </div>

          <div class="form-grid-2">
            <label class="field-item">
              <span class="field-label">噬菌体名称 *</span>
              <input
                v-model="draft.phage_name"
                type="text"
                class="wb-input"
                placeholder="例如 Phage_KP01"
                required
              />
            </label>

            <label class="field-item">
              <span class="field-label">宿主菌名称 *</span>
              <input
                v-model="draft.host_name"
                type="text"
                class="wb-input"
                placeholder="例如 KP-101"
                required
              />
            </label>

            <label class="field-item">
              <span class="field-label">宿主物种</span>
              <input
                v-model="draft.host_species"
                type="text"
                class="wb-input"
                placeholder="例如 Klebsiella pneumoniae"
              />
            </label>

            <label class="field-item">
              <span class="field-label">测定方法</span>
              <select v-model="draft.assay_type" class="wb-select">
                <option v-for="m in ASSAY_METHODS" :key="m.value" :value="m.value">
                  {{ m.label }}
                </option>
              </select>
            </label>

            <label class="field-item">
              <span class="field-label">点滴法等级 (联动裂解分)</span>
              <select
                class="wb-select"
                data-testid="spot-grade-select"
                :value="draft.spot_grade"
                @change="handleSpotGradeChange"
              >
                <option value="">未选择</option>
                <option v-for="opt in SPOT_GRADE_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>

            <label class="field-item">
              <span class="field-label">裂解评分 (0-5)</span>
              <input
                v-model.number="draft.lysis_score"
                type="number"
                min="0"
                max="5"
                step="1"
                class="wb-input"
                data-testid="lysis-score-input"
              />
            </label>

            <label class="field-item">
              <span class="field-label">EOP (相对成斑率)</span>
              <input
                :value="draft.eop ?? ''"
                type="number"
                min="0"
                step="any"
                class="wb-input"
                @input="draft.eop = parseNullableNumber(($event.target as HTMLInputElement).value)"
              />
            </label>

            <label class="field-item">
              <span class="field-label">噬斑直径 (mm)</span>
              <input
                :value="draft.plaque_diameter_mm ?? ''"
                type="number"
                min="0"
                step="0.1"
                class="wb-input"
                @input="draft.plaque_diameter_mm = parseNullableNumber(($event.target as HTMLInputElement).value)"
              />
            </label>

            <label class="field-item">
              <span class="field-label">晕环直径 (mm)</span>
              <input
                :value="draft.halo_diameter_mm ?? ''"
                type="number"
                min="0"
                step="0.1"
                class="wb-input"
                @input="draft.halo_diameter_mm = parseNullableNumber(($event.target as HTMLInputElement).value)"
              />
            </label>

            <label class="field-item">
              <span class="field-label">MOI</span>
              <input
                :value="draft.moi ?? ''"
                type="number"
                min="0"
                step="any"
                class="wb-input"
                @input="draft.moi = parseNullableNumber(($event.target as HTMLInputElement).value)"
              />
            </label>

            <label class="field-item">
              <span class="field-label">复孔序号</span>
              <input v-model.number="draft.replicate_index" type="number" min="1" step="1" class="wb-input" />
            </label>

            <label class="field-item">
              <span class="field-label">测定日期</span>
              <input v-model="draft.assay_date" type="date" class="wb-input" />
            </label>

            <label class="field-item">
              <span class="field-label">操作员</span>
              <input v-model="draft.operator" type="text" class="wb-input" />
            </label>

            <label class="field-item field-span-2">
              <span class="field-label">实验备注</span>
              <textarea v-model="draft.notes" rows="2" class="wb-textarea" />
            </label>
          </div>
        </section>

        <!-- 区块 B：液体生长曲线 (OD600) -->
        <section class="wb-card">
          <div class="block-header">
            <h4 class="block-title">B. 液体生长曲线 (OD600)</h4>
            <button
              type="button"
              class="wb-btn-primary"
              data-testid="save-od-curve-btn"
              :disabled="saving || odRows.length < 2"
              @click="submitOdCurve"
            >
              保存 OD600 曲线
            </button>
          </div>

          <div class="wb-surface-muted od-metrics-bar" data-testid="od-metrics-summary">
            <span>
              AUC 比值：
              <strong>{{ draft.auc_ratio !== null ? draft.auc_ratio.toFixed(4) : '待计算' }}</strong>
            </span>
            <span>
              生长抑制率：
              <strong>
                {{
                  draft.growth_inhibition_pct !== null
                    ? `${draft.growth_inhibition_pct.toFixed(2)}%`
                    : '待计算'
                }}
              </strong>
            </span>
          </div>

          <div class="od-csv-box">
            <label class="field-item">
              <span class="field-label">粘贴时间序列 CSV (格式：time_h, treated_od, control_od)</span>
              <textarea
                v-model="odCsvText"
                rows="3"
                class="wb-textarea"
                data-testid="od-csv-textarea"
                placeholder="0,0.10,0.10&#10;2,0.12,0.48&#10;4,0.15,0.86"
              />
            </label>
            <div class="od-csv-actions">
              <button
                type="button"
                class="wb-btn-outline"
                data-testid="parse-od-csv-btn"
                @click="parseOdCsv"
              >
                解析 CSV 到数据表
              </button>
              <button type="button" class="wb-btn-outline" @click="addOdRow">+ 添加时间点</button>
            </div>
          </div>

          <!-- 逐行编辑表格 -->
          <div v-if="odRows.length > 0" class="od-table-wrap">
            <table class="od-points-table">
              <thead>
                <tr>
                  <th>时间 (h)</th>
                  <th>处理组 OD600</th>
                  <th>对照组 OD600</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, idx) in odRows" :key="idx">
                  <td>
                    <input v-model.number="row.time_h" type="number" step="0.1" class="wb-input od-num-input" />
                  </td>
                  <td>
                    <input v-model.number="row.treated_od" type="number" step="0.001" class="wb-input od-num-input" />
                  </td>
                  <td>
                    <input
                      :value="row.control_od ?? ''"
                      type="number"
                      step="0.001"
                      class="wb-input od-num-input"
                      @input="row.control_od = parseNullableNumber(($event.target as HTMLInputElement).value)"
                    />
                  </td>
                  <td>
                    <button
                      type="button"
                      class="wb-btn-outline danger"
                      @click="removeOdRow(idx)"
                    >
                      删除
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- SVG 生长曲线图 -->
          <div v-if="svgChart" class="od-chart-box">
            <svg
              :viewBox="`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`"
              class="od-svg"
              data-testid="od-curve-svg"
              aria-label="OD600 生长曲线"
            >
              <line
                :x1="PAD_LEFT"
                :y1="PAD_TOP"
                :x2="PAD_LEFT"
                :y2="SVG_HEIGHT - PAD_BOTTOM"
                stroke="#94a3b8"
                stroke-width="1"
              />
              <line
                :x1="PAD_LEFT"
                :y1="SVG_HEIGHT - PAD_BOTTOM"
                :x2="SVG_WIDTH - PAD_RIGHT"
                :y2="SVG_HEIGHT - PAD_BOTTOM"
                stroke="#94a3b8"
                stroke-width="1"
              />
              <polyline
                v-if="svgChart.controlPoints"
                :points="svgChart.controlPoints"
                fill="none"
                stroke="#64748b"
                stroke-width="2"
                stroke-dasharray="5 3"
              />
              <polyline
                :points="svgChart.treatedPoints"
                fill="none"
                stroke="#2563eb"
                stroke-width="2.2"
              />
              <text :x="PAD_LEFT" :y="SVG_HEIGHT - 8" font-size="10" fill="#475569">
                {{ svgChart.minT }}h
              </text>
              <text
                :x="SVG_WIDTH - PAD_RIGHT - 28"
                :y="SVG_HEIGHT - 8"
                font-size="10"
                fill="#475569"
              >
                {{ svgChart.maxT }}h
              </text>
              <text x="4" :y="PAD_TOP + 10" font-size="10" fill="#475569">
                {{ svgChart.maxY }}
              </text>
              <text x="4" :y="SVG_HEIGHT - PAD_BOTTOM" font-size="10" fill="#475569">0</text>
            </svg>
            <div class="od-legend">
              <span class="od-legend-item"><span class="line-swatch treated"></span>噬菌体处理组</span>
              <span class="od-legend-item"><span class="line-swatch control"></span>无噬菌体对照组</span>
            </div>
          </div>
          <div v-else class="wb-surface-muted empty-od-hint">
            录入至少 2 个时间点后自动绘制 OD600 生长曲线并可保存计算 AUC。
          </div>
        </section>

        <!-- 区块 C：本地实验原始资料归档 -->
        <section class="wb-card">
          <div class="block-header">
            <h4 class="block-title">C. 本地实验原始资料归档</h4>
          </div>

          <div v-if="!draft.id" class="wb-surface-muted empty-od-hint">
            请先保存测定记录，生成记录 ID 后即可上传平板照片、Excel 或 PDF 原始资料。
          </div>

          <template v-else>
            <div class="att-upload-bar">
              <input
                v-model="attachmentNotes"
                type="text"
                class="wb-input"
                placeholder="附件说明（可选，例如：37度 18h 平板照片）"
              />
              <label class="wb-btn-outline upload-label">
                <span>{{ uploadingAttachment ? '上传中...' : '选择文件上传' }}</span>
                <input
                  type="file"
                  class="hidden-file-input"
                  :disabled="uploadingAttachment"
                  @change="handleAttachmentUpload"
                />
              </label>
            </div>

            <div v-if="attachmentsLoading" class="empty-od-hint">正在加载附件列表...</div>
            <div v-else-if="attachments.length === 0" class="wb-surface-muted empty-od-hint">
              暂无归档附件。
            </div>
            <ul v-else class="att-list">
              <li v-for="att in attachments" :key="att.id" class="att-item">
                <div class="att-preview">
                  <img
                    v-if="isImageAttachment(att)"
                    :src="getAttachmentDownloadUrl(att.id)"
                    :alt="att.file_name"
                    class="att-thumb"
                  />
                  <div v-else class="att-ext-badge">
                    {{ (att.file_ext || 'FILE').replace('.', '').toUpperCase() }}
                  </div>
                </div>
                <div class="att-meta">
                  <div class="att-name">{{ att.file_name }}</div>
                  <div class="att-sub">
                    {{ formatFileSize(att.size_bytes) }}
                    <span v-if="att.notes"> | {{ att.notes }}</span>
                  </div>
                </div>
                <div class="att-actions">
                  <a
                    :href="getAttachmentDownloadUrl(att.id)"
                    :download="att.file_name"
                    class="wb-btn-outline"
                  >
                    下载
                  </a>
                  <button
                    type="button"
                    class="wb-btn-outline danger"
                    :data-testid="`delete-att-${att.id}`"
                    @click="handleDeleteAttachment(att)"
                  >
                    删除
                  </button>
                </div>
              </li>
            </ul>
          </template>
        </section>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.assay-drawer-dialog {
  border: none;
  padding: 0;
  margin: 0 0 0 auto;
  width: min(620px, 96vw);
  height: 100vh;
  max-height: 100vh;
  box-shadow: -8px 0 36px rgba(15, 23, 42, 0.22);
}

.assay-drawer-dialog::backdrop {
  background: rgba(15, 23, 42, 0.42);
}

.drawer-shell {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #f8fafc;
}

.drawer-header {
  background: #ffffff;
}

.drawer-title {
  margin: 0;
  font-size: 1rem;
  color: #0f172a;
}

.drawer-subtitle {
  margin: 3px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.block-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.block-title {
  margin: 0;
  font-size: 0.9rem;
  color: #1e293b;
}

.form-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.field-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-span-2 {
  grid-column: span 2;
}

.field-label {
  font-size: 0.76rem;
  font-weight: 600;
  color: #475569;
}

.od-metrics-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  font-size: 0.84rem;
  color: #1e293b;
}

.od-csv-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.od-csv-actions {
  display: flex;
  gap: 8px;
}

.od-table-wrap {
  max-height: 180px;
  overflow-y: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.od-points-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.78rem;
}

.od-points-table th,
.od-points-table td {
  padding: 5px 8px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
}

.od-num-input {
  width: 92px;
  padding: 4px 6px;
}

.od-chart-box {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  background: #ffffff;
}

.od-svg {
  width: 100%;
  height: auto;
  display: block;
}

.od-legend {
  display: flex;
  justify-content: center;
  gap: 16px;
  margin-top: 6px;
  font-size: 0.75rem;
  color: #475569;
}

.od-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.line-swatch {
  width: 16px;
  height: 2px;
  display: inline-block;
}

.line-swatch.treated {
  background: #2563eb;
}

.line-swatch.control {
  border-top: 2px dashed #64748b;
}

.empty-od-hint {
  font-size: 0.8rem;
  color: #64748b;
}

.att-upload-bar {
  display: flex;
  gap: 8px;
  align-items: center;
}

.att-upload-bar .wb-input {
  flex: 1;
}

.upload-label {
  position: relative;
  overflow: hidden;
}

.hidden-file-input {
  position: absolute;
  inset: 0;
  opacity: 0;
  cursor: pointer;
}

.att-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.att-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
}

.att-preview {
  width: 44px;
  height: 44px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  overflow: hidden;
  background: #f1f5f9;
}

.att-thumb {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.att-ext-badge {
  font-size: 0.68rem;
  font-weight: 700;
  color: #475569;
}

.att-meta {
  flex: 1;
  min-width: 0;
}

.att-name {
  font-size: 0.82rem;
  font-weight: 600;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.att-sub {
  font-size: 0.72rem;
  color: #64748b;
}

.att-actions {
  display: inline-flex;
  gap: 6px;
  flex-shrink: 0;
}
</style>
