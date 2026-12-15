/**
 * usePhageStructure - 噬菌体结构与尾型预测 Composable
 * 底层队列同步、日志裁剪与定时兜底轮询统一委托 useTaskQueueWorkbench。
 */
import { ref, type Ref } from 'vue'
import { getBridge, onEvent } from '../../../../../bridge/electron-bridge'
import { useTaskQueueWorkbench } from '../../../../../composables/useTaskQueueWorkbench'
import { createLogger } from '../../../../../utils/logger'
import { notifyUser } from '../../../../../utils/notify'
import type {
  PhageStructureResult,
  StructureBatchRunPayload,
  StructureCapabilities,
  StructureInspectContig,
  StructureLinkedSources,
  StructureQueueSnapshot,
  StructureRunForm,
  StructureSourceMode,
  StructureTaskHistoryItem,
} from '../types'

const log = createLogger('PhageStructure')

export interface StructureLogLine {
  time: string
  line: string
}

function nowTimeStr(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

const DEFAULT_STRUCTURE_QUEUE: StructureQueueSnapshot = {
  max_workers: 1,
  is_busy: false,
  running: [],
  queued: [],
  running_count: 0,
  queued_count: 0,
}

export function usePhageStructure() {
  const bridge = getBridge()

  const capabilities = ref<StructureCapabilities | null>(null)
  const linkedSources = ref<StructureLinkedSources>({ annotations: [], phage_discoveries: [] })
  const errorMsg = ref<string>('')
  const isCapabilitiesLoading = ref<boolean>(false)
  const isSourcesLoading = ref<boolean>(false)
  const isInspecting = ref<boolean>(false)

  const inspectedContigs = ref<StructureInspectContig[]>([])
  const inspectTotalBp = ref<number>(0)

  function extractStructureQueueState(snap: StructureQueueSnapshot) {
    const runningIds = snap.running || []
    const waitingMap = new Map<string, number>()
    if (Array.isArray(snap.waiting_tasks) && snap.waiting_tasks.length > 0) {
      snap.waiting_tasks.forEach((w, idx) => {
        waitingMap.set(w.task_id, typeof w.position === 'number' ? w.position : idx + 1)
      })
    } else {
      ; (snap.queued || []).forEach((tid, idx) => waitingMap.set(tid, idx + 1))
    }
    return { runningIds, waitingMap }
  }

  const wb = useTaskQueueWorkbench<
    StructureTaskHistoryItem,
    StructureQueueSnapshot,
    PhageStructureResult,
    StructureLogLine
  >({
    getTaskId: (t) => t.task_id,
    getTaskStatus: (t) => t.status,
    getTaskProgress: (t) => t.progress || 0,
    initialQueueStatus: { ...DEFAULT_STRUCTURE_QUEUE },
    extractQueueState: extractStructureQueueState,
    applyTaskQueueState: (task, state, position) => {
      if (state === 'running') {
        task.status = 'running'
        delete task.queue_position
      } else {
        const pos = position ?? 1
        task.status = 'queued'
        task.queue_position = pos
        task.current_step = `排队等待中 (#${pos})`
      }
    },
    applyTaskHeal: (task, matched, targetState) => {
      Object.assign(task, matched)
      if (targetState === 'terminal') {
        task.status = matched.status
      }
    },
    isQueueBusyFn: (q, tasks) => {
      const snap = q || DEFAULT_STRUCTURE_QUEUE
      return (
        Boolean(snap.is_busy || snap.paused || snap.is_paused) ||
        snap.running_count > 0 ||
        snap.queued_count > 0 ||
        tasks.some((t) => ['running', 'queued', 'pending'].includes(t.status))
      )
    },
    fetchHistoryAndQueue: async () => {
      const [histRes, snap] = await Promise.all([
        bridge.get_phage_structure_history(100).catch((err: unknown) => {
          log.warn('加载历史列表失败:', err)
          return null
        }),
        bridge.get_phage_structure_queue_status().catch((err: unknown) => {
          log.warn('拉取队列状态失败:', err)
          return null
        }),
      ])
      return {
        tasks: Array.isArray(histRes?.tasks) ? (histRes.tasks as StructureTaskHistoryItem[]) : undefined,
        queue: (snap as StructureQueueSnapshot | null) || undefined,
      }
    },
    subscribeEvent: onEvent,
    pollIntervalMs: 2200,
    maxLogs: 200,
    isDuplicateLog: (last, next) => Boolean(last && last.line === next.line),
    onMountInit: async (ctx) => {
      await Promise.all([loadCapabilities(), loadLinkedSources(), ctx.fetchHistory()])
    },
    onWsEvent: (eventType, rawData, ctx) => {
      if (eventType === 'phage_structure_queue_update' && rawData) {
        ctx.syncQueueSnapshot(rawData as StructureQueueSnapshot)
        return
      }
      const data = rawData as {
        task_id?: string
        progress?: number
        current_step?: string
        status?: StructureTaskHistoryItem['status']
        error?: unknown
      } | null
      if (!data || !data.task_id) return

      const activeId = ctx.currentTask.value?.task_id
      if (eventType === 'phage_structure_progress') {
        const h = ctx.historyTasks.value.find((t) => t.task_id === data.task_id)
        if (h && !ctx.isTerminal(h.status)) {
          if (typeof data.progress === 'number' && data.progress >= 0) {
            h.progress = Math.max(h.progress || 0, data.progress)
          }
          if (data.current_step) h.current_step = data.current_step
          if (data.status) h.status = data.status
        }
        if (activeId === data.task_id && ctx.currentTask.value && !ctx.isTerminal(ctx.currentTask.value.status)) {
          if (typeof data.progress === 'number' && data.progress >= 0) {
            ctx.currentTask.value.progress = Math.max(ctx.currentTask.value.progress || 0, data.progress)
          }
          if (data.current_step) {
            ctx.currentTask.value.current_step = data.current_step
            appendLog(data.current_step)
          }
          if (data.status) ctx.currentTask.value.status = data.status
        }
      } else if (eventType === 'phage_structure_completed') {
        void ctx.fetchHistory()
        if (activeId === data.task_id) {
          appendLog('结构与形态预测完成，正在拉取分析报告...')
          void loadTaskResult(data.task_id)
        }
      } else if (eventType === 'phage_structure_error') {
        void ctx.fetchHistory()
        if (activeId === data.task_id && ctx.currentTask.value) {
          ctx.currentTask.value.status = data.status || 'failed'
          ctx.currentTask.value.error_msg = String(data.error || '结构预测执行失败')
          ctx.currentTask.value.current_step =
            ctx.currentTask.value.status === 'cancelled' ? '任务已中止' : '分析异常失败'
          appendLog(ctx.currentTask.value.error_msg)
        }
      }
    },
  })

  const queueStatus = wb.queueStatus as Ref<StructureQueueSnapshot>

  function appendLog(line: string): void {
    if (!line) return
    wb.appendLog({ time: nowTimeStr(), line })
  }

  async function loadCapabilities(): Promise<void> {
    isCapabilitiesLoading.value = true
    try {
      capabilities.value = await bridge.get_phage_structure_capabilities()
    } catch (err) {
      log.warn('读取引擎状态失败:', err)
    } finally {
      isCapabilitiesLoading.value = false
    }
  }

  async function loadLinkedSources(): Promise<void> {
    isSourcesLoading.value = true
    try {
      const res = await bridge.get_phage_structure_sources()
      linkedSources.value = {
        annotations: Array.isArray(res?.annotations) ? res.annotations : [],
        phage_discoveries: Array.isArray(res?.phage_discoveries) ? res.phage_discoveries : [],
      }
    } catch (err) {
      log.warn('读取联动数据源失败:', err)
    } finally {
      isSourcesLoading.value = false
    }
  }

  async function loadHistory(): Promise<void> {
    await wb.fetchHistory()
  }

  async function loadTaskResult(taskId: string): Promise<void> {
    wb.isResultLoading.value = true
    try {
      const res = (await bridge.get_phage_structure_result(taskId)) as PhageStructureResult
      wb.resultData.value = res
      if (wb.currentTask.value?.task_id === taskId) {
        wb.currentTask.value.status = 'completed'
        wb.currentTask.value.progress = 100
        wb.currentTask.value.summary = res.summary
      }
    } catch (err) {
      errorMsg.value = `加载结构预测结果失败: ${String(err)}`
    } finally {
      wb.isResultLoading.value = false
    }
  }

  async function inspectInput(payload: {
    source_mode: StructureSourceMode
    fasta_path?: string
    fasta_content?: string
    source_task_id?: string
    region_index?: number
  }): Promise<void> {
    isInspecting.value = true
    errorMsg.value = ''
    try {
      const res = await bridge.inspect_phage_structure_input(payload)
      inspectedContigs.value = Array.isArray(res?.contigs) ? res.contigs : []
      inspectTotalBp.value = Number(res?.total_length || 0)
    } catch (err) {
      inspectedContigs.value = []
      inspectTotalBp.value = 0
      errorMsg.value = `输入预检失败: ${String(err)}`
    } finally {
      isInspecting.value = false
    }
  }

  async function submitTask(form: StructureRunForm): Promise<void> {
    wb.isSubmitting.value = true
    errorMsg.value = ''
    wb.clearLogs()
    try {
      const payload = {
        task_name: form.task_name,
        source_mode: form.source_mode,
        fasta_path: form.fasta_path || undefined,
        fasta_content: form.fasta_content || undefined,
        source_task_id: form.source_task_id || undefined,
        region_index: form.region_index || undefined,
        selected_contigs: form.selected_contigs.length > 0 ? form.selected_contigs : undefined,
        threads: form.threads > 0 ? form.threads : undefined,
        genetic_code: form.genetic_code,
        auto_select_genetic_code: form.auto_select_genetic_code ?? true,
        evalue_cutoff: form.evalue_cutoff,
        score_cutoff: form.score_cutoff,
        force_hmm_rescan: form.force_hmm_rescan,
        enable_phold_enhance: form.enable_phold_enhance,
        phold_trigger_mode: form.phold_trigger_mode || 'auto',
        enable_ai_classifier: form.enable_ai_classifier ?? true,
        enable_phagetailfinder: form.enable_phagetailfinder,
        ptf_accurate_mode: form.ptf_accurate_mode,
        enable_checkv: Boolean(form.enable_checkv),
      }
      const res = await bridge.run_phage_structure_task(payload)
      const created: StructureTaskHistoryItem = {
        task_id: res.task_id,
        task_name: res.task_name || form.task_name,
        source_mode: form.source_mode,
        status: res.is_busy ? 'queued' : 'running',
        progress: 0,
        queue_position: res.queue_position,
        current_step: res.is_busy ? `排队等待中 (#${res.queue_position})` : '正在初始化结构与尾部预测流程...',
        created_at: new Date().toISOString().slice(0, 19).replace('T', ' '),
      }
      wb.currentTask.value = created
      wb.activeTaskId.value = created.task_id
      wb.resultData.value = null
      appendLog(created.current_step || '已提交结构预测任务')
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `提交预测任务失败: ${String(err)}`
    } finally {
      wb.isSubmitting.value = false
    }
  }

  async function submitBatchTasks(batchPayload: StructureBatchRunPayload): Promise<void> {
    wb.isSubmitting.value = true
    errorMsg.value = ''
    wb.clearLogs()
    try {
      const res = await bridge.run_phage_structure_batch(batchPayload)
      if (!res || res.success === false || !Array.isArray(res.tasks) || res.tasks.length === 0) {
        throw new Error(res?.error || res?.detail || '批量入队失败，未创建有效任务')
      }
      const first = res.tasks[0]
      if (!first) {
        throw new Error('批量入队失败，未返回首个有效任务')
      }
      const snap = res.queue as StructureQueueSnapshot | undefined
      if (snap) {
        wb.syncQueueSnapshot(snap)
      }
      const firstIsRunning = snap ? (snap.running || []).includes(first.task_id) : !first.is_busy
      const created: StructureTaskHistoryItem = {
        task_id: first.task_id,
        task_name: first.task_name,
        source_mode: first.source_mode || 'file',
        status: firstIsRunning ? 'running' : 'queued',
        progress: 0,
        queue_position: first.queue_position,
        current_step: firstIsRunning
          ? `批量队列共 ${res.batch_count} 个样本，正在启动第 1 个任务...`
          : `批量队列共 ${res.batch_count} 个样本，排队等待中 (#${first.queue_position || 1})`,
        created_at: new Date().toISOString().slice(0, 19).replace('T', ' '),
      }
      wb.currentTask.value = created
      wb.activeTaskId.value = created.task_id
      wb.resultData.value = null
      appendLog(`已将 ${res.batch_count} 个结构与尾部形态预测任务按序加入后台排队队列`)
      notifyUser(
        `已批量导入 ${res.batch_count} 个预测任务到队列，系统将自动依次执行`,
        'success'
      )
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `批量提交排队任务失败: ${String(err)}`
    } finally {
      wb.isSubmitting.value = false
    }
  }

  async function selectTask(task: StructureTaskHistoryItem): Promise<void> {
    errorMsg.value = ''
    if (wb.currentTask.value?.task_id !== task.task_id) {
      wb.clearLogs()
    }
    wb.currentTask.value = { ...task }
    wb.activeTaskId.value = task.task_id
    wb.resultData.value = null
    await wb.fetchHistory()
    if (task.status === 'completed') {
      await loadTaskResult(task.task_id)
    }
  }

  function startNewTask(): void {
    errorMsg.value = ''
    wb.currentTask.value = null
    wb.activeTaskId.value = ''
    wb.resultData.value = null
    wb.clearLogs()
    inspectedContigs.value = []
    inspectTotalBp.value = 0
  }

  async function cancelTask(taskId: string): Promise<void> {
    errorMsg.value = ''
    try {
      const res = (await bridge.cancel_phage_structure_task(taskId)) as {
        success?: boolean
        status?: string
        error?: string
        detail?: string
      } | null
      if (res?.success === false || res?.status === 'not_found') {
        errorMsg.value = `取消任务失败: ${res?.error || res?.detail || '未找到目标任务或无法取消'}`
        return
      }
      if (res?.status === 'cancelling') {
        if (wb.currentTask.value?.task_id === taskId) {
          wb.currentTask.value.current_step = '正在取消结构预测任务...'
        }
      } else {
        if (wb.currentTask.value?.task_id === taskId) {
          wb.currentTask.value.status = 'cancelled'
          wb.currentTask.value.current_step = '任务已取消'
          wb.isRunning.value = false
        }
        const matched = wb.historyTasks.value.find((t) => t.task_id === taskId)
        if (matched) {
          matched.status = 'cancelled'
          matched.current_step = '任务已取消'
        }
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `取消任务失败: ${String(err)}`
    }
  }

  async function pauseQueue(): Promise<void> {
    errorMsg.value = ''
    try {
      const res = (await bridge.pause_phage_structure_queue?.()) as {
        success?: boolean
        error?: string
        detail?: string
        data?: StructureQueueSnapshot
        queue?: StructureQueueSnapshot
        running_count?: number
      } | null
      if (res?.success === false) {
        errorMsg.value = `挂起队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap =
        res?.queue ??
        res?.data ??
        (res && typeof res.running_count === 'number' ? (res as unknown as StructureQueueSnapshot) : null)
      if (snap) {
        wb.syncQueueSnapshot(snap)
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `挂起队列失败: ${String(err)}`
    }
  }

  async function resumeQueue(): Promise<void> {
    errorMsg.value = ''
    try {
      const res = (await bridge.resume_phage_structure_queue?.()) as {
        success?: boolean
        error?: string
        detail?: string
        data?: StructureQueueSnapshot
        queue?: StructureQueueSnapshot
        running_count?: number
      } | null
      if (res?.success === false) {
        errorMsg.value = `恢复队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap =
        res?.queue ??
        res?.data ??
        (res && typeof res.running_count === 'number' ? (res as unknown as StructureQueueSnapshot) : null)
      if (snap) {
        wb.syncQueueSnapshot(snap)
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `恢复队列失败: ${String(err)}`
    }
  }

  async function deleteTask(taskId: string): Promise<void> {
    try {
      await bridge.delete_phage_structure_task(taskId)
      if (wb.currentTask.value?.task_id === taskId) {
        startNewTask()
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `删除任务失败: ${String(err)}`
    }
  }

  function downloadFile(
    taskId: string,
    fileType: 'json' | 'summary_tsv' | 'features_tsv' | 'tmp_tsv' | 'gbk'
  ): void {
    const url = bridge.get_phage_structure_download_url(taskId, fileType)
    window.open(url, '_blank', 'noopener,noreferrer')
  }

  async function openResultsFolder(taskId: string): Promise<void> {
    try {
      await bridge.open_phage_structure_folder(taskId)
    } catch (err) {
      errorMsg.value = `打开结果目录失败: ${String(err)}`
    }
  }

  async function fetchGbkForViewer(taskId: string): Promise<{ gbkText: string; taskName: string }> {
    return await bridge.get_phage_structure_gbk(taskId)
  }

  return {
    capabilities,
    linkedSources,
    historyList: wb.historyTasks,
    currentTask: wb.currentTask,
    currentResult: wb.resultData,
    queueStatus,
    consoleLogs: wb.consoleLogs,
    errorMsg,
    isCapabilitiesLoading,
    isSourcesLoading,
    isInspecting,
    isSubmitting: wb.isSubmitting,
    isResultLoading: wb.isResultLoading,
    isQueued: wb.isQueued,
    isRunning: wb.isTaskRunning,
    isQueueBusy: wb.isEngineBusy,
    inspectedContigs,
    inspectTotalBp,
    loadCapabilities,
    loadLinkedSources,
    loadHistory,
    inspectInput,
    submitTask,
    submitBatchTasks,
    selectTask,
    startNewTask,
    cancelTask,
    pauseQueue,
    resumeQueue,
    deleteTask,
    downloadFile,
    openResultsFolder,
    fetchGbkForViewer,
  }
}
