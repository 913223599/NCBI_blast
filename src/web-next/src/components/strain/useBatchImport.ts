/**
 * 批量样本导入逻辑组合式函数
 * 负责 Excel/CSV/JSON 文件解析、标准编号映射、生物安全分区预分配及入库事务。
 */
import { ref, computed, onMounted, onUnmounted } from 'vue'
import ExcelJS from 'exceljs'
import { createLogger } from '../../utils/logger'
import { useStrainStore } from '../../stores/strain'
import { useAppStore } from '../../stores/app'
import { normalizeSampleType, pickDefaultLabelTemplateId } from '../../stores/strain/sampleTypeUtils'
import type { SampleCategory, StrainRecord } from '../../stores/strain/types'
import { strainRecordsToLabelRecords } from '../../views/Strain/modules/labelPrint/engine/recordMapper'
import { AllocationCoordinator } from '../../modules/BioSpatial-Coordinator'
import type { AllocationResult } from '../../modules/BioSpatial-Coordinator/strategies/SpeciesZoningStrategy'
import { ImportTemplateManager } from '../../modules/BioSpatial-Coordinator/core/ImportTemplateManager'

const _log = createLogger('BatchImport')

export type RawImportRow = Record<string, string>
export type ImportDraftRecord = Omit<StrainRecord, 'id' | 'addedAt'>

const SAMPLE_TYPE_TO_CODE_CATEGORY: Record<string, string> = {
  '细菌': 'B',
  Bacteria: 'B',
  '病毒': 'V',
  Virus: 'V',
  '噬菌体': 'P',
  Phage: 'P',
  '真菌': 'F',
  Fungi: 'F',
  Archaea: 'A',
  '质粒/载体': 'L',
  Plasmid: 'L',
  Vector: 'L',
  '细胞': 'C',
  CellLine: 'C',
  CompetentCell: 'C',
  '核酸': 'D',
  GenomicDNA: 'D',
  RNA: 'R',
  '蛋白/抗体': 'T',
  Protein: 'T',
}

const STANDARD_SOURCE_OPTIONS = [
  '自采 (-)',
  '原始菌株 (T)',
  '标准菌株 (B)',
  '疾控外部分离 (G)',
  '购买 (P)',
]

function parseSampleCodeSegments(sampleCode: string): { codeGenus: string; codeSerial: number } {
  const match = /^([A-Z]{4}|ZJ)(\d{3,6})$/i.exec(sampleCode.trim())
  if (!match) {
    return { codeGenus: '', codeSerial: 0 }
  }
  return {
    codeGenus: (match[1] || '').toUpperCase(),
    codeSerial: parseInt(match[2] || '0', 10) || 0,
  }
}

const SPECIAL_METADATA_FIELDS: Record<string, string> = {
  resistance: 'resistance',
  concentration: 'concentration',
  culturecondition: 'cultureCondition',
  growthtemp: 'growthTemp',
  backbone: 'backbone',
  insertname: 'insertName',
  hoststrain: 'hostStrain',
  marker: 'marker',
  isexpression: 'isExpression',
  titer: 'titer',
  potency: 'potency',
  serotype: 'serotype',
  inactivationmethod: 'inactivationMethod',
  celltype: 'cellType',
  medium: 'medium',
  authentication: 'authentication',
  lifestyle: 'lifestyle',
  morphology: 'morphology',
  latentperiod: 'latentPeriod',
  burstsize: 'burstSize',
  hostrange: 'hostRange',
  containertype: 'containerType',
  phageoriginalcode: 'phageOriginalCode',
  initialhostcode: 'initialHostCode',
  optimalhostcode: 'optimalHostCode',
  maxtiter: 'maxTiter',
  storagetiter: 'storageTiter',
  stocktiter: 'storageTiter',
  入库效价: 'storageTiter',
  登记效价: 'storageTiter',
  最高扩增效价: 'maxTiter',
  最高效价: 'maxTiter',
  optimalmedium: 'optimalMedium',
  hasdepolymerasehalo: 'hasDepolymeraseHalo',
  isbaseformula: 'isBaseFormula',
}

const LEGACY_LIFESTYLE_MAP: Record<string, string> = {
  virulent: 'Lytic',
  lytic: 'Lytic',
  temperate: 'Temperate',
  uncertain: 'Uncertain',
  unknown: 'Unknown',
}

const LEGACY_MORPHOLOGY_MAP: Record<string, string> = {
  myoviridae: 'Myovirus',
  siphoviridae: 'Siphovirus',
  podoviridae: 'Podovirus',
  myovirus: 'Myovirus',
  siphovirus: 'Siphovirus',
  podovirus: 'Podovirus',
  filamentous: 'Filamentous',
  icosahedral: 'Icosahedral',
  pleomorphic: 'Pleomorphic',
  other: 'Other',
}

function normalizeImportHeader(header: string): string {
  return header.trim().toLowerCase().replace(/[\s_]+/g, '')
}

export function detectSampleTypeFromHeaders(rawHeaders: string[]): string | null {
  const headers = new Set(rawHeaders.map(normalizeImportHeader).filter(Boolean))
  if (headers.has('backbone') || headers.has('vector')) return 'Plasmid'
  if (
    headers.has('hoststrain') ||
    headers.has('lifestyle') ||
    headers.has('burstsize') ||
    headers.has('latentperiod') ||
    headers.has('phageoriginalcode') ||
    headers.has('optimalhostcode') ||
    headers.has('maxtiter') ||
    headers.has('storagetiter')
  ) {
    return 'Phage'
  }
  if (
    headers.has('titer') ||
    headers.has('potency') ||
    headers.has('serotype') ||
    headers.has('inactivationmethod')
  ) {
    return 'Virus'
  }
  if (headers.has('resistance') && headers.has('culturecondition')) return 'Bacteria'
  if (headers.has('celltype')) return 'CellLine'
  return null
}

function normalizeSequenceType(raw: string): 'DNA' | 'RNA' | 'Protein' {
  const upper = raw.trim().toUpperCase()
  if (upper === 'RNA') return 'RNA'
  if (upper === 'PROTEIN') return 'Protein'
  return 'DNA'
}

export function normalizeImportRowToDraftFields(recordData: RawImportRow): {
  sampleType: SampleCategory
  sequenceType: 'DNA' | 'RNA' | 'Protein'
  codePassage: number
  host: string
  metadata: Record<string, string>
  normalizedData: Record<string, string>
} {
  const normalizedData: Record<string, string> = {}
  for (const [key, val] of Object.entries(recordData)) {
    normalizedData[normalizeImportHeader(key)] = String(val ?? '')
  }

  const rawType = normalizedData.sampletype || 'Other'
  const sampleType = normalizeSampleType(rawType)
  const codePassage = Math.max(
    0,
    parseInt(normalizedData.codepassage || normalizedData.passagenumber || '0', 10) || 0
  )

  const metadata: Record<string, string> = {
    biosafetyLevel: normalizedData.biosafetylevel || '',
    passageNumber: normalizedData.passagenumber || String(codePassage || ''),
    batchNumber: normalizedData.batchnumber || '',
    storageDate: normalizedData.storagedate || '',
    storageMedium: normalizedData.storagemedium || '',
    description: normalizedData.description || '',
  }

  Object.entries(SPECIAL_METADATA_FIELDS).forEach(([rawKey, camelKey]) => {
    const fieldVal = normalizedData[rawKey]
    if (fieldVal && fieldVal !== '-') {
      metadata[camelKey] = fieldVal
    }
  })

  if (metadata.lifestyle) {
    metadata.lifestyle = LEGACY_LIFESTYLE_MAP[metadata.lifestyle.trim().toLowerCase()] || metadata.lifestyle
  }
  if (metadata.morphology) {
    metadata.morphology = LEGACY_MORPHOLOGY_MAP[metadata.morphology.trim().toLowerCase()] || metadata.morphology
  }

  let host = normalizedData.host || ''
  if (sampleType === 'Phage') {
    const resolvedHost = (metadata.optimalHostCode || metadata.hostStrain || host || metadata.initialHostCode || '').trim()
    host = resolvedHost
    if (resolvedHost) {
      metadata.hostStrain = resolvedHost
    }
    if (!metadata.storageTiter && (metadata.titer || metadata.potency)) {
      metadata.storageTiter = metadata.titer || metadata.potency || ''
    }
    metadata.titerUnit = metadata.titerUnit || 'PFU/mL'
  }

  const seqTypeRaw = normalizedData.sequencetype || normalizedData.seqtype || 'DNA'
  const sequenceType = normalizeSequenceType(seqTypeRaw)

  return {
    sampleType,
    sequenceType,
    codePassage,
    host,
    metadata,
    normalizedData,
  }
}

const STANDARD_SOURCE_FLAG_RULES: Array<{ pattern: RegExp; flag: string }> = [
  { pattern: /原始菌株|原保菌管|特殊来源|^T$/i, flag: 'T' },
  { pattern: /标准菌株|标准株|^B$/i, flag: 'B' },
  { pattern: /疾控|外部分离|外部赠送|赠送|^G$/i, flag: 'G' },
  { pattern: /购买|采购|产品分离|^P$/i, flag: 'P' },
  { pattern: /自采|常规|^-$/i, flag: '-' },
]

export function resolveStandardSourceMapping(rawSource: string): { sourceFlag: string } {
  const trimmed = String(rawSource || '').trim()
  if (!trimmed) {
    return { sourceFlag: '-' }
  }
  for (const rule of STANDARD_SOURCE_FLAG_RULES) {
    if (rule.pattern.test(trimmed)) {
      return { sourceFlag: rule.flag }
    }
  }
  return { sourceFlag: '-' }
}

const MAX_QUANTITY_PER_ROW = 50
const MAX_TOTAL_EXPANSION = 5000

async function parseXLSXFile(file: File): Promise<RawImportRow[]> {
  const workbook = new ExcelJS.Workbook()
  const arrayBuffer = await file.arrayBuffer()
  await workbook.xlsx.load(arrayBuffer)

  const worksheet = workbook.getWorksheet(1)
  if (!worksheet) return []

  const records: RawImportRow[] = []
  const headers: string[] = []

  const firstRow = worksheet.getRow(1)
  firstRow.eachCell((cell, colNumber) => {
    headers[colNumber] = cell.text.trim().toLowerCase()
  })
  const detectedType = detectSampleTypeFromHeaders(headers.filter(Boolean))

  worksheet.eachRow((row, rowNumber) => {
    if (rowNumber === 1) return

    const record: RawImportRow = {}
    row.eachCell((cell, colNumber) => {
      const header = headers[colNumber]
      if (header) {
        record[header] = cell.text.trim()
      }
    })

    if (Object.keys(record).length > 0) {
      if (detectedType && !record.sampletype) {
        record.sampletype = detectedType
      }
      records.push(record)
    }
  })

  return records
}

export function parseCSVContent(text: string): { records: RawImportRow[]; detectedType: string | null } {
  const lines = text.trim().split('\n')
  if (lines.length < 2) return { records: [], detectedType: null }

  const headers = lines[0]?.split(',').map((h) => h.trim().toLowerCase()) || []
  const records: RawImportRow[] = []
  const detectedType = detectSampleTypeFromHeaders(headers)

  for (let i = 1; i < lines.length; i++) {
    const values = lines[i]?.split(',').map((v) => v.trim()) || []
    if (values.length === 0 || (values.length === 1 && values[0] === '')) continue
    const record: RawImportRow = {}

    headers.forEach((header, index) => {
      if (header) record[header] = values[index] || ''
    })

    if (detectedType && !record.sampletype) record.sampletype = detectedType
    records.push(record)
  }

  return { records, detectedType }
}

export function useBatchImport(emit: {
  (e: 'close'): void
  (e: 'imported', count: number): void
}) {
  const fileInputRef = ref<HTMLInputElement | null>(null)
  const strain = useStrainStore()
  const appStore = useAppStore()

  const openDropdown = ref<string | null>(null)
  const targetFreezerId = ref<string>('')
  const importMode = ref<'auto' | 'manual' | 'logical'>(strain.freezers.length > 0 ? 'auto' : 'logical')
  const printAfterImport = ref(false)
  const selectedFiles = ref<File[]>([])
  const parsedRecords = ref<RawImportRow[]>([])
  const importing = ref(false)

  // 手动位置选择
  const selectedShelfId = ref('')
  const selectedCabinetId = ref('')
  const selectedDrawerId = ref('')
  const selectedBoxId = ref('')

  // 智能配位相关状态
  const showReceipt = ref(false)
  const allocationResults = ref<AllocationResult[]>([])
  const finalRecordsToImport = ref<ImportDraftRecord[]>([])

  const targetFreezer = computed(
    () => strain.freezers.find((f) => f.id === targetFreezerId.value) || null
  )

  const selectedShelf = computed(() => {
    if (!targetFreezer.value) return null
    return targetFreezer.value.shelves.find((s) => s.id === selectedShelfId.value) || null
  })

  const selectedCabinet = computed(() => {
    if (!selectedShelf.value) return null
    return selectedShelf.value.cabinets.find((c) => c.id === selectedCabinetId.value) || null
  })

  const selectedDrawer = computed(() => {
    if (!selectedCabinet.value) return null
    return selectedCabinet.value.drawers.find((d) => d.id === selectedDrawerId.value) || null
  })

  const canImport = computed(() => {
    if (parsedRecords.value.length === 0) return false
    if (importMode.value === 'logical') return true
    if (!targetFreezerId.value) return false
    if (importMode.value === 'manual') {
      return Boolean(
        selectedShelfId.value &&
          selectedCabinetId.value &&
          selectedDrawerId.value &&
          selectedBoxId.value
      )
    }
    return true
  })

  function getFreezerLabel(): string {
    if (!targetFreezerId.value) return '选择冰箱'
    return targetFreezer.value?.name || '选择冰箱'
  }

  function toggleDropdown(name: string) {
    openDropdown.value = openDropdown.value === name ? null : name
  }

  function selectFreezer(id: string) {
    targetFreezerId.value = id
    openDropdown.value = null
    selectedShelfId.value = ''
    selectedCabinetId.value = ''
    selectedDrawerId.value = ''
    selectedBoxId.value = ''
  }

  function handleFileUpload(event: Event) {
    const input = event.target as HTMLInputElement
    if (input.files && input.files.length > 0) {
      const newFiles = Array.from(input.files)
      selectedFiles.value = [...selectedFiles.value, ...newFiles]
      void parseFiles(newFiles)
      input.value = ''
    }
  }

  function removeFile(index: number) {
    selectedFiles.value.splice(index, 1)
    parsedRecords.value = []
    if (selectedFiles.value.length > 0) {
      void parseFiles(selectedFiles.value)
    }
  }

  async function parseFiles(files: File[]) {
    for (const file of files) {
      await parseFile(file)
    }
  }

  async function parseFile(file: File) {
    try {
      let records: RawImportRow[] = []
      if (file.name.endsWith('.xlsx')) {
        records = await parseXLSXFile(file)
      } else if (file.name.endsWith('.json')) {
        const text = await file.text()
        const raw = JSON.parse(text) as unknown
        records = Array.isArray(raw) ? (raw as RawImportRow[]) : []
      } else {
        const text = await file.text()
        const { records: csvRecords, detectedType } = parseCSVContent(text)
        records = csvRecords
        if (detectedType) {
          appStore.showNotification(`文件 [${file.name}] 检测到类型: ${detectedType}`, 'info')
        }
      }
      parsedRecords.value = [...parsedRecords.value, ...records]
      appStore.showNotification(`成功解析 [${file.name}] ${records.length} 条记录`, 'success')
    } catch (error) {
      appStore.showNotification(`文件 [${file.name}] 解析失败`, 'error')
      _log.error(`文件 [${file.name}] 解析失败`, error)
    }
  }

  function buildProcessedBatch(): ImportDraftRecord[] {
    const processedBatch: ImportDraftRecord[] = []

    for (const recordData of parsedRecords.value) {
      const {
        sampleType,
        sequenceType,
        codePassage,
        host,
        metadata,
        normalizedData,
      } = normalizeImportRowToDraftFields(recordData)

      const qtyRaw =
        normalizedData.quantity ||
        normalizedData.count ||
        normalizedData['备份数量'] ||
        normalizedData['数量'] ||
        '1'
      const quantity = Math.min(MAX_QUANTITY_PER_ROW, Math.max(1, parseInt(qtyRaw, 10) || 1))

      if (processedBatch.length + quantity > MAX_TOTAL_EXPANSION) {
        appStore.showNotification(
          `安全限制：总膨胀量已达 ${MAX_TOTAL_EXPANSION} 条上限，后续记录将被跳过。请分批导入。`,
          'warning'
        )
        break
      }

      const rawType = normalizedData.sampletype || 'Other'
      const species = normalizedData.species || 'Unknown'
      const { sourceFlag } = resolveStandardSourceMapping(normalizedData.source || '')
      if (!metadata.sourceFlag) {
        metadata.sourceFlag = sourceFlag
      }

      const sampleCode = (normalizedData.samplecode || normalizedData.id || '').trim()
      const accession = (normalizedData.accession || '').trim()
      const { codeGenus, codeSerial } = parseSampleCodeSegments(sampleCode)
      const codeCategory =
        SAMPLE_TYPE_TO_CODE_CATEGORY[rawType] ||
        SAMPLE_TYPE_TO_CODE_CATEGORY[sampleType] ||
        ''

      for (let i = 0; i < quantity; i++) {
        processedBatch.push({
          name: normalizedData.name || 'Unknown',
          accession,
          sampleCode,
          species,
          strain: normalizedData.strain || metadata.phageOriginalCode || '',
          sampleType,
          sequenceType,
          sequence: normalizedData.sequence || '',
          source: normalizedData.source || '',
          host,
          country: normalizedData.country || '',
          collectionDate: normalizedData.collectiondate || metadata.storageDate || '',
          metadata: { ...metadata },
          freezerId: importMode.value === 'logical' ? '' : targetFreezerId.value,
          codeSource: sourceFlag,
          codeCategory,
          codeGenus,
          codeSpecies: '',
          codePassage,
          codeSerial,
        })
      }
    }

    return processedBatch
  }

  async function handleImport() {
    if (!canImport.value || importing.value) return
    importing.value = true

    try {
      const processedBatch = buildProcessedBatch()

      if (importMode.value === 'logical') {
        const logicalRecords = processedBatch.map((recordData) => ({
          ...recordData,
          freezerId: '',
          shelfId: '',
          cabinetId: '',
          drawerId: '',
          boxId: '',
          position: '',
        }))
        const savedOk = await strain.addLogicalRecords(logicalRecords)
        if (savedOk) {
          appStore.showNotification(`已逻辑入库 ${logicalRecords.length} 条样本`, 'success')
          if (printAfterImport.value) {
            const labelRecords = strainRecordsToLabelRecords(logicalRecords as StrainRecord[], true)
            strain.openLabelPrintModal({
              title: `批量导入 (${logicalRecords.length} 条)`,
              rawStrainRecords: logicalRecords as StrainRecord[],
              records: labelRecords,
              suggestedTemplateId: pickDefaultLabelTemplateId(labelRecords),
              expandTubes: true,
            })
          }
          emit('imported', logicalRecords.length)
          emit('close')
        } else {
          appStore.showNotification('逻辑入库保存失败，请检查后端连接', 'error')
        }
        return
      }

      if (importMode.value === 'auto') {
        const currentFreezers = strain.freezers.filter((f) => f.id === targetFreezerId.value)
        const results = AllocationCoordinator.processBatchAssignment(processedBatch, {
          freezers: currentFreezers,
          records: strain.records,
        })

        allocationResults.value = results

        if (results.length === 0) {
          appStore.showNotification(
            '未能在冰箱中找到符合“生物安全隔离”规则的空位（同属只能同种，大类禁止混装）',
            'error'
          )
          return
        }

        if (results.length < processedBatch.length) {
          appStore.showNotification(
            `受制于生物安全隔离规则，仅自动分配了 ${results.length}/${processedBatch.length} 条记录`,
            'warning'
          )
        }

        finalRecordsToImport.value = results.map((res) => ({
          ...(res.record as ImportDraftRecord),
          boxId: res.allocatedBoxId,
          position: res.positionLabel,
          shelfId: '',
          cabinetId: '',
          drawerId: '',
        }))

        showReceipt.value = true
      } else {
        const recordsToImport: ImportDraftRecord[] = processedBatch.map((recordData) => ({
          ...recordData,
          shelfId: selectedShelfId.value,
          cabinetId: selectedCabinetId.value,
          drawerId: selectedDrawerId.value,
          boxId: selectedBoxId.value,
          position: '',
        }))
        await saveToStore(recordsToImport)
      }
    } catch (error) {
      appStore.showNotification('配位计算失败: ' + String(error), 'error')
      _log.error('配位计算失败', error)
    } finally {
      importing.value = false
    }
  }

  function handleConfirmPlacement() {
    void saveToStore(finalRecordsToImport.value)
  }

  async function downloadTemplate(type: string = 'General') {
    const { blob, fileName } = await ImportTemplateManager.generateXLSX(type, STANDARD_SOURCE_OPTIONS)

    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.setAttribute('href', url)
    link.setAttribute('download', fileName)
    link.style.visibility = 'hidden'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  }

  async function saveToStore(records: ImportDraftRecord[]) {
    if (records.length === 0) return

    importing.value = true
    try {
      _log.debug(`[Import] 开始链式入库事务... 总计 ${records.length} 条`)
      const success = await strain.addRecords(records)

      if (success) {
        _log.debug('[Import] 样本保存成功，同步刷新拓扑映射...')
        strain.refreshFreezerOccupancy(true)

        appStore.showNotification(`已导入 ${records.length} 条样本并更新盒位`, 'success')
        if (printAfterImport.value) {
          const labelRecords = strainRecordsToLabelRecords(records as StrainRecord[], true)
          strain.openLabelPrintModal({
            title: `批量导入 (${records.length} 条)`,
            rawStrainRecords: records as StrainRecord[],
            records: labelRecords,
            suggestedTemplateId: pickDefaultLabelTemplateId(labelRecords),
            expandTubes: true,
          })
        }
        emit('imported', records.length)
        emit('close')
      } else {
        appStore.showNotification('部分样本保存失败，请检查数据库连接', 'error')
      }
    } catch (error) {
      _log.error('[Import Transaction Error]', error)
      appStore.showNotification('事务提交过程中发生异常', 'error')
    } finally {
      importing.value = false
    }
  }

  function handleClickOutside() {
    openDropdown.value = null
  }

  onMounted(() => {
    document.addEventListener('click', handleClickOutside)
  })

  onUnmounted(() => {
    document.removeEventListener('click', handleClickOutside)
  })

  return {
    fileInputRef,
    strain,
    openDropdown,
    targetFreezerId,
    importMode,
    printAfterImport,
    selectedFiles,
    parsedRecords,
    importing,
    selectedShelfId,
    selectedCabinetId,
    selectedDrawerId,
    selectedBoxId,
    showReceipt,
    allocationResults,
    targetFreezer,
    selectedShelf,
    selectedCabinet,
    selectedDrawer,
    canImport,
    getFreezerLabel,
    toggleDropdown,
    selectFreezer,
    handleFileUpload,
    removeFile,
    handleImport,
    handleConfirmPlacement,
    downloadTemplate,
  }
}
