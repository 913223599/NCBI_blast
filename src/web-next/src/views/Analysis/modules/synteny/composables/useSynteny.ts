/**
 * useSynteny - 基因组共线性分析工作台状态与生命周期编排 Composable
 * 统一管理多源数据加载、历史任务持久化、异步队列控制、WebSocket 实时进度订阅及跨模块流转消费。
 */
import { computed, onActivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { getBridge, onEvent } from '../../../../../bridge'
import { useAppStore } from '../../../../../stores/app'
import { useWorkflowBusStore, type ArtifactRef } from '../../../../../stores/workflowBus'
import { createLogger } from '../../../../../utils/logger'
import { downloadFileFromUrl } from '../../../../../utils/fileDownloader'
import type {
  SyntenyGenomeSource,
  SyntenyHistoryItem,
  SyntenyQueueSnapshot,
  SyntenyResult,
  SyntenyRunPayload,
  SyntenySourcesResponse,
} from '../types'

const logger = createLogger('Synteny')

function parseIncomingEvent(raw: unknown): Record<string, unknown> | null {
  if (typeof raw === 'string') {
    try {
      const parsed = JSON.parse(raw) as unknown
      return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null
    } catch {
      return null
    }
  }
  return raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : null
}

function genomeKey(item: SyntenyGenomeSource): string {
  return `${item.source_kind}:${item.source_id || item.file_path || item.label}`
}

export function useSynteny() {
  const appStore = getActivePinia() ? useAppStore() : null
  const workflowBus = getActivePinia() ? useWorkflowBusStore() : null

  const sources = ref<SyntenySourcesResponse>({
    assemblies: [],
    annotations: [],
    biobank_samples: [],
    capabilities: {
      blastn: null,
      tblastx: null,
      blastp: null,
      makeblastdb: null,
      pyrodigal: false,
      edlib: false,
    },
  })
  const isSourcesLoading = ref(false)
  const historyTasks = ref<SyntenyHistoryItem[]>([])
  const isHistoryLoading = ref(false)
  const queueStatus = ref<SyntenyQueueSnapshot>({
    is_busy: false,
    is_paused: false,
    current_task_id: null,
    running_count: 0,
    queued_count: 0,
    waiting_count: 0,
    running_tasks: [],
    waiting_tasks: [],
  })

  const activeTaskId = ref<string>('')
  const currentTask = ref<SyntenyHistoryItem | null>(null)
  const currentResult = ref<SyntenyResult | null>(null)
  const isResultLoading = ref(false)
  const isSubmitting = ref(false)
  const error = ref<string | null>(null)
  const showSetupForm = ref(true)

  // 待提交基因组队列（可被多模块流转不断追加预填）
  const draftGenomes = ref<SyntenyGenomeSource[]>([])
  const draftTaskName = ref<string>('')
  const draftParams = ref<Partial<SyntenyRunPayload> | null>(null)
  const draftParamsVersion = ref<number>(0)
  const pendingBusNotice = ref<string>('')

  let unsubWs: (() => void) | null = null
  let resultLoadToken = 0

  function notify(message: string, type: 'info' | 'success' | 'warning' | 'error' = 'info'): void {
    appStore?.showNotification(message, type)
  }

  function mergeDraftGenomes(items: SyntenyGenomeSource[], replace = false): number {
    const base = replace ? [] : [...draftGenomes.value]
    const seen = new Set(base.map(genomeKey))
    let added = 0
    for (const item of items) {
      const k = genomeKey(item)
      if (!seen.has(k) && base.length < 20) {
        seen.add(k)
        base.push(item)
        added += 1
      }
    }
    draftGenomes.value = base
    return added
  }

  function parseArtifactToGenomes(artifact: ArtifactRef): SyntenyGenomeSource[] {
    const out: SyntenyGenomeSource[] = []
    const meta = artifact.metadata || {}
    const rawGenomes = meta.genomes
    if (Array.isArray(rawGenomes)) {
      for (const entry of rawGenomes) {
        if (!entry || typeof entry !== 'object') continue
        const obj = entry as Record<string, unknown>
        const kind = String(obj.source_kind || 'file') as SyntenyGenomeSource['source_kind']
        const sid = String(obj.source_id || obj.file_path || '')
        if (!sid) continue
        out.push({
          source_kind: ['assembly', 'annotation', 'biobank', 'file'].includes(kind) ? kind : 'file',
          source_id: sid,
          label: String(obj.label || sid),
          file_path: typeof obj.file_path === 'string' ? obj.file_path : undefined,
          sample_id: typeof obj.sample_id === 'string' ? obj.sample_id : undefined,
          sample_type: typeof obj.sample_type === 'string' ? obj.sample_type : undefined,
        })
      }
      if (out.length > 0) return out
    }

    if (artifact.sourceModule === 'assembly' && artifact.sourceTaskId) {
      out.push({
        source_kind: 'assembly',
        source_id: artifact.sourceTaskId,
        label: String(meta.taskName || artifact.label || artifact.sourceTaskId).replace(/\.fasta$/i, ''),
        file_path: artifact.fastaPath || artifact.filePath,
        sample_id: artifact.sampleId,
        sample_type: typeof meta.sampleType === 'string' ? meta.sampleType : undefined,
      })
      return out
    }

    if (artifact.sourceModule === 'annotation' && artifact.sourceTaskId) {
      out.push({
        source_kind: 'annotation',
        source_id: artifact.sourceTaskId,
        label: String(meta.taskName || artifact.label || artifact.sourceTaskId),
        file_path: artifact.gbkPath || artifact.filePath,
        sample_id: artifact.sampleId,
        sample_type: typeof meta.sampleType === 'string' ? meta.sampleType : undefined,
      })
      return out
    }

    if (artifact.sampleIds && artifact.sampleIds.length > 0) {
      const sourceKindHint =
        artifact.sourceModule === 'pan_genomics' || artifact.sourceModule === 'annotation'
          ? 'annotation'
          : 'biobank'
      for (const sid of artifact.sampleIds) {
        out.push({
          source_kind: sourceKindHint,
          source_id: sid,
          label: sid,
          sample_id: sourceKindHint === 'biobank' ? sid : undefined,
        })
      }
      return out
    }

    const filePath = artifact.gbkPath || artifact.fastaPath || artifact.filePath
    if (filePath) {
      out.push({
        source_kind: 'file',
        source_id: filePath,
        label: artifact.label || filePath.split(/[\\/]/).pop() || filePath,
        file_path: filePath,
        sample_id: artifact.sampleId,
      })
    }
    return out
  }

  function consumeWorkflowHandoff(): boolean {
    if (!workflowBus) return false
    const artifact = workflowBus.consume('synteny')
    if (!artifact) return false
    const parsed = parseArtifactToGenomes(artifact)
    if (parsed.length === 0) return false
    const replace = parsed.length >= 2
    const added = mergeDraftGenomes(parsed, replace)
    showSetupForm.value = true
    activeTaskId.value = ''
    currentTask.value = null
    currentResult.value = null
    pendingBusNotice.value =
      parsed.length >= 2
        ? `已载入来自上游模块的 ${parsed.length} 份基因组，可直接调整顺序后开始共线性比对`
        : `已将「${parsed[0]?.label}」加入待比对列表（当前 ${draftGenomes.value.length} 份）`
    if (added > 0) {
      notify(pendingBusNotice.value, 'info')
    }
    return true
  }

  async function fetchSources(): Promise<void> {
    isSourcesLoading.value = true
    try {
      const res = await getBridge().get_synteny_sources()
      if (res?.success && res.data) {
        sources.value = res.data
      }
    } catch (err) {
      logger.warn('加载共线性数据源失败:', err)
    } finally {
      isSourcesLoading.value = false
    }
  }

  async function fetchQueueStatus(): Promise<void> {
    try {
      const res = await getBridge().get_synteny_queue_status()
      if (res?.success && res.data) {
        queueStatus.value = res.data
      }
    } catch (err) {
      logger.debug('拉取共线性队列快照失败:', err)
    }
  }

  async function fetchHistory(autoSelectFirst = false): Promise<void> {
    isHistoryLoading.value = true
    try {
      const res = await getBridge().get_synteny_history(200)
      if (res?.success && Array.isArray(res.data)) {
        historyTasks.value = res.data
        if (activeTaskId.value) {
          const matched = res.data.find((t) => t.task_id === activeTaskId.value)
          if (matched) currentTask.value = matched
        } else if (autoSelectFirst && !draftGenomes.value.length) {
          const firstCompleted = res.data.find((t) => t.status === 'completed')
          const firstActive = res.data.find((t) => t.status === 'running' || t.status === 'queued')
          const target = firstActive || firstCompleted
          if (target) {
            await selectTask(target)
          }
        }
      }
    } catch (err) {
      logger.warn('拉取共线性历史失败:', err)
    } finally {
      isHistoryLoading.value = false
    }
  }

  async function loadTaskResult(taskId: string): Promise<void> {
    const token = ++resultLoadToken
    isResultLoading.value = true
    error.value = null
    try {
      const res = await getBridge().get_synteny_result(taskId)
      if (token !== resultLoadToken) return
      if (res?.success && res.data) {
        currentResult.value = res.data
      } else {
        error.value = res?.error || '未能加载共线性分析结果'
      }
    } catch (err) {
      if (token !== resultLoadToken) return
      error.value = `加载共线性结果失败: ${String(err)}`
    } finally {
      if (token === resultLoadToken) {
        isResultLoading.value = false
      }
    }
  }

  async function selectTask(task: SyntenyHistoryItem): Promise<void> {
    showSetupForm.value = false
    activeTaskId.value = task.task_id
    currentTask.value = task
    error.value = null
    if (task.status === 'completed') {
      await loadTaskResult(task.task_id)
    } else {
      currentResult.value = null
    }
  }

  function startNewAnalysis(preserveParams = false): void {
    showSetupForm.value = true
    activeTaskId.value = ''
    currentTask.value = null
    currentResult.value = null
    error.value = null
    if (!preserveParams) {
      draftParams.value = null
    }
  }

  function reuseTaskConfig(task: SyntenyHistoryItem): void {
    const p = task.params
    const genomes = p?.genomes
    if (Array.isArray(genomes) && genomes.length > 0) {
      draftGenomes.value = genomes.map((g) => ({ ...g }))
    }
    draftTaskName.value = `${task.task_name}_重跑`
    draftParams.value = p ? { ...p } : null
    draftParamsVersion.value += 1
    startNewAnalysis(true)
    notify(`已载入「${task.task_name}」的基因组与分析参数`, 'info')
  }

  async function submitAnalysis(payload: SyntenyRunPayload): Promise<void> {
    if (isSubmitting.value) return
    isSubmitting.value = true
    error.value = null
    try {
      const res = await getBridge().submit_synteny_task({ ...payload, async_mode: true })
      if (!res?.success || !res.task_id) {
        throw new Error(res?.error || res?.message || '提交共线性分析任务失败')
      }
      const newTask: SyntenyHistoryItem = {
        task_id: res.task_id,
        task_name: res.task_name || payload.task_name || `共线性分析 (${payload.genomes.length} 株)`,
        genome_count: payload.genomes.length,
        status: res.is_busy || res.is_paused ? 'queued' : 'running',
        progress: 0,
        current_step: '已加入共线性分析队列...',
        created_at: new Date().toISOString().replace('T', ' ').slice(0, 19),
        queue_position: res.queue_position,
        params: payload,
      }
      historyTasks.value = [newTask, ...historyTasks.value.filter((t) => t.task_id !== res.task_id)]
      activeTaskId.value = res.task_id
      currentTask.value = newTask
      currentResult.value = null
      showSetupForm.value = false
      notify(res.message || '已提交共线性分析任务', 'success')
      await fetchQueueStatus()
    } catch (err) {
      error.value = String(err)
      notify(`提交失败: ${String(err)}`, 'error')
    } finally {
      isSubmitting.value = false
    }
  }

  async function cancelTask(taskId: string): Promise<void> {
    try {
      await getBridge().cancel_synteny_task(taskId)
      notify('已发送取消请求', 'info')
      await fetchHistory(false)
      await fetchQueueStatus()
    } catch (err) {
      notify(`取消任务失败: ${String(err)}`, 'error')
    }
  }

  async function renameTask(taskId: string, newName: string): Promise<void> {
    const cleaned = newName.trim()
    if (!cleaned) return
    try {
      const res = await getBridge().rename_synteny_task(taskId, cleaned)
      if (res?.success) {
        historyTasks.value = historyTasks.value.map((t) =>
          t.task_id === taskId ? { ...t, task_name: cleaned } : t
        )
        if (currentTask.value?.task_id === taskId) {
          currentTask.value = { ...currentTask.value, task_name: cleaned }
        }
        if (currentResult.value?.task_id === taskId) {
          currentResult.value = { ...currentResult.value, task_name: cleaned }
        }
        notify('任务已重命名', 'success')
      }
    } catch (err) {
      notify(`重命名失败: ${String(err)}`, 'error')
    }
  }

  async function deleteTask(taskId: string): Promise<void> {
    try {
      await getBridge().delete_synteny_task(taskId)
      historyTasks.value = historyTasks.value.filter((t) => t.task_id !== taskId)
      if (activeTaskId.value === taskId) {
        const nextTask = historyTasks.value.find((t) => t.status === 'completed') || historyTasks.value[0]
        if (nextTask) {
          await selectTask(nextTask)
        } else {
          startNewAnalysis()
        }
      }
      notify('已删除共线性分析记录', 'info')
    } catch (err) {
      notify(`删除失败: ${String(err)}`, 'error')
    }
  }

  async function pauseQueue(): Promise<void> {
    try {
      const res = await getBridge().pause_synteny_queue()
      if (res?.data) queueStatus.value = res.data
    } catch (err) {
      logger.warn('挂起共线性队列失败:', err)
    }
  }

  async function resumeQueue(): Promise<void> {
    try {
      const res = await getBridge().resume_synteny_queue()
      if (res?.data) queueStatus.value = res.data
    } catch (err) {
      logger.warn('恢复共线性队列失败:', err)
    }
  }

  async function downloadExport(taskId: string, kind: 'tsv' | 'paf'): Promise<void> {
    const ext = kind === 'tsv' ? 'blocks.tsv' : 'paf'
    await downloadFileFromUrl(
      `/api/analysis/synteny/${encodeURIComponent(taskId)}/export/${kind}`,
      `synteny_${taskId}_${ext}`
    )
  }

  async function downloadReorderedFasta(taskId: string, genomeId: string, label: string): Promise<void> {
    const safe = label.replace(/[^\w.-]+/g, '_')
    await downloadFileFromUrl(
      `/api/analysis/synteny/${encodeURIComponent(taskId)}/export/reordered-fasta/${encodeURIComponent(genomeId)}`,
      `${safe}_reordered.fasta`
    )
  }

  function sendToFigureStudio(result: SyntenyResult): void {
    if (!workflowBus) return
    workflowBus.dispatchTo('studio_synteny', {
      kind: 'fasta',
      label: result.task_name,
      sourceModule: 'synteny',
      sourceTaskId: result.task_id,
      metadata: {
        syntenyTaskId: result.task_id,
        title: result.task_name,
        mode: 'nucleotide_ribbon',
      },
    })
    notify('已发送至科研绘图工坊 · 比较基因组共线性丝带图', 'success')
  }

  async function extractAndSendToBlast(
    taskId: string,
    genomeId: string,
    label: string,
    start: number,
    end: number,
    contigId?: string
  ): Promise<void> {
    try {
      const res = await getBridge().extract_synteny_region(taskId, {
        genome_id: genomeId,
        contig_id: contigId,
        start,
        end,
        use_reordered: true,
      })
      const fasta = res?.data?.fasta || ''
      if (!fasta) {
        notify('未能提取该区间序列', 'warning')
        return
      }
      workflowBus?.dispatchTo('blast', {
        kind: 'fasta',
        label: `${label}_${start}_${end}.fasta`,
        sourceModule: 'synteny',
        sourceTaskId: taskId,
        sequenceText: fasta,
      })
      notify('已提取特异区间 FASTA 并发送至 BLAST 检索', 'success')
    } catch (err) {
      notify(`提取区间序列失败: ${String(err)}`, 'error')
    }
  }

  function handleWsEvent(eventType: string, rawData: unknown): void {
    if (!eventType.startsWith('synteny_')) return
    const obj = parseIncomingEvent(rawData)
    if (!obj) return

    if (eventType === 'synteny_queue_update') {
      queueStatus.value = obj as unknown as SyntenyQueueSnapshot
      return
    }
    const tid = typeof obj.task_id === 'string' ? obj.task_id : ''
    if (!tid) return

    if (eventType === 'synteny_progress') {
      const pct = typeof obj.progress === 'number' ? obj.progress : 0
      const msg = typeof obj.message === 'string' ? obj.message : ''
      const status = (typeof obj.status === 'string' ? obj.status : 'running') as SyntenyHistoryItem['status']
      historyTasks.value = historyTasks.value.map((t) =>
        t.task_id === tid ? { ...t, progress: pct, current_step: msg || t.current_step, status } : t
      )
      if (currentTask.value?.task_id === tid) {
        currentTask.value = {
          ...currentTask.value,
          progress: pct,
          current_step: msg || currentTask.value.current_step,
          status,
        }
      }
      return
    }

    if (eventType === 'synteny_completed') {
      historyTasks.value = historyTasks.value.map((t) =>
        t.task_id === tid ? { ...t, status: 'completed', progress: 100, current_step: '共线性比较分析已完成' } : t
      )
      if (currentTask.value?.task_id === tid) {
        currentTask.value = {
          ...currentTask.value,
          status: 'completed',
          progress: 100,
          current_step: '共线性比较分析已完成',
        }
        void loadTaskResult(tid)
      }
      void fetchHistory(false)
      void fetchQueueStatus()
      return
    }

    if (eventType === 'synteny_error') {
      const errStr = typeof obj.error === 'string' ? obj.error : '共线性分析失败'
      const st = (obj.status === 'cancelled' ? 'cancelled' : 'failed') as SyntenyHistoryItem['status']
      historyTasks.value = historyTasks.value.map((t) =>
        t.task_id === tid ? { ...t, status: st, error_msg: errStr, current_step: errStr } : t
      )
      if (currentTask.value?.task_id === tid) {
        currentTask.value = { ...currentTask.value, status: st, error_msg: errStr, current_step: errStr }
        error.value = errStr
      }
      void fetchQueueStatus()
    }
  }

  const viewState = computed<'setup' | 'queued' | 'running' | 'failed' | 'results'>(() => {
    if (showSetupForm.value || !currentTask.value) return 'setup'
    const st = currentTask.value.status
    if (st === 'queued' || st === 'pending') return 'queued'
    if (st === 'running') return 'running'
    if (st === 'failed' || st === 'cancelled') return 'failed'
    return 'results'
  })

  watch(
    () => workflowBus?.pendingByTarget.synteny,
    (pending) => {
      if (pending) {
        consumeWorkflowHandoff()
      }
    }
  )

  onMounted(async () => {
    unsubWs = onEvent(handleWsEvent)
    const hadHandoff = consumeWorkflowHandoff()
    await Promise.all([fetchSources(), fetchQueueStatus(), fetchHistory(!hadHandoff)])
  })

  onActivated(() => {
    consumeWorkflowHandoff()
  })

  onUnmounted(() => {
    if (unsubWs) {
      unsubWs()
      unsubWs = null
    }
  })

  return {
    sources,
    isSourcesLoading,
    historyTasks,
    isHistoryLoading,
    queueStatus,
    activeTaskId,
    currentTask,
    currentResult,
    isResultLoading,
    isSubmitting,
    error,
    viewState,
    draftGenomes,
    draftTaskName,
    draftParams,
    draftParamsVersion,
    pendingBusNotice,
    fetchSources,
    fetchHistory,
    selectTask,
    startNewAnalysis,
    reuseTaskConfig,
    submitAnalysis,
    cancelTask,
    renameTask,
    deleteTask,
    pauseQueue,
    resumeQueue,
    downloadExport,
    downloadReorderedFasta,
    sendToFigureStudio,
    extractAndSendToBlast,
  }
}
