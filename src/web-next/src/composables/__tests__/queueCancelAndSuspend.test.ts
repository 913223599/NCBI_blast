import { describe, it, expect, beforeEach, vi } from 'vitest'
import { defineComponent } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

type WsListener = (eventType: string, data: unknown) => void

const wsListeners: WsListener[] = []
const apiGetMock = vi.fn()
const apiPostMock = vi.fn()
const apiDeleteMock = vi.fn()

const mockBridge = {
  get_annotation_history: vi.fn(),
  get_annotation_result: vi.fn(),
  get_annotation_queue_status: vi.fn(),
  run_annotation_task: vi.fn(),
  cancel_annotation_task: vi.fn(),
  delete_annotation_task: vi.fn(),
  pause_annotation_queue: vi.fn(),
  resume_annotation_queue: vi.fn(),
  get_phage_discovery_models: vi.fn(),
  get_phage_discovery_history: vi.fn(),
  get_phage_discovery_queue_status: vi.fn(),
  cancel_phage_discovery_task: vi.fn(),
  pause_phage_discovery_queue: vi.fn(),
  resume_phage_discovery_queue: vi.fn(),
  get_phage_structure_capabilities: vi.fn(),
  get_phage_structure_sources: vi.fn(),
  get_phage_structure_history: vi.fn(),
  get_phage_structure_queue_status: vi.fn(),
  cancel_phage_structure_task: vi.fn(),
  pause_phage_structure_queue: vi.fn(),
  resume_phage_structure_queue: vi.fn(),
}

vi.mock('../../bridge/httpClient', () => ({
  API_BASE: '',
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
  apiDelete: (...args: unknown[]) => apiDeleteMock(...args),
}))

vi.mock('../../bridge/wsClient', () => ({
  onEvent: (handler: WsListener) => {
    wsListeners.push(handler)
    return () => {
      const idx = wsListeners.indexOf(handler)
      if (idx >= 0) wsListeners.splice(idx, 1)
    }
  },
}))

vi.mock('../../bridge/electron-bridge', () => ({
  API_BASE: '',
  getBridge: () => mockBridge,
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
  apiDelete: (...args: unknown[]) => apiDeleteMock(...args),
  onEvent: (handler: WsListener) => {
    wsListeners.push(handler)
    return () => {
      const idx = wsListeners.indexOf(handler)
      if (idx >= 0) wsListeners.splice(idx, 1)
    }
  },
}))

vi.mock('../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: (handler: WsListener) => {
    wsListeners.push(handler)
    return () => {
      const idx = wsListeners.indexOf(handler)
      if (idx >= 0) wsListeners.splice(idx, 1)
    }
  },
}))

vi.mock('../../utils/fileDownloader', () => ({
  downloadFileFromUrl: vi.fn(),
}))

vi.mock('../../locales', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}))

import { useTaskQueueWorkbench } from '../useTaskQueueWorkbench'
import { useAssembly } from '../../views/Assembly/composables/useAssembly'
import { useAnnotation } from '../../views/Analysis/modules/annotation/composables/useAnnotation'
import { usePhageDiscovery } from '../../views/Analysis/modules/phage_discovery/composables/usePhageDiscovery'
import { usePhageStructure } from '../../views/Analysis/modules/phage_structure/composables/usePhageStructure'
import { useBlastStore } from '../../stores/blast'
import { useTaskCenterStore } from '../../stores/taskCenter'
import { usePhyloStore } from '../../modules/phylo/stores/usePhyloStore'
import { phyloApi } from '../../modules/phylo/api/phyloApi'
import BlastHistoryPanel from '../../components/blast/BlastHistoryPanel.vue'

function emitWs(eventType: string, data: unknown): void {
  for (const listener of [...wsListeners]) {
    listener(eventType, data)
  }
}

describe('队列取消、状态恢复与挂起全链路回归测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    wsListeners.length = 0
    vi.clearAllMocks()
  })

  it('useTaskQueueWorkbench 支持 pending 判定与缺失活跃任务时自动刷新历史', async () => {
    interface Item {
      id: string
      status: string
      progress: number
      position?: number
    }
    interface Snap {
      is_busy: boolean
      running: string[]
      waiting_tasks: Array<{ task_id: string; position: number }>
    }

    const fetchHistoryAndQueue = vi
      .fn()
      .mockResolvedValueOnce({
        tasks: [{ id: 'T_PEND', status: 'pending', progress: 0 }],
        queue: {
          is_busy: true,
          running: [],
          waiting_tasks: [{ task_id: 'T_PEND', position: 2 }],
        },
      })
      .mockResolvedValueOnce({
        tasks: [{ id: 'T_PEND', status: 'cancelled', progress: 0 }],
        queue: { is_busy: false, running: [], waiting_tasks: [] },
      })

    let ctx!: ReturnType<typeof useTaskQueueWorkbench<Item, Snap, { id: string }, string>>
    const Comp = defineComponent({
      setup() {
        ctx = useTaskQueueWorkbench<Item, Snap, { id: string }, string>({
          getTaskId: (t) => t.id,
          getTaskStatus: (t) => t.status,
          getTaskProgress: (t) => t.progress,
          extractQueueState: (q) => ({
            runningIds: q.running,
            waitingMap: new Map(q.waiting_tasks.map((w) => [w.task_id, w.position])),
          }),
          applyTaskQueueState: (task, state, position) => {
            task.status = state
            if (position !== undefined) task.position = position
          },
          isQueueBusyFn: (q, tasks) =>
            Boolean(q?.is_busy) ||
            tasks.some((t) => ['running', 'queued', 'pending'].includes(t.status)),
          fetchHistoryAndQueue,
          fetchTaskResult: vi.fn().mockResolvedValue({ id: 'T_PEND' }),
          subscribeEvent: (h) => {
            wsListeners.push(h)
            return () => {}
          },
          pollIntervalMs: 5000,
        })
        return () => null
      },
    })

    const wrapper = mount(Comp)
    await flushPromises()
    ctx.currentTask.value = ctx.historyTasks.value[0] ?? null
    ctx.activeTaskId.value = 'T_PEND'

    expect(ctx.isQueued.value).toBe(true)

    ctx.syncQueueSnapshot({ is_busy: false, running: [], waiting_tasks: [] })
    await flushPromises()
    expect(fetchHistoryAndQueue).toHaveBeenCalledTimes(2)
    expect(ctx.historyTasks.value[0]?.status).toBe('cancelled')

    wrapper.unmount()
  })

  it('useAssembly: 取消遇到 not_found 时报错不伪造终态，且挂起/恢复正确同步状态', async () => {
    let asmPaused = false
    apiGetMock.mockImplementation((url: string) => {
      if (url === '/api/assembly/history') {
        return Promise.resolve({
          data: [{ id: 'ASM_Q1', name: 'A1', status: 'queued', progress: 0 }],
        })
      }
      if (url === '/api/assembly/queue') {
        return Promise.resolve({
          running_task: null,
          waiting_count: asmPaused ? 1 : 0,
          waiting_tasks: asmPaused ? [{ id: 'ASM_Q1', name: 'A1', status: 'queued', progress: 0 }] : [],
          is_busy: asmPaused,
          is_paused: asmPaused,
          paused: asmPaused,
        })
      }
      return Promise.resolve({})
    })

    let state!: ReturnType<typeof useAssembly>
    const Comp = defineComponent({
      setup() {
        state = useAssembly()
        return () => null
      },
    })
    const wrapper = mount(Comp)
    await flushPromises()
    state.currentTask.value = state.historyTasks.value[0] ?? null

    apiPostMock.mockResolvedValueOnce({ success: false, status: 'not_found', error: '目标不存在' })
    await state.cancelTask('ASM_Q1')
    expect(state.error.value).toContain('目标不存在')
    expect(state.currentTask.value?.status).toBe('queued')

    asmPaused = true
    apiPostMock.mockResolvedValueOnce({
      success: true,
      running_task: null,
      waiting_count: 1,
      waiting_tasks: [{ id: 'ASM_Q1', name: 'A1', status: 'queued', progress: 0 }],
      is_busy: true,
      is_paused: true,
      paused: true,
    })
    await state.pauseQueue()
    expect(state.queueStatus.value?.is_paused).toBe(true)
    expect(state.isEngineBusy.value).toBe(true)

    asmPaused = false
    apiPostMock.mockResolvedValueOnce({
      success: true,
      running_task: null,
      waiting_count: 0,
      waiting_tasks: [],
      is_busy: false,
      is_paused: false,
      paused: false,
    })
    await state.resumeQueue()
    expect(state.queueStatus.value?.is_paused).toBe(false)

    wrapper.unmount()
  })

  it('useAnnotation: 处理 annotation_cancelled/error、挂起恢复与取消失败提示', async () => {
    let annoPaused = false
    mockBridge.get_annotation_history.mockResolvedValue({
      success: true,
      data: [{ task_id: 'AN_1', task_name: 'Anno1', sample_type: 'PHAGE', engine: 'auto', status: 'queued', progress: 0 }],
    })
    mockBridge.get_annotation_queue_status.mockImplementation(() =>
      Promise.resolve({
        success: true,
        data: {
          is_busy: true,
          is_paused: annoPaused,
          waiting_count: 1,
          waiting_tasks: [{ task_id: 'AN_1', task_name: 'Anno1', position: 1 }],
          current_task: null,
          queue_size: 1,
        },
      })
    )

    let state!: ReturnType<typeof useAnnotation>
    const Comp = defineComponent({
      setup() {
        state = useAnnotation()
        return () => null
      },
    })
    const wrapper = mount(Comp)
    await flushPromises()
    state.activeTaskId.value = 'AN_1'
    state.currentTask.value = state.historyTasks.value[0] ?? null

    mockBridge.cancel_annotation_task.mockResolvedValueOnce({
      success: false,
      status: 'not_found',
      error: '任务不在队列中',
    })
    await state.cancelTask('AN_1')
    expect(state.error.value).toContain('任务不在队列中')
    expect(state.currentTask.value?.status).toBe('queued')

    annoPaused = true
    mockBridge.pause_annotation_queue.mockResolvedValueOnce({
      success: true,
      data: {
        is_busy: true,
        is_paused: true,
        waiting_count: 1,
        waiting_tasks: [{ task_id: 'AN_1', task_name: 'Anno1', position: 1 }],
        current_task: null,
        queue_size: 1,
      },
    })
    await state.pauseQueue()
    expect(state.queueStatus.value?.is_paused).toBe(true)

    emitWs('annotation_cancelled', { task_id: 'AN_1', message: '排队取消' })
    await flushPromises()
    expect(state.currentTask.value?.status).toBe('cancelled')

    state.currentTask.value = {
      task_id: 'AN_2',
      task_name: 'Anno2',
      sample_type: 'PHAGE',
      engine: 'auto',
      status: 'running',
      progress: 30,
      created_at: '',
      updated_at: '',
    }
    emitWs('annotation_error', { task_id: 'AN_2', error: '异常中断' })
    await flushPromises()
    expect(state.currentTask.value?.status).toBe('failed')
    expect(state.currentTask.value?.error_msg).toBe('异常中断')

    // 加载磁盘残留 features 的已取消任务时，状态必须维持 cancelled，绝不误改写为 completed
    mockBridge.get_annotation_result.mockResolvedValueOnce({
      success: true,
      data: {
        task_id: 'AN_CANCELLED_WITH_PARTIAL',
        task_name: 'PartialCancelled',
        sample_type: 'PHAGE',
        engine: 'pharokka',
        status: 'cancelled',
        progress: 40,
        current_step: '已取消',
        features: [{ id: 'F1', locus_tag: 'A_001', feature_type: 'CDS', start: 1, end: 300, strand: '+', length_bp: 300, product: 'hypothetical protein' }],
        summary: {},
        created_at: '',
        updated_at: '',
      },
    })
    await state.loadTaskResult('AN_CANCELLED_WITH_PARTIAL')
    expect(state.currentTask.value?.status).toBe('cancelled')
    expect(state.isRunning.value).toBe(false)

    wrapper.unmount()
  })

  it('usePhageDiscovery 与 usePhageStructure: 支持挂起恢复扁平快照与失败报错', async () => {
    let pdPaused = false
    let psPaused = false
    mockBridge.get_phage_discovery_history.mockResolvedValue({ tasks: [] })
    mockBridge.get_phage_discovery_queue_status.mockImplementation(() =>
      Promise.resolve({
        max_workers: 1,
        is_busy: pdPaused,
        is_paused: pdPaused,
        paused: pdPaused,
        running: [],
        queued: pdPaused ? ['PD_Q1'] : [],
        running_count: 0,
        queued_count: pdPaused ? 1 : 0,
      })
    )
    mockBridge.get_phage_structure_history.mockResolvedValue({ tasks: [] })
    mockBridge.get_phage_structure_queue_status.mockImplementation(() =>
      Promise.resolve({
        max_workers: 1,
        is_busy: psPaused,
        is_paused: psPaused,
        paused: psPaused,
        running: [],
        queued: psPaused ? ['PS_Q1'] : [],
        running_count: 0,
        queued_count: psPaused ? 1 : 0,
      })
    )

    let pdState!: ReturnType<typeof usePhageDiscovery>
    let psState!: ReturnType<typeof usePhageStructure>
    const Comp = defineComponent({
      setup() {
        pdState = usePhageDiscovery()
        psState = usePhageStructure()
        return () => null
      },
    })
    const wrapper = mount(Comp)
    await flushPromises()

    mockBridge.cancel_phage_discovery_task.mockResolvedValueOnce({
      success: false,
      status: 'not_found',
      error: '不存在的扫描任务',
    })
    await pdState.cancelTask('PD_GHOST')
    expect(pdState.errorMsg.value).toContain('不存在的扫描任务')

    pdPaused = true
    mockBridge.pause_phage_discovery_queue.mockResolvedValueOnce({
      success: true,
      max_workers: 1,
      is_busy: true,
      is_paused: true,
      paused: true,
      running: [],
      queued: ['PD_Q1'],
      running_count: 0,
      queued_count: 1,
    })
    await pdState.pauseQueue()
    expect(pdState.queueStatus.value.is_paused).toBe(true)
    expect(pdState.isQueueBusy.value).toBe(true)

    psPaused = true
    mockBridge.pause_phage_structure_queue.mockResolvedValueOnce({
      success: true,
      max_workers: 1,
      is_busy: true,
      is_paused: true,
      paused: true,
      running: [],
      queued: ['PS_Q1'],
      running_count: 0,
      queued_count: 1,
    })
    await psState.pauseQueue()
    expect(psState.queueStatus.value.is_paused).toBe(true)
    expect(psState.isQueueBusy.value).toBe(true)

    wrapper.unmount()
  })

  it('BlastHistoryPanel 针对 pending 排队任务提供挂起与取消按钮', async () => {
    const blast = useBlastStore()
    blast.tasks = [
      {
        taskId: 'BL_PEND',
        taskName: 'PendingBlast',
        status: 'pending',
        progress: 0,
        startTime: '2026-01-01 00:00:00',
        results: [],
      },
    ]

    const wrapper = mount(BlastHistoryPanel, {
      props: {
        editingTaskId: null,
        editName: '',
      },
    })

    const pauseBtn = wrapper.find('button[title="挂起排队"]')
    const cancelBtn = wrapper.find('button[title="取消"]')
    expect(pauseBtn.exists()).toBe(true)
    expect(cancelBtn.exists()).toBe(true)

    await pauseBtn.trigger('click')
    await cancelBtn.trigger('click')
    expect(wrapper.emitted('pauseTask')?.[0]?.[0]).toBe('BL_PEND')
    expect(wrapper.emitted('stopTask')?.[0]?.[0]).toBe('BL_PEND')

    wrapper.unmount()
  })

  it('usePhyloStore 排队提交不覆盖当前活跃任务并支持取消排队项', async () => {
    const store = usePhyloStore()
    store.profile = {
      sequence_count: 4,
      min_len: 100,
      max_len: 500,
      avg_len: 300,
      seq_type: 'nt',
      recommended_track: 'gene',
      has_aligned_same_length: false,
      warnings: [],
    } as never
    store.workbenchMode = 'general'
    store.activeJob = {
      job_id: 'PHY_RUN',
      title: 'Running',
      status: 'running',
      resolved_track: 'gene',
      config: { ...store.config },
      profile: null,
      stages: [],
      progress: 40,
      current_stage: 'msa',
      message: '',
      error: null,
      created_at: 100,
      started_at: 101,
      finished_at: null,
      elapsed_sec: 10,
      newick: null,
      metrics: null,
      job_dir: '',
      artifacts: {},
    }

    const submitSpy = vi.spyOn(phyloApi, 'submitJob').mockResolvedValueOnce({
      ...store.activeJob,
      job_id: 'PHY_Q2',
      title: 'Queued2',
      status: 'pending',
      queue_position: 2,
      progress: 0,
    })
    const cancelSpy = vi.spyOn(phyloApi, 'cancelJob').mockResolvedValueOnce()
    const listSpy = vi.spyOn(phyloApi, 'listJobs').mockResolvedValue([])
    const queueSpy = vi.spyOn(phyloApi, 'getQueueStatus').mockResolvedValue({
      max_concurrent_jobs: 1,
      max_queue_size: 20,
      is_busy: true,
      running_count: 1,
      queued_count: 0,
      running_jobs: [],
      queued_jobs: [],
    })

    await store.startAnalysis()
    expect(submitSpy).toHaveBeenCalledTimes(1)
    expect(store.activeJob?.job_id).toBe('PHY_RUN')
    expect(store.queuedJobs.map((q) => q.job_id)).toContain('PHY_Q2')

    await store.cancelJobById('PHY_Q2')
    expect(cancelSpy).toHaveBeenCalledWith('PHY_Q2')
    expect(store.queuedJobs).toHaveLength(0)

    submitSpy.mockRestore()
    cancelSpy.mockRestore()
    listSpy.mockRestore()
    queueSpy.mockRestore()
  })

  it('taskCenter 处理 annotation_cancelled/error 且识别 not_found 取消失败', async () => {
    apiGetMock.mockResolvedValue({})
    const tc = useTaskCenterStore()
    await tc.init()

    emitWs('annotation_progress', { task_id: 'TC_A1', progress: 20, current_step: 'orf' })
    expect(tc.tasks.find((t) => t.taskId === 'TC_A1')?.status).toBe('running')

    emitWs('annotation_cancelled', { task_id: 'TC_A1', message: '已被用户取消' })
    expect(tc.tasks.find((t) => t.taskId === 'TC_A1')?.status).toBe('cancelled')

    emitWs('annotation_error', { task_id: 'TC_A2', error: '注释器错误' })
    expect(tc.tasks.find((t) => t.taskId === 'TC_A2')?.status).toBe('failed')

    apiPostMock.mockResolvedValueOnce({ status: 'not_found', error: '任务已消失' })
    const ok = await tc.cancelTask({
      uid: 'annotation:TC_GHOST',
      engine: 'annotation',
      taskId: 'TC_GHOST',
      title: 'Ghost',
      status: 'queued',
      progress: 0,
      stageText: '排队',
      updatedAt: Date.now(),
      routePath: '/analysis',
      canCancel: true,
    })
    expect(ok).toBe(false)
    expect(tc.lastError).toBe('任务已消失')
  })
})
