import { ref, shallowRef } from 'vue'
import type {
  Freezer,
  StrainRecord,
  SearchFilters,
  ImportTask,
  PendingBlastDraft,
  PreservationDraftItem,
} from './types'
import type { CodeLookupEntry, SourceEntry, SerialCounter } from '../../types/codeSystem'

export function useStrainState() {
  /* ======== 冰箱管理 ======== */
  const freezers = shallowRef<Freezer[]>([])
  const activeFreezerId = ref<string | null>(null)

  /* ======== 数据状态 ======== */
  const records = shallowRef<StrainRecord[]>([])
  
  // === 编码系统状态 ===
  const codeLookupEntries = ref<CodeLookupEntry[]>([]) 
  const sourceEntries = ref<SourceEntry[]>([])      
  const serialCounters = ref<SerialCounter[]>([])     
  const codeConfig = ref({
    assignMode: 'sequential',
    serialDigits: 4,
    version: '1.0.0'
  })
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
  const locationMap = ref<Record<string, string>>({}) // ID -> Name 快速索引
  const serverTotalCount = ref<number>(0) // 后端返回的真实数据总量

  /* ======== 运行时标志 ======== */
  let isPerformingLocalUpdate = false
  let lastLocalUpdateTime = 0

  return {
    freezers,
    activeFreezerId,
    records,
    codeLookupEntries,
    sourceEntries,
    serialCounters,
    codeConfig,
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
