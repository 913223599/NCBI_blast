/**
 * 标签打印工坊核心状态机与工作台逻辑 (useLabelPrintWorkbench)
 */
import { computed, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  LabelElement,
  LabelElementType,
  LabelPrintLayoutMode,
  LabelPrintRecord,
  LabelRepeatMode,
  LabelRuntimeCapabilities,
  LabelTemplate,
  LabelTemplateField,
  PrinterInfo,
} from '../../../../../bridge/domains/biobankLabelPrint'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { useStrainStore } from '../../../../../stores/strain'
import { createLogger } from '../../../../../utils/logger'
import {
  BUILTIN_MEDIA_SPECS,
  computeLabelSpecDots,
  loadAllMediaSpecs,
  loadStoredPrintSettings,
  saveCustomMediaSpecs,
  saveStoredPrintSettings,
  type MediaSpecPreset,
} from '../engine/mediaSpecs'
import {
  buildNativeZplPreview,
  expandLabelCopies,
  pairLabelRecords,
} from '../engine/recordMapper'

const log = createLogger('LabelPrintWorkbench')

export type LabelDataSourceTab = 'queue' | 'direct' | 'sequence' | 'import'

const MAX_HISTORY = 50

export function useLabelPrintWorkbench() {
  const appStore = useAppStore()
  const strainStore = useStrainStore()
  const confirmDialog = useConfirmDialog()

  const printers = ref<PrinterInfo[]>([])
  const capabilities = ref<LabelRuntimeCapabilities | null>(null)
  const loadingPrinters = ref(false)

  const templates = ref<LabelTemplate[]>([])
  const loadingTemplates = ref(false)
  const savingTemplate = ref(false)

  const mediaSpecs = ref<MediaSpecPreset[]>(loadAllMediaSpecs())
  const stored = loadStoredPrintSettings()

  const selectedPrinterName = ref<string>(stored.printerName)
  const selectedMediaSpecId = ref<string>(stored.mediaSpecId)
  const selectedTemplateId = ref<string>(stored.templateId)

  const offsetX = ref<number>(stored.offsetX)
  const offsetY = ref<number>(stored.offsetY)
  const darkness = ref<number>(stored.darkness)
  const speed = ref<number>(stored.speed)

  const layoutMode = ref<LabelPrintLayoutMode>('dual_sequential')
  const repeatMode = ref<LabelRepeatMode>('item_first')
  const copies = ref<number>(1)

  // 设计器画布编辑态（支持撤销/重做）
  const workingTemplateName = ref<string>('')
  const workingTemplateFields = ref<LabelTemplateField[]>([])
  const workingElements = ref<LabelElement[]>([])
  const selectedElementIndex = ref<number | null>(null)
  const historyStack = ref<string[]>([])
  const historyPointer = ref<number>(-1)
  const showGridDots = ref<boolean>(true)
  const snapToGrid = ref<boolean>(true)
  const canvasZoom = ref<number>(1.35)

  // 数据来源管理
  const dataSourceTab = ref<LabelDataSourceTab>(
    strainStore.labelPrintContext?.records?.length ? 'queue' : 'direct'
  )
  const directFormData = ref<LabelPrintRecord>({
    name: '大肠杆菌 DH5α',
    latin_name: 'E. coli DH5α',
    vial_id: 'HJBV0001',
    location: 'HJBV-AA-01',
    date: new Date().toISOString().slice(0, 10),
    passage: 'P1',
    tube_order: '1/3',
    original_code: 'S-01',
  })
  const directCopies = ref<number>(1)
  const directAutoIncrement = ref<boolean>(true)

  const seqConfig = ref({
    prefix: 'HJBV',
    startNum: 1,
    count: 12,
    step: 1,
    digits: 4,
    suffix: '',
    extraName: '菌株样品',
    extraLatin: 'Vibrio sp.',
    extraLocation: 'HJBV-AA-01',
  })

  const importedFileName = ref<string>('')
  const importedColumns = ref<string[]>([])
  const importedRecords = ref<LabelPrintRecord[]>([])
  const parsingImport = ref<boolean>(false)
  const resolvedLatinMap = ref<Record<string, string>>({})
  const queriedLatinKeys = new Set<string>()

  function mergeResolvedLatin(records: LabelPrintRecord[]): LabelPrintRecord[] {
    const map = resolvedLatinMap.value
    return records.map((rec) => {
      if (String(rec.latin_name || '').trim()) {
        return rec
      }
      const cnName = String(rec.name || '').trim()
      const resolved = cnName ? map[cnName] : ''
      if (!resolved) {
        return rec
      }
      return {
        ...rec,
        latin_name: resolved,
      }
    })
  }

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
    if (missingNames.length === 0) return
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
    } catch (err) {
      log.warn('resolveLabelLatinNames failed', err)
    }
  }

  const previewModalOpen = ref<boolean>(false)
  const previewPairsPage = ref<number>(0)
  const printing = ref<boolean>(false)
  const zplInspectText = ref<string>('')
  const zplModalOpen = ref<boolean>(false)

  const activeMediaSpec = computed<MediaSpecPreset>(() => {
    return (
      mediaSpecs.value.find((s) => s.id === selectedMediaSpecId.value) ??
      mediaSpecs.value[0] ??
      BUILTIN_MEDIA_SPECS[0]!
    )
  })

  const computedSpec = computed(() =>
    computeLabelSpecDots(activeMediaSpec.value, {
      offsetX: offsetX.value,
      offsetY: offsetY.value,
      darkness: darkness.value,
      speed: speed.value,
    })
  )

  const activeTemplate = computed<LabelTemplate | null>(() => {
    return templates.value.find((t) => t.id === selectedTemplateId.value) ?? templates.value[0] ?? null
  })

  const selectedElement = computed<LabelElement | null>(() => {
    if (
      selectedElementIndex.value === null ||
      selectedElementIndex.value < 0 ||
      selectedElementIndex.value >= workingElements.value.length
    ) {
      return null
    }
    return workingElements.value[selectedElementIndex.value] ?? null
  })

  const canUndo = computed(() => historyPointer.value > 0)
  const canRedo = computed(
    () => historyPointer.value >= 0 && historyPointer.value < historyStack.value.length - 1
  )

  const queueRecords = computed<LabelPrintRecord[]>(() => {
    return mergeResolvedLatin(strainStore.labelPrintContext?.records ?? [])
  })

  const enrichedImportedRecords = computed<LabelPrintRecord[]>(() => {
    return mergeResolvedLatin(importedRecords.value)
  })

  watch(
    () => [strainStore.labelPrintContext?.records, importedRecords.value] as const,
    ([rawQueue, rawImported]) => {
      const combined = [...(rawQueue ?? []), ...(rawImported ?? [])]
      if (combined.length > 0) {
        void enrichMissingLatinNames(combined)
      }
    },
    { immediate: true }
  )

  const previewSampleData = computed<LabelPrintRecord>(() => {
    if (dataSourceTab.value === 'queue' && queueRecords.value.length > 0) {
      return queueRecords.value[0]!
    }
    if (dataSourceTab.value === 'import' && enrichedImportedRecords.value.length > 0) {
      return enrichedImportedRecords.value[0]!
    }
    if (dataSourceTab.value === 'sequence') {
      const serial = `${seqConfig.value.prefix}${String(seqConfig.value.startNum).padStart(seqConfig.value.digits, '0')}${seqConfig.value.suffix}`
      return {
        name: seqConfig.value.extraName || '序列样本',
        latin_name: seqConfig.value.extraLatin || '',
        vial_id: serial,
        code: serial,
        sn: serial,
        location: seqConfig.value.extraLocation || '',
        date: new Date().toISOString().slice(0, 10),
        passage: '',
        tube_order: `1/${Math.max(1, seqConfig.value.count || 1)}`,
      }
    }
    return directFormData.value
  })

  function buildDirectItems(): LabelPrintRecord[] {
    const count = Math.max(1, Math.min(2000, Math.round(directCopies.value || 1)))
    const base = { ...directFormData.value }
    if (!directAutoIncrement.value || count === 1) {
      return Array.from({ length: count }, () => ({ ...base }))
    }
    const rawCode = String(base.vial_id || base.code || base.sn || '')
    const match = /^(.*?)(\d+)$/.exec(rawCode)
    return Array.from({ length: count }, (_, idx) => {
      if (!match) return { ...base }
      const numStr = match[2] || '1'
      const prefix = match[1] || ''
      const nextNum = parseInt(numStr, 10) + idx
      const padded = String(nextNum).padStart(numStr.length, '0')
      const nextVal = `${prefix}${padded}`
      return {
        ...base,
        vial_id: nextVal,
        code: nextVal,
        sn: nextVal,
      }
    })
  }

  function buildSequenceItems(): LabelPrintRecord[] {
    const count = Math.max(1, Math.min(5000, Math.round(seqConfig.value.count || 1)))
    const today = new Date().toISOString().slice(0, 10)
    return Array.from({ length: count }, (_, idx) => {
      const n = seqConfig.value.startNum + idx * (seqConfig.value.step || 1)
      const serial = `${seqConfig.value.prefix}${String(n).padStart(seqConfig.value.digits || 4, '0')}${seqConfig.value.suffix}`
      return {
        name: seqConfig.value.extraName || '序列标签',
        latin_name: seqConfig.value.extraLatin || '',
        vial_id: serial,
        code: serial,
        sn: serial,
        location: seqConfig.value.extraLocation || '',
        date: today,
        passage: '',
        tube_order: `${idx + 1}/${count}`,
      }
    })
  }

  const activePrintRecords = computed<LabelPrintRecord[]>(() => {
    if (dataSourceTab.value === 'queue') {
      return queueRecords.value
    }
    if (dataSourceTab.value === 'import') {
      return enrichedImportedRecords.value
    }
    if (dataSourceTab.value === 'sequence') {
      return buildSequenceItems()
    }
    return buildDirectItems()
  })

  const expandedPreviewRecords = computed<LabelPrintRecord[]>(() => {
    if (dataSourceTab.value === 'direct') {
      return activePrintRecords.value
    }
    if (dataSourceTab.value === 'sequence') {
      return activePrintRecords.value
    }
    return expandLabelCopies(activePrintRecords.value, copies.value, repeatMode.value)
  })

  const previewPairs = computed(() =>
    pairLabelRecords(
      expandedPreviewRecords.value,
      layoutMode.value,
      computedSpec.value.columns
    )
  )

  watch([offsetX, offsetY, darkness, speed, selectedPrinterName, selectedTemplateId, selectedMediaSpecId], () => {
    saveStoredPrintSettings({
      offsetX: offsetX.value,
      offsetY: offsetY.value,
      darkness: darkness.value,
      speed: speed.value,
      printerName: selectedPrinterName.value,
      templateId: selectedTemplateId.value,
      mediaSpecId: selectedMediaSpecId.value,
    })
  })

  watch(
    () => strainStore.labelPrintContext,
    (ctx) => {
      if (ctx && ctx.records.length > 0) {
        dataSourceTab.value = 'queue'
        if (ctx.suggestedTemplateId) {
          selectTemplate(ctx.suggestedTemplateId)
        }
      }
    }
  )

  function pushHistorySnapshot(): void {
    const snapshot = JSON.stringify({
      elements: workingElements.value,
      fields: workingTemplateFields.value,
      name: workingTemplateName.value,
    })
    const sliced = historyStack.value.slice(0, historyPointer.value + 1)
    sliced.push(snapshot)
    if (sliced.length > MAX_HISTORY) {
      sliced.shift()
    }
    historyStack.value = sliced
    historyPointer.value = sliced.length - 1
  }

  function applyTemplateToEditor(tpl: LabelTemplate): void {
    workingTemplateName.value = tpl.name
    workingTemplateFields.value = tpl.fields.map((f) => ({ ...f }))
    workingElements.value = tpl.elements.map((el) => ({ ...el }))
    selectedElementIndex.value = null
    for (const f of tpl.fields) {
      if (f.default && !directFormData.value[f.key]) {
        directFormData.value[f.key] = f.default
      }
    }
    if (tpl.media_spec_id && mediaSpecs.value.some((m) => m.id === tpl.media_spec_id)) {
      selectedMediaSpecId.value = tpl.media_spec_id
    }
    historyStack.value = []
    historyPointer.value = -1
    pushHistorySnapshot()
  }

  function selectTemplate(templateId: string): void {
    const found = templates.value.find((t) => t.id === templateId)
    if (!found) return
    selectedTemplateId.value = found.id
    applyTemplateToEditor(found)
  }

  function undo(): void {
    if (!canUndo.value) return
    historyPointer.value -= 1
    const snap = JSON.parse(historyStack.value[historyPointer.value]!) as {
      elements: LabelElement[]
      fields: LabelTemplateField[]
      name: string
    }
    workingElements.value = snap.elements
    workingTemplateFields.value = snap.fields
    workingTemplateName.value = snap.name
  }

  function redo(): void {
    if (!canRedo.value) return
    historyPointer.value += 1
    const snap = JSON.parse(historyStack.value[historyPointer.value]!) as {
      elements: LabelElement[]
      fields: LabelTemplateField[]
      name: string
    }
    workingElements.value = snap.elements
    workingTemplateFields.value = snap.fields
    workingTemplateName.value = snap.name
  }

  function addElement(kind: LabelElementType | 'filled_rect'): void {
    const nextIdx = workingElements.value.length
    const baseMap: Record<string, LabelElement> = {
      text: {
        type: 'text',
        x: 20,
        y: 16,
        size: 14,
        font_family: 'msyh',
        bold: false,
        align: 'left',
        rotation: 0,
        content: '{name}',
      },
      barcode: {
        type: 'barcode',
        barcode_type: 'code128',
        x: 10,
        y: 62,
        w: 200,
        h: 42,
        show_text: true,
        font_size: 10,
        font_family: 'arial',
        content: '{vial_id}',
      },
      qr: {
        type: 'qr',
        x: 168,
        y: 30,
        mag: 3,
        rotation: 0,
        content: '{vial_id}',
      },
      datamatrix: {
        type: 'datamatrix',
        x: 175,
        y: 52,
        size: 48,
        w: 48,
        h: 48,
        rotation: 0,
        content: '{vial_id}',
      },
      circle: {
        type: 'circle',
        x: 196,
        y: 14,
        cx: 234,
        cy: 52,
        r: 36,
        thickness: 1,
        dashed: true,
        filled: false,
      },
      line: {
        type: 'line',
        x: 10,
        y: 30,
        x2: 228,
        y2: 30,
        width: 1,
      },
      rect: {
        type: 'rect',
        x: 4,
        y: 4,
        w: 220,
        h: 108,
        thickness: 1,
        corner_radius: 4,
        filled: false,
      },
      filled_rect: {
        type: 'rect',
        x: 16,
        y: 16,
        w: 72,
        h: 22,
        thickness: 1,
        corner_radius: 2,
        filled: true,
      },
    }
    const created = baseMap[kind] ?? baseMap.text!
    workingElements.value = [...workingElements.value, { ...created }]
    selectedElementIndex.value = nextIdx
    pushHistorySnapshot()
  }

  function updateElementField<K extends keyof LabelElement>(
    index: number,
    field: K,
    value: LabelElement[K],
    recordHistory = true
  ): void {
    const target = workingElements.value[index]
    if (!target) return
    const next = [...workingElements.value]
    const updated: LabelElement = { ...target, [field]: value }
    if (target.type === 'datamatrix' && field === 'size' && typeof value === 'number') {
      updated.w = value
      updated.h = value
    }
    next[index] = updated
    workingElements.value = next
    if (recordHistory) {
      pushHistorySnapshot()
    }
  }

  function removeElement(index: number): void {
    if (index < 0 || index >= workingElements.value.length) return
    workingElements.value = workingElements.value.filter((_, idx) => idx !== index)
    if (selectedElementIndex.value === index) {
      selectedElementIndex.value = null
    } else if (selectedElementIndex.value !== null && selectedElementIndex.value > index) {
      selectedElementIndex.value -= 1
    }
    pushHistorySnapshot()
  }

  function moveElementOrder(index: number, delta: -1 | 1): void {
    const targetIdx = index + delta
    if (targetIdx < 0 || targetIdx >= workingElements.value.length) return
    const next = [...workingElements.value]
    const current = next[index]!
    next[index] = next[targetIdx]!
    next[targetIdx] = current
    workingElements.value = next
    selectedElementIndex.value = targetIdx
    pushHistorySnapshot()
  }

  function toggleElementLock(index: number): void {
    const el = workingElements.value[index]
    if (!el) return
    updateElementField(index, 'locked', !el.locked)
  }

  function toggleElementHidden(index: number): void {
    const el = workingElements.value[index]
    if (!el) return
    updateElementField(index, 'hidden', !el.hidden)
  }

  function addVariableField(key: string, label: string, defaultVal: string): void {
    const cleanKey = key.trim().replace(/[^A-Za-z0-9_]/g, '')
    if (!cleanKey) return
    if (workingTemplateFields.value.some((f) => f.key === cleanKey)) {
      appStore.showNotification(`变量字段 {${cleanKey}} 已存在`, 'warning')
      return
    }
    workingTemplateFields.value = [
      ...workingTemplateFields.value,
      { key: cleanKey, label: label.trim() || cleanKey, default: defaultVal },
    ]
    if (defaultVal && !directFormData.value[cleanKey]) {
      directFormData.value[cleanKey] = defaultVal
    }
    pushHistorySnapshot()
  }

  function removeVariableField(key: string): void {
    workingTemplateFields.value = workingTemplateFields.value.filter((f) => f.key !== key)
    pushHistorySnapshot()
  }

  function insertMacroToSelected(macro: string): void {
    if (selectedElementIndex.value === null) {
      appStore.showNotification('请先在画布或图层树中选择一个文本/编码元素', 'info')
      return
    }
    const el = workingElements.value[selectedElementIndex.value]
    if (!el) return
    updateElementField(
      selectedElementIndex.value,
      'content',
      `${el.content || ''}${macro}`
    )
  }

  function alignSelectedElement(action: 'center_h' | 'center_v' | 'left' | 'right' | 'top' | 'bottom'): void {
    if (selectedElementIndex.value === null) return
    const el = workingElements.value[selectedElementIndex.value]
    if (!el) return
    const w = computedSpec.value.single_width_dots
    const h = computedSpec.value.single_height_dots
    const elW = el.w || el.size || 60
    const elH = el.h || el.size || 20
    if (action === 'left') updateElementField(selectedElementIndex.value, 'x', 4)
    else if (action === 'right') updateElementField(selectedElementIndex.value, 'x', Math.max(4, w - elW - 4))
    else if (action === 'top') updateElementField(selectedElementIndex.value, 'y', 4)
    else if (action === 'bottom') updateElementField(selectedElementIndex.value, 'y', Math.max(4, h - elH - 4))
    else if (action === 'center_h') updateElementField(selectedElementIndex.value, 'x', Math.max(0, Math.round((w - elW) / 2)))
    else if (action === 'center_v') updateElementField(selectedElementIndex.value, 'y', Math.max(0, Math.round((h - elH) / 2)))
  }

  async function refreshPrinters(): Promise<void> {
    loadingPrinters.value = true
    try {
      const res = await getBridge().listLabelPrinters()
      if (Array.isArray(res?.printers)) {
        printers.value = res.printers
        capabilities.value = res.capabilities ?? null
        if (
          !selectedPrinterName.value ||
          !printers.value.some((p) => p.name === selectedPrinterName.value)
        ) {
          const preferred =
            printers.value.find((p) => p.is_zebra) ??
            printers.value.find((p) => p.is_default) ??
            printers.value[0]
          if (preferred) {
            selectedPrinterName.value = preferred.name
          }
        }
      }
    } catch (err) {
      log.warn('拉取打印机列表失败', err)
    } finally {
      loadingPrinters.value = false
    }
  }

  async function loadTemplates(): Promise<void> {
    loadingTemplates.value = true
    try {
      const res = await getBridge().listLabelTemplates()
      if (Array.isArray(res?.data) && res.data.length > 0) {
        templates.value = res.data
        const ctxTpl = strainStore.labelPrintContext?.suggestedTemplateId
        const desiredId =
          (ctxTpl && templates.value.some((t) => t.id === ctxTpl) ? ctxTpl : '') ||
          (templates.value.some((t) => t.id === selectedTemplateId.value)
            ? selectedTemplateId.value
            : templates.value[0]!.id)
        selectTemplate(desiredId)
      }
    } catch (err) {
      log.warn('加载标签模板失败', err)
    } finally {
      loadingTemplates.value = false
    }
  }

  async function saveCurrentTemplate(): Promise<void> {
    if (!workingTemplateName.value.trim()) {
      appStore.showNotification('请先填写模板名称', 'warning')
      return
    }
    savingTemplate.value = true
    try {
      const cur = activeTemplate.value
      const res = await getBridge().saveLabelTemplate({
        id: cur?.is_custom ? cur.id : undefined,
        name: workingTemplateName.value.trim(),
        description: cur?.description || '用户自定义标签模板',
        media_spec_id: selectedMediaSpecId.value,
        fields: workingTemplateFields.value,
        elements: workingElements.value,
      })
      if (res?.data) {
        await loadTemplates()
        selectTemplate(res.data.id)
        appStore.showNotification(`模板「${res.data.name}」已保存`, 'success')
      } else {
        appStore.showNotification(res?.error || '保存模板失败', 'error')
      }
    } finally {
      savingTemplate.value = false
    }
  }

  async function createNewBlankTemplate(): Promise<void> {
    const newTpl: LabelTemplate = {
      id: '',
      name: `新标签模板 ${templates.value.length + 1}`,
      description: '新建自定义模板',
      is_custom: true,
      media_spec_id: selectedMediaSpecId.value,
      fields: [
        { key: 'name', label: '菌株/样本名称', default: '大肠杆菌 DH5α' },
        { key: 'vial_id', label: '冻存编号', default: 'HJBV0001' },
        { key: 'location', label: '盒位/位置', default: 'HJBV-AA-01' },
        { key: 'date', label: '冻存日期', default: new Date().toISOString().slice(0, 10) },
      ],
      elements: [
        { type: 'rect', x: 4, y: 4, w: 232, h: 112, thickness: 1, corner_radius: 4, filled: false },
        { type: 'text', x: 12, y: 10, size: 15, font_family: 'msyh', bold: true, content: '{name}' },
        { type: 'text', x: 12, y: 36, size: 14, font_family: 'arial', bold: true, content: '{vial_id}' },
        { type: 'text', x: 12, y: 62, size: 13, font_family: 'simhei', content: '{location}' },
        { type: 'text', x: 12, y: 88, size: 12, font_family: 'arial', content: '{date}' },
        { type: 'datamatrix', x: 174, y: 48, size: 52, w: 52, h: 52, content: '{vial_id}' },
      ],
    }
    const res = await getBridge().saveLabelTemplate(newTpl)
    if (res?.data) {
      await loadTemplates()
      selectTemplate(res.data.id)
      appStore.showNotification('已新建自定义模板并进入编辑', 'success')
    }
  }

  async function deleteCurrentCustomTemplate(): Promise<void> {
    const cur = activeTemplate.value
    if (!cur || !cur.is_custom) {
      appStore.showNotification('系统内置模板不可删除', 'warning')
      return
    }
    const ok = await confirmDialog.confirm({
      title: '删除自定义模板',
      message: `确定要删除模板「${cur.name}」吗？该操作不可撤销。`,
      confirmText: '确认删除',
      danger: true,
    })
    if (!ok) return
    const res = await getBridge().deleteLabelTemplate(cur.id)
    if (res?.status === 'success') {
      selectedTemplateId.value = 'cryovial_2ml_dm'
      await loadTemplates()
      appStore.showNotification('自定义模板已删除', 'success')
    } else {
      appStore.showNotification(res?.error || '删除模板失败', 'error')
    }
  }

  function addCustomMediaSpec(spec: Omit<MediaSpecPreset, 'id' | 'is_custom'>): void {
    const created: MediaSpecPreset = {
      ...spec,
      id: `spec_custom_${Date.now()}`,
      is_custom: true,
    }
    mediaSpecs.value = [...mediaSpecs.value, created]
    saveCustomMediaSpecs(mediaSpecs.value)
    selectedMediaSpecId.value = created.id
    appStore.showNotification(`已添加自定义耗材「${created.name}」`, 'success')
  }

  async function calibratePrinter(): Promise<void> {
    if (!selectedPrinterName.value) return
    const res = await getBridge().calibrateLabelPrinter(selectedPrinterName.value)
    if (res?.status === 'success') {
      appStore.showNotification(res.result?.message || '校准指令已下发', 'success')
    } else {
      appStore.showNotification(res?.result?.message || res?.error || '校准指令下发失败', 'error')
    }
  }

  async function printTestPage(): Promise<void> {
    if (!selectedPrinterName.value) return
    const res = await getBridge().printLabelTestPage(selectedPrinterName.value, computedSpec.value)
    if (res?.status === 'success') {
      appStore.showNotification(res.result?.message || '校准标尺测试页已发送', 'success')
    } else {
      appStore.showNotification(res?.result?.message || res?.error || '测试页打印失败', 'error')
    }
  }

  async function handleImportFile(file: File): Promise<void> {
    parsingImport.value = true
    try {
      const res = await getBridge().parseLabelImportFile(file)
      if (res?.status === 'success') {
        importedFileName.value = res.filename
        importedColumns.value = res.columns
        importedRecords.value = res.preview_rows
        void enrichMissingLatinNames(res.preview_rows)
        appStore.showNotification(`已解析 ${res.total_count} 条导入记录`, 'success')
      } else {
        appStore.showNotification(res?.error || '表格文件解析失败', 'error')
      }
    } finally {
      parsingImport.value = false
    }
  }

  function downloadSampleExcel(): void {
    const url = getBridge().getLabelSampleFileUrl(selectedTemplateId.value)
    const link = document.createElement('a')
    link.href = url
    link.download = `${selectedTemplateId.value}_导入样表.xlsx`
    link.style.display = 'none'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
  }

  function openPreviewModal(): void {
    if (activePrintRecords.value.length === 0) {
      appStore.showNotification('当前待打印数据列表为空，请先填写、选择或导入记录', 'warning')
      return
    }
    previewPairsPage.value = 0
    previewModalOpen.value = true
  }

  function openZplInspector(): void {
    zplInspectText.value = buildNativeZplPreview(
      computedSpec.value,
      workingElements.value,
      previewSampleData.value
    )
    zplModalOpen.value = true
  }

  async function executePrintJob(): Promise<boolean> {
    if (!selectedPrinterName.value) {
      appStore.showNotification('请先选择目标打印机', 'warning')
      return false
    }
    if (activePrintRecords.value.length === 0) {
      appStore.showNotification('待打印标签列表为空', 'warning')
      return false
    }
    printing.value = true
    try {
      const res = await getBridge().printLabelBatchRecords({
        printer_name: selectedPrinterName.value,
        template_id: selectedTemplateId.value,
        records: activePrintRecords.value,
        copies: dataSourceTab.value === 'direct' || dataSourceTab.value === 'sequence' ? 1 : copies.value,
        repeat_mode: repeatMode.value,
        mode: layoutMode.value,
        elements: workingElements.value,
        spec: computedSpec.value,
        preservation_batch_id:
          dataSourceTab.value === 'queue'
            ? strainStore.labelPrintContext?.preservationBatchId ?? null
            : null,
      })
      if (res?.status === 'success') {
        appStore.showNotification(
          res.result?.message || `已发送 ${res.total_labels ?? activePrintRecords.value.length} 张标签打印任务`,
          'success'
        )
        previewModalOpen.value = false
        return true
      }
      appStore.showNotification(
        res?.result?.message || res?.detail || res?.error || '打印任务下发失败',
        'error'
      )
      return false
    } finally {
      printing.value = false
    }
  }

  return {
    printers,
    capabilities,
    loadingPrinters,
    templates,
    loadingTemplates,
    savingTemplate,
    mediaSpecs,
    selectedPrinterName,
    selectedMediaSpecId,
    selectedTemplateId,
    activeMediaSpec,
    computedSpec,
    activeTemplate,
    offsetX,
    offsetY,
    darkness,
    speed,
    layoutMode,
    repeatMode,
    copies,
    workingTemplateName,
    workingTemplateFields,
    workingElements,
    selectedElementIndex,
    selectedElement,
    canUndo,
    canRedo,
    showGridDots,
    snapToGrid,
    canvasZoom,
    dataSourceTab,
    directFormData,
    directCopies,
    directAutoIncrement,
    seqConfig,
    importedFileName,
    importedColumns,
    importedRecords,
    parsingImport,
    queueRecords,
    previewSampleData,
    activePrintRecords,
    expandedPreviewRecords,
    previewPairs,
    previewModalOpen,
    previewPairsPage,
    printing,
    zplInspectText,
    zplModalOpen,
    refreshPrinters,
    loadTemplates,
    selectTemplate,
    undo,
    redo,
    addElement,
    updateElementField,
    removeElement,
    moveElementOrder,
    toggleElementLock,
    toggleElementHidden,
    addVariableField,
    removeVariableField,
    insertMacroToSelected,
    alignSelectedElement,
    saveCurrentTemplate,
    createNewBlankTemplate,
    deleteCurrentCustomTemplate,
    addCustomMediaSpec,
    calibratePrinter,
    printTestPage,
    handleImportFile,
    downloadSampleExcel,
    openPreviewModal,
    openZplInspector,
    executePrintJob,
  }
}
