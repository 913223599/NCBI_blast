import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useI18n } from '../../../locales'
import { useStrainStore } from '../../../stores/strain'
import { isPhageType, normalizeSampleType } from '../../../stores/strain/sampleTypeUtils'
import type {
  HostAssayRecord,
  LysisLinkBundle,
  SampleAnalysisLink,
  SampleBatchRecord,
  StrainRecord,
  StrainRecordDetail,
} from '../../../stores/strain'
import { useAppStore } from '../../../stores/app'
import { useSequenceStore } from '../../../stores/sequence'
import { useWorkflowBusStore, type WorkflowTargetModule } from '../../../stores/workflowBus'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
import { getBridge } from '../../../bridge'
import type { LinkableGenomicTask } from '../../../bridge/domains/biobankMatching'
import type { StrainDeleteResult } from '../../../bridge/domains/settingsAndStrain'
import type { SampleOption } from '../../common/SearchableSampleSelect.vue'
import { formatAnalysisModuleLabel, formatAnalysisModuleShortLabel } from '../../../utils/analysisLinkLabels'
import { createLogger } from '../../../utils/logger'
import { spotGradeToScore, type SpotGrade } from '../../../utils/lysisGrading'
import { formatTiterScientific } from '../../../utils/titerFormat'
import { copyTextToClipboard } from '../../../utils/clipboard'

const logger = createLogger('SampleDetail')

export interface SampleDetailProps {
  record: StrainRecord
}

export interface SampleDetailEmits {
  (e: 'close'): void
  (e: 'deleted'): void
}

export type DetailTabKey = 'overview' | 'assays' | 'batches' | 'links'
export type SampleAnalysisTarget = 'annotation' | 'phage_discovery' | 'phage_structure' | 'phylo'

export const SAMPLE_TYPE_OPTIONS = [
  { value: 'Bacteria', label: '细菌 (Bacteria)' },
  { value: 'Phage', label: '噬菌体 (Phage)' },
  { value: 'Virus', label: '病毒 (Virus)' },
  { value: 'Fungi', label: '真菌 (Fungi)' },
  { value: 'Plasmid', label: '质粒 (Plasmid)' },
  { value: 'Protein', label: '蛋白 (Protein)' },
  { value: 'CellLine', label: '细胞系 (Cell Line)' },
  { value: 'CompetentCell', label: '感受态 (Competent)' },
  { value: 'Sample', label: '样本 (Sample)' },
  { value: 'Other', label: '其他 (Other)' },
] as const

export const SEQUENCE_TYPE_OPTIONS = [
  { value: 'DNA', label: 'DNA (核酸)' },
  { value: 'RNA', label: 'RNA (核酸)' },
  { value: 'Protein', label: 'Protein (蛋白)' },
] as const

const TYPE_SPECIFIC_KEYS: Record<string, string[]> = {
  Bacteria: ['concentration', 'cultureCondition', 'growthTemp', 'resistance', 'genotype'],
  Fungi: ['concentration', 'cultureCondition', 'growthTemp', 'resistance', 'genotype'],
  Archaea: ['concentration', 'cultureCondition', 'growthTemp', 'resistance', 'genotype'],
  Virus: ['titer', 'potency', 'serotype', 'envelope', 'inactivationMethod'],
  Phage: [
    'phageOriginalCode',
    'initialHostCode',
    'optimalHostCode',
    'growthTemp',
    'maxTiter',
    'storageTiter',
    'optimalMedium',
    'lifestyle',
    'hasDepolymeraseHalo',
    'isBaseFormula',
    'titer',
    'hostStrain',
    'morphology',
    'latentPeriod',
    'burstSize',
    'hostRange',
  ],
  Plasmid: ['concentration', 'hostStrain', 'backbone', 'insertName', 'plasmidSize', 'promoter', 'isExpression', 'marker'],
  GenomicDNA: ['concentration', 'hostStrain', 'backbone', 'insertName', 'plasmidSize', 'promoter', 'isExpression', 'marker'],
  RNA: ['concentration', 'hostStrain', 'backbone', 'insertName', 'plasmidSize', 'promoter', 'isExpression', 'marker'],
  Oligo: ['concentration', 'hostStrain', 'backbone', 'insertName', 'plasmidSize', 'promoter', 'isExpression', 'marker'],
  Library: ['concentration', 'hostStrain', 'backbone', 'insertName', 'plasmidSize', 'promoter', 'isExpression', 'marker'],
  Protein: ['concentration', 'purity', 'molecularWeight', 'buffer', 'tags'],
  Enzyme: ['concentration', 'purity', 'molecularWeight', 'buffer', 'tags'],
  Antibody: ['concentration', 'purity', 'molecularWeight', 'buffer', 'tags'],
  Peptide: ['concentration', 'purity', 'molecularWeight', 'buffer', 'tags'],
  Antigen: ['concentration', 'purity', 'molecularWeight', 'buffer', 'tags'],
  CellLine: ['concentration', 'cellType', 'medium', 'doublingTime', 'authentication'],
  CompetentCell: ['concentration', 'cellType', 'medium', 'doublingTime', 'authentication'],
  Hybridomas: ['concentration', 'cellType', 'medium', 'doublingTime', 'authentication'],
}

const METADATA_UNITS: Record<string, string | Record<string, string>> = {
  concentration: {
    Bacteria: 'CFU/mL',
    Fungi: 'CFU/mL',
    Archaea: 'CFU/mL',
    Plasmid: 'ng/μL',
    GenomicDNA: 'ng/μL',
    RNA: 'ng/μL',
    Oligo: 'ng/μL',
    Library: 'ng/μL',
    Protein: 'mg/mL',
    Enzyme: 'mg/mL',
    Antibody: 'mg/mL',
    Peptide: 'mg/mL',
    Antigen: 'mg/mL',
    CellLine: 'cells/mL',
    CompetentCell: 'cells/mL',
    Hybridomas: 'cells/mL',
  },
  growthTemp: '°C',
  purity: '%',
  molecularWeight: 'kDa',
  doublingTime: 'h',
  plasmidSize: 'bp',
  potency: { Virus: 'PFU/mL', Phage: 'PFU/mL' },
  titer: { Virus: 'TCID50/mL', Phage: 'PFU/mL' },
  maxTiter: 'PFU/mL',
  storageTiter: 'PFU/mL',
  latentPeriod: 'min',
  burstSize: 'PFU/cell',
  passageNumber: '代',
}

/** 效价类字段统一以科学计数法展示 */
const TITER_METADATA_KEYS = new Set(['titer', 'potency', 'maxTiter', 'storageTiter'])

const LEGACY_MORPHOLOGY_MAP: Record<string, string> = {
  myoviridae: 'Myovirus',
  siphoviridae: 'Siphovirus',
  podoviridae: 'Podovirus',
}

const ANALYSIS_MODULE_MAP: Record<string, WorkflowTargetModule> = {
  annotation: 'annotation',
  phage_discovery: 'phage_discovery',
  phage_structure: 'phage_structure',
  phylo: 'phylo',
  blast: 'blast',
  assembly: 'assembly',
  pan_genomics: 'pan_genomics',
  viewer: 'viewer',
  studio_host_matrix: 'studio_host_matrix',
}

function defaultTiterUnitForType(sampleType: string): string {
  return sampleType === 'Virus' ? 'TCID50/mL' : 'PFU/mL'
}

const LIFESTYLE_LOCAL_MAP: Record<string, string> = {
  virulent: 'Lytic',
  lytic: 'Lytic',
  烈性: 'Lytic',
  temperate: 'Temperate',
  lysogenic: 'Temperate',
  溶原: 'Temperate',
  温和: 'Temperate',
  uncertain: 'Uncertain',
  unknown: 'Unknown',
  未知: 'Unknown',
}

function normalizeLifestyleLocal(value: unknown): string {
  const text = String(value ?? '').trim()
  if (!text) return ''
  return LIFESTYLE_LOCAL_MAP[text.toLowerCase()] || LIFESTYLE_LOCAL_MAP[text] || text
}

function parsePassageNumber(value: string): number {
  const match = String(value || '').trim().match(/(\d+)/)
  if (!match) return 0
  const parsed = Number(match[1])
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0
}

function toFieldText(value: unknown): string {
  if (value === undefined || value === null) return ''
  return String(value).trim()
}

function buildRemoteFieldUpdates(
  oldRecord: StrainRecord,
  newRecord: StrainRecord,
  oldMeta: Record<string, unknown>,
  newMeta: Record<string, unknown>,
): Record<string, string> {
  const updates: Record<string, string> = {}
  const push = (key: string, before: string, after: string): void => {
    if (after && after !== before) updates[key] = after
  }
  const oldSpecies = toFieldText(oldMeta.speciesCn) || toFieldText(oldRecord.species)
  const newSpecies = toFieldText(newMeta.speciesCn) || toFieldText(newRecord.species)
  push('species', oldSpecies, newSpecies)
  push('position', toFieldText(oldRecord.position), toFieldText(newRecord.position))
  const oldStorageDate = toFieldText(oldMeta.storageDate) || toFieldText(oldRecord.collectionDate)
  const newStorageDate = toFieldText(newMeta.storageDate) || toFieldText(newRecord.collectionDate)
  push('storage_date', oldStorageDate, newStorageDate)
  push('source_flag', toFieldText(oldMeta.sourceFlag), toFieldText(newMeta.sourceFlag))
  push('is_verified', toFieldText(oldMeta.isVerified), toFieldText(newMeta.isVerified))
  push('is_sequenced', toFieldText(oldMeta.isSequenced), toFieldText(newMeta.isSequenced))
  push(
    'originalCode',
    toFieldText(oldMeta.originalCode) || toFieldText(oldRecord.strain),
    toFieldText(newMeta.originalCode) || toFieldText(newRecord.strain),
  )
  const oldOrigin =
    toFieldText(oldMeta.rawOrigin) || toFieldText(oldRecord.country) || toFieldText(oldRecord.source)
  const newOrigin =
    toFieldText(newMeta.rawOrigin) || toFieldText(newRecord.country) || toFieldText(newRecord.source)
  push('source', oldOrigin, newOrigin)
  const isPhage = normalizeSampleType(newRecord.sampleType) === 'Phage'
  if (isPhage) {
    push(
      'phageOriginalCode',
      toFieldText(oldMeta.phageOriginalCode),
      toFieldText(newMeta.phageOriginalCode),
    )
    push('initialHostCode', toFieldText(oldMeta.initialHostCode), toFieldText(newMeta.initialHostCode))
    push(
      'optimalHostCode',
      toFieldText(oldMeta.optimalHostCode) || toFieldText(oldMeta.hostStrain),
      toFieldText(newMeta.optimalHostCode) || toFieldText(newMeta.hostStrain),
    )
    push(
      'growthTemp',
      toFieldText(oldMeta.growthTemp) || toFieldText(oldMeta.growth_temp),
      toFieldText(newMeta.growthTemp) || toFieldText(newMeta.growth_temp),
    )
    push(
      'maxTiter',
      toFieldText(oldMeta.maxTiter) || toFieldText(oldMeta.max_titer),
      toFieldText(newMeta.maxTiter) || toFieldText(newMeta.max_titer),
    )
    push(
      'storageTiter',
      toFieldText(oldMeta.storageTiter) ||
        toFieldText(oldMeta.storage_titer) ||
        toFieldText(oldMeta.titer) ||
        toFieldText(oldMeta.potency),
      toFieldText(newMeta.storageTiter) ||
        toFieldText(newMeta.storage_titer) ||
        toFieldText(newMeta.titer) ||
        toFieldText(newMeta.potency),
    )
    push('optimalMedium', toFieldText(oldMeta.optimalMedium), toFieldText(newMeta.optimalMedium))
    push('lifestyle', toFieldText(oldMeta.lifestyle), toFieldText(newMeta.lifestyle))
    push(
      'hasDepolymeraseHalo',
      toFieldText(oldMeta.hasDepolymeraseHalo),
      toFieldText(newMeta.hasDepolymeraseHalo),
    )
    push('isBaseFormula', toFieldText(oldMeta.isBaseFormula), toFieldText(newMeta.isBaseFormula))
  } else {
    push(
      'hostSample',
      toFieldText(oldMeta.hostSample) || toFieldText(oldMeta.hostStrain) || toFieldText(oldRecord.host),
      toFieldText(newMeta.hostSample) || toFieldText(newMeta.hostStrain) || toFieldText(newRecord.host),
    )
    push('virulenceGenes', toFieldText(oldMeta.virulenceGenes), toFieldText(newMeta.virulenceGenes))
    push('growthTemp', toFieldText(oldMeta.growthTemp), toFieldText(newMeta.growthTemp))
    push('selectivePlate1', toFieldText(oldMeta.selectivePlate1), toFieldText(newMeta.selectivePlate1))
    push('selectivePlate2', toFieldText(oldMeta.selectivePlate2), toFieldText(newMeta.selectivePlate2))
    push('oxidaseTest', toFieldText(oldMeta.oxidaseTest), toFieldText(newMeta.oxidaseTest))
    push('catalaseTest', toFieldText(oldMeta.catalaseTest), toFieldText(newMeta.catalaseTest))
    push(
      'isAmplificationHost',
      toFieldText(oldMeta.isAmplificationHost),
      toFieldText(newMeta.isAmplificationHost),
    )
    push('canBeLysed', toFieldText(oldMeta.canBeLysed), toFieldText(newMeta.canBeLysed))
    push('lyticPhageIds', toFieldText(oldMeta.lyticPhageIds), toFieldText(newMeta.lyticPhageIds))
    push(
      'commercialProductLysisTest',
      toFieldText(oldMeta.commercialProductLysisTest),
      toFieldText(newMeta.commercialProductLysisTest),
    )
  }
  return updates
}

export function useSampleDetail(props: SampleDetailProps, emit: SampleDetailEmits) {
  const { t } = useI18n()
  const strain = useStrainStore()
  const sequenceStore = useSequenceStore()
  const appStore = useAppStore()
  const workflowBus = useWorkflowBusStore()
  const confirmDialog = useConfirmDialog()

  const activeTab = ref<DetailTabKey>('overview')
  const isEditing = ref(false)
  const openDropdown = ref<string | null>(null)
  const associatedSequences = ref<Awaited<ReturnType<typeof sequenceStore.loadSequencesBySample>>>([])
  const showAddGeneForm = ref(false)
  const detailRecord = ref<StrainRecordDetail | null>(null)
  const savedRecordOverride = ref<StrainRecord | null>(null)
  const dispatchingTarget = ref<SampleAnalysisTarget | null>(null)

  const hostAssays = ref<HostAssayRecord[]>([])
  const assaysLoading = ref(false)
  const lysisLinks = ref<LysisLinkBundle>({ record_id: props.record.id, as_phage: [], as_host: [], count: 0 })
  const lysisLinksLoading = ref(false)
  const newAssay = reactive({
    host_name: '',
    host_species: '',
    assay_type: 'spot' as 'spot' | 'eop' | 'liquid',
    spot_grade: '++' as SpotGrade,
    lysis_score: 3,
    eop: '',
    plaque_diameter_mm: '',
    halo_diameter_mm: '',
    notes: '',
  })

  const sampleBatches = ref<SampleBatchRecord[]>([])
  const batchesLoading = ref(false)
  const newBatch = reactive({
    batch_code: '',
    passage_number: 0,
    initial_titer: '',
    current_titer: '',
    titer_unit: defaultTiterUnitForType(props.record.sampleType),
    storage_temp: '-80°C',
    notes: '',
  })

  const analysisLinks = ref<SampleAnalysisLink[]>([])
  const linksLoading = ref(false)
  const linkableTasks = ref<LinkableGenomicTask[]>([])
  const linkableTasksLoading = ref(false)
  const selectedLinkTaskKey = ref('')
  const bindingExistingTask = ref(false)

  const linkedTaskKeySet = computed(
    () => new Set(analysisLinks.value.map((l) => `${l.module}::${l.task_id}`))
  )

  const linkableTaskOptions = computed<SampleOption[]>(() =>
    linkableTasks.value
      .filter((t) => !linkedTaskKeySet.value.has(`${t.module}::${t.task_id}`))
      .map((t) => ({
        id: `${t.module}::${t.task_id}`,
        name: t.task_name || t.task_id,
        type: formatAnalysisModuleShortLabel(t.module),
        countLabel: t.recommended ? '推荐匹配' : undefined,
        subtitle: t.linked_sample_ids.length > 0 ? `已关联 ${t.linked_sample_ids.length} 株` : undefined,
        raw: t,
      }))
  )

  const newGene = reactive({
    seqType: '16S',
    title: '',
    sequence: '',
  })

  const editForm = reactive<{
    name: string
    accession: string
    species: string
    strain: string
    sampleType: StrainRecord['sampleType']
    sequenceType: 'DNA' | 'RNA' | 'Protein'
    sequence: string
    source: string
    host: string
    country: string
    collectionDate: string
    metadata: Record<string, unknown>
  }>({
    name: '',
    accession: '',
    species: '',
    strain: '',
    sampleType: 'Bacteria',
    sequenceType: 'DNA',
    sequence: '',
    source: '',
    host: '',
    country: '',
    collectionDate: '',
    metadata: {},
  })

  const effectiveRecord = computed<StrainRecord>(
    () => savedRecordOverride.value || props.record
  )

  watch(
    () => props.record,
    () => {
      savedRecordOverride.value = null
    }
  )

  const resolvedSequenceText = computed(() => {
    return (
      detailRecord.value?.sequence ||
      effectiveRecord.value.sequence ||
      associatedSequences.value[0]?.sequence ||
      ''
    )
  })

  const expectedMetadataKeys = computed(() => {
    const cur = effectiveRecord.value
    const baseKeys = ['storageMedium', 'biosafetyLevel', 'passageNumber', 'containerType', 'description']
    const normalizedType = normalizeSampleType(cur.sampleType)
    const specificKeys = TYPE_SPECIFIC_KEYS[normalizedType] || []
    const actualKeys = cur.metadata ? Object.keys(cur.metadata) : []
    const merged = [...new Set([...baseKeys, ...specificKeys, ...actualKeys])]
    const hiddenKeys = new Set(['titerUnit', 'remoteSync', 'storageDate', 'originalCode'])
    if (isPhageType(normalizedType)) {
      const hasStorage = Boolean(cur.metadata?.storageTiter)
      return merged.filter(
        (k) =>
          !hiddenKeys.has(k) &&
          (k !== 'potency' || (!hasStorage && !cur.metadata?.titer)) &&
          (k !== 'titer' || (!hasStorage && Boolean(cur.metadata?.titer))),
      )
    }
    return merged.filter((k) => !hiddenKeys.has(k))
  })

  const hasMetadata = computed(() => expectedMetadataKeys.value.length > 0)

  const positionPath = computed(() => {
    const cur = effectiveRecord.value
    const fId = cur.freezerId || ''
    const bId = cur.boxId || ''
    if (!fId && !bId) return '逻辑样本库（未分配物理冻存盒）'
    if (!fId && bId) return `冻存盒 ${bId}（人工摆放，未规划物理冰箱位置）`
    const compositeKey = `${fId}|${bId}`
    if (strain.locationMap[compositeKey]) return strain.locationMap[compositeKey]
    if (strain.locationMap[bId]) return strain.locationMap[bId]
    const freezer = strain.freezers.find((f) => f.id === fId)
    return freezer ? `${freezer.name} / 未索引层 / ${bId}` : '逻辑样本库（未分配物理库位）'
  })

  function formatMetadataValue(key: string, val: unknown): string {
    const cur = effectiveRecord.value
    if (key === 'storageTiter' && (val === undefined || val === null || val === '')) {
      const legacyTiter = cur.metadata?.titer ?? cur.metadata?.potency
      if (legacyTiter !== undefined && legacyTiter !== null && legacyTiter !== '') {
        return formatMetadataValue(key, legacyTiter)
      }
    }
    if (val === undefined || val === null || val === '') return '-'
    if (key === 'lifestyle' && String(val).trim() === 'Virulent') {
      return 'Lytic'
    }
    if (key === 'morphology') {
      const mapped = LEGACY_MORPHOLOGY_MAP[String(val).trim().toLowerCase()]
      if (mapped) return mapped
    }
    const unitDef = METADATA_UNITS[key]
    if (!unitDef) return String(val)
    const unit = typeof unitDef === 'string' ? unitDef : unitDef[normalizeSampleType(cur.sampleType)] || ''
    const strVal = String(val).trim()
    if (key === 'growthTemp' && /(?:℃|°\s*C)/i.test(strVal)) {
      return strVal
    }
    const displayVal = TITER_METADATA_KEYS.has(key) ? formatTiterScientific(strVal) : strVal
    if (unit && !displayVal.toLowerCase().includes(unit.toLowerCase())) {
      return `${displayVal} ${unit}`
    }
    return displayVal
  }

  function toggleEditMode(): void {
    const cur = effectiveRecord.value
    const nextMeta: Record<string, unknown> = { ...(cur.metadata || {}) }
    const normalizedType = normalizeSampleType(cur.sampleType)
    if (normalizedType === 'Phage') {
      const resolvedHost = String(nextMeta.hostStrain || nextMeta.optimalHostCode || cur.host || '').trim()
      if (resolvedHost) nextMeta.hostStrain = resolvedHost
      if (!nextMeta.titer && nextMeta.potency) {
        nextMeta.titer = nextMeta.potency
      }
      if (nextMeta.lifestyle === 'Virulent') {
        nextMeta.lifestyle = 'Lytic'
      }
      if (typeof nextMeta.morphology === 'string') {
        const mappedMorph = LEGACY_MORPHOLOGY_MAP[nextMeta.morphology.trim().toLowerCase()]
        if (mappedMorph) nextMeta.morphology = mappedMorph
      }
      nextMeta.titerUnit = 'PFU/mL'
    } else if (normalizedType === 'Virus') {
      nextMeta.titerUnit = nextMeta.titerUnit || 'TCID50/mL'
    }

    const resolvedCollectionDate = cur.collectionDate || String(nextMeta.storageDate || '')
    if (resolvedCollectionDate && !nextMeta.storageDate) {
      nextMeta.storageDate = resolvedCollectionDate
    }

    const rawPassage = String(nextMeta.passageNumber ?? '').trim()
    if (!rawPassage) {
      if (cur.codePassage !== undefined && cur.codePassage > 0) {
        nextMeta.passageNumber = String(cur.codePassage)
      } else if (nextMeta.passage !== undefined && String(nextMeta.passage).trim()) {
        nextMeta.passageNumber = String(nextMeta.passage).trim()
      }
    }

    Object.assign(editForm, {
      name: cur.name,
      accession: cur.accession || '',
      species: cur.species || '',
      strain: cur.strain || String(nextMeta.originalCode || ''),
      sampleType: normalizedType,
      sequenceType: cur.sequenceType,
      sequence: detailRecord.value?.sequence || cur.sequence || '',
      source: cur.source || '',
      host: normalizedType === 'Phage'
        ? String(nextMeta.hostStrain || nextMeta.optimalHostCode || cur.host || '')
        : (cur.host || ''),
      country: cur.country || '',
      collectionDate: resolvedCollectionDate,
      metadata: nextMeta,
    })
    isEditing.value = true
  }

  async function handleSave(): Promise<void> {
    if (!editForm.name.trim()) {
      appStore.showNotification('样本名称不能为空', 'error')
      return
    }
    const bridge = getBridge()
    const priorRecord = effectiveRecord.value
    const priorMeta = { ...(priorRecord.metadata || {}) }
    const nextMetadata: Record<string, unknown> = { ...editForm.metadata }
    nextMetadata.originalCode = editForm.strain.trim()
    const cleanPassage = String(nextMetadata.passageNumber ?? '').trim()
    if (cleanPassage) {
      nextMetadata.passageNumber = cleanPassage
    } else {
      delete nextMetadata.passageNumber
    }

    const prevCollectionDate = props.record.collectionDate || ''
    const prevStorageDate = String(props.record.metadata?.storageDate || '')
    const curCollectionDate = (editForm.collectionDate || '').trim()
    const curStorageDate = String(nextMetadata.storageDate || '').trim()
    let syncedDate = curCollectionDate || curStorageDate
    if (curCollectionDate !== prevCollectionDate && curCollectionDate) {
      syncedDate = curCollectionDate
    } else if (curStorageDate !== prevStorageDate && curStorageDate) {
      syncedDate = curStorageDate
    }
    editForm.collectionDate = syncedDate
    if (syncedDate) {
      nextMetadata.storageDate = syncedDate
    }

    let nextHost = editForm.host
    const saveType = normalizeSampleType(editForm.sampleType)
    editForm.sampleType = saveType
    if (saveType === 'Phage') {
      const priorHost = String(priorRecord.host || priorMeta.hostStrain || priorMeta.optimalHostCode || '').trim()
      const metaHost = String(nextMetadata.hostStrain || '').trim()
      const formHost = String(editForm.host || '').trim()
      let resolvedHost = metaHost || formHost
      if (formHost && formHost !== priorHost) {
        resolvedHost = formHost
      }
      nextHost = resolvedHost
      nextMetadata.hostStrain = resolvedHost
      nextMetadata.titerUnit = 'PFU/mL'
      nextMetadata.lifestyle = normalizeLifestyleLocal(nextMetadata.lifestyle)
      nextMetadata.optimalHostCode = resolvedHost
    } else if (saveType === 'Virus') {
      nextMetadata.titerUnit = nextMetadata.titerUnit || 'TCID50/mL'
    }

    const nextCodePassage = cleanPassage
      ? parsePassageNumber(cleanPassage) || priorRecord.codePassage || 0
      : 0
    const sequenceDetailLoaded = detailRecord.value !== null
    const updatePayload: Partial<StrainRecord> = {
      name: editForm.name,
      accession: editForm.accession,
      species: editForm.species,
      strain: editForm.strain,
      sampleType: editForm.sampleType,
      sequenceType: editForm.sequenceType,
      source: editForm.source,
      collectionDate: syncedDate,
      host: nextHost,
      country: editForm.country,
      codePassage: nextCodePassage,
      metadata: nextMetadata,
    }
    // 列表接口返回的脱水记录不含sequence；详情未加载完成时禁止用空串覆盖已有序列。
    if (sequenceDetailLoaded) {
      updatePayload.sequence = editForm.sequence
    }
    const updatedCount = await strain.updateRecord(props.record.id, updatePayload)
    if (!updatedCount) {
      appStore.showNotification('保存样本信息失败，请检查后端状态后重试', 'error')
      return
    }
    const savedRecord: StrainRecord = {
      ...priorRecord,
      ...updatePayload,
      metadata: nextMetadata,
    }
    savedRecordOverride.value = {
      ...savedRecord,
    }
    if (detailRecord.value) {
      detailRecord.value = {
        ...detailRecord.value,
        ...savedRecord,
        metadata: nextMetadata,
      }
    }
    isEditing.value = false

    let remoteStatus = ''
    const remoteUpdates = buildRemoteFieldUpdates(
      priorRecord,
      savedRecord,
      priorMeta,
      nextMetadata,
    )
    const sampleCode = savedRecord.sampleCode || savedRecord.accession
    if (sampleCode && Object.keys(remoteUpdates).length > 0) {
      try {
        const remoteSyncRaw = nextMetadata.remoteSync ?? priorMeta.remoteSync
        let remoteSyncConnectorId = ''
        if (remoteSyncRaw && typeof remoteSyncRaw === 'object') {
          remoteSyncConnectorId = String(
            (remoteSyncRaw as { connectorId?: unknown }).connectorId || '',
          )
        } else if (typeof remoteSyncRaw === 'string' && remoteSyncRaw.trim()) {
          try {
            remoteSyncConnectorId = String(
              (JSON.parse(remoteSyncRaw) as { connectorId?: unknown }).connectorId || '',
            )
          } catch {
            remoteSyncConnectorId = ''
          }
        }
        let sourceConnectorId = String(
          nextMetadata.sourceConnectorId ||
            priorMeta.sourceConnectorId ||
            remoteSyncConnectorId ||
            '',
        ).trim()
        if (!sourceConnectorId) {
          const connectorsRes =
            typeof bridge.listBiobankConnectors === 'function'
              ? await bridge.listBiobankConnectors()
              : { connectors: [] }
          const connectors = Array.isArray(connectorsRes?.connectors)
            ? connectorsRes.connectors
            : []
          const isPhageRecord = normalizeSampleType(savedRecord.sampleType) === 'Phage'
          const looksLikePhage = (name?: string): boolean => /phage|噬菌体/i.test(String(name || ''))
          const remoteWritable = (c: (typeof connectors)[number]): boolean =>
            Boolean(
              c.enabled &&
                c.target_type === 'strain_records' &&
                c.plugin_id === 'tencent_docs_browser',
            )
          const connector =
            connectors.find(
              (c) =>
                remoteWritable(c) &&
                (isPhageRecord ? looksLikePhage(c.name) : !looksLikePhage(c.name)),
            ) || connectors.find((c) => remoteWritable(c))
          sourceConnectorId = connector?.id || ''
        }
        if (sourceConnectorId && typeof bridge.updateRemoteStrainFields === 'function') {
          const remoteRes = await bridge.updateRemoteStrainFields({
            connector_id: sourceConnectorId,
            sample_code: sampleCode,
            sheet_name: String(nextMetadata.remoteSheet || nextMetadata.sourceSheet || '') || undefined,
            updates: remoteUpdates,
          })
          if (remoteRes?.ok) {
            remoteStatus = '，远端在线表格已同步'
          } else {
            remoteStatus = `，本地已保存但远端未同步：${remoteRes?.message || '请检查在线表格登录状态'}`
          }
        } else if (sourceConnectorId) {
          remoteStatus = '，本地已保存（未配置可写的在线表格连接器，远端尚未同步）'
        }
      } catch (err) {
        logger.warn('台账保存后远端回写失败:', err)
        remoteStatus = '，本地已保存（远端回写失败，请稍后到连接器页同步）'
      }
    }

    const notificationType: 'success' | 'warning' = remoteStatus.includes('未同步') || remoteStatus.includes('失败')
      ? 'warning'
      : 'success'
    if (updatedCount > 1) {
      appStore.showNotification(
        `已同步更新 ${updatedCount} 条编号为「${sampleCode}」的备份菌株${remoteStatus}`,
        notificationType,
      )
    } else {
      appStore.showNotification(`样本信息已更新${remoteStatus}`, notificationType)
    }
  }

  function formatRemoteFailureDetail(res: StrainDeleteResult): string {
    if (res.failedRemote && res.failedRemote.length > 0) {
      return res.failedRemote
        .map((item) => {
          const code = item.sample_code || ''
          const sheet = item.sheet_name ? `(${item.sheet_name})` : ''
          const reason = item.reason || '远端清理失败'
          return `${code}${sheet}: ${reason}`.trim()
        })
        .join('；')
    }
    return res.message || '部分远端共享表格未能同步清理'
  }

  async function handleDelete(): Promise<void> {
    const ok = await confirmDialog.confirm({
      title: '删除样本',
      message: `确定要删除样本「${props.record.name}」吗？删除本地台账时，将同步清空在线共享表格对应菌株行内容（保留预铺保存位置孔位），确认继续？`,
      confirmText: '确认删除',
      danger: true,
    })
    if (!ok) return

    const res = await strain.removeRecord(props.record.id)
    if (!res.success) {
      appStore.showNotification(res.message || '删除或同步清理远端失败', 'error')
      return
    }

    if (res.partial === true) {
      const detail = formatRemoteFailureDetail(res)
      appStore.showNotification(`本地样本已删除，但部分远端同步清理失败：${detail}`, 'warning')
      const stillExists =
        Array.isArray(res.deletedIds) &&
        res.deletedIds.length > 0 &&
        !res.deletedIds.includes(props.record.id)
      if (!stillExists) {
        emit('deleted')
        emit('close')
      }
      return
    }

    const remoteCount = res.remoteClearedCodes?.length ?? 0
    appStore.showNotification(
      remoteCount > 0 ? `样本已删除（同步清理远端 ${remoteCount} 株记录）` : '样本已删除',
      'success',
    )
    emit('deleted')
    emit('close')
  }

  function formatDate(dateStr: string): string {
    if (!dateStr) return '-'
    return new Date(dateStr).toLocaleDateString('zh-CN')
  }

  function formatDateTime(dateStr: string): string {
    if (!dateStr) return '-'
    return new Date(dateStr).toLocaleString('zh-CN')
  }

  function getSequenceTypeLabel(): string {
    return SEQUENCE_TYPE_OPTIONS.find((o) => o.value === editForm.sequenceType)?.label || 'DNA'
  }

  function getSampleTypeLabel(type: string): string {
    return SAMPLE_TYPE_OPTIONS.find((o) => o.value === type)?.label.split(' ')[0] || type
  }

  function toggleDropdown(name: string): void {
    openDropdown.value = openDropdown.value === name ? null : name
  }

  function getMetadataLabel(key: string): string {
    return t(`metadata.${key}`)
  }

  function isFullWidthMetadata(key: string, val: unknown): boolean {
    return key === 'description' || key === 'genotype' || (Array.isArray(val) && val.length > 5)
  }

  function selectOption(field: 'sequenceType' | 'sampleType', value: string): void {
    if (field === 'sequenceType') {
      editForm.sequenceType = value as 'DNA' | 'RNA' | 'Protein'
    } else {
      editForm.sampleType = value as StrainRecord['sampleType']
      if (value === 'Phage') {
        const resolvedHost = String(editForm.metadata.hostStrain || editForm.host || '').trim()
        editForm.host = resolvedHost
        editForm.metadata = {
          ...editForm.metadata,
          hostStrain: resolvedHost,
          titerUnit: 'PFU/mL',
        }
      } else if (value === 'Virus') {
        editForm.metadata = {
          ...editForm.metadata,
          titerUnit: 'TCID50/mL',
        }
      }
    }
    openDropdown.value = null
  }

  function handleClickOutside(): void {
    openDropdown.value = null
  }

  async function loadAssociatedGenes(): Promise<void> {
    const targetId = props.record.id
    try {
      const seqs = await sequenceStore.loadSequencesBySample(targetId)
      if (props.record.id !== targetId) return
      associatedSequences.value = seqs
    } catch (err) {
      if (props.record.id !== targetId) return
      logger.warn('加载关联基因序列失败:', err)
    }
  }

  async function loadRecordDetail(): Promise<StrainRecordDetail | null> {
    const targetId = props.record.id
    try {
      const detail = await strain.fetchRecordDetail(targetId)
      if (props.record.id !== targetId) return null
      if (detail) {
        detailRecord.value = detail
      }
      return detail
    } catch (err) {
      if (props.record.id !== targetId) return null
      logger.warn('加载样本完整详情失败:', err)
      return null
    }
  }

  async function loadAssays(): Promise<void> {
    const targetId = props.record.id
    assaysLoading.value = true
    try {
      const list = await strain.loadHostAssays({ phage_sample_id: targetId })
      if (props.record.id !== targetId) return
      hostAssays.value = list
    } catch (err) {
      if (props.record.id !== targetId) return
      logger.warn('加载宿主裂解谱失败:', err)
    } finally {
      if (props.record.id === targetId) {
        assaysLoading.value = false
      }
    }
  }

  async function handleSaveAssay(): Promise<void> {
    const hostName = newAssay.host_name.trim()
    if (!hostName) {
      appStore.showNotification('请填写宿主菌株名称', 'warning')
      return
    }
    const toNum = (v: string): number | null => {
      if (!v.trim()) return null
      const parsed = Number(v)
      return Number.isFinite(parsed) ? parsed : null
    }

    const resolvedScore = spotGradeToScore(newAssay.spot_grade) ?? 0
    const saved = await strain.saveHostAssay({
      phage_sample_id: props.record.id,
      host_name: hostName,
      host_species: newAssay.host_species.trim() || null,
      assay_type: newAssay.assay_type,
      spot_grade: newAssay.spot_grade,
      lysis_score: resolvedScore,
      eop: toNum(newAssay.eop),
      plaque_diameter_mm: toNum(newAssay.plaque_diameter_mm),
      halo_diameter_mm: toNum(newAssay.halo_diameter_mm),
      notes: newAssay.notes.trim() || null,
    })

    if (saved) {
      appStore.showNotification('宿主裂解谱记录已保存', 'success')
      newAssay.host_name = ''
      newAssay.host_species = ''
      newAssay.spot_grade = '++'
      newAssay.lysis_score = 3
      newAssay.eop = ''
      newAssay.plaque_diameter_mm = ''
      newAssay.halo_diameter_mm = ''
      newAssay.notes = ''
      await Promise.all([loadAssays(), loadLysisLinks(), strain.loadLysisLinkSummary()])
    } else {
      appStore.showNotification('保存宿主裂解谱失败，请检查输入或后端状态', 'error')
    }
  }

  async function handleDeleteAssay(assayId: string): Promise<void> {
    const ok = await confirmDialog.confirm({
      title: '删除宿主测定记录',
      message: '确定要移除该条宿主裂解谱测定记录吗？',
      confirmText: '确认删除',
      danger: true,
    })
    if (!ok) return
    const deleted = await strain.deleteHostAssay(assayId)
    if (deleted) {
      appStore.showNotification('宿主测定记录已删除', 'success')
      await Promise.all([loadAssays(), loadLysisLinks(), strain.loadLysisLinkSummary()])
    } else {
      appStore.showNotification('删除宿主测定记录失败', 'error')
    }
  }

  async function loadLysisLinks(): Promise<void> {
    lysisLinksLoading.value = true
    try {
      const bundle = await strain.loadLysisLinks(props.record.id)
      if (bundle) lysisLinks.value = bundle
    } catch (err) {
      logger.warn('加载裂解关联失败:', err)
    } finally {
      lysisLinksLoading.value = false
    }
  }

  function openLysisLinkDialog(): void {
    strain.openLysisLinkDialog({
      recordId: props.record.id,
      recordName: props.record.sampleCode || props.record.name,
      recordType: props.record.sampleType,
    })
  }

  async function handleDeleteLysisLink(assayId: string, partnerName: string): Promise<void> {
    const ok = await confirmDialog.confirm({
      title: '解除裂解关联',
      message: `确定解除与「${partnerName}」的裂解关联吗？解除后双方详情与列表将同步更新。`,
      confirmText: '确认解除',
      danger: true,
    })
    if (!ok) return
    const deleted = await strain.deleteLysisLink(assayId)
    if (deleted) {
      appStore.showNotification('裂解关联已解除', 'success')
      await Promise.all([loadAssays(), loadLysisLinks(), strain.loadLysisLinkSummary()])
    } else {
      appStore.showNotification('解除裂解关联失败', 'error')
    }
  }

  async function loadBatches(): Promise<void> {
    batchesLoading.value = true
    try {
      sampleBatches.value = await strain.loadSampleBatches(props.record.id)
    } catch (err) {
      logger.warn('加载传代批次失败:', err)
    } finally {
      batchesLoading.value = false
    }
  }

  async function handleSaveBatch(): Promise<void> {
    const batchCode = newBatch.batch_code.trim()
    if (!batchCode) {
      appStore.showNotification('请填写批次编号 (Batch Code)', 'warning')
      return
    }
    const toNum = (v: string): number | null => {
      if (!v.trim()) return null
      const parsed = Number(v)
      return Number.isFinite(parsed) ? parsed : null
    }

    const saved = await strain.saveSampleBatch({
      sample_id: props.record.id,
      batch_code: batchCode,
      passage_number: Number(newBatch.passage_number) || 0,
      initial_titer: toNum(newBatch.initial_titer),
      current_titer: toNum(newBatch.current_titer),
      titer_unit: newBatch.titer_unit.trim() || defaultTiterUnitForType(props.record.sampleType),
      storage_temp: newBatch.storage_temp.trim() || null,
      notes: newBatch.notes.trim() || null,
    })

    if (saved) {
      appStore.showNotification('传代批次记录已保存', 'success')
      newBatch.batch_code = ''
      newBatch.initial_titer = ''
      newBatch.current_titer = ''
      newBatch.notes = ''
      await loadBatches()
    } else {
      appStore.showNotification('保存传代批次失败，请检查输入或后端状态', 'error')
    }
  }

  async function handleDeleteBatch(batchId: string): Promise<void> {
    const ok = await confirmDialog.confirm({
      title: '删除批次记录',
      message: '确定要删除该条传代批次与效价记录吗？',
      confirmText: '确认删除',
      danger: true,
    })
    if (!ok) return
    const deleted = await strain.deleteSampleBatch(batchId)
    if (deleted) {
      appStore.showNotification('批次记录已删除', 'success')
      await loadBatches()
    } else {
      appStore.showNotification('删除批次记录失败', 'error')
    }
  }

  async function loadLinks(): Promise<void> {
    linksLoading.value = true
    try {
      analysisLinks.value = await strain.loadAnalysisLinks({ sample_id: props.record.id })
    } catch (err) {
      logger.warn('加载分析联动记录失败:', err)
    } finally {
      linksLoading.value = false
    }
  }

  async function loadLinkableTasks(): Promise<void> {
    const bridge = getBridge()
    if (typeof bridge.listLinkableAnalysisTasks !== 'function') return
    linkableTasksLoading.value = true
    try {
      const res = await bridge.listLinkableAnalysisTasks({
        sample_id: props.record.id,
        limit: 200,
      })
      linkableTasks.value = Array.isArray(res?.items) ? res.items : []
    } catch (err) {
      logger.debug('加载可绑定生信分析任务失败:', err)
    } finally {
      linkableTasksLoading.value = false
    }
  }

  async function handleBindExistingTask(): Promise<void> {
    if (!selectedLinkTaskKey.value || bindingExistingTask.value) return
    const [mod, tid] = selectedLinkTaskKey.value.split('::')
    if (!mod || !tid) return
    const matched = linkableTasks.value.find((t) => t.module === mod && t.task_id === tid)
    bindingExistingTask.value = true
    try {
      const saved = await strain.saveAnalysisLink({
        sample_id: props.record.id,
        module: mod,
        task_id: tid,
        task_name: matched?.task_name || tid,
        status: 'completed',
        summary: matched?.summary || {},
      })
      if (saved) {
        selectedLinkTaskKey.value = ''
        appStore.showNotification(`已关联${formatAnalysisModuleLabel(mod)}任务`, 'success')
        await Promise.all([loadLinks(), loadLinkableTasks()])
      } else {
        appStore.showNotification('关联分析任务失败，请重试', 'error')
      }
    } catch (err) {
      logger.error('手动关联分析任务失败:', err)
      appStore.showNotification('关联分析任务失败，请重试', 'error')
    } finally {
      bindingExistingTask.value = false
    }
  }

  function openPredictHostRangeFromLink(link: SampleAnalysisLink): void {
    workflowBus.dispatchTo('matching_predict', {
      kind: 'sample_ids',
      label: link.task_name || props.record.sampleCode || props.record.name,
      sourceModule: link.module,
      sourceTaskId: link.task_id,
      sampleId: props.record.id,
      sampleIds: [props.record.id],
      metadata: {
        taskModule: link.module,
        taskId: link.task_id,
        taskName: link.task_name || link.task_id,
      },
    })
    emit('close')
  }

  async function handleDeleteLink(linkId: string): Promise<void> {
    const ok = await confirmDialog.confirm({
      title: '解除分析关联',
      message: '确定要移除该条生信分析任务关联吗？',
      confirmText: '确认移除',
      danger: true,
    })
    if (!ok) return
    const deleted = await strain.deleteAnalysisLink(linkId)
    if (deleted) {
      appStore.showNotification('分析关联已移除', 'success')
      await Promise.all([loadLinks(), loadLinkableTasks()])
    } else {
      appStore.showNotification('移除分析关联失败', 'error')
    }
  }

  function formatFastaPayload(rawSeq: string): string {
    const trimmed = rawSeq.trim()
    if (!trimmed) return ''
    if (trimmed.startsWith('>')) return trimmed
    const header = props.record.accession || props.record.sampleCode || props.record.name || props.record.id
    return `>${header} ${props.record.species || ''}`.trim() + `\n${trimmed}`
  }

  async function handleDispatchAnalysis(target: SampleAnalysisTarget): Promise<void> {
    if (dispatchingTarget.value) return
    dispatchingTarget.value = target
    try {
      let seq = resolvedSequenceText.value
      if (!seq) {
        const fetched = await loadRecordDetail()
        seq = fetched?.sequence || fetched?.sequences?.[0]?.sequence || ''
      }

      const fastaText = formatFastaPayload(seq)
      workflowBus.dispatchTo(target, {
        kind: 'fasta',
        label: props.record.name || props.record.accession || props.record.id,
        sourceModule: 'strain',
        sampleId: props.record.id,
        sampleIds: [props.record.id],
        sequenceText: fastaText || undefined,
        metadata: {
          accession: props.record.accession,
          sampleCode: props.record.sampleCode,
          species: props.record.species,
          sampleType: props.record.sampleType,
        },
      })

      appStore.showNotification(
        fastaText ? `已携带样本序列发送至分析模块` : `已携带样本编号发送至分析模块（暂无序列文本）`,
        'success'
      )
      emit('close')
    } catch (err) {
      logger.error('发起分析流转失败:', err)
      appStore.showNotification('发起分析失败，请重试', 'error')
    } finally {
      dispatchingTarget.value = null
    }
  }

  function openAnalysisLinkResult(link: SampleAnalysisLink): void {
    const target: WorkflowTargetModule = ANALYSIS_MODULE_MAP[link.module] || 'annotation'
    workflowBus.dispatchTo(target, {
      kind: 'fasta',
      label: link.task_name || props.record.name || link.task_id,
      sourceModule: 'strain',
      sourceTaskId: link.task_id,
      sampleId: props.record.id,
      sampleIds: [props.record.id],
      filePath: link.result_path || undefined,
      sequenceText: formatFastaPayload(resolvedSequenceText.value) || undefined,
      metadata: {
        linkId: link.id,
        module: link.module,
        status: link.status,
        summary: link.summary,
      },
    })
    emit('close')
  }

  function formatLinkSummary(link: SampleAnalysisLink): string {
    if (!link.summary && !link.summary_json) return '-'
    if (typeof link.summary === 'string') return link.summary
    if (link.summary && typeof link.summary === 'object') {
      return Object.entries(link.summary)
        .slice(0, 4)
        .map(([k, v]) => `${k}: ${String(v)}`)
        .join(' | ')
    }
    return link.summary_json || '-'
  }

  async function handleAddGene(): Promise<void> {
    if (!newGene.sequence) return
    const success = await sequenceStore.saveSequence({
      sampleId: props.record.id,
      sampleCode: props.record.sampleCode || props.record.accession || '',
      seqType: newGene.seqType,
      title: newGene.title || `${newGene.seqType} Sequencing`,
      sequence: newGene.sequence,
      seqLen: newGene.sequence.replace(/[\s\r\n]/g, '').length,
      metadata: {},
    })
    if (success) {
      appStore.showNotification('已成功保存至基因数据库并建立关联', 'success')
      showAddGeneForm.value = false
      newGene.title = ''
      newGene.sequence = ''
      await loadAssociatedGenes()
    }
  }

  async function handleDeleteGene(id: string): Promise<void> {
    const ok = await confirmDialog.confirm({
      title: '移除关联序列',
      message: '确定要从基因数据库中移除此序列吗？',
      confirmText: '确认移除',
      danger: true,
    })
    if (ok) {
      const success = await sequenceStore.deleteSequence(id)
      if (success) await loadAssociatedGenes()
    }
  }

  async function copySeq(text: string): Promise<void> {
    const ok = await copyTextToClipboard(text)
    appStore.showNotification(ok ? '序列已复制到剪贴板' : '复制失败，请检查剪贴板权限', ok ? 'success' : 'error')
  }

  async function loadAllDetailAssets(): Promise<void> {
    await Promise.all([
      loadAssociatedGenes(),
      loadRecordDetail(),
      loadAssays(),
      loadLysisLinks(),
      loadBatches(),
      loadLinks(),
    ])
  }

  watch(activeTab, (tab) => {
    if (tab === 'links' && linkableTasks.value.length === 0) {
      void loadLinkableTasks()
    }
  })

  watch(
    () => props.record.id,
    () => {
      activeTab.value = 'overview'
      detailRecord.value = null
      selectedLinkTaskKey.value = ''
      linkableTasks.value = []
      newBatch.titer_unit = defaultTiterUnitForType(props.record.sampleType)
      void loadAllDetailAssets()
    }
  )

  // 全局裂解关联弹窗关闭后回刷详情页，保证登记/编辑/解除结果即时可见
  watch(
    () => strain.lysisLinkOpen,
    (open, previous) => {
      if (previous && !open) {
        void loadLysisLinks()
        void strain.loadLysisLinkSummary()
      }
    }
  )

  onMounted(() => {
    document.addEventListener('click', handleClickOutside)
    void loadAllDetailAssets()
  })

  onUnmounted(() => {
    document.removeEventListener('click', handleClickOutside)
  })

  return {
    activeTab,
    isEditing,
    openDropdown,
    associatedSequences,
    detailRecord,
    effectiveRecord,
    resolvedSequenceText,
    dispatchingTarget,
    hostAssays,
    assaysLoading,
    lysisLinks,
    lysisLinksLoading,
    newAssay,
    sampleBatches,
    batchesLoading,
    newBatch,
    analysisLinks,
    linksLoading,
    linkableTaskOptions,
    linkableTasksLoading,
    selectedLinkTaskKey,
    bindingExistingTask,
    showAddGeneForm,
    newGene,
    editForm,
    expectedMetadataKeys,
    hasMetadata,
    positionPath,
    formatMetadataValue,
    toggleEditMode,
    handleSave,
    handleDelete,
    formatDate,
    formatDateTime,
    getSequenceTypeLabel,
    getSampleTypeLabel,
    toggleDropdown,
    getMetadataLabel,
    isFullWidthMetadata,
    selectOption,
    handleAddGene,
    handleDeleteGene,
    copySeq,
    loadAssays,
    handleSaveAssay,
    handleDeleteAssay,
    loadLysisLinks,
    openLysisLinkDialog,
    handleDeleteLysisLink,
    loadBatches,
    handleSaveBatch,
    handleDeleteBatch,
    loadLinks,
    loadLinkableTasks,
    handleBindExistingTask,
    handleDeleteLink,
    handleDispatchAnalysis,
    openAnalysisLinkResult,
    openPredictHostRangeFromLink,
    formatLinkSummary,
    formatAnalysisModuleLabel,
  }
}
