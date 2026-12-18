/**
 * usePhageDiscoverySetup - 前噬菌体扫描配置面板状态与逻辑
 * 上传/粘贴/历史导入统一交由 UnifiedBioInput，此处聚焦模型能力、路径配置与组装历史解析。
 */
import { computed, onActivated, onMounted, reactive, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { apiGet, getBridge } from '../../../../../bridge/electron-bridge'
import type { SampleOption } from '../../../../../components/common/SearchableSampleSelect.vue'
import { useWorkflowBusStore, type ArtifactRef } from '../../../../../stores/workflowBus'
import { createLogger } from '../../../../../utils/logger'
import { notifyUser } from '../../../../../utils/notify'
import type {
  PhageBatchSubmitPayload,
  PhageCapabilities,
  PhageContigInspectItem,
  PhageDirectoryFileItem,
  PhageScanForm,
} from '../types'
import { formatPhageModelBadge } from '../utils'

const logger = createLogger('PhageDiscoverySetup')

export interface AssemblyHistorySummary {
  task_id?: string
  id?: string
  name?: string
  status?: string
  sample_type?: string
  created_at?: unknown
  contigs_path?: string
  fasta_path?: string
  assembly_fasta?: string
  output_fasta?: string
}

export interface PhageDiscoverySetupProps {
  capabilities: PhageCapabilities | null
  isCapabilitiesLoading: boolean
  isInspecting: boolean
  isSubmitting: boolean
  isQueueBusy: boolean
  inspectedContigs: PhageContigInspectItem[]
  inspectTotalBp: number
}

export interface PhageDiscoverySetupEmits {
  (e: 'submit', form: PhageScanForm & { sample_id?: string }): void
  (e: 'submit-batch', payload: PhageBatchSubmitPayload): void
  (e: 'inspect', payload: { fasta_path?: string; fasta_content?: string }): void
  (e: 'save-config', payload: { default_model_dir?: string; blast_db?: string }): void
  (e: 'refresh-capabilities'): void
}

export function usePhageDiscoverySetup(
  props: PhageDiscoverySetupProps,
  emit: PhageDiscoverySetupEmits
) {
  const bridge = getBridge()

  const inputMode = ref<'upload' | 'paste' | 'assembly' | 'directory'>('upload')
  const isUploading = ref<boolean>(false)

  // 批量目录导入状态
  const directoryPath = ref<string>('')
  const directoryRecursive = ref<boolean>(true)
  const isScanningDirectory = ref<boolean>(false)
  const directoryTruncated = ref<boolean>(false)
  const directoryScanError = ref<string>('')
  const directoryFiles = ref<PhageDirectoryFileItem[]>([])
  const selectedDirectoryPaths = ref<string[]>([])
  const batchTaskNamePrefix = ref<string>('')

  const assemblyHistory = ref<AssemblyHistorySummary[]>([])
  const isAssemblyLoading = ref<boolean>(false)
  const selectedAssemblyTask = ref<string>('')

  const showAdvanced = ref<boolean>(false)
  const showPathConfig = ref<boolean>(false)
  const configModelDir = ref<string>('')
  const configBlastDb = ref<string>('')
  const handoffSampleId = ref<string>('')

  function getWorkflowBusSafe() {
    return getActivePinia() ? useWorkflowBusStore() : null
  }

  const form = reactive<PhageScanForm>({
    task_name: 'PhageDiscovery_Stage1_2',
    model_id: '',
    fasta_path: '',
    fasta_content: '',
    selected_contigs: [],
    custom_model_dir: '',
    device: 'auto',
    workers: 0,
    apply_protein_gate: false,
    blast_db: '',
    enable_checkv: false,
    seed_threshold: 0.95,
    extend_threshold: 0.30,
    sub_threshold: 0.45,
    merge_gap_bp: 3000,
    min_region_bp: 3000,
  })

  const availableModels = computed(() => props.capabilities?.models || [])

  watch(
    availableModels,
    (list) => {
      if (!list.length) {
        form.model_id = ''
        return
      }
      if (!form.model_id || !list.some((m) => m.model_id === form.model_id)) {
        form.model_id = list[0]?.model_id || ''
      }
    },
    { immediate: true }
  )

  const activeV42Model = computed(() => {
    const list = availableModels.value
    if (!list.length) return null
    return list.find((m) => m.model_id === form.model_id) || list[0] || null
  })

  const activeModelBadge = computed(() => {
    const m = activeV42Model.value
    if (!m) return 'Unified V4'
    return formatPhageModelBadge({
      modelId: m.model_id,
      modelVersion: m.version,
      modelLabel: m.label,
      featureProfile: m.feature_profile,
      hasUnifiedJudge: m.has_unified_judge,
    })
  })

  const computeEnv = computed(() => props.capabilities?.compute)
  const gateStatus = computed(() => props.capabilities?.protein_gate)

  const overallGcPercent = computed(() => {
    if (!props.inspectedContigs.length || props.inspectTotalBp <= 0) return 0
    let weighted = 0
    for (const c of props.inspectedContigs) {
      weighted += Number(c.gc_percent || 0) * Number(c.length || 0)
    }
    return Number((weighted / props.inspectTotalBp).toFixed(2))
  })

  const selectorContigs = computed(() =>
    props.inspectedContigs.map((c) => ({
      id: c.id,
      description: c.description || '',
      length_bp: c.length,
      gc_content: c.gc_percent,
      selected: true,
    }))
  )

  const assemblyHistoryOptions = computed<SampleOption[]>(() =>
    assemblyHistory.value.map((t) => {
      const tid = getAssemblyTaskId(t)
      return {
        id: tid,
        name: t.name || tid,
        type: t.sample_type || 'ASSEMBLY',
        createdAt: formatAssemblyTime(t.created_at) || undefined,
        raw: t,
      }
    })
  )

  watch(
    activeV42Model,
    (model) => {
      if (!model?.decoder_defaults) return
      if (model.has_unified_judge && form.task_name === 'PhageDiscovery_Stage1_2') {
        form.task_name = 'PhageDiscovery_Unified'
      } else if (!model.has_unified_judge && form.task_name === 'PhageDiscovery_Unified') {
        form.task_name = 'PhageDiscovery_Stage1_2'
      }
      form.seed_threshold = model.decoder_defaults.seed_threshold
      form.extend_threshold = model.decoder_defaults.extend_threshold
      form.sub_threshold = model.decoder_defaults.sub_threshold
      form.merge_gap_bp = model.decoder_defaults.merge_gap_bp
      form.min_region_bp = model.decoder_defaults.min_region_bp
    },
    { immediate: true }
  )

  watch(
    computeEnv,
    (env) => {
      if (env && form.workers === 0) {
        form.workers = env.safe_workers || 2
      }
    },
    { immediate: true }
  )

  watch(
    () => props.inspectedContigs,
    (list) => {
      form.selected_contigs = list.map((c) => c.id)
    }
  )

  function getAssemblyTaskId(t: AssemblyHistorySummary): string {
    return String(t?.task_id || t?.id || '')
  }

  function formatAssemblyTime(val: unknown): string {
    if (typeof val === 'number' && Number.isFinite(val)) {
      const ms = val < 1e12 ? val * 1000 : val
      const d = new Date(ms)
      if (!Number.isNaN(d.getTime())) {
        const pad = (n: number) => String(n).padStart(2, '0')
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
      }
    }
    if (typeof val === 'string') {
      const trimmed = val.trim()
      if (/^\d+(\.\d+)?$/.test(trimmed)) {
        return formatAssemblyTime(Number(trimmed))
      }
      return trimmed.slice(0, 16)
    }
    return ''
  }

  async function loadAssemblyHistory(): Promise<void> {
    isAssemblyLoading.value = true
    try {
      const res = await bridge.get_assembly_history()
      const resObj = res as
        | AssemblyHistorySummary[]
        | { data?: AssemblyHistorySummary[]; history?: AssemblyHistorySummary[]; tasks?: AssemblyHistorySummary[] }
      const list = Array.isArray(resObj) ? resObj : resObj?.data || resObj?.history || resObj?.tasks || []
      assemblyHistory.value = list.filter((t) => t.status === 'completed' || t.contigs_path || t.fasta_path)
    } catch (err) {
      logger.error('读取拼接历史失败:', err)
    } finally {
      isAssemblyLoading.value = false
    }
  }

  function switchMode(mode: 'upload' | 'paste' | 'assembly' | 'directory'): void {
    inputMode.value = mode
    if (mode === 'assembly' && assemblyHistory.value.length === 0) {
      void loadAssemblyHistory()
    }
  }

  async function scanDirectory(explicitPath?: string): Promise<void> {
    const targetDir = (explicitPath ?? directoryPath.value).trim()
    if (!targetDir) {
      directoryFiles.value = []
      selectedDirectoryPaths.value = []
      directoryTruncated.value = false
      directoryScanError.value = ''
      return
    }
    isScanningDirectory.value = true
    directoryScanError.value = ''
    try {
      const res = await bridge.scan_phage_discovery_directory({
        directory_path: targetDir,
        recursive: directoryRecursive.value,
      })
      directoryPath.value = res.directory_path || targetDir
      directoryFiles.value = Array.isArray(res.files) ? res.files : []
      directoryTruncated.value = Boolean(res.truncated)
      selectedDirectoryPaths.value = directoryFiles.value.map((f) => f.path)
    } catch (err) {
      logger.warn('扫描目录失败:', err)
      directoryFiles.value = []
      selectedDirectoryPaths.value = []
      directoryTruncated.value = false
      directoryScanError.value = err instanceof Error ? err.message : String(err)
    } finally {
      isScanningDirectory.value = false
    }
  }

  async function browseBatchDirectory(): Promise<void> {
    const picked = await bridge.request_directory_select('选择待扫描的基因组目录（支持递归子目录）')
    if (picked) {
      directoryPath.value = picked
      await scanDirectory(picked)
    }
  }

  async function onAssemblyTaskSelected(tid: string): Promise<void> {
    selectedAssemblyTask.value = tid
    if (!tid) {
      form.fasta_path = ''
      return
    }
    const t = assemblyHistory.value.find((item) => getAssemblyTaskId(item) === tid)
    if (!t) return

    let candidatePath = t.contigs_path || t.fasta_path || t.assembly_fasta || t.output_fasta || ''
    if (!candidatePath) {
      try {
        const res = await apiGet<{
          fasta_path?: string
          contigs_path?: string
          data?: { fasta_path?: string; contigs_path?: string }
        }>(`/api/assembly/result/${encodeURIComponent(tid)}`)
        candidatePath =
          res?.fasta_path || res?.contigs_path || res?.data?.fasta_path || res?.data?.contigs_path || ''
      } catch (err) {
        logger.debug('读取组装产物接口失败:', err)
      }
    }

    if (!candidatePath) {
      notifyUser('未能定位该组装任务的 FASTA 产物路径，请确认组装产物是否存在', 'warning')
      form.fasta_path = ''
      return
    }

    form.fasta_path = candidatePath
    form.fasta_content = ''
    const asmSampleId = (t as AssemblyHistorySummary & { sample_id?: string }).sample_id
    if (asmSampleId) {
      handoffSampleId.value = asmSampleId
    }
    if (
      !form.task_name ||
      form.task_name === 'PhageDiscovery_Unified' ||
      form.task_name === 'PhageDiscovery_Stage1_2' ||
      form.task_name === 'PhageDiscovery_V42'
    ) {
      form.task_name = `${t.name || tid}_PhageScan`
    }
    emit('inspect', { fasta_path: candidatePath })
  }

  function applyWorkflowArtifact(artifact: ArtifactRef): void {
    const sid = artifact.sampleId || artifact.sampleIds?.[0] || ''
    if (sid) {
      handoffSampleId.value = sid
    }

    const rawName =
      (typeof artifact.metadata?.taskName === 'string' && artifact.metadata.taskName) ||
      artifact.label ||
      ''
    const cleanStem = rawName ? rawName.replace(/\.(fasta|fa|fna|fsa|gbk|gb|gz)+$/i, '') : ''
    if (cleanStem) {
      form.task_name = cleanStem.endsWith('_PhageScan') ? cleanStem : `${cleanStem}_PhageScan`
    }

    const resolvedPath = artifact.fastaPath || artifact.filePath || ''
    if (resolvedPath.trim()) {
      inputMode.value = 'upload'
      form.fasta_path = resolvedPath.trim()
      form.fasta_content = ''
      emit('inspect', { fasta_path: form.fasta_path })
      return
    }

    if (artifact.sequenceText && artifact.sequenceText.trim()) {
      inputMode.value = 'paste'
      form.fasta_path = ''
      form.fasta_content = artifact.sequenceText
      emit('inspect', { fasta_content: form.fasta_content })
    }
  }

  function consumeWorkflowPayload(): void {
    const bus = getWorkflowBusSafe()
    if (!bus) return
    const artifact = bus.consume('phage_discovery')
    if (artifact) {
      applyWorkflowArtifact(artifact)
    }
  }

  watch(
    () => getWorkflowBusSafe()?.pendingByTarget.phage_discovery,
    (pending) => {
      if (pending) {
        consumeWorkflowPayload()
      }
    },
    { immediate: true }
  )

  onActivated(() => {
    consumeWorkflowPayload()
  })

  function onFileResolved(payload: { path: string; fileName: string; stem: string }): void {
    if (payload.stem) {
      form.task_name = `${payload.stem}_PhageScan`
    }
  }

  function loadDemoSequence(): void {
    inputMode.value = 'paste'
    form.fasta_path = ''
    const blockHost = 'ATGCGTACGTAGCTAGCTGATCGATCGTAGCTAGCTAGCATGCATCGATCGATCGATCGA'
    const blockPhage = 'ATGGCTAAAGAATTCGGATCCATGCGACTAGTCAGTGCATATGACTAGCTGACTGACTGAC'
    form.fasta_content = `>Demo_Bacterial_Chromosome_With_Candidate_Region\n${blockHost.repeat(40)}${blockPhage.repeat(90)}${blockHost.repeat(40)}\n`
    form.task_name = activeV42Model.value?.has_unified_judge ? 'Demo_Genome_Unified' : 'Demo_Genome_Stage1_2'
    emit('inspect', { fasta_content: form.fasta_content })
  }

  async function browseCustomModelDir(): Promise<void> {
    const picked = await bridge.request_directory_select('选择前噬菌体发现模型目录')
    if (picked) configModelDir.value = picked
  }

  async function browseBlastDbFile(): Promise<void> {
    if (window.electronAPI) {
      const paths = await bridge.request_file_load(['phr', 'pin', 'psq', 'pdb', 'pal'], false)
      if (paths && paths.length > 0 && paths[0]) {
        configBlastDb.value = paths[0].replace(/\.(phr|pin|psq|pdb|pal|pog|pos|pot|ptf|pto)$/i, '')
      }
    }
  }

  function applySavedPaths(): void {
    emit('save-config', {
      default_model_dir: configModelDir.value.trim() || undefined,
      blast_db: configBlastDb.value.trim() || undefined,
    })
    showPathConfig.value = false
  }

  function resetThresholds(): void {
    const def = activeV42Model.value?.decoder_defaults
    form.seed_threshold = def?.seed_threshold ?? 0.95
    form.extend_threshold = def?.extend_threshold ?? 0.30
    form.sub_threshold = def?.sub_threshold ?? 0.45
    form.merge_gap_bp = def?.merge_gap_bp ?? 3000
    form.min_region_bp = def?.min_region_bp ?? 3000
  }

  function formatParamsCount(n?: number): string {
    if (!n) return '--'
    return n >= 1000 ? `${(n / 1000).toFixed(1)}K` : String(n)
  }

  function onSubmit(): void {
    if (!activeV42Model.value && !form.custom_model_dir.trim()) {
      notifyUser('未检测到本地前噬菌体识别模型权重，请先配置模型目录', 'error')
      showPathConfig.value = true
      return
    }
    if (inputMode.value === 'directory') {
      const selectedSet = new Set(selectedDirectoryPaths.value)
      const chosenFiles = directoryFiles.value
        .filter((f) => selectedSet.has(f.path))
        .map((f) => ({
          fasta_path: f.path,
          task_name: f.suggested_task_name,
        }))
      if (chosenFiles.length === 0) {
        notifyUser('请先扫描目录并至少勾选 1 个待扫描文件', 'warning')
        return
      }
      emit('submit-batch', {
        files: chosenFiles,
        task_name_prefix: batchTaskNamePrefix.value.trim() || undefined,
        form: { ...form },
      })
      return
    }
    if (!form.fasta_path && !form.fasta_content.trim()) {
      notifyUser('请先选择或粘贴待扫描的基因组序列', 'warning')
      return
    }
    emit('submit', {
      ...form,
      ...(handoffSampleId.value ? { sample_id: handoffSampleId.value } : {}),
    })
    handoffSampleId.value = ''
  }

  onMounted(() => {
    if (inputMode.value === 'assembly') {
      void loadAssemblyHistory()
    }
  })

  return {
    inputMode,
    isUploading,
    directoryPath,
    directoryRecursive,
    isScanningDirectory,
    directoryTruncated,
    directoryScanError,
    directoryFiles,
    selectedDirectoryPaths,
    batchTaskNamePrefix,
    assemblyHistory,
    assemblyHistoryOptions,
    isAssemblyLoading,
    selectedAssemblyTask,
    showAdvanced,
    showPathConfig,
    configModelDir,
    configBlastDb,
    form,
    availableModels,
    activeV42Model,
    activeModelBadge,
    computeEnv,
    gateStatus,
    overallGcPercent,
    selectorContigs,
    switchMode,
    scanDirectory,
    browseBatchDirectory,
    onAssemblyTaskSelected,
    onFileResolved,
    loadDemoSequence,
    browseCustomModelDir,
    browseBlastDbFile,
    applySavedPaths,
    resetThresholds,
    formatParamsCount,
    onSubmit,
  }
}
