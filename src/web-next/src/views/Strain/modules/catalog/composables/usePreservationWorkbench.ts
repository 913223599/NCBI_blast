/**
 * usePreservationWorkbench - 新规则菌株批量保藏工作台核心状态与交互协调
 */
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { getBridge } from '../../../../../bridge'
import { PRESERVATION_BATCH_HISTORY_LIMIT } from '../../../../../bridge/domains/biobankPreservation'
import type { BiobankConnectorRecord } from '../../../../../bridge/domains/biobankConnectors'
import type {
  FreezerBindingOption,
  GenusRuleItem,
  LabelInfoPatchFields,
  LabelPrintPayload,
  ManualPhysicalBindingSpec,
  MissingRemoteSheetInfo,
  PhysicalBoxBinding,
  PreservationBatchRecord,
  PreservationCommitResponse,
  PreservationDraftInput,
  PreservationFormatValidation,
  PreservationPlanItem,
} from '../../../../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../../../../stores/app'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useStrainStore, type PreservationDraftItem } from '../../../../../stores/strain'
import { isPhageType, pickDefaultLabelTemplateId } from '../../../../../stores/strain/sampleTypeUtils'
import { formatPassageLabel, preservationPayloadToLabelRecords } from '../../labelPrint/engine/recordMapper'
import { recordSampleAnalysisLink } from '../../../../../utils/analysisLinkRecorder'
import { createLogger } from '../../../../../utils/logger'

const log = createLogger('PreservationWorkbench')

export type WorkbenchTab = 'plan' | 'batches'
type PreservationQueueDraft = PreservationDraftItem & { country?: string; notes?: string }

export interface RemoteCommitErrorState {
  message: string
  error_code: string
  missing_sheets: string[]
  conflict_codes: string[]
  tsv_by_sheet?: Record<string, string>
  partial_committed?: boolean
}

type CommitResponseExt = PreservationCommitResponse & {
  partial_committed?: boolean
  committed_codes?: string[]
  failed_codes?: string[]
  sequence_warnings?: string[]
}

const VALID_SOURCE_FLAGS = new Set(['-', 'B', 'G', 'P', 'T'])
const SAMPLE_CODE_FMT_RE = /^([A-Z]{4}|ZJ)\d{4}$/
const POSITION_FMT_RE = /^([A-Z]{4}|ZJ)-[A-Z]{2,3}-(\d{2})(?:~(\d{2}))?$/
const DATE_FMT_RE = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$/

function normalizeTubeCount(raw: unknown, fallback = 3): number {
  const num = Number(raw)
  if (!Number.isFinite(num)) return fallback
  const rounded = Math.round(num)
  if (rounded < 1) return 1
  if (rounded > 12) return 12
  return rounded
}

function _isLiveValidatedServerError(msg: string): boolean {
  return (
    msg.includes('菌株编号格式非法') ||
    msg.includes('菌株编号前缀') ||
    (msg.includes('来源标识') && msg.includes('非法')) ||
    msg.includes('有效种名') ||
    msg.includes('保存位置格式非法') ||
    msg.includes('保存位置属码') ||
    msg.includes('一株三管制') ||
    msg.includes('入库时间不能为空') ||
    msg.includes('入库时间格式非法')
  )
}

export function usePreservationWorkbench(openGetter: () => boolean) {
  const strainStore = useStrainStore()
  const appStore = useAppStore()
  const confirmDialog = useConfirmDialog()
  let router: ReturnType<typeof useRouter> | undefined
  try {
    router = useRouter()
  } catch {
    router = undefined
  }

  const activeTab = ref<WorkbenchTab>('plan')
  const loadingPlan = ref(false)
  const committing = ref(false)
  const loadingBatches = ref(false)
  const retryingBatchId = ref('')
  const creatingRemoteSheetKey = ref('')
  const reloggingIn = ref(false)

  const connectors = ref<BiobankConnectorRecord[]>([])
  const selectedConnectorId = ref<string>('')
  const preservationEntityType = ref<'Bacteria' | 'Phage'>('Bacteria')
  const isPhageMode = computed(() => preservationEntityType.value === 'Phage')
  const syncToRemote = ref(true)
  const writeMode = ref<'remote_first' | 'local_fallback'>('remote_first')
  const refreshRemoteBeforePlan = ref(false)
  const remoteRefreshed = ref(false)
  const remoteWarning = ref<string | null>(null)

  const rules = ref<GenusRuleItem[]>([])
  const scopedRules = computed<GenusRuleItem[]>(() => {
    const targetIsPhage = isPhageMode.value
    return rules.value.filter((rule) => {
      const code = String(rule.genus_code || '').trim().toUpperCase()
      const ruleIsPhage =
        typeof rule.is_phage === 'boolean' ? rule.is_phage : /^[A-Z]{2}P[A-Z]$/.test(code)
      return targetIsPhage ? ruleIsPhage : !ruleIsPhage
    })
  })
  const plannedItems = ref<PreservationPlanItem[]>([])
  const missingRemoteSheets = ref<MissingRemoteSheetInfo[]>([])
  const serverFormatValidation = ref<PreservationFormatValidation>({
    ok: true,
    errors: [],
    warnings: [],
  })
  const remoteCommitError = ref<RemoteCommitErrorState | null>(null)
  const freezerOptions = ref<FreezerBindingOption[]>([])
  let lastFreezerOptionsSig = ''

  function computeFreezerOptionsSignature(options: FreezerBindingOption[]): string {
    return options
      .map((f) => {
        const shelfSig = (f.shelves ?? [])
          .map((s) =>
            (s.cabinets ?? [])
              .map((c) =>
                (c.drawers ?? [])
                  .map((d) => `${d.id}:${(d.boxes ?? []).map((b) => `${b.id}:${b.name}`).join(',')}`)
                  .join('|')
              )
              .join(';')
          )
          .join('/')
        return `${f.id}:${f.name}[${shelfSig}]`
      })
      .join('||')
  }
  const boxBindings = ref<PhysicalBoxBinding[]>([])
  const manualPhysicalBindings = ref<Record<string, ManualPhysicalBindingSpec>>({})
  const lastCommitResult = ref<PreservationCommitResponse | null>(null)
  const batches = ref<PreservationBatchRecord[]>([])
  const historyBackfillPassage = ref('')
  const historyBackfillDate = ref('')
  const backfillingPassageKey = ref('')
  const batchInfoEditor = reactive<{
    visible: boolean
    loading: boolean
    saving: boolean
    batchId: string
    hasPhage: boolean
    bulk: {
      passage: string
      storage_date: string
      species_latin: string
      host: string
      initial_host_code: string
      max_titer: string
      storage_titer: string
    }
    rows: Array<{
      sample_code: string
      sample_type: string
      species_cn: string
      species_latin: string
      passage: string
      storage_date: string
      original_code: string
      host: string
      initial_host_code: string
      max_titer: string
      storage_titer: string
      position: string
    }>
  }>({
    visible: false,
    loading: false,
    saving: false,
    batchId: '',
    hasPhage: false,
    bulk: {
      passage: '',
      storage_date: '',
      species_latin: '',
      host: '',
      initial_host_code: '',
      max_titer: '',
      storage_titer: '',
    },
    rows: [],
  })

  const formatValidation = computed<PreservationFormatValidation>(() => {
    const errors: string[] = []
    const warnings: string[] = []

    for (const item of plannedItems.value) {
      const genusCode = String(item.genus_code || '').trim().toUpperCase()
      const sampleCode = String(item.sample_code || '').trim().toUpperCase()
      const sourceFlag = String(item.source_flag || '-').trim() || '-'
      const speciesVal = String(item.species_cn || item.species || item.species_latin || '').trim()
      const position = String(item.position || '').trim().toUpperCase()
      const storageDate = String(item.storage_date || '').trim()
      const itemIsPhage =
        isPhageType(item.sample_type) || /^[A-Z]{2}P[A-Z]$/.test(genusCode) || isPhageMode.value

      if (itemIsPhage && !genusCode && !item.matched) {
        errors.push(`${speciesVal || '未归属噬菌体'}: 请先按公式登记 4 位噬菌体属码（P 码）或选择所属分表`)
      } else {
        const codeMatch = SAMPLE_CODE_FMT_RE.exec(sampleCode)
        if (!codeMatch) {
          errors.push(`菌株编号格式非法: '${sampleCode}'（须为 <4位属码或ZJ><4位数字>）`)
        } else if (genusCode && codeMatch[1] !== genusCode) {
          errors.push(`菌株编号前缀 ${codeMatch[1]} 与所属属码 ${genusCode} 不一致`)
        }
      }

      if (!VALID_SOURCE_FLAGS.has(sourceFlag)) {
        errors.push(`来源标识 '${sourceFlag}' 非法，仅允许 -/B/G/P/T`)
      }

      if (!speciesVal || speciesVal.startsWith('示例')) {
        errors.push(`${sampleCode || '(空)'}: 必须提供有效种名（且不能以'示例'开头）`)
      }

      if (genusCode || item.matched) {
        const expectedTubes = normalizeTubeCount(item.tube_count ?? item.tube_slots?.length, 3)
        const isCustomLayout = Boolean(item.custom_tube_layout) || expectedTubes !== 3
        const posMatch = POSITION_FMT_RE.exec(position)
        if (!posMatch) {
          errors.push(`${sampleCode || '(空)'}: 保存位置格式非法 '${position}'（须如 HJBV-AA-01~03）`)
        } else {
          const posGenus = posMatch[1]
          const startSlot = Number(posMatch[2])
          const endSlot = posMatch[3] ? Number(posMatch[3]) : startSlot
          if (genusCode && posGenus !== genusCode) {
            errors.push(`${sampleCode}: 保存位置属码 ${posGenus} 与属码 ${genusCode} 不一致`)
          }
          if (isCustomLayout) {
            if (
              startSlot < 1 ||
              endSlot > 100 ||
              endSlot < startSlot ||
              endSlot - startSlot + 1 !== expectedTubes
            ) {
              errors.push(
                `${sampleCode}: 孔位 ${position} 须为盒内 01~100 范围内的连续 ${expectedTubes} 孔`
              )
            }
          } else if (startSlot < 1 || startSlot > 97 || endSlot - startSlot !== 2 || (startSlot - 1) % 3 !== 0) {
            errors.push(`${sampleCode}: 孔位 ${position} 违反一株三管制（须为每盒 01~03 到 97~99 的连续 3 孔）`)
          }
        }
      }

      if (!storageDate) {
        errors.push(`${sampleCode || '(空)'}: 入库时间不能为空`)
      } else {
        const dm = DATE_FMT_RE.exec(storageDate)
        if (!dm) {
          errors.push(`${sampleCode || '(空)'}: 入库时间格式非法 '${storageDate}'（须为 YYYY-MM-DD）`)
        } else {
          const year = Number(dm[1])
          const month = Number(dm[2])
          const day = Number(dm[3])
          if (year < 1900 || year > 2100 || month < 1 || month > 12 || day < 1 || day > 31) {
            errors.push(`${sampleCode || '(空)'}: 入库时间格式非法 '${storageDate}'（须为 YYYY-MM-DD）`)
          }
        }
      }
    }

    const extraServerErrors = (serverFormatValidation.value.errors || []).filter(
      (msg) => !_isLiveValidatedServerError(String(msg || ''))
    )
    const extraServerWarnings = (serverFormatValidation.value.warnings || []).filter(
      (msg) => !warnings.includes(msg)
    )

    for (const msg of extraServerErrors) {
      if (!errors.includes(msg)) {
        errors.push(msg)
      }
    }
    for (const msg of extraServerWarnings) {
      if (!warnings.includes(msg)) {
        warnings.push(msg)
      }
    }

    const serverEmptyFail =
      serverFormatValidation.value.ok === false &&
      (serverFormatValidation.value.errors || []).length === 0

    return {
      ok: errors.length === 0 && !serverEmptyFail,
      errors,
      warnings,
    }
  })

  watch(selectedConnectorId, (val) => {
    syncToRemote.value = Boolean(val)
  })

  const hasPhysicalConflict = computed(() =>
    boxBindings.value.some((binding) => Boolean(binding.physical_conflict))
  )
  const hasMissingGenusMatch = computed(() => plannedItems.value.some((it) => !it.matched))
  const hasMissingRemoteSheet = computed(() => missingRemoteSheets.value.length > 0)
  const hasFormatErrors = computed(() => formatValidation.value.ok === false)

  function isFieldMissing(val: unknown): boolean {
    return String(val ?? '').trim().length === 0
  }

  function isPassageMissing(val: unknown): boolean {
    return formatPassageLabel(val).length === 0
  }

  const requiredFieldErrors = computed<string[]>(() => {
    const errors: string[] = []
    plannedItems.value.forEach((item, idx) => {
      const missing: string[] = []
      const itemIsPhage =
        isPhageType(item.sample_type) ||
        /^[A-Z]{2}P[A-Z]$/.test(String(item.genus_code || '').trim().toUpperCase()) ||
        isPhageMode.value
      if (itemIsPhage) {
        if (isFieldMissing(item.phage_original_code) && isFieldMissing(item.original_code)) {
          missing.push('噬菌体原编号')
        }
        if (isFieldMissing(item.country) && isFieldMissing(item.source)) {
          missing.push('毒株来源')
        }
        if (
          isFieldMissing(item.optimal_host_code) &&
          isFieldMissing(item.initial_host_code) &&
          isFieldMissing(item.host)
        ) {
          missing.push('宿主菌编号')
        }
      } else {
        if (isFieldMissing(item.original_code)) missing.push('原编号')
        if (isFieldMissing(item.country)) missing.push('采集地区')
        if (isFieldMissing(item.source)) missing.push('分离来源')
        if (isFieldMissing(item.host)) missing.push('宿主样本')
      }
      if (isPassageMissing(item.passage)) {
        missing.push('传代代数')
      }
      if (missing.length > 0) {
        const label = String(item.sample_code || '').trim().toUpperCase() || `第 ${idx + 1} 行`
        errors.push(`${label}: 请填写必填项（${missing.join('、')}）`)
      }
    })
    return errors
  })
  const hasMissingRequiredFields = computed(() => requiredFieldErrors.value.length > 0)

  // 批量公共填充参数
  const batchDefaults = reactive({
    source_flag: '-',
    storage_date: new Date().toISOString().slice(0, 10),
    country: '',
    source: '',
    host: '',
    growth_temp: '',
    optimal_medium: '',
    // 录入时默认不录入生活史/解聚环/基础方/是否测序（均留空），禁止静默预设
    lifestyle: '',
    has_depolymerase_halo: '',
    is_base_formula: '',
    initial_host_code: '',
    is_verified: '',
    is_sequenced: '',
    tube_count: 3,
    passage: '',
  })

  // 手工新增条目的输入状态
  const manualForm = reactive({
    original_code: '',
    species_cn: '',
    species_latin: '',
    source_flag: '-',
    country: '',
    source: '',
    host: '',
    initial_host_code: '',
    optimal_host_code: '',
    max_titer: '',
    storage_titer: '',
    growth_temp: '',
    optimal_medium: '',
    // 录入时默认不录入生活史/解聚环/基础方/是否测序（均留空），禁止静默预设
    lifestyle: '',
    has_depolymerase_halo: '',
    is_base_formula: '',
    is_verified: '',
    is_sequenced: '',
    tube_count: 3,
    passage: '',
  })

  // 新属码登记表单状态
  const newGenusForm = reactive({
    visible: false,
    targetIndex: -1,
    genus_code: '',
    genus_cn: '',
    genus_latin: '',
    species_cn: '',
    species_latin: '',
    sheet_name: '',
    formula_note: '',
    conflict: false,
    needs_manual_genus: false,
    suggesting: false,
    saving: false,
    sync_to_remote: true,
  })

  const strainConnectors = computed(() =>
    connectors.value.filter((c) => c.enabled && c.target_type === 'strain_records')
  )

  function connectorLooksLikePhage(conn: BiobankConnectorRecord): boolean {
    const name = String(conn.name || '').toLowerCase()
    return name.includes('噬菌体') || name.includes('phage')
  }

  function pickPreferredConnectorId(sampleType: 'Bacteria' | 'Phage'): string {
    const enabled = strainConnectors.value
    if (enabled.length === 0) return ''
    const match =
      sampleType === 'Phage'
        ? enabled.find(connectorLooksLikePhage)
        : enabled.find((c) => !connectorLooksLikePhage(c))
    return (match ?? enabled[0])?.id || ''
  }

  function resetHostDraftInputs(): void {
    batchDefaults.host = ''
    batchDefaults.initial_host_code = ''
    manualForm.host = ''
    manualForm.optimal_host_code = ''
    manualForm.initial_host_code = ''
  }

  function syncItemHostMetadata(
    item: PreservationPlanItem,
    optHost: string,
    initHost: string
  ): void {
    const rawMeta = (item as PreservationPlanItem & { metadata?: Record<string, unknown> }).metadata
    if (!rawMeta || typeof rawMeta !== 'object') return
    const nextMeta: Record<string, unknown> = { ...rawMeta }
    if (optHost) {
      nextMeta.optimalHostCode = optHost
    } else {
      delete nextMeta.optimalHostCode
    }
    if (initHost) {
      nextMeta.initialHostCode = initHost
    } else {
      delete nextMeta.initialHostCode
    }
    ;(item as PreservationPlanItem & { metadata?: Record<string, unknown> }).metadata = nextMeta
  }

  function syncPlannedEditsToQueue(): void {
    if (plannedItems.value.length === 0) return
    const nextQueue = _toDraftInputsFromPlanned()
    if (typeof strainStore.replacePreservationQueue === 'function') {
      strainStore.replacePreservationQueue(nextQueue)
    } else {
      strainStore.preservationQueue = nextQueue
    }
  }

  function updatePlannedOptimalHost(idx: number, rawValue: string): void {
    const item = plannedItems.value[idx]
    if (!item) return
    item.optimal_host_code = rawValue
    const cleanOpt = rawValue.trim()
    const cleanInit = String(item.initial_host_code ?? '').trim()
    item.host = cleanOpt || cleanInit
    syncItemHostMetadata(item, cleanOpt, cleanInit)
    syncPlannedEditsToQueue()
  }

  function updatePlannedInitialHost(idx: number, rawValue: string): void {
    const item = plannedItems.value[idx]
    if (!item) return
    item.initial_host_code = rawValue
    const cleanOpt = String(item.optimal_host_code ?? '').trim()
    const cleanInit = rawValue.trim()
    if (!cleanOpt) {
      item.host = cleanInit
    }
    syncItemHostMetadata(item, cleanOpt, cleanInit)
    syncPlannedEditsToQueue()
  }

  async function switchEntityType(nextType: 'Bacteria' | 'Phage'): Promise<void> {
    if (preservationEntityType.value === nextType) return
    preservationEntityType.value = nextType
    resetHostDraftInputs()
    const preferredConn = pickPreferredConnectorId(nextType)
    if (preferredConn) {
      selectedConnectorId.value = preferredConn
    }
    if (plannedItems.value.length > 0) {
      const nextInputs = _toDraftInputsFromPlanned().map((it) => ({
        ...it,
        sample_type: nextType,
        genus_code: '',
      }))
      await runPlan(nextInputs, false)
    }
  }

  function _toDraftInputsFromPlanned(): PreservationDraftInput[] {
    return plannedItems.value.map((item) => {
      const rowType = item.sample_type || preservationEntityType.value
      const rowIsPhage = isPhageType(rowType)
      const optHost = rowIsPhage
        ? item.optimal_host_code !== undefined
          ? String(item.optimal_host_code).trim()
          : String(item.host || '').trim()
        : item.optimal_host_code
      const initHost = rowIsPhage
        ? item.initial_host_code !== undefined
          ? String(item.initial_host_code).trim()
          : ''
        : item.initial_host_code
      const resolvedHost = rowIsPhage
        ? (optHost || initHost || '')
        : String(item.host || '').trim()
      return {
        source_module: item.source_module,
        sample_type: rowType,
        original_code: item.original_code,
        phage_original_code: item.phage_original_code,
        initial_host_code: initHost,
        optimal_host_code: optHost,
        max_titer: item.max_titer,
        storage_titer: item.storage_titer,
        optimal_medium: item.optimal_medium,
        lifestyle: item.lifestyle,
        has_depolymerase_halo: item.has_depolymerase_halo,
        is_base_formula: item.is_base_formula,
        species_cn: item.species_cn,
        species_latin: item.species_latin,
        species: item.species,
        genus_code: item.genus_code,
        source_flag: item.source_flag,
        storage_date: item.storage_date,
        country: item.country,
        source: item.source,
        host: resolvedHost,
        notes: item.notes,
        virulence_genes: item.virulence_genes,
        growth_temp: item.growth_temp,
        selective_plate1: item.selective_plate1,
        selective_plate2: item.selective_plate2,
        oxidase_test: item.oxidase_test,
        catalase_test: item.catalase_test,
        is_verified: item.is_verified,
        is_sequenced: item.is_sequenced,
        is_amplification_host: item.is_amplification_host,
        can_be_lysed: item.can_be_lysed,
        lytic_phage_ids: item.lytic_phage_ids,
        commercial_product_lysis_test: item.commercial_product_lysis_test,
        accession: item.accession,
        sequence: item.sequence,
        tube_count: normalizeTubeCount(item.tube_count ?? item.tube_slots?.length, 3),
        passage: item.passage,
      }
    })
  }

  async function loadConnectorsAndRules(): Promise<void> {
    try {
      const [connRes, ruleRes] = await Promise.all([
        getBridge().listBiobankConnectors(),
        getBridge().listGenusRules(),
      ])
      connectors.value = Array.isArray(connRes?.connectors) ? connRes.connectors : []
      if (strainConnectors.value.length > 0) {
        const preferred = pickPreferredConnectorId(preservationEntityType.value)
        if (!selectedConnectorId.value || preferred) {
          selectedConnectorId.value = preferred || strainConnectors.value[0]!.id
        }
      }
      rules.value = Array.isArray(ruleRes?.rules) ? ruleRes.rules : []
    } catch (err) {
      log.warn('加载菌株库连接器或属码规则失败:', err)
    }
  }

  let planRequestSeq = 0

  async function runPlan(
    explicitInputs?: PreservationDraftInput[],
    forceRemoteRefresh?: boolean
  ): Promise<void> {
    const reqSeq = ++planRequestSeq
    const inputs = explicitInputs ?? _toDraftInputsFromPlanned()
    if (inputs.length === 0) {
      plannedItems.value = []
      missingRemoteSheets.value = []
      serverFormatValidation.value = { ok: true, errors: [], warnings: [] }
      boxBindings.value = []
      manualPhysicalBindings.value = {}
      return
    }
    loadingPlan.value = true
    remoteWarning.value = null
    remoteCommitError.value = null
    try {
      const res = await getBridge().planBiobankPreservation({
        connector_id: selectedConnectorId.value || null,
        refresh_remote: forceRemoteRefresh ?? refreshRemoteBeforePlan.value,
        items: inputs,
        physical_bindings: manualPhysicalBindings.value,
      })
      if (reqSeq !== planRequestSeq) return
      if (res?.error) {
        appStore.showNotification(`编号预检失败: ${res.error}`, 'error')
        return
      }
      if (res.connector_id && !selectedConnectorId.value) {
        selectedConnectorId.value = res.connector_id
      }
      remoteRefreshed.value = Boolean(res.remote_refreshed)
      remoteWarning.value = res.remote_warning ?? null
      if (Array.isArray(res.rules) && res.rules.length > 0) {
        rules.value = res.rules
      }
      plannedItems.value = Array.isArray(res.items) ? res.items : []
      missingRemoteSheets.value = Array.isArray(res.missing_remote_sheets)
        ? res.missing_remote_sheets
        : []
      serverFormatValidation.value = res.format_validation ?? { ok: true, errors: [], warnings: [] }
      if (Array.isArray(res.freezer_options)) {
        const nextSig = computeFreezerOptionsSignature(res.freezer_options)
        if (nextSig !== lastFreezerOptionsSig) {
          lastFreezerOptionsSig = nextSig
          freezerOptions.value = res.freezer_options
        }
      }
      const nextBindings = Array.isArray(res.box_bindings) ? res.box_bindings : []
      boxBindings.value = nextBindings
      if (nextBindings.length > 0) {
        const activeCodes = new Set(nextBindings.map((b) => b.logical_box_code))
        const pruned: Record<string, ManualPhysicalBindingSpec> = {}
        for (const [code, spec] of Object.entries(manualPhysicalBindings.value)) {
          if (activeCodes.has(code)) {
            pruned[code] = spec
          }
        }
        manualPhysicalBindings.value = pruned
      }
    } catch (err) {
      if (reqSeq !== planRequestSeq) return
      appStore.showNotification(`编号预检异常: ${String(err)}`, 'error')
    } finally {
      if (reqSeq === planRequestSeq) {
        loadingPlan.value = false
      }
    }
  }

  async function updateBoxBinding(
    logicalBoxCode: string,
    spec: ManualPhysicalBindingSpec
  ): Promise<void> {
    const cleanCode = String(logicalBoxCode || '').trim()
    if (!cleanCode) return
    manualPhysicalBindings.value = {
      ...manualPhysicalBindings.value,
      [cleanCode]: { ...spec },
    }
    await runPlan(undefined, false)
  }

  async function syncQueueAndInitPlan(): Promise<void> {
    await loadConnectorsAndRules()
    if (strainStore.preservationQueue.length > 0) {
      const inputs: PreservationDraftInput[] = strainStore.preservationQueue.map((q) => {
        const qExtra = q as PreservationQueueDraft
        const rowType = q.sample_type || preservationEntityType.value
        const rowIsPhage = isPhageType(rowType)
        const resolvedOptHost = rowIsPhage
          ? q.optimal_host_code !== undefined
            ? String(q.optimal_host_code).trim()
            : String(q.host || batchDefaults.host || '').trim()
          : q.optimal_host_code || q.host || ''
        const resolvedInitHost = rowIsPhage
          ? q.initial_host_code !== undefined
            ? String(q.initial_host_code).trim()
            : String(batchDefaults.initial_host_code || '').trim()
          : q.initial_host_code || batchDefaults.initial_host_code
        const resolvedHost = rowIsPhage
          ? resolvedOptHost || resolvedInitHost
          : q.host || batchDefaults.host
        return {
          source_module: q.source_module,
          sample_type: rowType,
          original_code: q.original_code || q.phage_original_code || '',
          phage_original_code: q.phage_original_code || q.original_code || '',
          initial_host_code: resolvedInitHost,
          optimal_host_code: resolvedOptHost,
          max_titer: q.max_titer || '',
          storage_titer: q.storage_titer || '',
          optimal_medium: q.optimal_medium || batchDefaults.optimal_medium,
          lifestyle: q.lifestyle || '',
          has_depolymerase_halo: q.has_depolymerase_halo || '',
          is_base_formula: q.is_base_formula || '',
          is_verified: q.is_verified || batchDefaults.is_verified,
          is_sequenced: q.is_sequenced || batchDefaults.is_sequenced,
          species_cn: q.species_cn,
          species_latin: q.species_latin,
          species: q.species,
          genus_code: q.genus_code,
          source_flag: q.source_flag || batchDefaults.source_flag,
          storage_date: q.storage_date || batchDefaults.storage_date,
          country: qExtra.country || batchDefaults.country,
          source: q.source || batchDefaults.source,
          host: resolvedHost,
          notes: qExtra.notes || '',
          growth_temp: q.growth_temp || batchDefaults.growth_temp,
          accession: q.accession,
          sequence: q.sequence,
          tube_count: normalizeTubeCount(q.tube_count ?? batchDefaults.tube_count, 3),
          passage: q.passage || batchDefaults.passage.trim(),
        }
      })
      await runPlan(inputs, refreshRemoteBeforePlan.value)
    }
  }

  async function applyBatchDefaults(onlyMissing = false): Promise<void> {
    const nextTubeCount = normalizeTubeCount(batchDefaults.tube_count, 3)
    batchDefaults.tube_count = nextTubeCount
    let tubeCountChanged = false
    const pick = (current: string | undefined, nextVal: string): string | undefined => {
      const cleanNext = nextVal.trim()
      if (!cleanNext) return current
      const curText = String(current ?? '').trim()
      if (onlyMissing && curText) return current
      return cleanNext
    }
    plannedItems.value = plannedItems.value.map((item) => {
      const prevCount = normalizeTubeCount(item.tube_count ?? item.tube_slots?.length, 3)
      const effectiveTubeCount = onlyMissing ? prevCount : nextTubeCount
      if (prevCount !== effectiveTubeCount) {
        tubeCountChanged = true
      }
      const nextOptHost = isPhageMode.value
        ? pick(item.optimal_host_code ?? item.host, batchDefaults.host)
        : item.optimal_host_code
      const nextInitHost = isPhageMode.value
        ? pick(item.initial_host_code, batchDefaults.initial_host_code)
        : item.initial_host_code
      const nextHost = isPhageMode.value
        ? String(nextOptHost ?? '').trim() || String(nextInitHost ?? '').trim() || String(item.host ?? '').trim()
        : pick(item.host, batchDefaults.host)
      const nextSourceFlag =
        onlyMissing && String(item.source_flag || '').trim() && item.source_flag !== '-'
          ? item.source_flag
          : batchDefaults.source_flag || item.source_flag
      const nextStorageDate =
        onlyMissing && String(item.storage_date || '').trim()
          ? item.storage_date
          : batchDefaults.storage_date || item.storage_date
      const updated: PreservationPlanItem = {
        ...item,
        tube_count: effectiveTubeCount,
        passage: pick(item.passage, batchDefaults.passage),
        source_flag: nextSourceFlag,
        storage_date: nextStorageDate,
        country: pick(item.country, batchDefaults.country),
        source: pick(item.source, batchDefaults.source),
        host: nextHost,
        optimal_host_code: nextOptHost,
        initial_host_code: nextInitHost,
        growth_temp: pick(item.growth_temp, batchDefaults.growth_temp),
        optimal_medium: isPhageMode.value
          ? pick(item.optimal_medium, batchDefaults.optimal_medium)
          : item.optimal_medium,
        lifestyle: isPhageMode.value ? pick(item.lifestyle, batchDefaults.lifestyle) : item.lifestyle,
        has_depolymerase_halo: isPhageMode.value
          ? pick(item.has_depolymerase_halo, batchDefaults.has_depolymerase_halo)
          : item.has_depolymerase_halo,
        is_base_formula: isPhageMode.value
          ? pick(item.is_base_formula, batchDefaults.is_base_formula)
          : item.is_base_formula,
        is_verified: pick(item.is_verified, batchDefaults.is_verified) ?? '',
        is_sequenced: pick(item.is_sequenced, batchDefaults.is_sequenced) ?? '',
      }
      if (isPhageMode.value) {
        syncItemHostMetadata(
          updated,
          String(updated.optimal_host_code ?? '').trim(),
          String(updated.initial_host_code ?? '').trim()
        )
      }
      return updated
    })
    syncPlannedEditsToQueue()
    if (tubeCountChanged && plannedItems.value.length > 0) {
      await runPlan(undefined, false)
    }
    appStore.showNotification(
      onlyMissing
        ? '已将公共保藏参数仅补填至空白项（已有行内修改已保留）'
        : '已将公共保藏参数应用到全部待保藏行',
      'info'
    )
  }

  async function addManualDraft(): Promise<void> {
    const cn = manualForm.species_cn.trim()
    const latin = manualForm.species_latin.trim()
    const orig = manualForm.original_code.trim()
    if (!cn && !latin) {
      appStore.showNotification('请至少填写中文物种名或拉丁物种名', 'warning')
      return
    }
    const entityType = preservationEntityType.value
    const resolvedInitHost =
      entityType === 'Phage'
        ? manualForm.initial_host_code.trim() || batchDefaults.initial_host_code.trim()
        : undefined
    const resolvedHost =
      entityType === 'Phage'
        ? manualForm.optimal_host_code.trim() ||
          manualForm.host.trim() ||
          batchDefaults.host.trim() ||
          String(resolvedInitHost || '').trim()
        : manualForm.host.trim() || batchDefaults.host.trim()
    const resolvedSourceFlag =
      manualForm.source_flag && manualForm.source_flag !== '-'
        ? manualForm.source_flag
        : batchDefaults.source_flag || '-'
    const draft: PreservationDraftInput = {
      source_module: 'manual',
      sample_type: entityType,
      original_code: orig,
      phage_original_code: entityType === 'Phage' ? orig : undefined,
      initial_host_code: resolvedInitHost,
      optimal_host_code: entityType === 'Phage' ? resolvedHost : undefined,
      max_titer: entityType === 'Phage' ? manualForm.max_titer.trim() : undefined,
      storage_titer: entityType === 'Phage' ? manualForm.storage_titer.trim() : undefined,
      optimal_medium: entityType === 'Phage' ? (manualForm.optimal_medium.trim() || batchDefaults.optimal_medium) : undefined,
      lifestyle: entityType === 'Phage' ? (manualForm.lifestyle || batchDefaults.lifestyle) : undefined,
      has_depolymerase_halo: entityType === 'Phage' ? (manualForm.has_depolymerase_halo || batchDefaults.has_depolymerase_halo) : undefined,
      is_base_formula: entityType === 'Phage' ? (manualForm.is_base_formula || batchDefaults.is_base_formula) : undefined,
      species_cn: cn,
      species_latin: latin,
      species: cn || latin,
      source_flag: resolvedSourceFlag,
      storage_date: batchDefaults.storage_date,
      country: manualForm.country.trim() || batchDefaults.country,
      source: manualForm.source.trim() || batchDefaults.source,
      host: resolvedHost,
      growth_temp: manualForm.growth_temp.trim() || batchDefaults.growth_temp,
      is_verified: manualForm.is_verified || batchDefaults.is_verified,
      is_sequenced: manualForm.is_sequenced || batchDefaults.is_sequenced,
      tube_count: normalizeTubeCount(batchDefaults.tube_count, 3),
      passage: manualForm.passage.trim() || batchDefaults.passage.trim(),
    }
    const nextInputs = [..._toDraftInputsFromPlanned(), draft]
    if (typeof strainStore.replacePreservationQueue === 'function') {
      strainStore.replacePreservationQueue(nextInputs)
    } else {
      strainStore.enqueuePreservationDrafts([draft])
    }
    manualForm.original_code = ''
    manualForm.species_cn = ''
    manualForm.species_latin = ''
    manualForm.host = ''
    manualForm.optimal_host_code = ''
    manualForm.initial_host_code = ''
    manualForm.max_titer = ''
    manualForm.storage_titer = ''
    manualForm.passage = ''
    manualForm.is_sequenced = ''
    await runPlan(nextInputs, false)
  }

  async function removePlannedItem(idx: number): Promise<void> {
    const nextInputs = _toDraftInputsFromPlanned().filter((_, i) => i !== idx)
    strainStore.removePreservationDraft(idx)
    await runPlan(nextInputs, false)
  }

  async function handleTubeCountChange(idx: number, rawCount: number): Promise<void> {
    const targetItem = plannedItems.value[idx]
    if (!targetItem) return
    const nextCount = normalizeTubeCount(rawCount, 3)
    targetItem.tube_count = nextCount
    const inputs = _toDraftInputsFromPlanned()
    if (inputs[idx]) {
      inputs[idx]!.tube_count = nextCount
    }
    await runPlan(inputs, false)
  }

  async function clearAllPlannedItems(): Promise<void> {
    if (plannedItems.value.length === 0) return
    const confirmed = await confirmDialog.confirm({
      title: '清空待保藏队列',
      message: `确定清空当前待保藏列表中的全部 ${plannedItems.value.length} 株记录吗？该操作将同步清空暂存队列。`,
      confirmText: '确认清空',
      danger: true,
    })
    if (!confirmed) return
    strainStore.clearPreservationQueue()
    plannedItems.value = []
    missingRemoteSheets.value = []
    serverFormatValidation.value = { ok: true, errors: [], warnings: [] }
    boxBindings.value = []
    manualPhysicalBindings.value = {}
    remoteCommitError.value = null
    resetHostDraftInputs()
    appStore.showNotification('已清空待保藏队列', 'success')
  }

  async function handleGenusCodeChange(idx: number, nextCode: string): Promise<void> {
    const inputs = _toDraftInputsFromPlanned()
    if (inputs[idx]) {
      inputs[idx]!.genus_code = nextCode
    }
    await runPlan(inputs, false)
  }

  async function refreshSuggestedGenusCode(): Promise<void> {
    const bridge = getBridge()
    if (typeof bridge.suggestGenusCode !== 'function') return
    newGenusForm.suggesting = true
    try {
      const targetItem = plannedItems.value[newGenusForm.targetIndex]
      const category =
        isPhageType(targetItem?.sample_type) || isPhageMode.value ? 'P' : 'B'
      const res = await bridge.suggestGenusCode({
        genus_cn: newGenusForm.genus_cn.trim(),
        genus_latin: newGenusForm.genus_latin.trim(),
        species_cn: newGenusForm.species_cn.trim(),
        species_latin: newGenusForm.species_latin.trim(),
        ...(category === 'P' ? { category: 'P' as const } : {}),
      })
      if (res?.genus_cn && (!newGenusForm.genus_cn.trim() || res.dict_matched)) {
        newGenusForm.genus_cn = res.genus_cn
      }
      if (res?.genus_latin && (!newGenusForm.genus_latin.trim() || res.dict_matched)) {
        newGenusForm.genus_latin = res.genus_latin
      }
      const prevCode = newGenusForm.genus_code
      if (res?.suggested_code) {
        newGenusForm.genus_code = res.suggested_code
        if (!newGenusForm.sheet_name.trim() || newGenusForm.sheet_name === prevCode) {
          newGenusForm.sheet_name = res.suggested_code
        }
      }
      newGenusForm.formula_note = res?.formula_note || ''
      newGenusForm.conflict = Boolean(res?.conflict)
      newGenusForm.needs_manual_genus = Boolean(res?.needs_manual_genus)
    } catch (err) {
      log.warn('属码建议刷新失败:', err)
    } finally {
      newGenusForm.suggesting = false
    }
  }

  async function openNewGenusCreator(idx: number): Promise<void> {
    const item = plannedItems.value[idx]
    if (!item) return
    newGenusForm.targetIndex = idx
    newGenusForm.species_cn = item.species_cn || ''
    newGenusForm.species_latin = item.species_latin || ''
    newGenusForm.genus_cn = ''
    newGenusForm.genus_latin = ''
    newGenusForm.genus_code = ''
    newGenusForm.sheet_name = ''
    newGenusForm.formula_note = ''
    newGenusForm.conflict = false
    newGenusForm.needs_manual_genus = false
    if (item.suggested_rule) {
      newGenusForm.genus_cn = item.suggested_rule.genus_cn || ''
      newGenusForm.genus_latin = item.suggested_rule.genus_latin || ''
      newGenusForm.genus_code = item.suggested_rule.suggested_code || ''
      newGenusForm.sheet_name = item.suggested_rule.suggested_code || ''
      newGenusForm.formula_note = item.suggested_rule.formula_note || ''
      newGenusForm.conflict = Boolean(item.suggested_rule.conflict)
      newGenusForm.needs_manual_genus = Boolean(item.suggested_rule.needs_manual_genus)
    } else {
      await refreshSuggestedGenusCode()
    }
    newGenusForm.visible = true
  }

  async function saveNewGenusAndReplan(): Promise<void> {
    const code = newGenusForm.genus_code.trim().toUpperCase()
    if (!code || !newGenusForm.genus_cn.trim()) {
      appStore.showNotification('属码与中文属名均不能为空', 'warning')
      return
    }
    newGenusForm.saving = true
    try {
      const shouldSyncSheet = Boolean(syncToRemote.value && newGenusForm.sync_to_remote && selectedConnectorId.value)
      const res = await getBridge().upsertGenusRule({
        genus_code: code,
        genus_cn: newGenusForm.genus_cn.trim(),
        genus_latin: newGenusForm.genus_latin.trim(),
        sheet_name: newGenusForm.sheet_name.trim() || code,
        create_remote_sheet: shouldSyncSheet,
        connector_id: selectedConnectorId.value || null,
      })
      if (res?.error) {
        appStore.showNotification(`登记新属失败: ${res.error}`, 'error')
        return
      }
      const remoteSheetRes = res?.remote_sheet_result ?? res?.rule?.remote_sheet_result ?? null
      newGenusForm.visible = false
      const inputs = _toDraftInputsFromPlanned()
      if (newGenusForm.targetIndex >= 0 && inputs[newGenusForm.targetIndex]) {
        inputs[newGenusForm.targetIndex]!.genus_code = code
      }
      await runPlan(inputs, false)
      if (remoteSheetRes && !remoteSheetRes.ok) {
        appStore.showNotification(
          `已登记属码 ${code}，但远程建表未完成: ${remoteSheetRes.message}`,
          'warning'
        )
      } else if (remoteSheetRes?.created) {
        appStore.showNotification(`已登记新属码 ${code} 并在远程创建标准 20 列分表`, 'success')
      } else {
        appStore.showNotification(`已登记新属码 ${code} 并重新分配编号`, 'success')
      }
    } finally {
      newGenusForm.saving = false
    }
  }

  async function createMissingRemoteSheet(info: MissingRemoteSheetInfo): Promise<void> {
    if (!selectedConnectorId.value) {
      appStore.showNotification('请先在顶部选择目标共享表连接器', 'warning')
      return
    }
    const bridge = getBridge()
    if (typeof bridge.createRemoteGenusSheet !== 'function') {
      appStore.showNotification('当前运行环境不支持远程新建属表桥接', 'warning')
      return
    }
    creatingRemoteSheetKey.value = info.sheet_name
    try {
      const res = await bridge.createRemoteGenusSheet({
        genus_code: info.genus_code,
        genus_cn: info.genus_cn,
        genus_latin: info.genus_latin,
        sheet_name: info.sheet_name,
        connector_id: selectedConnectorId.value,
      })
      if (!res?.ok || res?.error) {
        const msg = res?.message || res?.error || '创建远程属分表失败'
        const isTimeout = msg.includes('超时') || msg.includes('AbortError')
        remoteCommitError.value = {
          message: msg,
          error_code: isTimeout
            ? 'timeout'
            : String(res?.error_code || (msg.includes('扫码') ? 'login_required' : 'write_failed')),
          missing_sheets: [info.sheet_name],
          conflict_codes: [],
        }
        appStore.showNotification(`新建远程属表失败: ${msg}`, 'error')
        return
      }
      remoteCommitError.value = null
      await runPlan(undefined, false)
      appStore.showNotification(res.message || `已在远端创建属分表「${info.sheet_name}」`, 'success')
    } finally {
      creatingRemoteSheetKey.value = ''
    }
  }

  async function createMissingRemoteSheetByName(sheetName: string): Promise<void> {
    const cleanName = String(sheetName || '').trim()
    if (!cleanName) return
    const matchedMissing = missingRemoteSheets.value.find(
      (s) => s.sheet_name === cleanName || s.genus_code === cleanName
    )
    const matchedRule = rules.value.find(
      (r) => r.sheet_name === cleanName || r.genus_code === cleanName
    )
    const matchedPlan = plannedItems.value.find(
      (it) => it.sheet_name === cleanName || it.genus_code === cleanName
    )
    const info: MissingRemoteSheetInfo = matchedMissing ?? {
      genus_code: matchedRule?.genus_code || matchedPlan?.genus_code || cleanName,
      sheet_name: matchedRule?.sheet_name || matchedPlan?.sheet_name || cleanName,
      genus_cn: matchedRule?.genus_cn || '',
      genus_latin: matchedRule?.genus_latin || '',
      item_count:
        plannedItems.value.filter((it) => it.sheet_name === cleanName || it.genus_code === cleanName)
          .length || 1,
    }
    await createMissingRemoteSheet(info)
  }

  async function replanAfterConflict(): Promise<void> {
    remoteCommitError.value = null
    await runPlan(undefined, true)
    appStore.showNotification('已从远端刷新最新库存并重新分配编号', 'info')
  }

  async function reloginTencentDocs(): Promise<void> {
    if (!selectedConnectorId.value) {
      appStore.showNotification('未选择目标在线表格连接器', 'warning')
      return
    }
    const bridge = getBridge()
    if (typeof bridge.openBrowserLogin !== 'function') {
      appStore.showNotification('请前往「数据连接器」弹窗打开扫码窗口完成登录', 'info')
      return
    }
    reloggingIn.value = true
    try {
      const status = await bridge.openBrowserLogin(selectedConnectorId.value)
      if (status?.logged_in) {
        remoteCommitError.value = null
        appStore.showNotification('腾讯文档扫码会话已更新，可重新点击确认保藏', 'success')
      } else {
        appStore.showNotification(status?.message || '尚未检测到登录完成，请重新尝试扫码', 'warning')
      }
    } finally {
      reloggingIn.value = false
    }
  }

  async function commitPreservation(): Promise<void> {
    if (plannedItems.value.length === 0) {
      appStore.showNotification('暂无可保藏的菌株条目', 'warning')
      return
    }
    if (hasPhysicalConflict.value) {
      appStore.showNotification('存在物理冰箱孔位冲突，请调整物理映射或改用仅逻辑入库', 'warning')
      return
    }
    if (hasMissingRequiredFields.value) {
      const fallbackRequired = isPhageMode.value
        ? '噬菌体原编号、传代代数、地址/毒株来源、宿主菌编号均为必填'
        : '原编号、传代代数、采集地区、分离来源、宿主样本均为必填'
      appStore.showNotification(
        `保藏必填项未完善: ${requiredFieldErrors.value[0] || fallbackRequired}`,
        'warning'
      )
      return
    }
    const unassignedRow = plannedItems.value.find(
      (item) => !String(item.genus_code || '').trim() || !Number(item.serial_number || 0)
    )
    if (unassignedRow) {
      const label = String(
        unassignedRow.species_cn || unassignedRow.species_latin || unassignedRow.original_code || '待保藏条目'
      ).trim()
      appStore.showNotification(
        `${label} 尚未匹配所属分表或分配编号，请先在表格中选择分表或按公式登记新属后再提交`,
        'warning'
      )
      return
    }
    const effectiveSyncToRemote = Boolean(selectedConnectorId.value) && syncToRemote.value
    const effectiveMode = effectiveSyncToRemote ? writeMode.value : 'local_fallback'
    if (effectiveMode === 'remote_first' && hasMissingRemoteSheet.value) {
      const missingNames = missingRemoteSheets.value.map((s) => s.sheet_name).join('、')
      appStore.showNotification(`远程表格缺失属分表（${missingNames}），请先新建属表并同步到远程`, 'warning')
      return
    }
    if (effectiveMode === 'remote_first' && hasFormatErrors.value) {
      appStore.showNotification(
        `格式校验未通过: ${formatValidation.value.errors[0] || '请检查红色错误条目'}`,
        'warning'
      )
      return
    }
    const normalizedCommitItems = plannedItems.value.map((item) => {
      if (!isPhageMode.value && !isPhageType(item.sample_type)) {
        return item
      }
      const phageOrig = String(item.phage_original_code || item.original_code || '').trim()
      const optHost =
        item.optimal_host_code !== undefined
          ? String(item.optimal_host_code).trim()
          : String(item.host || '').trim()
      const initHost = String(item.initial_host_code || '').trim()
      const resolvedHost = optHost || initHost
      const rawMeta = (item as PreservationPlanItem & { metadata?: Record<string, unknown> }).metadata
      let syncedMetadata: Record<string, unknown> | undefined
      if (rawMeta && typeof rawMeta === 'object') {
        syncedMetadata = { ...rawMeta }
        if (optHost) {
          syncedMetadata.optimalHostCode = optHost
        } else {
          delete syncedMetadata.optimalHostCode
        }
        if (initHost) {
          syncedMetadata.initialHostCode = initHost
        } else {
          delete syncedMetadata.initialHostCode
        }
      }
      return {
        ...item,
        ...(syncedMetadata ? { metadata: syncedMetadata } : {}),
        sample_type: 'Phage' as const,
        phage_original_code: phageOrig,
        original_code: phageOrig,
        optimal_host_code: optHost,
        initial_host_code: initHost,
        host: resolvedHost,
      }
    })
    remoteCommitError.value = null
    committing.value = true
    try {
      const primarySource = normalizedCommitItems[0]?.source_module || 'manual'
      const res = (await getBridge().commitBiobankPreservation({
        connector_id: selectedConnectorId.value || null,
        source_module: primarySource,
        sync_to_remote: effectiveSyncToRemote,
        write_mode: effectiveMode,
        items: normalizedCommitItems,
        physical_bindings: manualPhysicalBindings.value,
      })) as CommitResponseExt
      if (res?.ok === false || res?.error || !res?.batch) {
        const msg = res?.remote_result?.message || res?.error || '远端提交未通过，已保持本地零写入'
        const details = res?.remote_result?.details
        const isTimeout = msg.includes('超时') || msg.includes('AbortError')
        const detectedCode = isTimeout
          ? 'timeout'
          : String(details?.error_code || (msg.includes('扫码') ? 'login_required' : ''))

        if (
          res?.partial_committed &&
          Array.isArray(res?.committed_codes) &&
          res.committed_codes.length > 0
        ) {
          const committedSet = new Set(
            res.committed_codes.map((c) => String(c || '').trim().toUpperCase()).filter(Boolean)
          )
          const prevPlanned = [...plannedItems.value]
          const committedItemsList: PreservationPlanItem[] = []
          const remainingItems: PreservationPlanItem[] = []
          const committedIndices: number[] = []

          prevPlanned.forEach((item, idx) => {
            const code = String(item.sample_code || '').trim().toUpperCase()
            if (code && committedSet.has(code)) {
              committedItemsList.push(item)
              committedIndices.push(idx)
            } else {
              remainingItems.push(item)
            }
          })

          plannedItems.value = remainingItems

          const queue = strainStore.preservationQueue
          if (queue.length === prevPlanned.length) {
            for (let i = committedIndices.length - 1; i >= 0; i--) {
              strainStore.removePreservationDraft(committedIndices[i]!)
            }
          } else if (queue.length > 0 && committedItemsList.length > 0) {
            const usedQueueIdx = new Set<number>()
            const indicesToRemove: number[] = []
            for (const cItem of committedItemsList) {
              const cOrig = String(cItem.original_code || '').trim()
              const cLatin = String(cItem.species_latin || '').trim()
              const cCn = String(cItem.species_cn || '').trim()
              const matchIdx = queue.findIndex((q, qIdx) => {
                if (usedQueueIdx.has(qIdx)) return false
                if (cOrig && String(q.original_code || '').trim() === cOrig) return true
                if (cLatin && String(q.species_latin || '').trim() === cLatin) return true
                if (cCn && String(q.species_cn || '').trim() === cCn) return true
                return false
              })
              if (matchIdx >= 0) {
                usedQueueIdx.add(matchIdx)
                indicesToRemove.push(matchIdx)
              }
            }
            indicesToRemove.sort((a, b) => b - a)
            for (const qIdx of indicesToRemove) {
              strainStore.removePreservationDraft(qIdx)
            }
          }

          const failedSuffix =
            Array.isArray(res.failed_codes) && res.failed_codes.length > 0
              ? `（未提交: ${res.failed_codes.join(', ')}）`
              : ''
          remoteCommitError.value = {
            message: `已部分落盘 ${res.committed_codes.length} 株（${res.committed_codes.join(', ')}），剩余 ${remainingItems.length} 株保留等待重试${failedSuffix}：${msg}`,
            error_code: detectedCode,
            missing_sheets: Array.isArray(details?.missing_sheets) ? details.missing_sheets : [],
            conflict_codes: Array.isArray(details?.conflict_codes) ? details.conflict_codes : [],
            tsv_by_sheet: res?.tsv_by_sheet,
            partial_committed: true,
          }
          await Promise.all([loadBatches(), strainStore.initFromDatabase(true)])
          appStore.showNotification(
            `部分菌株已落盘（${res.committed_codes.length} 株），剩余 ${remainingItems.length} 株保留等待重试：${msg}`,
            'warning'
          )
          return
        }

        remoteCommitError.value = {
          message: msg,
          error_code: detectedCode,
          missing_sheets: Array.isArray(details?.missing_sheets) ? details.missing_sheets : [],
          conflict_codes: Array.isArray(details?.conflict_codes) ? details.conflict_codes : [],
          tsv_by_sheet: res?.tsv_by_sheet,
        }
        appStore.showNotification(`保藏提交未通过: ${msg}`, 'error')
        return
      }
      lastCommitResult.value = res
      strainStore.clearPreservationQueue()
      plannedItems.value = []
      boxBindings.value = []
      manualPhysicalBindings.value = {}
      serverFormatValidation.value = { ok: true, errors: [], warnings: [] }
      resetHostDraftInputs()
      await Promise.all([loadBatches(), strainStore.initFromDatabase(true)])

      const blastLinkTasks = (res.items ?? [])
        .filter(
          (item) =>
            item.source_module === 'blast' &&
            typeof item.record_id === 'string' &&
            item.record_id.trim().length > 0
        )
        .map((item) =>
          recordSampleAnalysisLink({
            sampleId: item.record_id,
            module: 'blast',
            taskId: `preservation_blast_${res.batch!.id}_${item.sample_code || item.index}`,
            taskName: item.sample_code ? `BLAST 保藏入库 (${item.sample_code})` : 'BLAST 保藏入库',
            status: 'completed',
            metadata: {
              batch_id: res.batch!.id,
              sample_code: item.sample_code,
              original_code: item.original_code,
              accession: item.accession,
              species: item.species_cn || item.species_latin || item.species,
            },
          })
        )
      if (blastLinkTasks.length > 0) {
        void Promise.allSettled(blastLinkTasks)
      }

      if (res.batch.status === 'remote_synced') {
        appStore.showNotification(
          `保藏完成：本地入库 ${res.batch.total_items} 株，已同步写回并校验远端表格。`,
          'success'
        )
      } else if (res.batch.status === 'remote_failed') {
        appStore.showNotification(
          `本地已保存 ${res.batch.total_items} 株，远端自动写回失败，可点重试或复制 TSV。`,
          'warning'
        )
      } else {
        appStore.showNotification(`本地保藏成功：已入库 ${res.batch.total_items} 株菌株。`, 'success')
      }
    } catch (err) {
      const msg = err instanceof Error ? `${err.name}: ${err.message}` : String(err)
      const isTimeout = msg.includes('超时') || msg.includes('AbortError')
      remoteCommitError.value = {
        message: isTimeout ? `请求超时（${msg}），请点击「刷新远端核对状态」确认远端写入情况` : msg,
        error_code: isTimeout ? 'timeout' : 'write_failed',
        missing_sheets: [],
        conflict_codes: [],
      }
      appStore.showNotification(`保藏提交异常: ${msg}`, 'error')
    } finally {
      committing.value = false
    }
  }

  function launchCommitTour(): void {
    const stops = lastCommitResult.value?.physical_tour_stops
    if (!stops || stops.length === 0) return
    strainStore.requestLocateIn3D({
      mode: 'batch_tour',
      stops,
      title: '刚入库菌株 3D 巡览',
    })
    strainStore.closePreservationWorkbench()
    if (router && typeof router.push === 'function') {
      void router.push('/strain/storage')
    }
  }

  async function loadBatches(): Promise<void> {
    loadingBatches.value = true
    try {
      const res = await getBridge().listPreservationBatches(PRESERVATION_BATCH_HISTORY_LIMIT)
      batches.value = Array.isArray(res?.batches) ? res.batches : []
    } finally {
      loadingBatches.value = false
    }
  }

  async function retryRemoteSync(batchId: string): Promise<void> {
    retryingBatchId.value = batchId
    try {
      const res = await getBridge().retryPreservationRemoteSync(batchId)
      if (res?.error) {
        appStore.showNotification(`重试远端同步失败: ${res.error}`, 'error')
        return
      }
      if (lastCommitResult.value?.batch?.id === batchId) {
        lastCommitResult.value = res
      }
      await loadBatches()
      if (res.batch?.status === 'remote_synced') {
        appStore.showNotification('已成功补写远端共享表格并完成二次核验', 'success')
      } else {
        appStore.showNotification(res.remote_result?.message || '远端同步仍未完成', 'warning')
      }
    } finally {
      retryingBatchId.value = ''
    }
  }

  async function copySheetTsv(sheetName: string, tsvText: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(tsvText)
      appStore.showNotification(`已复制分表「${sheetName}」标准 TSV 行，可直接粘贴到在线表格`, 'success')
    } catch (err) {
      appStore.showNotification(`复制失败，请手动复制文本 (${String(err)})`, 'warning')
    }
  }

  function downloadPrintPayloadJson(payload: LabelPrintPayload): void {
    const content = JSON.stringify(payload, null, 2)
    const blob = new Blob([content], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `LabelPrint_${payload.batch_id}.json`
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    appStore.showNotification('已导出 3 管标签打印 JSON', 'success')
  }

  async function exportBatchPrintPayload(batchId: string): Promise<void> {
    const payload = await getBridge().getPreservationPrintPayload(batchId)
    if (payload?.error || !Array.isArray(payload?.jobs)) {
      appStore.showNotification(`获取标签打印数据失败: ${payload?.error || '无任务数据'}`, 'error')
      return
    }
    downloadPrintPayloadJson(payload)
  }

  function openLabelPrintForPayload(payload: LabelPrintPayload): void {
    const records = preservationPayloadToLabelRecords(payload, true)
    strainStore.openLabelPrintModal({
      title: `保藏批次 ${payload.batch_id}`,
      preservationBatchId: payload.batch_id,
      preservationPayload: payload,
      records,
      suggestedTemplateId: pickDefaultLabelTemplateId(records),
      expandTubes: true,
    })
  }

  async function printPreservationBatch(batchId: string): Promise<void> {
    const payload = await getBridge().getPreservationPrintPayload(batchId)
    if (payload?.error || !Array.isArray(payload?.jobs)) {
      appStore.showNotification(`获取批次打印载荷失败: ${payload?.error || '无任务数据'}`, 'error')
      return
    }
    openLabelPrintForPayload(payload)
  }

  async function backfillAllLegacyPassage(scope: 'all_batches' | 'all_missing'): Promise<void> {
    const rawPassage = historyBackfillPassage.value.trim()
    const normalizedPassage = rawPassage ? formatPassageLabel(rawPassage) : ''
    if (rawPassage && !normalizedPassage) {
      appStore.showNotification('传代代数格式无效，请填写如 P1', 'warning')
      return
    }
    const rawDate = historyBackfillDate.value.trim()
    if (rawDate && !DATE_FMT_RE.test(rawDate)) {
      appStore.showNotification('冻存日期格式无效，须为 YYYY-MM-DD', 'warning')
      return
    }
    const fields: LabelInfoPatchFields = {
      ...(normalizedPassage ? { passage: normalizedPassage } : {}),
      ...(rawDate ? { storage_date: rawDate } : {}),
    }
    if (Object.keys(fields).length === 0) {
      appStore.showNotification('请先输入至少一项补填信息（传代代数或冻存日期）', 'warning')
      return
    }
    const summaryLabels = [
      normalizedPassage ? `代数 ${normalizedPassage}` : '',
      rawDate ? `日期 ${rawDate}` : '',
    ].filter(Boolean)
    if (scope === 'all_missing') {
      const confirmed = await confirmDialog.confirm({
        title: '批量补填过往缺失信息',
        message: `确定为全库中缺失对应字段的过往菌株/噬菌体记录统一补填（${summaryLabels.join('、')}）吗？已有有效数值的字段不会被覆盖。`,
        confirmText: '确认批量补填',
      })
      if (!confirmed) return
    }
    backfillingPassageKey.value = scope
    try {
      const bridge = getBridge()
      const res =
        typeof bridge.backfillStrainLabelInfo === 'function'
          ? await bridge.backfillStrainLabelInfo({ fields, only_missing: true, scope })
          : await bridge.backfillStrainPassage({ passage: normalizedPassage, only_missing: true, scope })
      if (res?.error || res?.ok === false) {
        appStore.showNotification(`批量补填信息失败: ${res?.error || '操作未完成'}`, 'error')
        return
      }
      await Promise.all([loadBatches(), strainStore.initFromDatabase(true)])
      appStore.showNotification(
        `已完成信息补填（${summaryLabels.join('、')}）：更新 ${res.updated_records ?? 0} 条台账记录、${res.updated_items ?? 0} 条批次明细`,
        'success'
      )
    } finally {
      backfillingPassageKey.value = ''
    }
  }

  async function openBatchInfoEditor(batchId: string): Promise<void> {
    batchInfoEditor.visible = true
    batchInfoEditor.loading = true
    batchInfoEditor.batchId = batchId
    batchInfoEditor.bulk = {
      passage: '',
      storage_date: '',
      species_latin: '',
      host: '',
      initial_host_code: '',
      max_titer: '',
      storage_titer: '',
    }
    batchInfoEditor.rows = []
    try {
      const res = await getBridge().getPreservationBatch(batchId)
      if (res?.error || !Array.isArray(res?.items)) {
        appStore.showNotification(`加载批次明细失败: ${res?.error || '未找到明细'}`, 'error')
        batchInfoEditor.visible = false
        return
      }
      const mapped = res.items.map((it) => {
        const meta = (it.metadata || {}) as Record<string, unknown>
        const rowType = String(it.sample_type || '').trim() || (isPhageType(it.sample_type) ? 'Phage' : 'Bacteria')
        return {
          sample_code: String(it.sample_code || '').trim(),
          sample_type: rowType,
          species_cn: String(it.species_cn || '').trim(),
          species_latin: String(it.species_latin || meta.speciesLatin || '').trim(),
          passage: formatPassageLabel(it.passage || meta.passageNumber || meta.passage),
          storage_date: String(it.storage_date || meta.storageDate || '').trim(),
          original_code: String(it.original_code || meta.phageOriginalCode || meta.originalCode || '').trim(),
          host: String(it.optimal_host_code || meta.optimalHostCode || it.host || meta.initialHostCode || '').trim(),
          initial_host_code: String(it.initial_host_code || meta.initialHostCode || '').trim(),
          max_titer: String(it.max_titer || meta.maxTiter || '').trim(),
          storage_titer: String(it.storage_titer || meta.storageTiter || meta.titer || '').trim(),
          position: String(it.position || '').trim(),
        }
      })
      batchInfoEditor.hasPhage = mapped.some((r) => isPhageType(r.sample_type))
      batchInfoEditor.rows = mapped
    } finally {
      batchInfoEditor.loading = false
    }
  }

  function closeBatchInfoEditor(): void {
    batchInfoEditor.visible = false
    batchInfoEditor.rows = []
  }

  function applyBatchInfoEditorBulk(onlyMissing: boolean): void {
    const rawPassage = batchInfoEditor.bulk.passage.trim()
    const normPassage = rawPassage ? formatPassageLabel(rawPassage) : ''
    if (rawPassage && !normPassage) {
      appStore.showNotification('批量传代代数格式无效，请填写如 P1', 'warning')
      return
    }
    const bulkDate = batchInfoEditor.bulk.storage_date.trim()
    const bulkLatin = batchInfoEditor.bulk.species_latin.trim()
    const bulkHost = batchInfoEditor.bulk.host.trim()
    const bulkInitialHost = batchInfoEditor.bulk.initial_host_code.trim()
    const bulkTiter = batchInfoEditor.bulk.max_titer.trim()
    const bulkStorageTiter = batchInfoEditor.bulk.storage_titer.trim()
    if (!normPassage && !bulkDate && !bulkLatin && !bulkHost && !bulkInitialHost && !bulkTiter && !bulkStorageTiter) {
      appStore.showNotification('请先在上方填写至少一项要批量应用的字段', 'warning')
      return
    }
    batchInfoEditor.rows.forEach((row) => {
      if (normPassage && (!onlyMissing || !row.passage.trim())) row.passage = normPassage
      if (bulkDate && (!onlyMissing || !row.storage_date.trim())) row.storage_date = bulkDate
      if (bulkLatin && (!onlyMissing || !row.species_latin.trim())) row.species_latin = bulkLatin
      if (isPhageType(row.sample_type)) {
        if (bulkHost && (!onlyMissing || !row.host.trim())) row.host = bulkHost
        if (bulkInitialHost && (!onlyMissing || !row.initial_host_code.trim())) {
          row.initial_host_code = bulkInitialHost
        }
        if (bulkTiter && (!onlyMissing || !row.max_titer.trim())) row.max_titer = bulkTiter
        if (bulkStorageTiter && (!onlyMissing || !row.storage_titer.trim())) {
          row.storage_titer = bulkStorageTiter
        }
      }
    })
  }

  async function saveBatchInfoEditor(andPrint = false): Promise<void> {
    if (!batchInfoEditor.batchId || batchInfoEditor.rows.length === 0) return
    const itemUpdates: Record<string, LabelInfoPatchFields> = {}
    for (const row of batchInfoEditor.rows) {
      const code = row.sample_code.trim()
      if (!code) continue
      const patch: LabelInfoPatchFields = {}
      if (row.species_cn.trim()) patch.species_cn = row.species_cn.trim()
      if (row.species_latin.trim()) patch.species_latin = row.species_latin.trim()
      const normPass = row.passage.trim() ? formatPassageLabel(row.passage) : ''
      if (row.passage.trim() && !normPass) {
        appStore.showNotification(`${code} 传代代数格式无效（请填写如 P1）`, 'warning')
        return
      }
      if (normPass) patch.passage = normPass
      if (row.storage_date.trim()) patch.storage_date = row.storage_date.trim()
      if (row.original_code.trim()) patch.original_code = row.original_code.trim()
      if (row.host.trim()) patch.host = row.host.trim()
      if (isPhageType(row.sample_type) && row.initial_host_code.trim()) {
        patch.initial_host_code = row.initial_host_code.trim()
      }
      if (row.max_titer.trim()) patch.max_titer = row.max_titer.trim()
      if (row.storage_titer.trim()) patch.storage_titer = row.storage_titer.trim()
      if (Object.keys(patch).length > 0) {
        itemUpdates[code] = patch
      }
    }
    if (Object.keys(itemUpdates).length === 0) {
      appStore.showNotification('请至少填写一项有效的标签信息后再保存', 'warning')
      return
    }
    batchInfoEditor.saving = true
    try {
      const res = await getBridge().updatePreservationBatchLabelInfo(batchInfoEditor.batchId, {
        only_missing: false,
        item_updates: itemUpdates,
      })
      if (res?.error || res?.ok === false) {
        appStore.showNotification(`保存补填信息失败: ${res?.error || '操作未完成'}`, 'error')
        return
      }
      await Promise.all([loadBatches(), strainStore.initFromDatabase(true)])
      appStore.showNotification(
        `批次 ${batchInfoEditor.batchId} 已保存补填信息（更新 ${res.updated_items ?? 0} 条明细）`,
        'success'
      )
      if (andPrint && res.label_print_payload) {
        const payload = res.label_print_payload
        closeBatchInfoEditor()
        openLabelPrintForPayload(payload)
      }
    } finally {
      batchInfoEditor.saving = false
    }
  }

  watch(
    () => strainStore.labelPrintQuickModalOpen,
    (isOpen, prevOpen) => {
      if (prevOpen && !isOpen && openGetter()) {
        void loadBatches()
      }
    }
  )

  watch(
    openGetter,
    async (isOpen, prevOpen) => {
      if (!isOpen && prevOpen) {
        syncPlannedEditsToQueue()
        return
      }
      if (isOpen) {
        activeTab.value = 'plan'
        lastCommitResult.value = null
        remoteCommitError.value = null
        missingRemoteSheets.value = []
        serverFormatValidation.value = { ok: true, errors: [], warnings: [] }
        boxBindings.value = []
        manualPhysicalBindings.value = {}
        closeBatchInfoEditor()
        const queueHasPhage = strainStore.preservationQueue.some((it) => it.sample_type === 'Phage')
        preservationEntityType.value = queueHasPhage
          ? 'Phage'
          : strainStore.preservationDefaultSampleType || 'Bacteria'
        selectedConnectorId.value = ''
        await syncQueueAndInitPlan()
        await loadBatches()
      }
    },
    { immediate: true }
  )

  return {
    strainStore,
    activeTab,
    loadingPlan,
    committing,
    loadingBatches,
    retryingBatchId,
    creatingRemoteSheetKey,
    reloggingIn,
    strainConnectors,
    selectedConnectorId,
    preservationEntityType,
    isPhageMode,
    switchEntityType,
    syncToRemote,
    writeMode,
    refreshRemoteBeforePlan,
    remoteRefreshed,
    remoteWarning,
    rules,
    scopedRules,
    plannedItems,
    missingRemoteSheets,
    formatValidation,
    remoteCommitError,
    hasMissingGenusMatch,
    hasMissingRemoteSheet,
    hasFormatErrors,
    requiredFieldErrors,
    hasMissingRequiredFields,
    isFieldMissing,
    isPassageMissing,
    freezerOptions,
    boxBindings,
    manualPhysicalBindings,
    hasPhysicalConflict,
    lastCommitResult,
    batches,
    historyBackfillPassage,
    historyBackfillDate,
    backfillingPassageKey,
    batchInfoEditor,
    batchDefaults,
    manualForm,
    newGenusForm,
    runPlan,
    updateBoxBinding,
    updatePlannedOptimalHost,
    updatePlannedInitialHost,
    applyBatchDefaults,
    addManualDraft,
    removePlannedItem,
    handleTubeCountChange,
    clearAllPlannedItems,
    handleGenusCodeChange,
    openNewGenusCreator,
    refreshSuggestedGenusCode,
    saveNewGenusAndReplan,
    createMissingRemoteSheet,
    createMissingRemoteSheetByName,
    replanAfterConflict,
    reloginTencentDocs,
    commitPreservation,
    launchCommitTour,
    loadBatches,
    retryRemoteSync,
    copySheetTsv,
    downloadPrintPayloadJson,
    exportBatchPrintPayload,
    openLabelPrintForPayload,
    printPreservationBatch,
    backfillAllLegacyPassage,
    openBatchInfoEditor,
    closeBatchInfoEditor,
    applyBatchInfoEditorBulk,
    saveBatchInfoEditor,
  }
}
