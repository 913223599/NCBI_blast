import { ref, shallowRef } from 'vue'
import type {
  Freezer,
  Freezer3DLocateRequest,
  StrainRecord,
  SearchFilters,
  ImportTask,
  PendingBlastDraft,
  PreservationDraftItem,
  LabelPrintSourceContext,
  LysisLinkContext,
  LysisLinkSummary,
} from './types'

export function useStrainState() {
  /* ======== 冰箱管理 ======== */
  const freezers = shallowRef<Freezer[]>([])
  const activeFreezerId = ref<string | null>(null)

  /* ======== 数据状态 ======== */
  const records = shallowRef<StrainRecord[]>([])
  const isInitialized = ref(false)
  const filteredRecords = shallowRef<StrainRecord[]>([])
  const searchFilters = ref<SearchFilters>({
    keyword: '',
    species: '',
    sampleType: '',
    sequenceType: '',
    country: '',
    dateFrom: '',
    dateTo: '',
    minLength: null,
    maxLength: null,
    integrityOnly: false,
    sortKey: 'sampleCode',
    sortOrder: null
  })

  /* ======== 导入状态 ======== */
  const files = ref<string[]>([]) // 待处理文件列表
  const importTasks = ref<ImportTask[]>([])
  const activeTaskId = ref<string | null>(null)
  const inputMode = ref<'file' | 'text' | 'ncbi'>('file')
  const importText = ref('')

  /* ======== 选择状态 ======== */
  const selectedRecords = ref<Set<string>>(new Set())
  const activeRecord = ref<StrainRecord | null>(null)
  const pendingBlastDraft = ref<PendingBlastDraft | null>(null)
  const preservationQueue = ref<PreservationDraftItem[]>([])
  const preservationWorkbenchOpen = ref<boolean>(false)
  const preservationDefaultSampleType = ref<'Bacteria' | 'Phage'>('Bacteria')
  const labelPrintContext = ref<LabelPrintSourceContext | null>(null)
  const labelPrintQuickModalOpen = ref<boolean>(false)
  // 噬菌体 ⇄ 菌株裂解关联登记弹窗：发起对象与列表计数共享状态
  const lysisLinkContext = ref<LysisLinkContext | null>(null)
  const lysisLinkOpen = ref<boolean>(false)
  const lysisLinkSummary = ref<LysisLinkSummary>({ as_phage: {}, as_host: {}, total_links: 0 })
  const pendingLocateRequest = ref<Freezer3DLocateRequest | null>(null)
  const locationMap = ref<Record<string, string>>({}) // ID -> Name 快速索引
  const serverTotalCount = ref<number>(0) // 后端返回的真实数据总量

  /* ======== 运行时标志 ======== */
  let isPerformingLocalUpdate = false
  let lastLocalUpdateTime = 0

  return {
    freezers,
    activeFreezerId,
    records,
    isInitialized,
    filteredRecords,
    searchFilters,
    files,
    importTasks,
    activeTaskId,
    inputMode,
    importText,
    selectedRecords,
    activeRecord,
    pendingBlastDraft,
    preservationQueue,
    preservationWorkbenchOpen,
    preservationDefaultSampleType,
    labelPrintContext,
    labelPrintQuickModalOpen,
    lysisLinkContext,
    lysisLinkOpen,
    lysisLinkSummary,
    pendingLocateRequest,
    locationMap,
    serverTotalCount,
    getIsUpdating: () => isPerformingLocalUpdate,
    getLastLocalUpdateTime: () => lastLocalUpdateTime,
    setIsUpdating: (val: boolean) => { 
      isPerformingLocalUpdate = val 
      if (val) lastLocalUpdateTime = Date.now()
    }
  }
}

export type StrainState = ReturnType<typeof useStrainState>
