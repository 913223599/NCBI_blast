/**
 * useTaskQueueWorkbench - 四大分析/组装工作台共享任务队列编排 Composable
 * 统一沉淀历史拉取、队列快照同步、WS 事件订阅、日志裁剪、定时兜底轮询与核心竞态防护：
 * 1. 提交乐观插队后若 WS 已推进至 running(progress>0 或已调度运行)或终态，晚到 HTTP 响应绝不倒退覆盖；
 * 2. 终态锁定（completed / failed / aborted / cancelled 不被迟到排队快照或旧日志回退）；
 * 3. 轮询 + 日志流自愈（聚焦任务滞留 queued/pending 时由运行快照/历史/日志单向推前）；
 * 4. 队列快照出现本地历史未知的 task_id 时自动触发历史刷新；
 * 5. consoleLogs 上限裁剪，防止长时任务内存无限增长。
 */
import { computed, onMounted, onUnmounted, ref, type ComputedRef, type Ref } from 'vue'
import { onEvent as defaultOnEvent } from '../bridge/electron-bridge'
import { createLogger } from '../utils/logger'

const workbenchLog = createLogger('TaskQueueWorkbench')

export const DEFAULT_TERMINAL_STATUSES = new Set([
  'completed',
  'failed',
  'aborted',
  'cancelled',
  'error',
])

export interface ExtractedQueueState {
  runningIds: string[]
  waitingMap: Map<string, number>
}

export interface ResolvePostSubmitOptions {
  taskId: string
  optimisticQueued: boolean
  backendStatus?: string
  backendIsBusy?: boolean
  queuePosition?: number
  runningTaskId?: string | null
}

export interface PostSubmitOutcome {
  shouldWaitInQueue: boolean
  alreadyTerminal: boolean
  alreadyAdvancedToRunning: boolean
}

export interface TaskQueueWorkbenchOptions<TTask, TQueue, TResult, TLog = string> {
  /** 提取任务唯一标识 */
  getTaskId: (task: TTask) => string
  /** 提取任务状态 */
  getTaskStatus: (task: TTask) => string
  /** 提取任务进度 (0-100) */
  getTaskProgress?: (task: TTask) => number
  /** 判断终态（默认 completed / failed / aborted / cancelled / error） */
  isTerminalStatus?: (status: string) => boolean
  /** 提取队列快照中的运行中 ID 列表与排队位次映射 */
  extractQueueState?: (queue: TQueue) => ExtractedQueueState
  /** 将队列快照态（running / queued）同步到单个任务对象 */
  applyTaskQueueState?: (task: TTask, state: 'running' | 'queued', position?: number) => void
  /** 将历史拉取自愈结果合并到聚焦任务对象 */
  applyTaskHeal?: (task: TTask, matched: TTask, targetState: 'running' | 'terminal') => void
  /** 判定引擎/队列是否处于忙碌态 */
  isQueueBusyFn?: (queue: TQueue | null, tasks: TTask[]) => boolean
  /** 拉取历史列表与队列状态 */
  fetchHistoryAndQueue: () => Promise<{ tasks?: TTask[]; queue?: TQueue | null } | void>
  /** 拉取指定任务的完整结果 */
  fetchTaskResult?: (taskId: string) => Promise<TResult | null | void>
  /** WS 事件订阅器（默认 bridge/electron-bridge 的 onEvent，支持注入以保留单测 mock 捕获） */
  subscribeEvent?: (handler: (eventType: string, data: unknown) => void) => () => void
  /** 自定义 WS 事件处理函数 */
  onWsEvent?: (
    eventType: string,
    data: unknown,
    ctx: TaskQueueWorkbenchReturn<TTask, TQueue, TResult, TLog>
  ) => void
  /** 轮询钩子（在定时轮询且满足轮询条件时触发） */
  onPollTick?: (ctx: TaskQueueWorkbenchReturn<TTask, TQueue, TResult, TLog>) => Promise<void> | void
  /** 自定义轮询条件（默认 isRunning || isQueued || isEngineBusy） */
  shouldPoll?: (ctx: TaskQueueWorkbenchReturn<TTask, TQueue, TResult, TLog>) => boolean
  /** 挂载初始化钩子（默认拉取历史与队列） */
  onMountInit?: (ctx: TaskQueueWorkbenchReturn<TTask, TQueue, TResult, TLog>) => Promise<void> | void
  /** 初始队列状态 */
  initialQueueStatus?: TQueue | null
  /** 定时兜底轮询周期 (ms)，设为 0 关闭轮询，默认 3000 */
  pollIntervalMs?: number
  /** 日志保留最大条数，默认 500 */
  maxLogs?: number
  /** 达到上限后截断删除条数（未设置则裁剪至 maxLogs） */
  trimBatch?: number
  /** 日志相邻去重判断 */
  isDuplicateLog?: (last: TLog | undefined, next: TLog) => boolean
}

export interface TaskQueueWorkbenchReturn<TTask, TQueue, TResult, TLog = string> {
  isRunning: Ref<boolean>
  isTaskRunning: ComputedRef<boolean>
  isQueued: ComputedRef<boolean>
  isEngineBusy: ComputedRef<boolean>
  currentTask: Ref<TTask | null>
  resultData: Ref<TResult | null>
  historyTasks: Ref<TTask[]>
  activeTaskId: Ref<string>
  queueStatus: Ref<TQueue | null>
  error: Ref<string | null>
  consoleLogs: Ref<TLog[]>
  isHistoryLoading: Ref<boolean>
  isResultLoading: Ref<boolean>
  isSubmitting: Ref<boolean>
  fetchHistory: () => Promise<void>
  loadTaskResult: (taskId: string) => Promise<TResult | null>
  syncQueueSnapshot: (snap: TQueue) => void
  healFocusTask: (tasks: TTask[], queue: TQueue | null) => void
  markTaskRunningOnLog: (taskId: string, runningStep?: string) => void
  resolvePostSubmitStatus: (opts: ResolvePostSubmitOptions) => PostSubmitOutcome
  appendLog: (entry: TLog) => void
  clearLogs: () => void
  isTerminal: (status?: string | null) => boolean
}

export function useTaskQueueWorkbench<TTask, TQueue, TResult, TLog = string>(
  options: TaskQueueWorkbenchOptions<TTask, TQueue, TResult, TLog>
): TaskQueueWorkbenchReturn<TTask, TQueue, TResult, TLog> {
  const isRunning = ref<boolean>(false)
  const currentTask = ref<TTask | null>(null) as Ref<TTask | null>
  const resultData = ref<TResult | null>(null) as Ref<TResult | null>
  const historyTasks = ref<TTask[]>([]) as Ref<TTask[]>
  const activeTaskId = ref<string>('')
  const queueStatus = ref<TQueue | null>(
    options.initialQueueStatus !== undefined ? options.initialQueueStatus : null
  ) as Ref<TQueue | null>
  const error = ref<string | null>(null)
  const consoleLogs = ref<TLog[]>([]) as Ref<TLog[]>
  const isHistoryLoading = ref<boolean>(false)
  const isResultLoading = ref<boolean>(false)
  const isSubmitting = ref<boolean>(false)

  const maxLogs = options.maxLogs ?? 500
  const pollIntervalMs = options.pollIntervalMs ?? 3000

  function isTerminal(status?: string | null): boolean {
    if (!status) return false
    if (options.isTerminalStatus) return options.isTerminalStatus(status)
    return DEFAULT_TERMINAL_STATUSES.has(status)
  }

  const isTaskRunning = computed(() =>
    currentTask.value ? options.getTaskStatus(currentTask.value) === 'running' : false
  )

  const isQueued = computed(() => {
    if (!currentTask.value) return false
    const st = options.getTaskStatus(currentTask.value)
    return st === 'queued' || st === 'pending'
  })

  const isEngineBusy = computed(() => {
    if (options.isQueueBusyFn) {
      return options.isQueueBusyFn(queueStatus.value, historyTasks.value)
    }
    return historyTasks.value.some((t) => {
      const s = options.getTaskStatus(t)
      return s === 'running' || s === 'queued'
    })
  })

  function appendLog(entry: TLog): void {
    const last = consoleLogs.value[consoleLogs.value.length - 1]
    if (options.isDuplicateLog && options.isDuplicateLog(last, entry)) {
      return
    }
    consoleLogs.value.push(entry)
    if (maxLogs > 0 && consoleLogs.value.length > maxLogs) {
      if (options.trimBatch && options.trimBatch > 0 && options.trimBatch < consoleLogs.value.length) {
        consoleLogs.value.splice(0, options.trimBatch)
      } else {
        consoleLogs.value.splice(0, consoleLogs.value.length - maxLogs)
      }
    }
  }

  function clearLogs(): void {
    consoleLogs.value = []
  }

  function healFocusTask(tasks: TTask[], queue: TQueue | null): void {
    if (!currentTask.value) return
    const focusId = activeTaskId.value || options.getTaskId(currentTask.value)
    const matched = tasks.find((t) => options.getTaskId(t) === focusId)
    if (!matched) return

    const curStatus = options.getTaskStatus(currentTask.value)
    if (isTerminal(curStatus)) return

    const extracted = queue && options.extractQueueState ? options.extractQueueState(queue) : null
    const isQueueRunningFocus = extracted ? extracted.runningIds.includes(focusId) : false
    const waitingPos = extracted ? extracted.waitingMap.get(focusId) : undefined
    const matchedStatus = options.getTaskStatus(matched)

    if (matchedStatus === 'running' || isQueueRunningFocus) {
      isRunning.value = true
      if (options.applyTaskHeal) {
        options.applyTaskHeal(currentTask.value, matched, 'running')
      } else {
        Object.assign(currentTask.value as object, matched as object)
      }
    } else if (waitingPos !== undefined) {
      isRunning.value = false
      options.applyTaskQueueState?.(currentTask.value, 'queued', waitingPos)
    } else if (isTerminal(matchedStatus)) {
      isRunning.value = false
      if (options.applyTaskHeal) {
        options.applyTaskHeal(currentTask.value, matched, 'terminal')
      } else {
        Object.assign(currentTask.value as object, matched as object)
      }
    }
  }

  let pendingMissingFetch = false

  function syncQueueSnapshot(snap: TQueue): void {
    queueStatus.value = snap
    if (!options.extractQueueState) return

    const { runningIds, waitingMap } = options.extractQueueState(snap)
    const runningSet = new Set(runningIds)

    // 不变量4: 队列快照出现本地未知任务，或活跃任务已不在队列快照中时触发历史刷新
    const snapshotIds = [...runningSet, ...waitingMap.keys()]
    const hasMissing = snapshotIds.some(
      (id) => !historyTasks.value.some((t) => options.getTaskId(t) === id)
    )
    const isActiveInQueue = (id: string) => runningSet.has(id) || waitingMap.has(id)
    const hasStaleLocalActive =
      historyTasks.value.some((t) => {
        const st = options.getTaskStatus(t)
        return (st === 'running' || st === 'queued' || st === 'pending') && !isActiveInQueue(options.getTaskId(t))
      }) ||
      Boolean(
        currentTask.value &&
          (() => {
            const curSt = options.getTaskStatus(currentTask.value)
            return (
              (curSt === 'running' || curSt === 'queued' || curSt === 'pending') &&
              !isActiveInQueue(options.getTaskId(currentTask.value))
            )
          })()
      )
    if ((hasMissing || hasStaleLocalActive) && !pendingMissingFetch && !isHistoryLoading.value) {
      pendingMissingFetch = true
      void fetchHistory().finally(() => {
        pendingMissingFetch = false
      })
    }

    // 不变量2: 终态锁定，禁止倒退已终态的任务
    historyTasks.value.forEach((item) => {
      const id = options.getTaskId(item)
      const status = options.getTaskStatus(item)
      if (isTerminal(status)) return

      if (runningSet.has(id)) {
        options.applyTaskQueueState?.(item, 'running')
      } else if (waitingMap.has(id)) {
        options.applyTaskQueueState?.(item, 'queued', waitingMap.get(id) || 1)
      }
    })

    if (currentTask.value) {
      const curId = options.getTaskId(currentTask.value)
      const curStatus = options.getTaskStatus(currentTask.value)
      if (!isTerminal(curStatus)) {
        if (runningSet.has(curId)) {
          options.applyTaskQueueState?.(currentTask.value, 'running')
          isRunning.value = true
        } else if (waitingMap.has(curId)) {
          options.applyTaskQueueState?.(currentTask.value, 'queued', waitingMap.get(curId) || 1)
          isRunning.value = false
        }
      }
    }
  }

  function markTaskRunningOnLog(taskId: string, runningStep?: string): void {
    if (!taskId) return
    if (currentTask.value && options.getTaskId(currentTask.value) === taskId) {
      const curStatus = options.getTaskStatus(currentTask.value)
      if (!isTerminal(curStatus) && (curStatus === 'queued' || curStatus === 'pending')) {
        options.applyTaskQueueState?.(currentTask.value, 'running')
        if (runningStep) {
          const rec = currentTask.value as Record<string, unknown>
          if ('last_step' in rec && (!rec.last_step || String(rec.last_step).includes('排队'))) {
            rec.last_step = runningStep
          } else if ('current_step' in rec && (!rec.current_step || String(rec.current_step).includes('排队'))) {
            rec.current_step = runningStep
          }
        }
        isRunning.value = true
      }
    }

    const matchedHist = historyTasks.value.find((t) => options.getTaskId(t) === taskId)
    if (matchedHist) {
      const hStatus = options.getTaskStatus(matchedHist)
      if (!isTerminal(hStatus) && (hStatus === 'queued' || hStatus === 'pending')) {
        options.applyTaskQueueState?.(matchedHist, 'running')
      }
    }
  }

  function resolvePostSubmitStatus(opts: ResolvePostSubmitOptions): PostSubmitOutcome {
    const target =
      currentTask.value && options.getTaskId(currentTask.value) === opts.taskId
        ? currentTask.value
        : historyTasks.value.find((t) => options.getTaskId(t) === opts.taskId) || null

    const curStatus = target ? options.getTaskStatus(target) : null
    const curProgress = target && options.getTaskProgress ? options.getTaskProgress(target) : 0
    const extracted =
      queueStatus.value && options.extractQueueState
        ? options.extractQueueState(queueStatus.value)
        : null
    const snapshotRunning = extracted ? extracted.runningIds.includes(opts.taskId) : false

    const alreadyTerminal = isTerminal(curStatus)
    const alreadyAdvancedToRunning =
      curStatus === 'running' &&
      (curProgress > 0 || opts.runningTaskId === opts.taskId || snapshotRunning)

    const queuePos = opts.queuePosition ?? 0
    const shouldWaitInQueue =
      !alreadyTerminal &&
      !alreadyAdvancedToRunning &&
      opts.backendStatus !== 'running' &&
      (Boolean(opts.backendIsBusy) ||
        queuePos > 1 ||
        (opts.optimisticQueued && opts.backendStatus === 'queued'))

    return {
      shouldWaitInQueue,
      alreadyTerminal,
      alreadyAdvancedToRunning,
    }
  }

  async function fetchHistory(): Promise<void> {
    isHistoryLoading.value = true
    try {
      const result = await options.fetchHistoryAndQueue()
      if (result && Array.isArray(result.tasks)) {
        historyTasks.value = result.tasks
      }
      if (result && result.queue !== undefined && result.queue !== null) {
        queueStatus.value = result.queue
      }
      healFocusTask(historyTasks.value, queueStatus.value)
    } catch (err: unknown) {
      workbenchLog.warn('拉取任务历史或队列状态失败:', err)
    } finally {
      isHistoryLoading.value = false
    }
  }

  async function loadTaskResult(taskId: string): Promise<TResult | null> {
    if (!taskId || !options.fetchTaskResult) return null
    isResultLoading.value = true
    try {
      const res = await options.fetchTaskResult(taskId)
      if (res !== undefined && res !== null) {
        resultData.value = res
        return res
      }
      return null
    } finally {
      isResultLoading.value = false
    }
  }

  const ctx: TaskQueueWorkbenchReturn<TTask, TQueue, TResult, TLog> = {
    isRunning,
    isTaskRunning,
    isQueued,
    isEngineBusy,
    currentTask,
    resultData,
    historyTasks,
    activeTaskId,
    queueStatus,
    error,
    consoleLogs,
    isHistoryLoading,
    isResultLoading,
    isSubmitting,
    fetchHistory,
    loadTaskResult,
    syncQueueSnapshot,
    healFocusTask,
    markTaskRunningOnLog,
    resolvePostSubmitStatus,
    appendLog,
    clearLogs,
    isTerminal,
  }

  let unsubscribeWs: (() => void) | null = null
  let pollingTimer: ReturnType<typeof setInterval> | null = null

  onMounted(async () => {
    const subscribe = options.subscribeEvent || defaultOnEvent
    if (options.onWsEvent) {
      unsubscribeWs = subscribe((eventType: string, data: unknown) => {
        options.onWsEvent?.(eventType, data, ctx)
      })
    }

    if (options.onMountInit) {
      await options.onMountInit(ctx)
    } else {
      await fetchHistory()
    }

    if (pollIntervalMs > 0) {
      pollingTimer = setInterval(() => {
        const focusStatus = currentTask.value ? options.getTaskStatus(currentTask.value) : ''
        const defaultPoll =
          isRunning.value ||
          focusStatus === 'running' ||
          focusStatus === 'queued' ||
          focusStatus === 'pending' ||
          isEngineBusy.value

        const active = options.shouldPoll ? options.shouldPoll(ctx) : defaultPoll
        if (!active) return

        if (options.onPollTick) {
          void options.onPollTick(ctx)
        } else {
          void fetchHistory()
        }
      }, pollIntervalMs)
    }
  })

  onUnmounted(() => {
    if (unsubscribeWs) {
      unsubscribeWs()
      unsubscribeWs = null
    }
    if (pollingTimer) {
      clearInterval(pollingTimer)
      pollingTimer = null
    }
  })

  return ctx
}
