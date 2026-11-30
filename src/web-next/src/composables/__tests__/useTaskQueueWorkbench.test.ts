import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { defineComponent } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { useTaskQueueWorkbench } from '../useTaskQueueWorkbench'

interface MockTask {
  task_id: string
  status: string
  progress: number
  current_step?: string
  position?: number
}

interface MockQueue {
  is_busy: boolean
  running: string[]
  waiting_tasks: Array<{ task_id: string; position: number }>
}

describe('useTaskQueueWorkbench 共享队列工作台 Composable', () => {
  const wsHandlers: Array<(eventType: string, data: unknown) => void> = []

  function mockSubscribeEvent(handler: (eventType: string, data: unknown) => void) {
    wsHandlers.push(handler)
    return () => {
      const idx = wsHandlers.indexOf(handler)
      if (idx >= 0) wsHandlers.splice(idx, 1)
    }
  }

  beforeEach(() => {
    wsHandlers.length = 0
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  function mountWorkbench(overrides: Record<string, unknown> = {}) {
    let ctx!: ReturnType<typeof useTaskQueueWorkbench<MockTask, MockQueue, { task_id: string }, string>>
    const fetchHistoryAndQueue = vi.fn().mockResolvedValue({
      tasks: [],
      queue: { is_busy: false, running: [], waiting_tasks: [] },
    })
    const fetchTaskResult = vi.fn().mockResolvedValue({ task_id: 'T1' })

    const Comp = defineComponent({
      setup() {
        ctx = useTaskQueueWorkbench<MockTask, MockQueue, { task_id: string }, string>({
          getTaskId: (t) => t.task_id,
          getTaskStatus: (t) => t.status,
          getTaskProgress: (t) => t.progress,
          extractQueueState: (q) => ({
            runningIds: q.running,
            waitingMap: new Map(q.waiting_tasks.map((w) => [w.task_id, w.position])),
          }),
          applyTaskQueueState: (task, state, position) => {
            task.status = state
            if (state === 'queued') {
              task.position = position ?? 1
              task.current_step = `排队中 #${task.position}`
            } else {
              delete task.position
            }
          },
          applyTaskHeal: (task, matched, state) => {
            if (state === 'running') {
              task.status = 'running'
              task.progress = Math.max(task.progress || 0, matched.progress || 0)
              if (!task.current_step || task.current_step.includes('排队')) {
                task.current_step = matched.current_step || '正在运行...'
              }
            } else {
              task.status = matched.status
              task.progress = matched.progress ?? task.progress
              task.current_step = matched.current_step || task.current_step
            }
          },
          isQueueBusyFn: (q, tasks) =>
            Boolean(q?.is_busy) || tasks.some((t) => t.status === 'running' || t.status === 'queued'),
          fetchHistoryAndQueue,
          fetchTaskResult,
          subscribeEvent: mockSubscribeEvent,
          maxLogs: 5,
          pollIntervalMs: 1000,
          ...overrides,
        })
        return () => null
      },
    })

    const wrapper = mount(Comp)
    return { ctx, wrapper, fetchHistoryAndQueue, fetchTaskResult }
  }

  it('不变量1: 提交后若 WS 已抢先推进到 running 且进度 > 0 或终态，晚到 HTTP 响应不得倒退为 queued', async () => {
    const { ctx, wrapper } = mountWorkbench()
    await flushPromises()

    ctx.currentTask.value = {
      task_id: 'T_RACE',
      status: 'running',
      progress: 25,
      current_step: '运行阶段',
    }
    ctx.isRunning.value = true

    const outcome = ctx.resolvePostSubmitStatus({
      taskId: 'T_RACE',
      optimisticQueued: true,
      backendStatus: 'queued',
      backendIsBusy: true,
      queuePosition: 2,
      runningTaskId: 'T_RACE',
    })
    expect(outcome.alreadyTerminal).toBe(false)
    expect(outcome.shouldWaitInQueue).toBe(false)

    ctx.currentTask.value.status = 'completed'
    const terminalOutcome = ctx.resolvePostSubmitStatus({
      taskId: 'T_RACE',
      optimisticQueued: true,
      backendStatus: 'queued',
      backendIsBusy: true,
      queuePosition: 2,
    })
    expect(terminalOutcome.alreadyTerminal).toBe(true)
    expect(terminalOutcome.shouldWaitInQueue).toBe(false)

    wrapper.unmount()
  })

  it('不变量2: 终态锁定 — 已 completed/failed/cancelled/aborted 的任务不被旧排队快照或日志回退', async () => {
    const { ctx, wrapper } = mountWorkbench()
    await flushPromises()

    ctx.historyTasks.value = [
      { task_id: 'T_DONE', status: 'completed', progress: 100, current_step: '已完成' },
      { task_id: 'T_ABORT', status: 'aborted', progress: 40, current_step: '已中止' },
    ]
    ctx.currentTask.value = ctx.historyTasks.value[0]!
    ctx.activeTaskId.value = 'T_DONE'

    ctx.syncQueueSnapshot({
      is_busy: true,
      running: ['T_ABORT'],
      waiting_tasks: [{ task_id: 'T_DONE', position: 1 }],
    })

    expect(ctx.historyTasks.value[0]?.status).toBe('completed')
    expect(ctx.historyTasks.value[1]?.status).toBe('aborted')
    expect(ctx.currentTask.value?.status).toBe('completed')

    ctx.markTaskRunningOnLog('T_DONE')
    expect(ctx.currentTask.value?.status).toBe('completed')
    expect(ctx.isRunning.value).toBe(false)

    wrapper.unmount()
  })

  it('不变量3与4: 未知 task_id 快照触发历史刷新，且日志流与历史自愈可单向拉回 running', async () => {
    const fetchHistoryAndQueue = vi.fn().mockResolvedValue({
      tasks: [
        {
          task_id: 'T_HEAL',
          status: 'running',
          progress: 42,
          current_step: '蛋白同源比对',
        },
      ],
      queue: {
        is_busy: true,
        running: ['T_HEAL'],
        waiting_tasks: [],
      },
    })

    const { ctx, wrapper } = mountWorkbench({ fetchHistoryAndQueue })
    await flushPromises()
    fetchHistoryAndQueue.mockClear()

    ctx.activeTaskId.value = 'T_HEAL'
    ctx.currentTask.value = {
      task_id: 'T_HEAL',
      status: 'queued',
      progress: 0,
      current_step: '排队中 #1',
    }
    ctx.isRunning.value = false

    // 快照中出现本地历史未知的 task_id 时触发 fetchHistory
    ctx.syncQueueSnapshot({
      is_busy: true,
      running: ['T_UNKNOWN'],
      waiting_tasks: [],
    })
    await flushPromises()
    expect(fetchHistoryAndQueue).toHaveBeenCalled()

    // 日志流到达时从 queued 自愈至 running
    ctx.currentTask.value.status = 'queued'
    ctx.isRunning.value = false
    ctx.markTaskRunningOnLog('T_HEAL')
    expect(ctx.currentTask.value.status).toBe('running')
    expect(ctx.isRunning.value).toBe(true)

    // 历史拉取自愈单向推前进度
    ctx.currentTask.value.status = 'queued'
    ctx.isRunning.value = false
    await ctx.fetchHistory()
    expect(ctx.currentTask.value.status).toBe('running')
    expect(ctx.currentTask.value.progress).toBe(42)
    expect(ctx.isRunning.value).toBe(true)

    wrapper.unmount()
  })

  it('不变量5: 日志裁剪上限与定时兜底轮询及卸载清理', async () => {
    vi.useFakeTimers()
    const fetchHistoryAndQueue = vi.fn().mockResolvedValue({
      tasks: [{ task_id: 'T_POLL', status: 'running', progress: 10 }],
      queue: { is_busy: true, running: ['T_POLL'], waiting_tasks: [] },
    })

    const { ctx, wrapper } = mountWorkbench({ fetchHistoryAndQueue })
    await flushPromises()

    for (let i = 1; i <= 8; i++) {
      ctx.appendLog(`line-${i}`)
    }
    expect(ctx.consoleLogs.value).toEqual(['line-4', 'line-5', 'line-6', 'line-7', 'line-8'])

    const callsBefore = fetchHistoryAndQueue.mock.calls.length
    await vi.advanceTimersByTimeAsync(1100)
    expect(fetchHistoryAndQueue.mock.calls.length).toBeGreaterThan(callsBefore)

    const callsAtUnmount = fetchHistoryAndQueue.mock.calls.length
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(2500)
    expect(fetchHistoryAndQueue.mock.calls.length).toBe(callsAtUnmount)
  })
})
