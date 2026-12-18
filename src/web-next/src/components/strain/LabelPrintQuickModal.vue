<script setup lang="ts">
/**
 * LabelPrintQuickModal - 全局快捷标签打印确认弹窗
 * 由批量保藏、历史保藏批次、快速入库、台账多选或样本详情直接唤起，支持一株三管展开与双列实景预览。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { getBridge } from '../../bridge'
import type {
  LabelPrintLayoutMode,
  LabelPrintRecord,
  LabelRepeatMode,
  LabelTemplate,
  PrinterInfo,
} from '../../bridge/domains/biobankLabelPrint'
import type { LabelInfoPatchFields } from '../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../stores/app'
import { useStrainStore } from '../../stores/strain'
import { isPhageType, pickDefaultLabelTemplateId } from '../../stores/strain/sampleTypeUtils'
import { safeCloseDialog, safeShowModal } from '../../utils/dialogHelper'
import { shouldSubmitOnEnter } from '../../utils/ime'
import { formatTiterScientific } from '../../utils/titerFormat'
import { createLogger } from '../../utils/logger'
import {
  BUILTIN_MEDIA_SPECS,
  computeLabelSpecDots,
  loadAllMediaSpecs,
  loadStoredPrintSettings,
  saveStoredPrintSettings,
} from '../../views/Strain/modules/labelPrint/engine/mediaSpecs'
import {
  renderBlankLabelCanvas,
  renderLabelCanvas,
} from '../../views/Strain/modules/labelPrint/engine/canvasRenderer'
import {
  buildPhageSubtitle,
  expandLabelCopies,
  formatPassageLabel,
  pairLabelRecords,
  preservationPayloadToLabelRecords,
  strainRecordsToLabelRecords,
} from '../../views/Strain/modules/labelPrint/engine/recordMapper'

const strainStore = useStrainStore()
const appStore = useAppStore()
const logger = createLogger('LabelPrintQuickModal')
let initSeq = 0
let router: ReturnType<typeof useRouter> | undefined
try {
  router = useRouter()
} catch {
  router = undefined
}

const dialogRef = ref<HTMLDialogElement | null>(null)
const leftCanvasRef = ref<HTMLCanvasElement | null>(null)
const rightCanvasRef = ref<HTMLCanvasElement | null>(null)

const printers = ref<PrinterInfo[]>([])
const templates = ref<LabelTemplate[]>([])
const loadingInit = ref(false)
const printing = ref(false)
const showDetails = ref(false)
const lastResultMsg = ref<{ ok: boolean; text: string } | null>(null)
const resolvedLatinMap = ref<Record<string, string>>({})
const queriedLatinKeys = new Set<string>()
const batchPassageInput = ref('')
const savingPassage = ref(false)
const fieldOverrides = ref<Record<string, Partial<LabelPrintRecord>>>({})

const stored = loadStoredPrintSettings()
const selectedPrinter = ref(stored.printerName)
const selectedTemplateId = ref(stored.templateId || 'cryovial_2ml_dm')
const selectedSpecId = ref(stored.mediaSpecId || 'dual_30x15_g2')
const offsetX = ref(stored.offsetX)
const offsetY = ref(stored.offsetY)
const darkness = ref(stored.darkness)
const speed = ref(stored.speed)
const expandTubes = ref(true)
const layoutMode = ref<LabelPrintLayoutMode>('dual_sequential')
const repeatMode = ref<LabelRepeatMode>('item_first')
const copies = ref(1)
const currentPage = ref(0)

const mediaSpecs = loadAllMediaSpecs()
const currentMediaSpec = computed(
  () =>
    mediaSpecs.find((s) => s.id === selectedSpecId.value) ??
    mediaSpecs[0] ??
    BUILTIN_MEDIA_SPECS[0]!
)
const computedSpec = computed(() =>
  computeLabelSpecDots(currentMediaSpec.value, {
    offsetX: offsetX.value,
    offsetY: offsetY.value,
    darkness: darkness.value,
    speed: speed.value,
  })
)

const activeTemplate = computed(
  () => templates.value.find((t) => t.id === selectedTemplateId.value) ?? templates.value[0] ?? null
)

const canToggleExpandTubes = computed(() => {
  const ctx = strainStore.labelPrintContext
  return Boolean(ctx?.preservationPayload || (ctx?.rawStrainRecords && ctx.rawStrainRecords.length > 0))
})

const rawEffectiveRecords = computed<LabelPrintRecord[]>(() => {
  const ctx = strainStore.labelPrintContext
  if (!ctx) return []
  if (ctx.preservationPayload) {
    return preservationPayloadToLabelRecords(ctx.preservationPayload, expandTubes.value)
  }
  if (ctx.rawStrainRecords && ctx.rawStrainRecords.length > 0) {
    return strainRecordsToLabelRecords(ctx.rawStrainRecords, expandTubes.value)
  }
  return ctx.records || []
})

function getRecordOverrideKey(rec: LabelPrintRecord, idx: number): string {
  const vid = String(rec.vial_id || '').trim().toUpperCase()
  return vid || `__idx_${idx}`
}

const effectiveRecords = computed<LabelPrintRecord[]>(() => {
  const map = resolvedLatinMap.value
  const overrides = fieldOverrides.value
  return rawEffectiveRecords.value.map((rec, idx) => {
    const ovKey = getRecordOverrideKey(rec, idx)
    const patch = overrides[ovKey]
    const nextName = patch && patch.name !== undefined ? String(patch.name) : rec.name
    const cnKey = String(nextName || '').trim()
    const rawPatchLatin = patch && patch.latin_name !== undefined ? String(patch.latin_name) : undefined
    const baseLatin = rawPatchLatin !== undefined ? rawPatchLatin : String(rec.latin_name || '')
    const resolvedLatin = !baseLatin.trim() && cnKey ? map[cnKey] || '' : ''
    const nextLatin = resolvedLatin || baseLatin
    if (!patch && !resolvedLatin) {
      return rec
    }
    const merged: LabelPrintRecord = {
      ...rec,
      ...(patch || {}),
      name: nextName,
      title: nextName,
      latin_name: nextLatin,
    }
    if (isPhageType(merged.sample_type)) {
      const nextSub = buildPhageSubtitle({
        host: String(merged.host || ''),
        titer: String(merged.titer || ''),
        phageOriginalCode: String(merged.phage_original_code || merged.original_code || ''),
        speciesLatin: nextLatin,
      })
      merged.subtitle = nextSub
      if (!nextLatin.trim() && nextSub) {
        merged.latin_name = nextSub
      }
    }
    return merged
  })
})

const hasPhageRecords = computed(() =>
  effectiveRecords.value.some((rec) => isPhageType(rec.sample_type))
)

const missingPassageCount = computed(() =>
  effectiveRecords.value.filter((rec) => !String(rec.passage || '').trim()).length
)

const missingInfoSummary = computed<{ sampleCount: number; labelCount: number; fieldLabels: string[] }>(() => {
  const sampleKeys = new Set<string>()
  const fieldSet = new Set<string>()
  let labelCount = 0
  effectiveRecords.value.forEach((rec, idx) => {
    const missing: string[] = []
    if (!String(rec.passage || '').trim()) missing.push('代数')
    if (!String(rec.name || '').trim()) missing.push('种名')
    if (isPhageType(rec.sample_type)) {
      if (!String(rec.phage_original_code || rec.original_code || '').trim()) missing.push('原编号')
      if (!String(rec.host || '').trim()) missing.push('宿主菌')
      if (!String(rec.titer || '').trim()) missing.push('效价')
    } else if (!String(rec.latin_name || '').trim()) {
      missing.push('学名')
    }
    if (!String(rec.date || '').trim()) missing.push('日期')
    if (missing.length > 0) {
      labelCount += 1
      sampleKeys.add(getRecordOverrideKey(rec, idx))
      missing.forEach((lbl) => fieldSet.add(lbl))
    }
  })
  const order = ['代数', '种名', '学名', '原编号', '宿主菌', '效价', '日期']
  return {
    sampleCount: sampleKeys.size,
    labelCount,
    fieldLabels: order.filter((lbl) => fieldSet.has(lbl)),
  }
})

async function enrichMissingLatinNames(records: LabelPrintRecord[]): Promise<void> {
  const bridge = getBridge()
  if (!bridge || typeof bridge.resolveLabelLatinNames !== 'function') {
    return
  }
  const missingNames: string[] = []
  const seen = new Set<string>()
  for (const rec of records) {
    if (String(rec.latin_name || '').trim()) continue
    const cnName = String(rec.name || '').trim()
    if (!cnName || seen.has(cnName)) continue
    if (resolvedLatinMap.value[cnName] || queriedLatinKeys.has(cnName)) continue
    seen.add(cnName)
    missingNames.push(cnName)
  }
  if (missingNames.length === 0) {
    return
  }
  for (const name of missingNames) {
    queriedLatinKeys.add(name)
  }
  try {
    const res = await bridge.resolveLabelLatinNames(missingNames)
    const mapping = res?.mapping
    if (!mapping || typeof mapping !== 'object') return
    const nextUpdates: Record<string, string> = {}
    for (const [k, v] of Object.entries(mapping)) {
      const latin = String(v || '').trim()
      if (k && latin) {
        nextUpdates[k] = latin
      }
    }
    if (Object.keys(nextUpdates).length > 0) {
      resolvedLatinMap.value = {
        ...resolvedLatinMap.value,
        ...nextUpdates,
      }
    }
  } catch {
    // 词典检索失败不阻塞预览与打印主流程
  }
}

const expandedRecords = computed(() =>
  expandLabelCopies(effectiveRecords.value, copies.value, repeatMode.value)
)

const pairs = computed(() =>
  pairLabelRecords(expandedRecords.value, layoutMode.value, computedSpec.value.columns)
)

const currentPair = computed(() => pairs.value[currentPage.value] ?? { left: null, right: null })

function renderPreviewCanvases(): void {
  const tpl = activeTemplate.value
  const spec = computedSpec.value
  const opts = {
    logicalW: spec.label_width_dots,
    logicalH: spec.label_height_dots,
    is_combo: Boolean(spec.is_combo),
    spec,
  }
  if (currentPair.value.left && tpl) {
    renderLabelCanvas(leftCanvasRef.value, tpl.elements, currentPair.value.left, opts)
  } else {
    renderBlankLabelCanvas(leftCanvasRef.value, spec.label_width_dots, spec.label_height_dots)
  }
  if (spec.columns > 1) {
    if (currentPair.value.right && tpl) {
      renderLabelCanvas(rightCanvasRef.value, tpl.elements, currentPair.value.right, opts)
    } else {
      renderBlankLabelCanvas(rightCanvasRef.value, spec.label_width_dots, spec.label_height_dots)
    }
  }
}

async function initModalData(): Promise<void> {
  const seq = ++initSeq
  loadingInit.value = true
  lastResultMsg.value = null
  currentPage.value = 0
  batchPassageInput.value = ''
  fieldOverrides.value = {}
  const ctx = strainStore.labelPrintContext
  if (ctx?.suggestedTemplateId) {
    selectedTemplateId.value = ctx.suggestedTemplateId
  } else if (effectiveRecords.value.length > 0) {
    selectedTemplateId.value = pickDefaultLabelTemplateId(effectiveRecords.value)
  }
  if (typeof ctx?.expandTubes === 'boolean') {
    expandTubes.value = ctx.expandTubes
  } else {
    expandTubes.value = true
  }
  try {
    const [printerRes, tplRes] = await Promise.all([
      getBridge().listLabelPrinters(),
      getBridge().listLabelTemplates(),
      enrichMissingLatinNames(rawEffectiveRecords.value),
    ])
    if (seq !== initSeq) return
    if (Array.isArray(printerRes?.printers)) {
      printers.value = printerRes.printers
      if (!selectedPrinter.value || !printers.value.some((p) => p.name === selectedPrinter.value)) {
        const preferred =
          printers.value.find((p) => p.is_zebra) ??
          printers.value.find((p) => p.is_default) ??
          printers.value[0]
        if (preferred) selectedPrinter.value = preferred.name
      }
    }
    if (Array.isArray(tplRes?.data) && tplRes.data.length > 0) {
      templates.value = tplRes.data
      if (!templates.value.some((t) => t.id === selectedTemplateId.value)) {
        selectedTemplateId.value = templates.value[0]!.id
      }
    }
  } catch (err) {
    if (seq !== initSeq) return
    logger.error('初始化标签打印弹窗数据失败:', err)
    appStore.showNotification(
      `加载打印机或模板列表失败: ${err instanceof Error ? err.message : String(err)}`,
      'error'
    )
  } finally {
    if (seq === initSeq) {
      loadingInit.value = false
      await nextTick()
      renderPreviewCanvases()
    }
  }
}

watch(
  () => strainStore.labelPrintQuickModalOpen,
  async (open) => {
    await nextTick()
    if (open) {
      safeShowModal(dialogRef.value)
      await initModalData()
    } else {
      safeCloseDialog(dialogRef.value, 'cancel')
    }
  },
  { immediate: true }
)

watch(rawEffectiveRecords, (records) => {
  void enrichMissingLatinNames(records)
})

watch(
  [currentPage, selectedTemplateId, selectedSpecId, layoutMode, repeatMode, copies, expandTubes, pairs, fieldOverrides],
  async () => {
    if (currentPage.value >= pairs.value.length) {
      currentPage.value = Math.max(0, pairs.value.length - 1)
    }
    await nextTick()
    renderPreviewCanvases()
  }
)

type EditableLabelField = 'name' | 'latin_name' | 'original_code' | 'host' | 'titer' | 'passage' | 'date'

const LABEL_FIELD_TO_BACKEND: Record<EditableLabelField, keyof LabelInfoPatchFields> = {
  name: 'species_cn',
  latin_name: 'species_latin',
  original_code: 'original_code',
  host: 'host',
  titer: 'storage_titer',
  passage: 'passage',
  date: 'storage_date',
}

async function persistLabelInfoToDatabase(opts: {
  fields?: LabelInfoPatchFields
  onlyMissing: boolean
  itemUpdates?: Record<string, LabelInfoPatchFields>
  targetRecords: LabelPrintRecord[]
}): Promise<boolean> {
  const ctx = strainStore.labelPrintContext
  const bridge = getBridge()
  const batchId = ctx?.preservationBatchId ? String(ctx.preservationBatchId).trim() : ''
  if (batchId && typeof bridge.updatePreservationBatchLabelInfo === 'function') {
    const res = await bridge.updatePreservationBatchLabelInfo(batchId, {
      ...(opts.fields ? { fields: opts.fields } : {}),
      only_missing: opts.onlyMissing,
      ...(opts.itemUpdates ? { item_updates: opts.itemUpdates } : {}),
    })
    if (res?.error || res?.ok === false) {
      appStore.showNotification(`回写批次标签信息失败: ${res?.error || '操作未完成'}`, 'error')
      return false
    }
    if (ctx && res.label_print_payload) {
      ctx.preservationPayload = res.label_print_payload
    }
    void strainStore.initFromDatabase(true)
    return true
  }

  const targetCodes = Array.from(
    new Set(
      opts.targetRecords
        .map((rec) => String(rec.vial_id || '').trim().toUpperCase())
        .filter(Boolean)
    )
  )
  const targetCodeSet = new Set(targetCodes)
  const rawRecordIds = Array.isArray(ctx?.rawStrainRecords)
    ? ctx.rawStrainRecords
        .filter((row) => {
          const code = String(row.sampleCode || row.name || '').trim().toUpperCase()
          return code && targetCodeSet.has(code)
        })
        .map((row) => row.id)
        .filter(Boolean)
    : []
  if ((targetCodes.length > 0 || rawRecordIds.length > 0) && typeof bridge.backfillStrainLabelInfo === 'function') {
    const res = await bridge.backfillStrainLabelInfo({
      ...(opts.fields ? { fields: opts.fields } : {}),
      only_missing: opts.onlyMissing,
      scope: 'selected',
      sample_codes: targetCodes,
      record_ids: rawRecordIds,
      ...(opts.itemUpdates ? { item_updates: opts.itemUpdates } : {}),
    })
    if (res?.error || res?.ok === false) {
      appStore.showNotification(`回写台账标签信息失败: ${res?.error || '操作未完成'}`, 'error')
      return false
    }
    void strainStore.initFromDatabase(true)
    return true
  }
  return false
}

async function applyQuickPassage(onlyMissing: boolean): Promise<void> {
  const normalized = formatPassageLabel(batchPassageInput.value)
  if (!normalized) {
    appStore.showNotification('请输入有效的传代代数（如 P1）', 'warning')
    return
  }
  const targetPairs = effectiveRecords.value
    .map((rec, idx) => ({ rec, idx }))
    .filter(({ rec }) => !onlyMissing || !String(rec.passage || '').trim())
  if (targetPairs.length === 0) {
    appStore.showNotification('当前待打印记录均已包含传代代数', 'info')
    return
  }
  const nextOverrides = { ...fieldOverrides.value }
  for (const { rec, idx } of targetPairs) {
    const key = getRecordOverrideKey(rec, idx)
    nextOverrides[key] = { ...(nextOverrides[key] || {}), passage: normalized }
  }
  fieldOverrides.value = nextOverrides
  savingPassage.value = true
  try {
    const saved = await persistLabelInfoToDatabase({
      fields: { passage: normalized },
      onlyMissing,
      targetRecords: targetPairs.map((p) => p.rec),
    })
    appStore.showNotification(
      saved
        ? `已将 ${normalized} 补填至标签预览并同步回写本地库`
        : `已将 ${normalized} 应用至当前标签预览`,
      'success'
    )
  } catch (err) {
    logger.error('批量补填传代代数失败:', err)
    appStore.showNotification(
      `补填传代代数回写失败: ${err instanceof Error ? err.message : String(err)}`,
      'error'
    )
  } finally {
    savingPassage.value = false
  }
}

async function handleRowFieldChange(
  rec: LabelPrintRecord,
  idx: number,
  fieldKey: EditableLabelField,
  rawVal: string
): Promise<void> {
  let cleanVal = String(rawVal ?? '').trim()
  if (fieldKey === 'passage') {
    cleanVal = formatPassageLabel(cleanVal)
  } else if (fieldKey === 'titer' && cleanVal) {
    cleanVal = formatTiterScientific(cleanVal)
  }
  const key = getRecordOverrideKey(rec, idx)
  const prevPatch = fieldOverrides.value[key] || {}
  const nextPatch: Partial<LabelPrintRecord> = {
    ...prevPatch,
    [fieldKey]: cleanVal,
    ...(fieldKey === 'original_code' && isPhageType(rec.sample_type) ? { phage_original_code: cleanVal } : {}),
  }
  fieldOverrides.value = {
    ...fieldOverrides.value,
    [key]: nextPatch,
  }
  const vialId = String(rec.vial_id || '').trim().toUpperCase()
  if (!cleanVal || !vialId) {
    return
  }
  const backendField = LABEL_FIELD_TO_BACKEND[fieldKey]
  savingPassage.value = true
  try {
    await persistLabelInfoToDatabase({
      onlyMissing: false,
      itemUpdates: { [vialId]: { [backendField]: cleanVal } },
      targetRecords: [rec],
    })
  } catch (err) {
    logger.error('单行标签字段回写失败:', err)
    appStore.showNotification(
      `标签字段回写失败: ${err instanceof Error ? err.message : String(err)}`,
      'error'
    )
  } finally {
    savingPassage.value = false
  }
}

function handleQuickPassageEnter(ev: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(ev)) return
  ev.preventDefault()
  void applyQuickPassage(missingPassageCount.value > 0)
}

watch([selectedPrinter, selectedTemplateId, selectedSpecId, offsetX, offsetY, darkness, speed], () => {
  saveStoredPrintSettings({
    printerName: selectedPrinter.value,
    templateId: selectedTemplateId.value,
    mediaSpecId: selectedSpecId.value,
    offsetX: offsetX.value,
    offsetY: offsetY.value,
    darkness: darkness.value,
    speed: speed.value,
  })
})

function handleTemplateChanged(): void {
  const tpl = activeTemplate.value
  if (tpl?.media_spec_id && mediaSpecs.some((s) => s.id === tpl.media_spec_id)) {
    selectedSpecId.value = tpl.media_spec_id
  }
}

async function handlePrintTestPage(): Promise<void> {
  if (!selectedPrinter.value) return
  try {
    const res = await getBridge().printLabelTestPage(selectedPrinter.value, computedSpec.value)
    if (res?.status === 'success') {
      appStore.showNotification(res.result?.message || '校准测试页已发送', 'success')
    } else {
      appStore.showNotification(res?.result?.message || res?.error || '测试页发送失败', 'error')
    }
  } catch (err) {
    logger.error('发送校准测试页失败:', err)
    appStore.showNotification(
      `发送校准测试页失败: ${err instanceof Error ? err.message : String(err)}`,
      'error'
    )
  }
}

function handleOpenFullWorkbench(): void {
  strainStore.sendRecordsToLabelWorkbench({
    title: strainStore.labelPrintContext?.title || '标签队列',
    preservationBatchId: strainStore.labelPrintContext?.preservationBatchId,
    preservationPayload: strainStore.labelPrintContext?.preservationPayload,
    rawStrainRecords: strainStore.labelPrintContext?.rawStrainRecords,
    records: effectiveRecords.value,
    suggestedTemplateId: selectedTemplateId.value,
    expandTubes: expandTubes.value,
  })
  if (router && typeof router.push === 'function') {
    void router.push('/strain/label-print')
  }
}

async function handleConfirmPrint(): Promise<void> {
  if (!selectedPrinter.value) {
    appStore.showNotification('请先选择目标打印机', 'warning')
    return
  }
  if (effectiveRecords.value.length === 0) {
    appStore.showNotification('无可打印标签记录', 'warning')
    return
  }
  printing.value = true
  lastResultMsg.value = null
  try {
    const res = await getBridge().printLabelBatchRecords({
      printer_name: selectedPrinter.value,
      template_id: selectedTemplateId.value,
      records: effectiveRecords.value,
      copies: copies.value,
      repeat_mode: repeatMode.value,
      mode: layoutMode.value,
      spec: computedSpec.value,
      preservation_batch_id: strainStore.labelPrintContext?.preservationBatchId ?? null,
    })
    if (res?.status === 'success') {
      const msg = res.result?.message || `已下发 ${expandedRecords.value.length} 张标签至打印队列`
      lastResultMsg.value = { ok: true, text: msg }
      appStore.showNotification(msg, 'success')
    } else {
      const errMsg = res?.result?.message || res?.detail || res?.error || '打印任务下发失败'
      lastResultMsg.value = { ok: false, text: errMsg }
      appStore.showNotification(errMsg, 'error')
    }
  } catch (err) {
    logger.error('批量标签打印下发异常:', err)
    const errMsg = `打印任务下发异常: ${err instanceof Error ? err.message : String(err)}`
    lastResultMsg.value = { ok: false, text: errMsg }
    appStore.showNotification(errMsg, 'error')
  } finally {
    printing.value = false
  }
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="label-quick-dialog"
    closedby="any"
    aria-labelledby="label-quick-modal-title"
    @close="strainStore.closeLabelPrintModal()"
  >
    <div v-if="strainStore.labelPrintQuickModalOpen" class="modal-shell">
      <header class="wb-dialog-header">
        <div>
          <h3 id="label-quick-modal-title" class="modal-title">
            斑马标签打印确认 · {{ strainStore.labelPrintContext?.title || '冻存管标签' }}
          </h3>
          <p class="modal-sub">
            待打记录 {{ effectiveRecords.length }} 条 · 合计出纸 {{ expandedRecords.length }} 张（{{ pairs.length }} 行 ·
            {{ computedSpec.columns === 1 ? '单列' : '双列' }}）
          </p>
        </div>
        <div class="header-actions">
          <button
            type="button"
            class="wb-btn-outline"
            data-testid="quick-print-open-studio-btn"
            @click="handleOpenFullWorkbench"
          >
            前往标签工坊设计模板
          </button>
          <button
            type="button"
            class="wb-btn-outline"
            data-testid="quick-print-close-btn"
            @click="strainStore.closeLabelPrintModal()"
          >
            关闭
          </button>
        </div>
      </header>

      <div class="wb-dialog-body modal-body">
        <div class="controls-grid wb-surface-muted">
          <div class="ctrl-item">
            <label for="qp-printer">目标打印机</label>
            <select id="qp-printer" v-model="selectedPrinter" class="wb-select" data-testid="qp-printer-select">
              <option v-for="p in printers" :key="p.name" :value="p.name">
                {{ p.name }}{{ p.is_virtual ? ' (仿真)' : '' }}
              </option>
            </select>
          </div>

          <div class="ctrl-item">
            <label for="qp-template">标签模板</label>
            <select
              id="qp-template"
              v-model="selectedTemplateId"
              class="wb-select"
              data-testid="qp-template-select"
              @change="handleTemplateChanged"
            >
              <option v-for="t in templates" :key="t.id" :value="t.id">
                {{ t.name }}
              </option>
            </select>
          </div>

          <div class="ctrl-item">
            <label for="qp-spec">耗材规格</label>
            <select id="qp-spec" v-model="selectedSpecId" class="wb-select" data-testid="qp-spec-select">
              <option v-for="s in mediaSpecs" :key="s.id" :value="s.id">
                {{ s.name }}
              </option>
            </select>
          </div>

          <div class="ctrl-item">
            <label for="qp-layout">双列排布模式</label>
            <select id="qp-layout" v-model="layoutMode" class="wb-select">
              <option value="dual_sequential">双列顺序 (左1 右2)</option>
              <option value="dual_duplicate">双列镜像 (左=右)</option>
              <option value="left_only">仅打左列</option>
              <option value="right_only">仅打右列</option>
            </select>
          </div>

          <div class="ctrl-item">
            <label for="qp-copies">每条份数 / 重复模式</label>
            <div class="inline-pair">
              <input id="qp-copies" v-model.number="copies" type="number" min="1" max="500" class="wb-input num-in" />
              <select v-model="repeatMode" class="wb-select" aria-label="多份重复顺序">
                <option value="item_first">逐个重复 (A,A,B,B)</option>
                <option value="set_first">逐份重复 (A,B,A,B)</option>
              </select>
            </div>
          </div>

          <div v-if="canToggleExpandTubes" class="ctrl-item">
            <label>孔位展开方式</label>
            <label class="check-pill">
              <input v-model="expandTubes" type="checkbox" data-testid="qp-expand-tubes-check" />
              <span>一株三管逐管打印（每管独立孔位）</span>
            </label>
          </div>
        </div>

        <!-- 遗漏标签信息便捷补填与持久化回写条 -->
        <div
          class="qp-passage-bar"
          :class="{ 'has-missing': missingInfoSummary.labelCount > 0 }"
          data-testid="qp-passage-backfill-bar"
        >
          <span class="qp-passage-hint">
            <template v-if="missingInfoSummary.labelCount > 0">
              检测到 {{ missingInfoSummary.sampleCount }} 株缺少标签信息（{{ missingInfoSummary.fieldLabels.join('、') }}），可直接补填并保存回本地库：
            </template>
            <template v-else>
              标签信息快捷补填与修正（同步更新预览与本地库）：
            </template>
          </span>
          <div class="qp-passage-actions">
            <input
              v-model="batchPassageInput"
              class="wb-input qp-passage-in"
              placeholder="补填代数（如 P1）"
              aria-label="快捷补填传代代数"
              data-testid="qp-batch-passage-input"
              @keydown.enter="handleQuickPassageEnter"
            />
            <button
              v-if="missingPassageCount > 0"
              type="button"
              class="wb-btn-primary"
              :disabled="savingPassage"
              data-testid="qp-apply-missing-passage-btn"
              @click="applyQuickPassage(true)"
            >
              {{ savingPassage ? '保存中...' : '补填缺失代数并保存' }}
            </button>
            <button
              type="button"
              class="wb-btn-outline"
              :disabled="savingPassage || effectiveRecords.length === 0"
              data-testid="qp-apply-all-passage-btn"
              @click="applyQuickPassage(false)"
            >
              统一设全部代数并保存
            </button>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="qp-toggle-edit-details-btn"
              @click="showDetails = !showDetails"
            >
              {{ showDetails ? '收起逐条编辑' : '逐条补填遗漏信息' }}
            </button>
          </div>
        </div>

        <!-- 实时预览区 -->
        <div class="preview-stage">
          <div class="preview-toolbar">
            <div class="offset-group">
              <span>X 偏移:</span>
              <input v-model.number="offsetX" type="number" class="wb-input mini-num" />
              <span>Y 偏移:</span>
              <input v-model.number="offsetY" type="number" class="wb-input mini-num" />
              <span>浓度:</span>
              <input v-model.number="darkness" type="number" min="0" max="30" class="wb-input mini-num" />
              <span>速度:</span>
              <input v-model.number="speed" type="number" min="1" max="8" class="wb-input mini-num" />
              <button type="button" class="wb-btn-outline" @click="handlePrintTestPage">
                打印标尺测试页
              </button>
            </div>

            <div class="pager-group">
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="currentPage <= 0"
                data-testid="qp-prev-page-btn"
                @click="currentPage--"
              >
                上一组
              </button>
              <span class="page-indicator" data-testid="qp-page-indicator">
                第 {{ pairs.length === 0 ? 0 : currentPage + 1 }} / {{ pairs.length }} 组
              </span>
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="currentPage >= pairs.length - 1"
                data-testid="qp-next-page-btn"
                @click="currentPage++"
              >
                下一组
              </button>
            </div>
          </div>

          <div class="canvas-row">
            <div class="canvas-slot">
              <div class="slot-tag">左列标签</div>
              <canvas ref="leftCanvasRef" class="preview-canvas" />
            </div>
            <div v-if="computedSpec.columns > 1" class="gap-strip">
              {{ computedSpec.col_gap_mm }}mm
            </div>
            <div v-if="computedSpec.columns > 1" class="canvas-slot">
              <div class="slot-tag">右列标签</div>
              <canvas ref="rightCanvasRef" class="preview-canvas" />
            </div>
          </div>
        </div>

        <div class="details-toggle">
          <button type="button" class="wb-btn-link" @click="showDetails = !showDetails">
            {{ showDetails ? '收起待打印明细' : `查看待打印标签明细 (${effectiveRecords.length} 条)` }}
          </button>
        </div>

        <div v-if="showDetails" class="details-table-wrap">
          <table class="details-table">
            <thead>
              <tr>
                <th>#</th>
                <th>样本名称</th>
                <th>拉丁学名</th>
                <th>原编号</th>
                <template v-if="hasPhageRecords">
                  <th>宿主菌</th>
                  <th>效价</th>
                </template>
                <th>编号</th>
                <th>孔位</th>
                <th>代数</th>
                <th>管序</th>
                <th>日期</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(rec, idx) in effectiveRecords.slice(0, 100)" :key="`${rec.vial_id}-${idx}`">
                <td>{{ idx + 1 }}</td>
                <td>
                  <input
                    :value="rec.name || ''"
                    class="wb-input qp-row-text-in"
                    :class="{ 'qp-cell-missing': !String(rec.name || '').trim() }"
                    placeholder="中文种名"
                    aria-label="样本名称"
                    :data-testid="`qp-row-name-${idx}`"
                    @change="handleRowFieldChange(rec, idx, 'name', ($event.target as HTMLInputElement).value)"
                  />
                </td>
                <td>
                  <input
                    :value="rec.latin_name || ''"
                    class="wb-input qp-row-text-in"
                    :class="{ 'qp-cell-missing': !isPhageType(rec.sample_type) && !String(rec.latin_name || '').trim() }"
                    placeholder="拉丁学名"
                    aria-label="拉丁学名"
                    :data-testid="`qp-row-latin-${idx}`"
                    @change="handleRowFieldChange(rec, idx, 'latin_name', ($event.target as HTMLInputElement).value)"
                  />
                </td>
                <td>
                  <input
                    :value="rec.phage_original_code || rec.original_code || ''"
                    class="wb-input qp-row-mini-in"
                    :class="{ 'qp-cell-missing': isPhageType(rec.sample_type) && !String(rec.phage_original_code || rec.original_code || '').trim() }"
                    placeholder="原编号"
                    aria-label="原编号"
                    :data-testid="`qp-row-orig-${idx}`"
                    @change="handleRowFieldChange(rec, idx, 'original_code', ($event.target as HTMLInputElement).value)"
                  />
                </td>
                <template v-if="hasPhageRecords">
                  <td>
                    <input
                      :value="rec.host || ''"
                      class="wb-input qp-row-mini-in"
                      :class="{ 'qp-cell-missing': isPhageType(rec.sample_type) && !String(rec.host || '').trim() }"
                      placeholder="宿主菌"
                      aria-label="宿主菌"
                      :data-testid="`qp-row-host-${idx}`"
                      @change="handleRowFieldChange(rec, idx, 'host', ($event.target as HTMLInputElement).value)"
                    />
                  </td>
                  <td>
                    <input
                      :value="rec.titer || ''"
                      class="wb-input qp-row-mini-in"
                      :class="{ 'qp-cell-missing': isPhageType(rec.sample_type) && !String(rec.titer || '').trim() }"
                      placeholder="效价"
                      aria-label="效价"
                      :data-testid="`qp-row-titer-${idx}`"
                      @change="handleRowFieldChange(rec, idx, 'titer', ($event.target as HTMLInputElement).value)"
                    />
                  </td>
                </template>
                <td class="mono">{{ rec.vial_id }}</td>
                <td class="mono">{{ rec.location || '-' }}</td>
                <td>
                  <input
                    :value="rec.passage || ''"
                    class="wb-input qp-row-passage-in"
                    :class="{ 'qp-cell-missing': !String(rec.passage || '').trim() }"
                    placeholder="如 P1"
                    aria-label="标签传代代数"
                    :data-testid="`qp-row-passage-${idx}`"
                    @change="handleRowFieldChange(rec, idx, 'passage', ($event.target as HTMLInputElement).value)"
                  />
                </td>
                <td>{{ rec.tube_order || '-' }}</td>
                <td>
                  <input
                    :value="rec.date || ''"
                    class="wb-input qp-row-date-in"
                    :class="{ 'qp-cell-missing': !String(rec.date || '').trim() }"
                    placeholder="YYYY-MM-DD"
                    aria-label="冻存日期"
                    :data-testid="`qp-row-date-${idx}`"
                    @change="handleRowFieldChange(rec, idx, 'date', ($event.target as HTMLInputElement).value)"
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="lastResultMsg" class="result-banner" :class="lastResultMsg.ok ? 'ok' : 'err'">
          {{ lastResultMsg.text }}
        </div>
      </div>

      <footer class="wb-dialog-footer modal-footer">
        <span class="footer-note">
          203 DPI 高保真 ^GFA 光栅化输出 · 兼容 Zebra GT820 与离线仿真模式
        </span>
        <div class="footer-btns">
          <button type="button" class="wb-btn-outline" @click="strainStore.closeLabelPrintModal()">
            取消
          </button>
          <button
            type="button"
            class="wb-btn-primary"
            :disabled="printing || loadingInit || effectiveRecords.length === 0"
            data-testid="qp-confirm-print-btn"
            @click="handleConfirmPrint"
          >
            {{ printing ? '正在下发打印任务...' : `确认打印 (${expandedRecords.length} 张)` }}
          </button>
        </div>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.label-quick-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  width: min(960px, 94vw);
  max-height: 90vh;
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 24px 48px rgba(15, 23, 42, 0.24);
}
.label-quick-dialog::backdrop {
  background: rgba(15, 23, 42, 0.5);
}
.modal-shell {
  display: flex;
  flex-direction: column;
  max-height: 90vh;
}
.modal-title {
  margin: 0;
  font-size: 1rem;
  font-weight: 700;
}
.modal-sub {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}
.header-actions {
  display: flex;
  gap: 8px;
}
.modal-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  overflow-y: auto;
}
.controls-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px 14px;
  padding: 12px;
  border-radius: 8px;
}
.ctrl-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.78rem;
}
.ctrl-item > label {
  font-weight: 600;
  color: #475569;
}
.inline-pair {
  display: flex;
  gap: 6px;
}
.num-in {
  width: 68px;
}
.check-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  cursor: pointer;
}
.qp-passage-bar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
}
.qp-passage-bar.has-missing {
  border-color: #fcd34d;
  background: #fffbeb;
}
.qp-passage-hint {
  font-size: 0.78rem;
  font-weight: 600;
  color: #334155;
}
.qp-passage-bar.has-missing .qp-passage-hint {
  color: #92400e;
}
.qp-passage-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.qp-passage-in {
  width: 136px;
}
.qp-row-passage-in {
  width: 68px;
  padding: 3px 6px;
  font-size: 0.74rem;
  text-align: center;
}
.qp-row-text-in {
  width: 112px;
  padding: 3px 6px;
  font-size: 0.74rem;
}
.qp-row-mini-in {
  width: 82px;
  padding: 3px 6px;
  font-size: 0.74rem;
}
.qp-row-date-in {
  width: 96px;
  padding: 3px 6px;
  font-size: 0.74rem;
}
.qp-cell-missing {
  border-color: #f59e0b;
  background: #fffbeb;
}
.preview-stage {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.preview-toolbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.offset-group,
.pager-group {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  color: #475569;
}
.mini-num {
  width: 58px;
  padding: 4px 6px;
}
.page-indicator {
  font-weight: 600;
  color: #0f172a;
}
.canvas-row {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 12px;
  padding: 14px;
  background: #e2e8f0;
  border-radius: 8px;
  overflow-x: auto;
}
.canvas-slot {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}
.slot-tag {
  font-size: 0.7rem;
  font-weight: 600;
  color: #475569;
}
.preview-canvas {
  border: 1px solid #94a3b8;
  border-radius: 4px;
  background: #ffffff;
  box-shadow: 0 4px 10px rgba(15, 23, 42, 0.12);
}
.gap-strip {
  padding: 4px 6px;
  border: 1px dashed #64748b;
  border-radius: 4px;
  font-size: 0.7rem;
  color: #475569;
  background: rgba(255, 255, 255, 0.7);
}
.details-table-wrap {
  max-height: 180px;
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.details-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.76rem;
}
.details-table th,
.details-table td {
  padding: 6px 8px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
}
.details-table th {
  background: #f8fafc;
  font-weight: 600;
  color: #475569;
  position: sticky;
  top: 0;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.result-banner {
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 0.82rem;
  font-weight: 600;
}
.result-banner.ok {
  background: #dcfce7;
  color: #166534;
  border: 1px solid #86efac;
}
.result-banner.err {
  background: #fee2e2;
  color: #991b1b;
  border: 1px solid #fca5a5;
}
.modal-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.footer-note {
  font-size: 0.75rem;
  color: #64748b;
}
.footer-btns {
  display: flex;
  gap: 8px;
}
</style>
