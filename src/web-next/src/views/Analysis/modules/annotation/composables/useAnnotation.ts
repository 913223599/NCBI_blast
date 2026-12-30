/**
 * useAnnotation - 功能注释 Composable 状态与逻辑编排
 * 底层队列同步、日志裁剪与定时兜底轮询统一委托 useTaskQueueWorkbench。
 */
import { computed } from 'vue'
import { getBridge } from '../../../../../bridge'
import { onEvent } from '../../../../../bridge/electron-bridge'
import { useTaskQueueWorkbench } from '../../../../../composables/useTaskQueueWorkbench'
import { useAppStore } from '../../../../../stores/app'
import { downloadFileFromUrl } from '../../../../../utils/fileDownloader'
import { createLogger } from '../../../../../utils/logger'
import type {
  AnnotationQueueStatus,
  AnnotationRunParams,
  AnnotationTaskItem,
  ProgressEventPayload,
} from '../types'

const logger = createLogger('Annotation')

function toErrorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

interface AnnotationApiListResp {
  success?: boolean
  data?: AnnotationTaskItem[]
}

interface AnnotationQueueResp {
  success?: boolean
  data?: AnnotationQueueStatus
}

interface AnnotationSubmitResp {
  success?: boolean
  task_id: string
  task_name?: string
  status?: string
  is_busy?: boolean
  position?: number
  detail?: string
  error?: string
  message?: string
}

interface AnnotationResultResp {
  success?: boolean
  data?: AnnotationTaskItem
}

export function useAnnotation() {
  const wb = useTaskQueueWorkbench<AnnotationTaskItem, AnnotationQueueStatus, AnnotationTaskItem, string>({
    getTaskId: (t) => t.task_id,
    getTaskStatus: (t) => t.status,
    getTaskProgress: (t) => t.progress || 0,
    isQueueBusyFn: (q, tasks) =>
      Boolean(q?.is_busy || q?.is_paused || (q?.waiting_count ?? 0) > 0) ||
      tasks.some((t) => t.status === 'running' || t.status === 'queued' || t.status === 'pending'),
    extractQueueState: (q) => {
      const runningIds = q.current_task?.task_id ? [q.current_task.task_id] : []
      const waitingMap = new Map<string, number>()
      ;(q.waiting_tasks || []).forEach((w, idx) => {
        waitingMap.set(w.task_id, typeof w.position === 'number' ? w.position : idx + 1)
      })
      return { runningIds, waitingMap }
    },
    applyTaskQueueState: (task, state, position) => {
      if (state === 'queued') {
        const pos = position ?? 1
        task.status = 'queued'
        task.position = pos
        task.current_step = `排队等待中 #${pos}`
      } else {
        task.status = 'running'
      }
    },
    applyTaskHeal: (task, matched, targetState) => {
      if (targetState === 'running') {
        task.status = 'running'
        task.progress = Math.max(task.progress || 0, matched.progress || 0)
        if (!task.current_step || task.current_step.includes('排队')) {
          task.current_step = matched.current_step || '正在运行...'
        }
      } else {
        task.status = matched.status
        task.progress = matched.progress ?? task.progress
        task.current_step = matched.current_step || task.current_step
        if (matched.error_msg) task.error_msg = matched.error_msg
      }
    },
    fetchHistoryAndQueue: async () => {
      const bridge = getBridge()
      const [histRes, qRes] = (await Promise.all([
        bridge.get_annotation_history(200),
        bridge.get_annotation_queue_status ? bridge.get_annotation_queue_status() : Promise.resolve(null),
      ])) as [AnnotationApiListResp | null, AnnotationQueueResp | null]

      return {
        tasks: histRes && histRes.success ? histRes.data || [] : undefined,
        queue: qRes && qRes.success && qRes.data ? qRes.data : undefined,
      }
    },
    subscribeEvent: onEvent,
    pollIntervalMs: 3000,
    maxLogs: 500,
    onPollTick: async (ctx) => {
      await ctx.fetchHistory()
      const focusId = ctx.activeTaskId.value
      if (!focusId) return
      const matched = ctx.historyTasks.value.find((t) => t.task_id === focusId)
      if (
        matched &&
        (matched.status === 'completed' || matched.status === 'failed' || matched.status === 'cancelled') &&
        ctx.currentTask.value?.task_id === focusId &&
        ctx.currentTask.value.status !== matched.status
      ) {
        ctx.isRunning.value = false
        ctx.currentTask.value.status = matched.status
        ctx.currentTask.value.current_step = matched.current_step || ctx.currentTask.value.current_step
        if (matched.status === 'completed') {
          await loadTaskResult(focusId)
        }
      }
    },
    onWsEvent: (eventType, rawData, ctx) => {
      if (!rawData) return

      if (eventType === 'annotation_queue_status') {
        ctx.syncQueueSnapshot(rawData as AnnotationQueueStatus)
      } else if (eventType === 'annotation_progress') {
        const payload = rawData as ProgressEventPayload
        const isFocus = ctx.currentTask.value && ctx.currentTask.value.task_id === payload.task_id
        if (isFocus && ctx.currentTask.value && !ctx.isTerminal(ctx.currentTask.value.status)) {
          ctx.currentTask.value.status = 'running'
          ctx.currentTask.value.progress = Math.max(ctx.currentTask.value.progress || 0, payload.progress)
          ctx.currentTask.value.current_step = payload.current_step
          ctx.isRunning.value = true
          if (payload.log) {
            ctx.appendLog(`[${new Date().toLocaleTimeString()}] ${payload.log}`)
          }
        }
        const match = ctx.historyTasks.value.find((t) => t.task_id === payload.task_id)
        if (match && !ctx.isTerminal(match.status)) {
          match.progress = Math.max(match.progress || 0, payload.progress)
          match.current_step = payload.current_step
          if (payload.progress < 100) {
            match.status = 'running'
          }
        }
        if (payload.progress >= 100) {
          if (ctx.activeTaskId.value === payload.task_id || ctx.currentTask.value?.task_id === payload.task_id) {
            void loadTaskResult(payload.task_id)
          }
          void ctx.fetchHistory()
        }
      } else if (eventType === 'annotation_completed') {
        const donePayload = rawData as { task_id?: string }
        if (donePayload.task_id) {
          if (ctx.activeTaskId.value === donePayload.task_id || ctx.currentTask.value?.task_id === donePayload.task_id) {
            void loadTaskResult(donePayload.task_id)
          }
        }
        void ctx.fetchHistory()
      } else if (eventType === 'annotation_cancelled') {
        const cancelPayload = rawData as { task_id?: string; message?: string }
        const cid = cancelPayload.task_id
        if (cid) {
          if (ctx.currentTask.value?.task_id === cid) {
            ctx.currentTask.value.status = 'cancelled'
            ctx.currentTask.value.current_step = cancelPayload.message || '已取消'
            ctx.isRunning.value = false
          }
          const match = ctx.historyTasks.value.find((t) => t.task_id === cid)
          if (match) {
            match.status = 'cancelled'
            match.current_step = cancelPayload.message || '已取消'
          }
        }
        void ctx.fetchHistory()
      } else if (eventType === 'annotation_error') {
        const errPayload = rawData as { task_id?: string; error?: string; message?: string }
        const eid = errPayload.task_id
        const msg = errPayload.error || errPayload.message || '执行失败'
        if (eid) {
          if (ctx.currentTask.value?.task_id === eid) {
            ctx.currentTask.value.status = 'failed'
            ctx.currentTask.value.error_msg = msg
            ctx.currentTask.value.current_step = msg
            ctx.isRunning.value = false
          }
          const match = ctx.historyTasks.value.find((t) => t.task_id === eid)
          if (match) {
            match.status = 'failed'
            match.error_msg = msg
            match.current_step = msg
          }
        }
        void ctx.fetchHistory()
      }
    },
  })

  const {
    isRunning,
    isEngineBusy,
    currentTask,
    historyTasks,
    activeTaskId,
    queueStatus,
    error,
    consoleLogs,
    isHistoryLoading,
    fetchHistory,
  } = wb

  const resolvedQueueStatus = computed(() => queueStatus.value)

  async function submitTask(params: AnnotationRunParams) {
    error.value = null
    try {
      const bridge = getBridge()
      const res = (await bridge.run_annotation_task(
        params as unknown as Record<string, unknown>
      )) as unknown as AnnotationSubmitResp | null
      if (!res || !res.success) {
        throw new Error(res?.detail || res?.error || res?.message || '提交失败')
      }

      const newTaskId = res.task_id
      const position = res.position || 1
      const initialStatus = res.status === 'running' ? 'running' : 'queued'
      const pad = (n: number) => n.toString().padStart(2, '0')
      const now = new Date()
      const nowStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`

      const newTaskItem: AnnotationTaskItem = {
        task_id: newTaskId,
        task_name: res.task_name || params.task_name,
        sample_type: params.sample_type,
        engine: params.engine,
        status: initialStatus,
        progress: 0,
        position,
        current_step: initialStatus === 'running' ? '正在启动注释流水线...' : `已进入排队队列 #${position}`,
        created_at: nowStr,
        updated_at: nowStr,
      }

      historyTasks.value = [newTaskItem, ...historyTasks.value.filter((t) => t.task_id !== newTaskId)]
      activeTaskId.value = newTaskId
      currentTask.value = newTaskItem
      isRunning.value = initialStatus === 'running'
      wb.appendLog(
        `[${new Date().toLocaleTimeString()}] 任务已提交至队列，Task ID: ${newTaskId} (排队位次: #${position})`
      )
      await fetchHistory()
      return res
    } catch (e: unknown) {
      error.value = `任务提交失败: ${toErrorMessage(e)}`
      throw e
    }
  }

  async function loadTaskResult(taskId: string) {
    if (!taskId) return
    activeTaskId.value = taskId
    error.value = null

    const existing = historyTasks.value.find((t) => t.task_id === taskId)
    if (existing) {
      const qMatch = queueStatus.value?.waiting_tasks?.find((w) => w.task_id === taskId)
      currentTask.value = {
        ...existing,
        summary: existing.summary || ({} as AnnotationTaskItem['summary']),
        features: existing.features || [],
        safety_audit: existing.safety_audit || ({} as AnnotationTaskItem['safety_audit']),
        position: qMatch?.position || existing.position || 1,
      }
      isRunning.value = existing.status === 'running'
      if (existing.status === 'queued' || existing.status === 'pending') {
        return
      }
    }

    try {
      const bridge = getBridge()
      const res = (await bridge.get_annotation_result(taskId)) as AnnotationResultResp | null
      if (res && res.success && res.data) {
        const data = res.data
        if (!data.summary || typeof data.summary !== 'object') {
          data.summary = {} as AnnotationTaskItem['summary']
        }
        if (!Array.isArray(data.features)) {
          data.features = []
        }
        if (!data.safety_audit || typeof data.safety_audit !== 'object') {
          data.safety_audit = {} as AnnotationTaskItem['safety_audit']
        }

        if (!data.position && queueStatus.value?.waiting_tasks) {
          const qMatch = queueStatus.value.waiting_tasks.find((w) => w.task_id === taskId)
          if (qMatch && typeof qMatch.position === 'number') {
            data.position = qMatch.position
          }
        }
        if (!data.position && existing && existing.position) {
          data.position = existing.position
        }

        if (data.status === 'cancelled' || data.status === 'failed') {
          isRunning.value = false
        } else if (
          data.status === 'completed' ||
          data.progress >= 100 ||
          (data.status !== 'running' && data.status !== 'queued' && data.status !== 'pending' && data.features && data.features.length > 0)
        ) {
          data.status = 'completed'
          isRunning.value = false
        } else if (data.status === 'running') {
          isRunning.value = true
        } else {
          isRunning.value = false
        }
        currentTask.value = data
      }
    } catch (e: unknown) {
      logger.warn(`加载任务结果提示: ${toErrorMessage(e)}`)
    }
  }

  const cancellingTaskIds = new Set<string>()

  async function cancelTask(taskId?: string) {
    const tid = taskId || activeTaskId.value
    if (!tid || cancellingTaskIds.has(tid)) return
    cancellingTaskIds.add(tid)
    error.value = null
    const prevStep = currentTask.value?.task_id === tid ? currentTask.value.current_step : undefined
    if (currentTask.value && currentTask.value.task_id === tid && currentTask.value.status === 'running') {
      currentTask.value.current_step = '正在终止后台注释进程...'
    }
    try {
      const bridge = getBridge()
      const res = (await bridge.cancel_annotation_task(tid)) as {
        success?: boolean
        status?: string
        error?: string
        detail?: string
      } | null
      if (res?.success === false || res?.status === 'not_found') {
        if (currentTask.value && currentTask.value.task_id === tid && prevStep !== undefined) {
          currentTask.value.current_step = prevStep
        }
        error.value = `取消任务失败: ${res?.error || res?.detail || '未找到该任务或无法取消'}`
        return
      }
      wb.appendLog(`[${new Date().toLocaleTimeString()}] 已向任务 ${tid} 发送取消请求并终止后台计算`)
      if (res?.status === 'cancelling') {
        if (currentTask.value && currentTask.value.task_id === tid) {
          currentTask.value.current_step = '正在安全终止任务...'
        }
      } else {
        if (currentTask.value && currentTask.value.task_id === tid) {
          currentTask.value.status = 'cancelled'
          currentTask.value.current_step = '已取消'
          isRunning.value = false
        }
        const match = historyTasks.value.find((t) => t.task_id === tid)
        if (match) {
          match.status = 'cancelled'
          match.current_step = '已取消'
        }
      }
      await fetchHistory()
    } catch (e: unknown) {
      if (currentTask.value && currentTask.value.task_id === tid && prevStep !== undefined) {
        currentTask.value.current_step = prevStep
      }
      error.value = `取消任务异常: ${toErrorMessage(e)}`
      logger.error('取消任务异常:', e)
    } finally {
      cancellingTaskIds.delete(tid)
    }
  }

  async function pauseQueue() {
    error.value = null
    try {
      const bridge = getBridge()
      const res = (await bridge.pause_annotation_queue?.()) as {
        success?: boolean
        error?: string
        detail?: string
        data?: AnnotationQueueStatus
        queue?: AnnotationQueueStatus
      } | null
      if (res?.success === false) {
        error.value = `挂起队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap = res?.data ?? res?.queue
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
      const bridge = getBridge()
      const res = (await bridge.resume_annotation_queue?.()) as {
        success?: boolean
        error?: string
        detail?: string
        data?: AnnotationQueueStatus
        queue?: AnnotationQueueStatus
      } | null
      if (res?.success === false) {
        error.value = `恢复队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap = res?.data ?? res?.queue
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
      const bridge = getBridge()
      await bridge.delete_annotation_task(taskId)
      if (activeTaskId.value === taskId) {
        activeTaskId.value = ''
        currentTask.value = null
        isRunning.value = false
      }
      await fetchHistory()
    } catch (e: unknown) {
      logger.error('删除任务异常:', e)
    }
  }

  async function downloadFile(taskId: string, fileType: string) {
    if (!taskId) return
    const appStore = useAppStore()
    const ext = fileType.toLowerCase()
    const typeNames: Record<string, string> = {
      gbk: 'GenBank 产物 (.gbk)',
      gff: 'GFF3 注释 (.gff)',
      faa: '蛋白质 FASTA (.faa)',
      ffn: '核酸基因 FASTA (.ffn)',
      tsv: 'TSV 功能注释表 (.tsv)',
      json: 'Summary 统计 (.json)',
    }
    const defaultFilename = `${taskId}.${ext}`
    const url = `/api/analysis/annotation/${taskId}/download/${ext}`
    appStore.showNotification(`正在准备下载 ${typeNames[ext] || ext}...`, 'info')
    try {
      const result = await downloadFileFromUrl(url, defaultFilename)
      if (result.success) {
        appStore.showNotification(
          result.savedPath ? `文件已成功保存至: ${result.savedPath}` : `文件已成功下载: ${defaultFilename}`,
          'success'
        )
      } else if (!result.cancelled) {
        appStore.showNotification(`下载失败: ${result.error || '未知错误'}`, 'error')
      }
    } catch (err: unknown) {
      appStore.showNotification(`下载异常: ${toErrorMessage(err)}`, 'error')
    }
  }

  return {
    isRunning,
    isEngineBusy,
    currentTask,
    historyTasks,
    activeTaskId,
    queueStatus: resolvedQueueStatus,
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
    downloadFile,
  }
}
