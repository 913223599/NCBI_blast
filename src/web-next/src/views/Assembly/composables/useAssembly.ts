/**
 * useAssembly - 基因组组装 Composable 状态与逻辑编排
 * 底层队列同步、竞态防倒退、日志流自愈与定时兜底轮询统一委托 useTaskQueueWorkbench。
 */
import { apiDelete, apiGet, apiPost, onEvent } from '../../../bridge/electron-bridge'
import { useTaskQueueWorkbench } from '../../../composables/useTaskQueueWorkbench'
import { downloadFileFromUrl } from '../../../utils/fileDownloader'
import { createLogger } from '../../../utils/logger'
import type {
  AssemblyQueueStatus,
  AssemblyResultData,
  AssemblyRunParams,
  AssemblyTaskItem,
} from '../types'

const logger = createLogger('Assembly')

function toErrorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

function resolvePositiveDuration(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null
}

interface AssemblyQueueEventPayload {
  queue?: Array<{ id: string; status?: string; position?: number; name?: string; sample_type?: string }>
  running_task?: AssemblyQueueStatus['running_task']
  waiting_tasks?: AssemblyQueueStatus['waiting_tasks']
  waiting_count?: number
  is_busy?: boolean
  current_task_id?: string | null
}

interface AssemblyLogEventPayload {
  task_id?: string
  line?: string
}

interface AssemblyProgressEventPayload {
  task_id?: string
  step?: string
  progress?: number
  status?: string
  stats?: AssemblyTaskItem['results']
  duration_seconds?: number | null
}

interface AssemblyRunApiResponse {
  success?: boolean
  code?: number
  error?: string
  msg?: string
  message?: string
  task_id?: string
  queue_position?: number
  is_busy?: boolean
  status?: string
  data?: {
    task_id?: string
    queue_position?: number
    is_busy?: boolean
    status?: string
  }
}

export function useAssembly() {
  const lastLoggedStepByTask = new Map<string, string>()

  function extractAssemblyQueueState(q: AssemblyQueueStatus) {
    const runningIds = q.running_task?.id ? [q.running_task.id] : []
    const waitingMap = new Map<string, number>()
    ;(q.waiting_tasks || []).forEach((w, idx) => {
      const itemPos = (w as { position?: number }).position ?? w.queue_position
      waitingMap.set(w.id, typeof itemPos === 'number' ? itemPos : idx + 1)
    })
    return { runningIds, waitingMap }
  }

  const wb = useTaskQueueWorkbench<AssemblyTaskItem, AssemblyQueueStatus, AssemblyResultData, string>({
    getTaskId: (t) => t.id,
    getTaskStatus: (t) => t.status,
    getTaskProgress: (t) => t.progress || 0,
    isQueueBusyFn: (q, tasks) =>
      Boolean(q?.is_busy || q?.paused || q?.is_paused || (q?.waiting_count ?? 0) > 0) ||
      tasks.some((t) => t.status === 'running' || t.status === 'queued' || t.status === 'pending'),
    extractQueueState: extractAssemblyQueueState,
    applyTaskQueueState: (task, state, position) => {
      if (state === 'running') {
        task.status = 'running'
      } else {
        const pos = position ?? 1
        task.status = 'queued'
        task.queue_position = pos
        task.last_step = `排队中 (#${pos})`
      }
    },
    applyTaskHeal: (task, matched, targetState) => {
      if (targetState === 'running') {
        const prevProg = task.progress || 0
        const nextProg = matched.progress || 0
        task.status = 'running'
        task.progress = Math.max(prevProg, nextProg)
        const remoteStep = matched.last_step?.trim()
        const isGeneric = (s?: string) => !s || s === 'NGCS组装' || s === '正在运行...' || s.includes('排队')
        if (remoteStep && (!isGeneric(remoteStep) || isGeneric(task.last_step)) && (nextProg >= prevProg || isGeneric(task.last_step))) {
          task.last_step = remoteStep
        } else if (!task.last_step || task.last_step.includes('排队')) {
          task.last_step = '正在运行...'
        }
      } else {
        task.status = matched.status
        task.progress = matched.progress ?? task.progress
        task.last_step = matched.last_step || task.last_step
        if (matched.results) {
          task.results = { ...(task.results || {}), ...matched.results }
        }
        const healedDur = resolvePositiveDuration(matched.duration_seconds)
        if (healedDur !== null) {
          task.duration_seconds = healedDur
        }
      }
    },
    fetchHistoryAndQueue: async () => {
      const [histRes, qRes] = await Promise.all([
        apiGet<AssemblyTaskItem[] | { data?: AssemblyTaskItem[]; tasks?: AssemblyTaskItem[] }>('/api/assembly/history'),
        apiGet<AssemblyQueueStatus & { data?: AssemblyQueueStatus }>('/api/assembly/queue'),
      ])

      let tasks: AssemblyTaskItem[] = []
      if (Array.isArray(histRes)) {
        tasks = histRes
      } else if (histRes && Array.isArray(histRes.data)) {
        tasks = histRes.data
      } else if (histRes && Array.isArray(histRes.tasks)) {
        tasks = histRes.tasks
      }
      const queue = qRes ? qRes.data || qRes : null
      return { tasks, queue }
    },
    subscribeEvent: onEvent,
    pollIntervalMs: 3000,
    maxLogs: 2500,
    trimBatch: 500,
    onPollTick: async (ctx) => {
      await ctx.fetchHistory()
      if (ctx.activeTaskId.value) {
        const matched = ctx.historyTasks.value.find((t) => t.id === ctx.activeTaskId.value)
        if (
          matched &&
          (matched.status === 'completed' || matched.status === 'failed') &&
          ctx.resultData.value?.task_id !== ctx.activeTaskId.value
        ) {
          ctx.isRunning.value = false
          await loadTaskResult(ctx.activeTaskId.value)
        }
      }
    },
    onWsEvent: (type, rawData, ctx) => {
      if (type === 'assembly_queue_status' && rawData) {
        const data = rawData as AssemblyQueueEventPayload
        const snapshotList = Array.isArray(data.queue) ? data.queue : []
        const runningItem =
          data.running_task ||
          (snapshotList.find((item) => item.status === 'running' || item.id === data.current_task_id) as
            | AssemblyQueueStatus['running_task']
            | undefined) ||
          null
        const waitingItems = Array.isArray(data.waiting_tasks)
          ? data.waiting_tasks
          : (snapshotList.filter((item) => item.status === 'pending' || item.status === 'queued') as AssemblyQueueStatus['waiting_tasks'])

        ctx.syncQueueSnapshot({
          running_task: runningItem,
          waiting_count: typeof data.waiting_count === 'number' ? data.waiting_count : waitingItems.length,
          waiting_tasks: waitingItems,
          is_busy: typeof data.is_busy === 'boolean' ? data.is_busy : Boolean(data.current_task_id || runningItem),
        })
      }

      if (type === 'assembly_log' && rawData) {
        const { task_id, line } = rawData as AssemblyLogEventPayload
        if (
          task_id &&
          (ctx.activeTaskId.value === task_id || (!ctx.activeTaskId.value && ctx.currentTask.value?.id === task_id))
        ) {
          ctx.markTaskRunningOnLog(task_id, '正在运行...')
          if (line) {
            ctx.appendLog(line)
          }
        }
      }

      if (type === 'assembly_progress' && rawData) {
        const { task_id, step, progress, status, stats, duration_seconds } = rawData as AssemblyProgressEventPayload
        if (!task_id) return
        const validDur = resolvePositiveDuration(duration_seconds)
        const matched = ctx.historyTasks.value.find((t) => t.id === task_id)
        if (matched && !ctx.isTerminal(matched.status)) {
          matched.progress = progress !== undefined ? Math.max(matched.progress || 0, progress) : matched.progress
          matched.last_step = step || matched.last_step
          matched.status = (status as AssemblyTaskItem['status']) || matched.status
          if (stats) matched.results = stats
          if (validDur !== null) matched.duration_seconds = validDur
        }

        if (ctx.activeTaskId.value === task_id || (!ctx.activeTaskId.value && ctx.currentTask.value?.id === task_id)) {
          if (ctx.currentTask.value && !ctx.isTerminal(ctx.currentTask.value.status)) {
            ctx.currentTask.value.progress =
              progress !== undefined ? Math.max(ctx.currentTask.value.progress || 0, progress) : ctx.currentTask.value.progress
            ctx.currentTask.value.last_step = step || ctx.currentTask.value.last_step
            ctx.currentTask.value.status = (status as AssemblyTaskItem['status']) || ctx.currentTask.value.status
            if (stats) ctx.currentTask.value.results = stats
            if (validDur !== null) ctx.currentTask.value.duration_seconds = validDur
          }
          if (step && lastLoggedStepByTask.get(task_id) !== step) {
            lastLoggedStepByTask.set(task_id, step)
            ctx.appendLog(`[${new Date().toLocaleTimeString()}] ${step}`)
          }
          if (status === 'success' || status === 'completed') {
            ctx.isRunning.value = false
            void loadTaskResult(task_id)
          } else if (status === 'failed' || status === 'aborted') {
            ctx.isRunning.value = false
          } else if (status === 'running') {
            ctx.isRunning.value = true
          }
        }
      }
    },
  })

  const {
    isRunning,
    isEngineBusy,
    currentTask,
    resultData,
    historyTasks,
    activeTaskId,
    queueStatus,
    error,
    consoleLogs,
    isHistoryLoading,
    fetchHistory,
  } = wb

  async function submitTask(params: AssemblyRunParams) {
    error.value = null
    const taskId = `Assembly_${Date.now()}`
    const selectedEngine = params.engine === 'spades' ? 'spades' : 'ngcs'
    const engineLabel = selectedEngine === 'spades' ? 'SPAdes' : 'NGCS'
    const payload = {
      task_id: taskId,
      name: params.name || `Task_${taskId.slice(-6)}`,
      sample_type: params.sample_type || 'BACTERIA',
      tech: params.tech || 'ILLUMINA',
      r1: params.r1_path,
      r2: params.r2_path || null,
      long_reads: params.long_reads_path || null,
      config: {
        name: params.name,
        engine: selectedEngine,
        sample_type: params.sample_type,
        tech: params.tech,
        r1: params.r1_path,
        r2: params.r2_path || null,
        long_reads: params.long_reads_path || null,
        r1_name: params.r1_name,
        r2_name: params.r2_name,
        long_reads_name: params.long_reads_name,
        params: {
          engine: selectedEngine,
          threads: params.threads || 8,
          mode: params.mode || 'isolate',
          spades_mode: params.spades_mode || 'isolate',
          spades_frugal: params.spades_frugal ?? false,
          spades_k_list: params.spades_k_list || 'auto',
          spades_memory_gb: params.spades_memory_gb ?? 16,
          spades_cov_cutoff: params.spades_cov_cutoff || 'off',
          spades_only_assembler: params.spades_only_assembler ?? false,
          spades_use_scaffolds: params.spades_use_scaffolds ?? true,
          spades_long_read_type: params.spades_long_read_type || 'auto',
          min_read_length: params.min_read_length || 1000,
          min_contig_length: params.min_contig_length || 500,
          min_containment_identity: params.min_containment_identity ?? null,
          max_reads: params.max_reads || null,
          enable_qc: params.enable_qc ?? true,
          scaffold_gaps: params.scaffold_gaps ?? false,
          enable_polypolish: params.enable_polypolish ?? false,
          meta_consensus: params.meta_consensus ?? false,
          enable_host_filter: params.enable_host_filter ?? false,
          host_fasta: params.host_fasta || null,
          enable_depth_downsample: params.enable_depth_downsample ?? false,
          target_depth: params.target_depth ?? 300,
          estimated_genome_bp: params.estimated_genome_bp ?? 50000,
          enable_phage_postprocess: params.enable_phage_postprocess ?? (params.sample_type === 'PHAGE' || params.sample_type === 'VIRUS'),
        },
      },
    }

    const isQueued = isEngineBusy.value
    const newTaskItem: AssemblyTaskItem = {
      id: taskId,
      name: payload.name,
      sample_type: payload.sample_type,
      tech: payload.tech,
      status: isQueued ? 'queued' : 'running',
      progress: 0,
      last_step: isQueued ? '等待排队调度中...' : `正在启动 ${engineLabel} 组装调度...`,
      created_at: Date.now() / 1000,
      updated_at: Date.now() / 1000,
      config: payload.config,
      results: null,
      queue_position: isQueued ? (queueStatus.value?.waiting_count || 0) + 1 : 1,
    }

    historyTasks.value = [newTaskItem, ...historyTasks.value.filter((t) => t.id !== taskId)]
    activeTaskId.value = taskId
    currentTask.value = newTaskItem
    isRunning.value = !isQueued
    resultData.value = null

    wb.appendLog(`[${new Date().toLocaleTimeString()}] 拼接任务已派发: ${taskId} (引擎: ${engineLabel})`)
    wb.appendLog(
      `[${new Date().toLocaleTimeString()}] 测序平台: ${params.tech} | 模式: ${selectedEngine === 'spades' ? (params.spades_mode || 'isolate') : params.mode} | R1: ${params.r1_path}`
    )
    if (params.r2_path) wb.appendLog(`[${new Date().toLocaleTimeString()}] 双端 R2: ${params.r2_path}`)
    if (params.long_reads_path) {
      wb.appendLog(`[${new Date().toLocaleTimeString()}] 三代长读长: ${params.long_reads_path}`)
    }

    try {
      const res = await apiPost<AssemblyRunApiResponse>('/api/assembly/run', payload)
      if (!res || (res.success === false && res.code !== 200)) {
        throw new Error(res?.error || res?.msg || res?.message || '任务提交失败')
      }

      const assignedTaskId = res.task_id || res.data?.task_id || taskId
      const rawPos = res.queue_position ?? res.data?.queue_position ?? 0
      const queuePos = Number(rawPos) > 0 ? Number(rawPos) : 0
      const backendIsBusy = Boolean(res.is_busy ?? res.data?.is_busy ?? false)
      const backendStatus = res.status || res.data?.status

      const { shouldWaitInQueue, alreadyTerminal } = wb.resolvePostSubmitStatus({
        taskId: assignedTaskId,
        optimisticQueued: isQueued,
        backendStatus,
        backendIsBusy,
        queuePosition: queuePos,
        runningTaskId: queueStatus.value?.running_task?.id,
      })

      if (currentTask.value && currentTask.value.id === taskId && !alreadyTerminal) {
        currentTask.value.id = assignedTaskId
        currentTask.value.queue_position = queuePos
        currentTask.value.status = shouldWaitInQueue ? 'queued' : 'running'
        if (shouldWaitInQueue) {
          currentTask.value.last_step = `排队中 (#${Math.max(1, queuePos)})`
        } else if (!currentTask.value.last_step || currentTask.value.last_step.includes('排队')) {
          currentTask.value.last_step = `正在启动 ${engineLabel} 组装调度...`
        }
      }
      if (!alreadyTerminal) isRunning.value = !shouldWaitInQueue
      activeTaskId.value = assignedTaskId

      void fetchHistory()
      return res
    } catch (e: unknown) {
      const msg = toErrorMessage(e)
      error.value = `任务提交失败: ${msg}`
      if (currentTask.value && currentTask.value.id === taskId) {
        currentTask.value.status = 'failed'
        currentTask.value.last_step = `提交失败: ${msg}`
      }
      isRunning.value = false
      throw e
    }
  }

  async function loadTaskResult(taskId: string) {
    if (!taskId) return
    activeTaskId.value = taskId
    error.value = null

    const existing = historyTasks.value.find((t) => t.id === taskId)
    if (existing) {
      currentTask.value = { ...existing }
      isRunning.value = existing.status === 'running'
    }

    try {
      const res = await apiGet<
        AssemblyResultData & { success?: boolean; data?: AssemblyResultData }
      >(`/api/assembly/result/${taskId}`)
      const data =
        res && (res.task_id || res.stats)
          ? res
          : res?.data || (res && res.success !== false ? res : null)
      if (data && (data.task_id || data.stats || data.status)) {
        resultData.value = data
        const finalStats = data.stats || currentTask.value?.results
        const validDur = resolvePositiveDuration(data.duration_seconds)
        if (currentTask.value) {
          currentTask.value.status = (data.status as AssemblyTaskItem['status']) || currentTask.value.status
          currentTask.value.results = finalStats ?? null
          if (validDur !== null) currentTask.value.duration_seconds = validDur
        }
        const matched = historyTasks.value.find((t) => t.id === taskId)
        if (matched) {
          matched.status = (data.status as AssemblyTaskItem['status']) || matched.status
          if (finalStats) matched.results = { ...(matched.results || {}), ...finalStats }
          if (validDur !== null) matched.duration_seconds = validDur
        }
      }
    } catch (e: unknown) {
      logger.warn(`加载任务结果失败 (${taskId}):`, e)
    }
  }

  async function cancelTask(taskId: string) {
    if (!taskId) return
    error.value = null
    try {
      wb.appendLog(`[${new Date().toLocaleTimeString()}] 正在发送终止指令: ${taskId}...`)
      const res = (await apiPost(`/api/assembly/stop/${encodeURIComponent(taskId)}`)) as {
        success?: boolean
        status?: string
        error?: string
        detail?: string
      } | null
      if (res?.success === false || res?.status === 'not_found') {
        error.value = `终止任务失败: ${res.error || res.detail || '未找到目标任务或无法终止'}`
        return
      }
      if (res?.status !== 'cancelling') {
        if (currentTask.value && currentTask.value.id === taskId) {
          currentTask.value.status = 'aborted'
          isRunning.value = false
        }
        const match = historyTasks.value.find((t) => t.id === taskId)
        if (match) {
          match.status = 'aborted'
        }
      }
      await fetchHistory()
    } catch (e: unknown) {
      error.value = `终止任务失败: ${toErrorMessage(e)}`
    }
  }

  async function pauseQueue() {
    error.value = null
    try {
      const res = (await apiPost('/api/assembly/queue/pause')) as {
        success?: boolean
        error?: string
        detail?: string
        data?: AssemblyQueueStatus
        queue?: AssemblyQueueStatus
        waiting_count?: number
      } | null
      if (res?.success === false) {
        error.value = `挂起队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap =
        res?.data ??
        res?.queue ??
        (res && typeof res.waiting_count === 'number'
          ? (res as unknown as AssemblyQueueStatus)
          : null)
      if (snap) {
        wb.syncQueueSnapshot(snap)
      }
      await fetchHistory()
    } catch (e: unknown) {
      error.value = `挂起队列失败: ${toErrorMessage(e)}`
    }
  }

  async function resumeQueue() {
    error.value = null
    try {
      const res = (await apiPost('/api/assembly/queue/resume')) as {
        success?: boolean
        error?: string
        detail?: string
        data?: AssemblyQueueStatus
        queue?: AssemblyQueueStatus
        waiting_count?: number
      } | null
      if (res?.success === false) {
        error.value = `恢复队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap =
        res?.data ??
        res?.queue ??
        (res && typeof res.waiting_count === 'number'
          ? (res as unknown as AssemblyQueueStatus)
          : null)
      if (snap) {
        wb.syncQueueSnapshot(snap)
      }
      await fetchHistory()
    } catch (e: unknown) {
      error.value = `恢复队列失败: ${toErrorMessage(e)}`
    }
  }

  async function deleteTask(taskId: string) {
    if (!taskId) return
    try {
      await apiDelete(`/api/assembly/tasks/${taskId}`)
      historyTasks.value = historyTasks.value.filter((t) => t.id !== taskId)
      if (activeTaskId.value === taskId) {
        activeTaskId.value = ''
        currentTask.value = null
        resultData.value = null
        isRunning.value = false
      }
      await fetchHistory()
    } catch (e: unknown) {
      error.value = `删除任务失败: ${toErrorMessage(e)}`
    }
  }

  async function downloadFasta(taskId: string) {
    if (!taskId) return
    await downloadFileFromUrl(`/api/assembly/download/${taskId}`, `assembly_${taskId}.fasta`)
  }

  async function openFolder(taskId: string) {
    if (!taskId) return
    try {
      await apiPost(`/api/assembly/open-folder/${taskId}`)
    } catch (e: unknown) {
      logger.warn('打开产物目录失败:', e)
    }
  }

  return {
    isRunning,
    isEngineBusy,
    currentTask,
    resultData,
    historyTasks,
    activeTaskId,
    queueStatus,
    error,
    consoleLogs,
    isHistoryLoading,
    fetchHistory,
    submitTask,
    loadTaskResult,
    cancelTask,
    pauseQueue,
    resumeQueue,
    deleteTask,
    downloadFasta,
    openFolder,
  }
}
