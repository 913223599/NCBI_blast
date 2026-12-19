import { defineStore } from 'pinia'
import { computed } from 'vue'
import { useStrainState } from './state'
import { useSyncActions } from './actions-sync'
import { useRecordsActions } from './actions-records'
import { useFreezerActions } from './actions-freezer'
import { useImportActions } from './actions-import'
import { computePendingUnplacedBoxes, type PendingUnplacedBox } from './unplacedBoxes'
import type {
  Freezer,
  FreezerBox,
  FreezerCabinet,
  FreezerDrawer,
  FreezerShelf,
  Freezer3DLocateRequest,
  Freezer3DLocateTarget,
  HostAssayMatrixData,
  HostAssayRecord,
  PendingBlastDraft,
  PreservationDraftItem,
  LabelPrintSourceContext,
  LysisLinkContext,
  SampleAnalysisLink,
  SampleBatchRecord,
  SampleCategory,
  SearchFilters,
  StrainRecord,
  StrainRecordDetail,
} from './types'

export type {
  Freezer,
  FreezerBox,
  FreezerCabinet,
  FreezerDrawer,
  FreezerShelf,
  Freezer3DLocateRequest,
  Freezer3DLocateTarget,
  HostAssayMatrixData,
  HostAssayRecord,
  PendingBlastDraft,
  PreservationDraftItem,
  LabelPrintSourceContext,
  LysisLinkContext,
  SampleAnalysisLink,
  SampleBatchRecord,
  SampleCategory,
  SearchFilters,
  StrainRecord,
  StrainRecordDetail,
  PendingUnplacedBox,
}

export const useStrainStore = defineStore('strain', () => {
  // 1. 初始化基础状态
  const s = useStrainState()

  // 2. 桥接循环依赖
  let realRefreshDatabase: (() => Promise<void>) | null = null
  const refreshDatabaseProxy = async () => {
    if (realRefreshDatabase) {
      await realRefreshDatabase()
    }
  }

  // 3. 初始化各模块 Actions
  const recordsModule = useRecordsActions(s)
  const freezerModule = useFreezerActions(s)
  const importModule = useImportActions(s, refreshDatabaseProxy)
  const syncModule = useSyncActions(s, recordsModule, freezerModule)

  // 绑定真正的实现
  realRefreshDatabase = () => syncModule.initFromDatabase(true)

  // 启动同步监听
  syncModule.setupSync()

  // 4. 计算属性 (Getters)
  const activeFreezer = computed(() => {
    return s.freezers.value.find(f => f.id === s.activeFreezerId.value)
  })

  const fileCount = computed(() => s.files.value.length)
  const hasInput = computed(() => {
    return s.inputMode.value === 'file'
      ? s.files.value.length > 0
      : s.importText.value.trim().length > 0
  })

  // 统计类 Getters
  const hasData = computed(() => s.records.value.length > 0)
  const filteredCount = computed(() => s.filteredRecords.value.length)
  const selectedCount = computed(() => s.selectedRecords.value.size)
  const totalRecords = computed(() => {
    // 优先使用后端返回的 serverTotalCount，确保数据总量统计准确
    const serverCount = s.serverTotalCount.value
    const localCount = s.records.value.length
    return serverCount > localCount ? serverCount : localCount
  })
  
  const uniqueSpecies = computed(() => {
    const set = new Set(s.records.value.map(r => r.species).filter(Boolean))
    return Array.from(set).sort()
  })
  
  const uniqueCountries = computed(() => {
    const set = new Set(s.records.value.map(r => r.country).filter(Boolean))
    return Array.from(set).sort()
  })

  const pendingUnplacedBoxes = computed<PendingUnplacedBox[]>(() => {
    return computePendingUnplacedBoxes(s.records.value, s.freezers.value)
  })

  const pendingUnplacedBoxCount = computed(() => pendingUnplacedBoxes.value.length)

  // 5. 定义主 Store 暴露的额外逻辑
  function setActiveRecord(record: StrainRecord | null) {
    s.activeRecord.value = record
  }

  function setActiveFreezer(id: string | null) {
    s.activeFreezerId.value = id
  }

  function setSearchFilter<K extends keyof SearchFilters>(key: K, value: SearchFilters[K]) {
    s.searchFilters.value[key] = value
    recordsModule.applyFilters()
  }

  function switchInputMode(mode: 'file' | 'text' | 'ncbi') {
    s.inputMode.value = mode
  }

  function clearImportInput() {
    s.importText.value = ''
    s.files.value = []
  }

  function setPendingBlastDraft(draft: PendingBlastDraft | null) {
    s.pendingBlastDraft.value = draft
  }

  function consumePendingBlastDraft() {
    const draft = s.pendingBlastDraft.value
    s.pendingBlastDraft.value = null
    return draft
  }

  function enqueuePreservationDrafts(items: PreservationDraftItem[]) {
    const existingKeys = new Set(
      s.preservationQueue.value.map(
        (it) => `${it.source_module}::${it.original_code || ''}::${it.species_latin || it.species_cn || ''}`
      )
    )
    const next = [...s.preservationQueue.value]
    for (const item of items) {
      const key = `${item.source_module}::${item.original_code || ''}::${item.species_latin || item.species_cn || ''}`
      if (item.original_code && existingKeys.has(key)) continue
      existingKeys.add(key)
      next.push({ ...item })
    }
    s.preservationQueue.value = next
  }

  function removePreservationDraft(index: number) {
    s.preservationQueue.value = s.preservationQueue.value.filter((_, i) => i !== index)
  }

  function replacePreservationQueue(items: PreservationDraftItem[]) {
    s.preservationQueue.value = items.map((it) => ({ ...it }))
  }

  function clearPreservationQueue() {
    s.preservationQueue.value = []
  }

  function openPreservationWorkbench(options?: { sampleType?: 'Bacteria' | 'Phage' }) {
    if (options?.sampleType) {
      s.preservationDefaultSampleType.value = options.sampleType
    } else if (s.preservationQueue.value.some((it) => it.sample_type === 'Phage')) {
      s.preservationDefaultSampleType.value = 'Phage'
    } else {
      s.preservationDefaultSampleType.value = 'Bacteria'
    }
    s.preservationWorkbenchOpen.value = true
  }

  function closePreservationWorkbench() {
    s.preservationWorkbenchOpen.value = false
  }

  function openLabelPrintModal(ctx: LabelPrintSourceContext) {
    s.labelPrintContext.value = ctx
    s.labelPrintQuickModalOpen.value = true
  }

  function closeLabelPrintModal() {
    s.labelPrintQuickModalOpen.value = false
  }

  function openLysisLinkDialog(ctx: LysisLinkContext) {
    s.lysisLinkContext.value = { ...ctx }
    s.lysisLinkOpen.value = true
  }

  function closeLysisLinkDialog() {
    s.lysisLinkOpen.value = false
  }

  function sendRecordsToLabelWorkbench(ctx: LabelPrintSourceContext) {
    s.labelPrintContext.value = ctx
    s.labelPrintQuickModalOpen.value = false
  }

  function requestLocateIn3D(req: Freezer3DLocateRequest): void {
    s.pendingLocateRequest.value = req
  }

  function consumePendingLocateRequest(): Freezer3DLocateRequest | null {
    const req = s.pendingLocateRequest.value
    s.pendingLocateRequest.value = null
    return req
  }

  function exportSelected(format: 'csv' | 'fasta' | 'json'): string {
    const selected = s.records.value.filter((r: StrainRecord) => s.selectedRecords.value.has(r.id))
    if (selected.length === 0) return ''

    switch (format) {
      case 'csv':
        return generateCSV(selected)
      case 'fasta':
        return generateFASTA(selected)
      case 'json':
        return JSON.stringify(selected, null, 2)
      default:
        return ''
    }
  }

  function generateCSV(data: StrainRecord[]): string {
    const headers = [
      'Sample Code',
      'NCBI Accession',
      'Species',
      'Original Strain',
      'Sample Type',
      'Country',
      'Source',
      'Host',
      'Storage Date',
      'Location',
    ]
    const rows = data.map(r => {
      let locationStr = '-'
      if (r.freezerId && r.boxId) {
        const fId = String(r.freezerId).trim().toLowerCase()
        const bId = String(r.boxId).trim().toLowerCase()
        const path =
          s.locationMap.value[`${fId}|${bId}`] ||
          s.locationMap.value[bId] ||
          s.locationMap.value[`${fId}|name:${bId}`] ||
          '未知位置'
        locationStr = r.position ? `${path} - ${r.position}` : path
      } else if (r.position) {
        locationStr = r.position
      }
      return [
        r.sampleCode || '',
        r.accession || '',
        r.species || '',
        r.strain || '',
        r.sampleType || '',
        r.country || '',
        r.source || '',
        r.host || '',
        r.collectionDate || '',
        locationStr,
      ].map(v => `"${String(v || '').replace(/"/g, '""')}"`).join(',')
    })
    return [headers.join(','), ...rows].join('\n')
  }

  function generateFASTA(data: StrainRecord[]): string {
    return data
      .filter(r => r.sequence)
      .map(r => `>${r.sampleCode || r.accession || r.name || r.id} ${r.species || ''} ${r.strain || ''}`.trim() + `\n${r.sequence}`)
      .join('\n')
  }

  // 6. 返回所有状态和方法
  return {
    ...s,
    ...recordsModule,
    ...freezerModule,
    ...importModule,
    ...syncModule,
    activeFreezer,
    fileCount,
    hasInput,
    hasData,
    filteredCount,
    selectedCount,
    totalRecords,
    uniqueSpecies,
    uniqueCountries,
    pendingUnplacedBoxes,
    pendingUnplacedBoxCount,
    setActiveRecord,
    setActiveFreezer,
    setSearchFilter,
    switchInputMode,
    clearImportInput,
    setPendingBlastDraft,
    consumePendingBlastDraft,
    enqueuePreservationDrafts,
    removePreservationDraft,
    replacePreservationQueue,
    clearPreservationQueue,
    openPreservationWorkbench,
    closePreservationWorkbench,
    openLabelPrintModal,
    closeLabelPrintModal,
    openLysisLinkDialog,
    closeLysisLinkDialog,
    sendRecordsToLabelWorkbench,
    requestLocateIn3D,
    consumePendingLocateRequest,
    exportSelected
  }
})
