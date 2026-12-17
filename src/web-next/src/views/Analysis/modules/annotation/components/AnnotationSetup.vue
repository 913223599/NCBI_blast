<script setup lang="ts">
/**
 * AnnotationSetup - 功能注释输入与参数配置面板
 * 输入源选择与多 Contig 预检筛选统一复用 UnifiedBioInput。
 */
import { computed, nextTick, onActivated, onMounted, reactive, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { getBridge } from '../../../../../bridge'
import { apiGet } from '../../../../../bridge/electron-bridge'
import UnifiedBioInput from '../../../../../components/bio/UnifiedBioInput.vue'
import SearchableSampleSelect from '../../../../../components/common/SearchableSampleSelect.vue'
import type { SampleOption } from '../../../../../components/common/SearchableSampleSelect.vue'
import { useAppStore } from '../../../../../stores/app'
import { useStrainStore } from '../../../../../stores/strain'
import { useWorkflowBusStore, type ArtifactRef } from '../../../../../stores/workflowBus'
import { resolveRecordOriginalCode } from '../../../../../utils/analysisLinkLabels'
import { createLogger } from '../../../../../utils/logger'
import type { AnnotationRunParams, ContigMetaItem, FastaInspectResult } from '../types'
import {
  type AssemblyHistoryItem,
  SAMPLE_FASTA,
  buildAnnotationTaskName,
  extractCompletedAssemblyHistory,
  formatHistoryTime,
  getAssemblyTaskId,
  resolveAssemblyFastaFallbackPath,
  validateAnnotationSubmit,
} from './annotationSetupHelpers'

const logger = createLogger('AnnotationSetup')
const appStore = useAppStore()

export interface AnnotationBusHandoffPayload {
  fastaPath?: string
  fastaContent?: string
  taskName?: string
  sampleType?: 'PHAGE' | 'BACTERIA' | 'VIRUS' | 'GENERAL'
  sampleId?: string
  nonce: number
}

const props = defineProps<{
  isRunning: boolean
  isBusy?: boolean
  initialFasta?: string
  initialName?: string
  initialSampleType?: 'PHAGE' | 'BACTERIA' | 'VIRUS' | 'GENERAL'
  busHandoff?: AnnotationBusHandoffPayload | null
}>()

const emit = defineEmits<{
  (e: 'run', params: AnnotationRunParams & { sample_id?: string }): void
}>()

const bioInputRef = ref<InstanceType<typeof UnifiedBioInput> | null>(null)
const inputMode = ref<'upload' | 'paste' | 'assembly'>('upload')

const form = reactive<AnnotationRunParams>({
  task_name: 'Annotation_' + new Date().toISOString().slice(0, 10).replace(/-/g, ''),
  sample_type: 'BACTERIA',
  engine: 'auto',
  fasta_path: '',
  fasta_content: '',
  prefix: 'ANNO',
  genetic_code: 11,
  min_contig_len: 200,
  threads: undefined,
  enable_waterfall: true,
  enable_homology: true,
  enable_phold: true,
  enable_safety_audit: true,
  enable_checkv: true,
  enable_defense_scan: true,
  auto_select_genetic_code: false,
  enable_dnaapler: false,
})

const isUploading = ref<boolean>(false)
const inspectedContigs = ref<ContigMetaItem[]>([])
const inspectTotalLength = ref<number>(0)
const inspectGc = ref<number>(0)
const isInspecting = ref<boolean>(false)
const selectedContigIds = ref<string[]>([])

const assemblyHistory = ref<AssemblyHistoryItem[]>([])
const selectedAssemblyTask = ref<string>('')
const selectedSampleId = ref<string>('')
const isAssemblyLoading = ref<boolean>(false)
const showAdvanced = ref<boolean>(false)

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null
}

function getStrainStoreSafe() {
  return getActivePinia() ? useStrainStore() : null
}

const biobankSampleOptions = computed<SampleOption[]>(() => {
  const store = getStrainStoreSafe()
  if (!store) return []
  return [...(store.records || [])]
    .filter((r) => r.sampleType === 'Phage' || r.sampleType === 'Bacteria')
    .sort((a, b) => (a.sampleCode || a.name).localeCompare(b.sampleCode || b.name))
    .map((rec) => {
      const orig = resolveRecordOriginalCode(rec)
      return {
        id: rec.id,
        name: `${rec.sampleCode || rec.name}${orig ? ` (${orig})` : ''}`,
        type: rec.sampleType === 'Phage' ? 'PHAGE' : 'BACTERIA',
        subtitle: rec.species || undefined,
      }
    })
})

function resolveSampleType(raw: unknown): AnnotationRunParams['sample_type'] | undefined {
  const upper = typeof raw === 'string' ? raw.trim().toUpperCase() : ''
  if (upper === 'PHAGE' || upper === 'BACTERIA' || upper === 'VIRUS' || upper === 'GENERAL') {
    return upper
  }
  return undefined
}

function applyHandoffPayload(payload: {
  fastaPath?: string
  fastaContent?: string
  taskName?: string
  sampleType?: AnnotationRunParams['sample_type']
  sampleId?: string
}): void {
  if (payload.sampleId !== undefined) {
    selectedSampleId.value = payload.sampleId
  }
  if (payload.taskName && payload.taskName.trim()) {
    form.task_name = payload.taskName.trim()
  }
  if (payload.sampleType) {
    form.sample_type = payload.sampleType
  }
  if (payload.fastaPath && payload.fastaPath.trim()) {
    inputMode.value = 'upload'
    form.fasta_path = payload.fastaPath.trim()
    form.fasta_content = ''
    void nextTick(() => void inspectCurrentFasta({ fasta_path: form.fasta_path }))
  } else if (payload.fastaContent && payload.fastaContent.trim()) {
    inputMode.value = 'paste'
    form.fasta_path = ''
    form.fasta_content = payload.fastaContent
    void nextTick(() => void inspectCurrentFasta({ fasta_content: payload.fastaContent }))
  }
}

function applyWorkflowArtifact(artifact: ArtifactRef): void {
  const rawName =
    (typeof artifact.metadata?.taskName === 'string' && artifact.metadata.taskName) ||
    artifact.label ||
    ''
  const cleanName = rawName ? rawName.replace(/\.(fasta|fa|fna|fsa|gbk|gb|gz)+$/i, '') : ''
  applyHandoffPayload({
    fastaPath: artifact.fastaPath || artifact.filePath || '',
    fastaContent: artifact.sequenceText || '',
    taskName: cleanName ? (cleanName.endsWith('_Anno') ? cleanName : `${cleanName}_Anno`) : undefined,
    sampleType:
      resolveSampleType(artifact.metadata?.sampleType) ||
      (artifact.sourceModule === 'phage_discovery' ? 'PHAGE' : undefined),
    sampleId: artifact.sampleId || artifact.sampleIds?.[0] || '',
  })
}

function consumeWorkflowAnnotation(): void {
  const bus = getWorkflowBusSafe()
  if (!bus) return
  const artifact = bus.consume('annotation')
  if (artifact) {
    applyWorkflowArtifact(artifact)
  }
}

const assemblyHistoryOptions = computed<SampleOption[]>(() =>
  assemblyHistory.value.map((t) => {
    const tid = getAssemblyTaskId(t)
    return {
      id: tid,
      name: t.name || tid,
      type: t.sample_type || 'ASSEMBLY',
      createdAt: formatHistoryTime(t.created_at) || undefined,
      raw: t,
    }
  })
)

watch(
  () => [props.initialFasta, props.initialName, props.initialSampleType] as const,
  ([fasta, name, sampleType]) => {
    if (!fasta || !fasta.trim()) return
    inputMode.value = 'paste'
    form.fasta_path = ''
    form.fasta_content = fasta
    if (name && name.trim()) form.task_name = name.trim()
    if (sampleType) form.sample_type = sampleType
    void nextTick(() => void inspectCurrentFasta())
  },
  { immediate: true }
)

watch(
  () => props.busHandoff,
  (handoff) => {
    if (!handoff) return
    applyHandoffPayload(handoff)
  },
  { immediate: true }
)

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.annotation,
  (pending) => {
    if (pending) {
      consumeWorkflowAnnotation()
    }
  },
  { immediate: true }
)

onActivated(() => {
  consumeWorkflowAnnotation()
})

function loadSampleData(): void {
  inputMode.value = 'paste'
  form.fasta_path = ''
  form.fasta_content = SAMPLE_FASTA
  form.task_name = 'Sample_Plasmid_Annotation'
  void inspectCurrentFasta()
}

async function inspectCurrentFasta(overridePayload?: {
  fasta_path?: string
  fasta_content?: string
}): Promise<void> {
  const targetPath =
    overridePayload?.fasta_path !== undefined
      ? overridePayload.fasta_path
      : (inputMode.value === 'upload' || inputMode.value === 'assembly') && form.fasta_path
        ? form.fasta_path
        : undefined
  const targetContent =
    overridePayload?.fasta_content !== undefined
      ? overridePayload.fasta_content
      : inputMode.value === 'paste' && form.fasta_content?.trim()
        ? form.fasta_content
        : undefined

  if (!targetPath && !targetContent) {
    inspectedContigs.value = []
    selectedContigIds.value = []
    return
  }

  isInspecting.value = true
  try {
    const bridge = getBridge()
    const res = (await bridge.inspect_annotation_fasta({
      fasta_path: targetPath,
      fasta_content: targetContent,
    })) as unknown as FastaInspectResult
    if (res && res.success && res.contigs) {
      inspectedContigs.value = res.contigs
      inspectTotalLength.value = res.total_length
      inspectGc.value = res.gc_content
      selectedContigIds.value = res.contigs.map((c) => c.id)
    } else {
      inspectedContigs.value = []
      selectedContigIds.value = []
    }
  } catch (e) {
    logger.warn('预检查 FASTA 异常:', e)
    inspectedContigs.value = []
    selectedContigIds.value = []
  } finally {
    isInspecting.value = false
  }
}

function onFileResolved(payload: { path: string; fileName: string; stem: string }): void {
  if (!form.task_name || form.task_name.startsWith('Annotation_')) {
    form.task_name = `${payload.stem || payload.fileName}_Anno`
  }
}

async function fetchAssemblyHistory(): Promise<void> {
  isAssemblyLoading.value = true
  try {
    const bridge = getBridge()
    let res: unknown = null
    if (typeof bridge.fetchAssemblyHistory === 'function') {
      res = await bridge.fetchAssemblyHistory()
    } else if (typeof bridge.get_assembly_history === 'function') {
      res = await bridge.get_assembly_history()
    }
    const completed = extractCompletedAssemblyHistory(res)
    if (completed.length > 0 || Array.isArray(res)) {
      assemblyHistory.value = completed
    }
  } catch (e) {
    logger.warn('获取组装历史失败:', e)
  } finally {
    isAssemblyLoading.value = false
  }
}

async function onAssemblyTaskSelected(tid: string): Promise<void> {
  selectedAssemblyTask.value = tid
  if (!tid) {
    form.fasta_path = ''
    inspectedContigs.value = []
    selectedContigIds.value = []
    return
  }
  const task = assemblyHistory.value.find((t) => getAssemblyTaskId(t) === tid)
  if (!task) return

  let resolvedPath = resolveAssemblyFastaFallbackPath(task, tid)
  if (!resolvedPath) {
    try {
      const res = await apiGet<{
        fasta_path?: string
        contigs_path?: string
        data?: { fasta_path?: string; contigs_path?: string }
      }>(`/api/assembly/result/${encodeURIComponent(tid)}`)
      resolvedPath =
        res?.fasta_path || res?.contigs_path || res?.data?.fasta_path || res?.data?.contigs_path || ''
    } catch (err) {
      logger.debug('读取组装产物结果接口异常:', err)
    }
  }
  if (!resolvedPath) {
    appStore.showNotification('未能获取到该组装任务的 FASTA 产物路径，请确认产物文件存在', 'warning')
    form.fasta_path = ''
    return
  }
  form.fasta_path = resolvedPath
  form.task_name = `${task.name || tid}_Anno`
  form.sample_type = task.sample_type || 'BACTERIA'
  const taskSampleId = (task as AssemblyHistoryItem & { sample_id?: string }).sample_id
  if (taskSampleId) {
    selectedSampleId.value = taskSampleId
  }
  void inspectCurrentFasta({ fasta_path: resolvedPath })
}

const isSubmitting = ref<boolean>(false)

async function onSubmit(): Promise<void> {
  if (isSubmitting.value || isUploading.value || isInspecting.value) return

  const validationError = validateAnnotationSubmit(
    inputMode.value,
    form,
    inspectedContigs.value.length,
    selectedContigIds.value.length
  )
  if (validationError) {
    appStore.showNotification(validationError, 'warning')
    return
  }

  isSubmitting.value = true
  try {
    emit('run', {
      ...form,
      ...(selectedSampleId.value ? { sample_id: selectedSampleId.value } : {}),
      selected_contigs: inspectedContigs.value.length > 1 ? selectedContigIds.value : undefined,
    })
    resetFormAfterSubmit()
  } finally {
    setTimeout(() => {
      isSubmitting.value = false
    }, 500)
  }
}

function resetFormAfterSubmit(): void {
  bioInputRef.value?.clearUploadedFile()
  form.fasta_path = ''
  form.fasta_content = ''
  selectedAssemblyTask.value = ''
  selectedSampleId.value = ''
  inspectedContigs.value = []
  selectedContigIds.value = []
  form.task_name = buildAnnotationTaskName()
}

onMounted(() => {
  void fetchAssemblyHistory()
  const strainStore = getStrainStoreSafe()
  if (strainStore && !strainStore.isInitialized && typeof strainStore.initFromDatabase === 'function') {
    void strainStore.initFromDatabase(true)
  }
})
</script>

<template>
  <div class="annotation-setup-card">
    <div class="setup-header">
      <div class="title-with-icon">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#3b82f6" stroke-width="2.2">
          <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
          <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
          <line x1="9" y1="7" x2="15" y2="7" />
          <line x1="9" y1="11" x2="13" y2="11" />
        </svg>
        <h2>基因组功能注释配置</h2>
      </div>
      <button class="sample-btn" type="button" @click="loadSampleData">
        载入质粒示例
      </button>
    </div>

    <div class="source-content">
      <UnifiedBioInput
        ref="bioInputRef"
        v-model:mode="inputMode"
        v-model:fasta-path="form.fasta_path"
        v-model:fasta-content="form.fasta_content"
        v-model:selected-contigs="selectedContigIds"
        :selected-task-id="selectedAssemblyTask"
        accept=".fasta,.fa,.fna,.fsa,.seq,.txt"
        electron-file-type="fasta"
        upload-label="本地文件上传"
        paste-label="粘贴 FASTA 序列"
        assembly-label="从组装历史选择"
        upload-tip="拖拽 FASTA 序列文件至此处，或点击选择文件"
        upload-sub-tip="支持 .fasta / .fa / .fna / .fsa 格式（基因组 Contigs 或 Scaffolds）"
        paste-tip="请粘贴包含 > 头部或纯核酸的 FASTA 内容"
        paste-placeholder=">Sequence_1&#10;ATGAAACGCATTAGCACCACCATTACCACCACCATCACCATT..."
        :paste-min-length="1"
        :history-options="assemblyHistoryOptions"
        :is-history-loading="isAssemblyLoading"
        history-loading-text="正在拉取组装历史..."
        history-empty-text="暂未发现已完成的组装拼接任务，请使用文件上传或直接粘贴。"
        history-label="选择组装任务产物:"
        history-placeholder="-- 请选择组装任务 --"
        history-path-label="产物路径:"
        :is-inspecting="isInspecting"
        inspect-loading-text="正在解析序列 Contig 列表与长度分布..."
        :inspected-contigs="inspectedContigs"
        :inspect-total-length="inspectTotalLength"
        :inspect-gc="inspectGc"
        @inspect="inspectCurrentFasta"
        @file-resolved="onFileResolved"
        @history-selected="onAssemblyTaskSelected"
        @uploading-change="(v) => (isUploading = v)"
      />
    </div>

    <!-- 3. 参数配置表单 -->
    <div class="params-grid">
      <div class="form-group">
        <label>任务名称</label>
        <input type="text" v-model="form.task_name" placeholder="请输入任务标识" class="text-input" />
      </div>

      <div class="form-group">
        <label>样本生物类型</label>
        <select v-model="form.sample_type" class="custom-select">
          <option value="PHAGE">噬菌体 (Bacteriophage - 优先 PHROGs & 3D结构)</option>
          <option value="BACTERIA">细菌 (Bacteria / Archaea - 优先 Prokka全特征)</option>
          <option value="VIRUS">病毒 / 质粒 (Viruses & Plasmids)</option>
          <option value="GENERAL">通用原核生物 (General)</option>
        </select>
      </div>

      <div class="form-group">
        <label>注释引擎模式</label>
        <select v-model="form.engine" class="custom-select">
          <option value="auto">自动级联引擎 (推荐: 主干预测 + 同源比对 + 结构补全)</option>
          <option value="pharokka">Pharokka (噬菌体专用)</option>
          <option value="prokka">Prokka (微生物通用)</option>
          <option value="prodigal">Prodigal (快速 CDS 识别)</option>
          <option value="phold">Phold (3D 结构同源注释)</option>
          <option value="builtin">内置 Python 引擎 (无外部依赖)</option>
        </select>
      </div>

      <div class="form-group">
        <label>位点前缀 (Locus Prefix)</label>
        <input type="text" v-model="form.prefix" placeholder="如 ANNO / BUCT551" class="text-input" />
      </div>

      <div v-if="biobankSampleOptions.length > 0" class="form-group form-group-wide">
        <label>关联菌毒种库样本（可选，完成后自动挂接档案与尾丝/防御特征）</label>
        <SearchableSampleSelect
          v-model="selectedSampleId"
          :options="biobankSampleOptions"
          :show-import-option="false"
          placeholder="可选：绑定库内标准编号或原始编号..."
          search-placeholder="搜索编号 / 原编号 / 物种..."
          count-unit="株样本"
        />
      </div>
    </div>

    <!-- 4. 高级参数抽屉 -->
    <div class="advanced-section">
      <button type="button" class="toggle-advanced-btn" @click="showAdvanced = !showAdvanced">
        <svg
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          :style="{ transform: showAdvanced ? 'rotate(90deg)' : 'none', transition: 'transform 0.2s' }"
        >
          <polyline points="9 18 15 12 9 6" />
        </svg>
        高级参数 (密码子表 / 最小长度 / 流程开关)
      </button>

      <div v-show="showAdvanced" class="advanced-body">
        <div class="params-grid">
          <div class="form-group">
            <label>遗传密码子表 (Genetic Code)</label>
            <select v-model.number="form.genetic_code" class="custom-select">
              <option :value="11">Code 11: 细菌、古菌、质粒与多数噬菌体标准</option>
              <option :value="1">Code 1: 标准通用密码子 (Standard)</option>
              <option :value="4">Code 4: 支原体/螺旋体密码子</option>
              <option :value="15">Code 15: Blepharisma / 重编码噬菌体 (TAG-&gt;Gln)</option>
            </select>
          </div>

          <div class="form-group">
            <label>最小 Contig 过滤阈值 (bp)</label>
            <input type="number" v-model.number="form.min_contig_len" min="30" step="50" class="text-input" />
          </div>
        </div>

        <div class="waterfall-options-box">
          <div class="opt-box-title">多工具联合注释</div>
          <div class="opt-checkbox-grid">
            <label class="checkbox-label" title="按顺序流经各引擎，自动补全未知蛋白 (hypothetical protein)">
              <input type="checkbox" v-model="form.enable_waterfall" />
              <span>启用多引擎级联互补 (推荐: 逐层补全未知蛋白)</span>
            </label>
            <label class="checkbox-label" title="使用 PhageScope 参考蛋白库进行多核 BLASTP 比对">
              <input type="checkbox" v-model="form.enable_homology" />
              <span>PhageScope 参考蛋白库同源比对 (105万条)</span>
            </label>
            <label class="checkbox-label" title="基于 ESMFold 与 Foldseek 识别远缘结构同源蛋白">
              <input type="checkbox" v-model="form.enable_phold" />
              <span>Phold 三维结构注释增强 (Foldseek)</span>
            </label>
            <label class="checkbox-label" title="筛查耐药基因、毒力因子与 Anti-CRISPR 抗防御基因">
              <input type="checkbox" v-model="form.enable_safety_audit" />
              <span>CARD 耐药 / VFDB 毒力 / Anti-CRISPR 安全筛查</span>
            </label>
            <label class="checkbox-label" title="自动评估遗传密码表 11 / 4 / 15 编码完整性">
              <input type="checkbox" v-model="form.auto_select_genetic_code" />
              <span>自动评估 11 / 4 / 15 遗传密码表（仅噬菌体/病毒）</span>
            </label>
            <label class="checkbox-label" title="启用 Pharokka --dnaapler 对闭环噬菌体基因组重排起始位点">
              <input type="checkbox" v-model="form.enable_dnaapler" />
              <span>启用 Pharokka 环状起始重排 (--dnaapler)</span>
            </label>
            <label class="checkbox-label" title="调用 CheckV 评估基因组完整度与宿主基因污染率">
              <input type="checkbox" v-model="form.enable_checkv" />
              <span>CheckV 基因组完整度与宿主污染评估</span>
            </label>
            <label class="checkbox-label" title="扫描 DefenseFinder 与 dbAPIS 抗防御/原核免疫 HMM 库">
              <input type="checkbox" v-model="form.enable_defense_scan" />
              <span>DefenseFinder / dbAPIS 抗防御与宿主免疫扫描</span>
            </label>
          </div>
        </div>
      </div>
    </div>

    <!-- 5. 操作触发按钮 -->
    <div class="setup-actions">
      <button
        type="button"
        class="submit-btn"
        :disabled="isUploading || isInspecting || isSubmitting"
        @click="onSubmit"
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
          <polygon v-if="!isBusy && !isRunning" points="5 3 19 12 5 21 5 3" />
          <path v-else d="M12 5v14M5 12h14" />
        </svg>
        <span v-if="isSubmitting">正在提交...</span>
        <span v-else-if="isBusy || isRunning">加入注释分析队列</span>
        <span v-else>启动功能注释分析</span>
      </button>
    </div>
  </div>
</template>

<style scoped src="./annotationSetup.css"></style>
