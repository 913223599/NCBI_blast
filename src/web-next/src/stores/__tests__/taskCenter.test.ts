import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const apiGetMock = vi.fn()
const apiPostMock = vi.fn()
const wsListeners: Array<(eventType: string, data: unknown) => void> = []
const onEventMock = vi.fn((handler: (eventType: string, data: unknown) => void) => {
  wsListeners.push(handler)
  return () => {
    const idx = wsListeners.indexOf(handler)
    if (idx >= 0) wsListeners.splice(idx, 1)
  }
})

vi.mock('../../bridge/httpClient', () => ({
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
}))

vi.mock('../../bridge/wsClient', () => ({
  onEvent: (handler: (eventType: string, data: unknown) => void) => onEventMock(handler),
}))

import { useTaskCenterStore } from '../taskCenter'
import { useBlastStore } from '../blast'

function emitWs(eventType: string, data: unknown): void {
  for (const listener of [...wsListeners]) {
    listener(eventType, data)
  }
}

describe('taskCenter 全局任务中心 Store 测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    apiGetMock.mockReset()
    apiPostMock.mockReset()
    onEventMock.mockClear()
    wsListeners.length = 0
  })

  it('init() 应保持幂等，多次调用仅注册一次 WS 监听器', async () => {
    apiGetMock.mockResolvedValue({})
    const taskCenter = useTaskCenterStore()

    await taskCenter.init()
    await taskCenter.init()

    expect(onEventMock).toHaveBeenCalledTimes(1)
    expect(wsListeners).toHaveLength(1)
  })

  it('refreshAll() 应对 null / undefined / {} / 异常响应保持健壮且不抛错', async () => {
    apiGetMock.mockImplementation((endpoint: string) => {
      if (endpoint === '/api/assembly/queue') return Promise.resolve(null)
      if (endpoint === '/api/analysis/annotation/queue/status') return Promise.resolve(undefined)
      if (endpoint === '/api/analysis/phage_discovery/queue/status') return Promise.resolve({})
      if (endpoint === '/api/analysis/phage_structure/queue/status') return Promise.resolve({ success: false })
      if (endpoint === '/api/analysis/pan_genomics/queue/status') return Promise.reject(new Error('timeout'))
      if (endpoint === '/api/phylo/queue/status') return Promise.resolve({ data: null })
      if (endpoint === '/api/phylo/jobs/active') return Promise.resolve({})
      return Promise.resolve({})
    })

    const taskCenter = useTaskCenterStore()
    await expect(taskCenter.refreshAll()).resolves.toBeUndefined()
    expect(taskCenter.tasks).toEqual([])
    expect(taskCenter.activeCount).toBe(0)
  })

  it('应正确聚合 6 个后端队列与 BLAST Store 任务并计算统计属性', async () => {
    apiGetMock.mockImplementation((endpoint: string) => {
      if (endpoint === '/api/assembly/queue') {
        return Promise.resolve({
          success: true,
          data: {
            running_task: { id: 'asm_1', name: 'SampleA_asm', status: 'running', progress: 42, last_step: 'Unicycler 组装中' },
            waiting_tasks: [{ id: 'asm_2', name: 'SampleB_asm', status: 'queued', progress: 0 }],
          },
        })
      }
      if (endpoint === '/api/analysis/annotation/queue/status') {
        return Promise.resolve({
          success: true,
          data: {
            running_tasks: [{ task_id: 'ann_1', task_name: 'Anno_1', status: 'running', progress: 65, current_step: 'Prokka CDS 预测' }],
            waiting_tasks: [],
          },
        })
      }
      if (endpoint === '/api/analysis/phage_discovery/queue/status') {
        return Promise.resolve({
          running_tasks: [{ task_id: 'pd_1', task_name: 'PhageScan_1', status: 'running', progress: 30, current_step: 'Stage 1.2 推理' }],
          waiting_tasks: [{ task_id: 'pd_2', task_name: 'PhageScan_2', status: 'queued', progress: 0 }],
        })
      }
      if (endpoint === '/api/analysis/phage_structure/queue/status') {
        return Promise.resolve({
          data: {
            running_tasks: [],
            waiting_tasks: [{ task_id: 'ps_1', task_name: 'Struct_1', status: 'queued', progress: 0 }],
          },
        })
      }
      if (endpoint === '/api/analysis/pan_genomics/queue/status') {
        return Promise.resolve({
          success: true,
          data: {
            running_tasks: [{ task_id: 'pg_1', task_name: 'Pan_5strains', status: 'running', progress: 80, current_step: 'ANI 矩阵计算' }],
            waiting_tasks: [],
          },
        })
      }
      if (endpoint === '/api/phylo/queue/status') {
        return Promise.resolve({
          running_jobs: ['phylo_1'],
          queued_jobs: [{ job_id: 'phylo_2', title: 'Tree_2', status: 'pending' }],
        })
      }
      if (endpoint === '/api/phylo/jobs/active') {
        return Promise.resolve({
          jobs: [
            { job_id: 'phylo_1', title: 'Tree_1', status: 'running', progress: 55, message: 'IQ-TREE 建树中' },
          ],
        })
      }
      return Promise.resolve({})
    })

    const blastStore = useBlastStore()
    blastStore.addTask({
      taskId: 'blast_1',
      fileName: '16S_query.fasta',
      status: 'running',
      progress: 50,
      startTime: '2026-11-30T10:00:00Z',
    })

    const taskCenter = useTaskCenterStore()
    await taskCenter.refreshAll()

    expect(taskCenter.runningCount).toBe(6)
    expect(taskCenter.queuedCount).toBe(4)
    expect(taskCenter.activeCount).toBe(10)
    expect(taskCenter.activeTasks).toHaveLength(10)

    const phyloItem = taskCenter.tasks.find((t) => t.uid === 'phylo:phylo_1')
    expect(phyloItem?.name).toBe('Tree_1')
    expect(phyloItem?.progress).toBe(55)
    expect(phyloItem?.stageText).toBe('IQ-TREE 建树中')
    expect(phyloItem?.routePath).toBe('/comparative/phylo')

    const blastItem = taskCenter.tasks.find((t) => t.uid === 'blast:blast_1')
    expect(blastItem?.routePath).toBe('/sequence/blast')
    expect(blastItem?.canCancel).toBe(true)
  })

  it('WS 实时事件应正确驱动进度、完成、失败、取消与队列快照同步', async () => {
    apiGetMock.mockResolvedValue({})
    const taskCenter = useTaskCenterStore()
    await taskCenter.init()

    emitWs('assembly_queue_status', {
      running_tasks: [{ id: 'asm_ws', name: 'WS_Asm', status: 'running', progress: 10, last_step: '初始化' }],
      waiting_tasks: [],
    })
    emitWs('assembly_progress', { task_id: 'asm_ws', progress: 72, step: '组装 Contigs', status: 'running' })

    const asm = taskCenter.tasks.find((t) => t.uid === 'assembly:asm_ws')
    expect(asm?.progress).toBe(72)
    expect(asm?.stageText).toBe('组装 Contigs')

    emitWs('annotation_queue_status', {
      running_tasks: [{ task_id: 'ann_ws', task_name: 'WS_Ann', status: 'running', progress: 5 }],
      waiting_tasks: [],
    })
    emitWs('annotation_progress', { task_id: 'ann_ws', progress: 60, current_step: 'PHROG 注释' })
    expect(taskCenter.tasks.find((t) => t.uid === 'annotation:ann_ws')?.progress).toBe(60)
    emitWs('annotation_completed', { task_id: 'ann_ws' })
    expect(taskCenter.tasks.find((t) => t.uid === 'annotation:ann_ws')?.status).toBe('completed')
    expect(taskCenter.tasks.find((t) => t.uid === 'annotation:ann_ws')?.progress).toBe(100)

    emitWs('phage_discovery_progress', { task_id: 'pd_ws', progress: 45, message: '滑动窗口扫描' })
    expect(taskCenter.tasks.find((t) => t.uid === 'phage_discovery:pd_ws')?.status).toBe('running')
    emitWs('phage_discovery_done', { task_id: 'pd_ws' })
    expect(taskCenter.tasks.find((t) => t.uid === 'phage_discovery:pd_ws')?.status).toBe('completed')

    emitWs('phage_structure_error', { task_id: 'ps_ws', error: '内存不足', status: 'failed' })
    expect(taskCenter.tasks.find((t) => t.uid === 'phage_structure:ps_ws')?.status).toBe('failed')

    emitWs('phylo_stage', { job_id: 'ph_ws', progress: 40, message: 'MAFFT 多序列比对', status: 'running' })
    emitWs('phylo_cancelled', { job_id: 'ph_ws', message: '用户已取消' })
    expect(taskCenter.tasks.find((t) => t.uid === 'phylo:ph_ws')?.status).toBe('cancelled')

    emitWs('pan_genomics_completed', { task_id: 'pg_ws' })
    expect(taskCenter.tasks.find((t) => t.uid === 'pan_genomics:pg_ws')?.status).toBe('completed')

    // clearFinished 仅清理已完成/失败/取消项，保留运行中与排队项
    taskCenter.clearFinished()
    expect(taskCenter.tasks.some((t) => t.uid === 'assembly:asm_ws')).toBe(true)
    expect(taskCenter.tasks.some((t) => t.uid === 'annotation:ann_ws')).toBe(false)
    expect(taskCenter.tasks.some((t) => t.uid === 'phage_discovery:pd_ws')).toBe(false)
    expect(taskCenter.tasks.some((t) => t.uid === 'phage_structure:ps_ws')).toBe(false)
    expect(taskCenter.tasks.some((t) => t.uid === 'phylo:ph_ws')).toBe(false)
    expect(taskCenter.tasks.some((t) => t.uid === 'pan_genomics:pg_ws')).toBe(false)
  })

  it('cancelTask 应按引擎调用对应取消接口并更新状态，drawerOpen 开关应正确切换', async () => {
    apiGetMock.mockResolvedValue({})
    apiPostMock.mockResolvedValue({ success: true })

    const blastStore = useBlastStore()
    blastStore.addTask({
      taskId: 'b_99',
      fileName: 'seq.fasta',
      status: 'running',
      progress: 12,
      startTime: '2026-11-30T10:00:00Z',
    })

    const taskCenter = useTaskCenterStore()
    await taskCenter.init()

    emitWs('assembly_queue_status', {
      running_tasks: [{ id: 'a1', name: 'Asm1', status: 'running', progress: 20 }],
      waiting_tasks: [],
    })
    emitWs('annotation_queue_status', {
      running_tasks: [{ task_id: 'n1', task_name: 'Ann1', status: 'running', progress: 20 }],
      waiting_tasks: [],
    })
    emitWs('phage_discovery_queue_update', {
      running_tasks: [{ task_id: 'd1', task_name: 'Pd1', status: 'running', progress: 20 }],
      waiting_tasks: [],
    })
    emitWs('phage_structure_queue_update', {
      running_tasks: [{ task_id: 's1', task_name: 'Ps1', status: 'running', progress: 20 }],
      waiting_tasks: [],
    })
    emitWs('pan_genomics_queue_update', {
      running_tasks: [{ task_id: 'g1', task_name: 'Pg1', status: 'running', progress: 20 }],
      waiting_tasks: [],
    })
    emitWs('phylo_queue_update', {
      running_jobs: ['y1'],
      queued_jobs: [],
    })

    const items = [...taskCenter.tasks]
    for (const item of items) {
      await taskCenter.cancelTask(item)
    }

    expect(apiPostMock).toHaveBeenCalledWith('/api/assembly/stop/a1')
    expect(apiPostMock).toHaveBeenCalledWith('/api/analysis/annotation/n1/cancel')
    expect(apiPostMock).toHaveBeenCalledWith('/api/analysis/phage_discovery/d1/cancel')
    expect(apiPostMock).toHaveBeenCalledWith('/api/analysis/phage_structure/s1/cancel')
    expect(apiPostMock).toHaveBeenCalledWith('/api/analysis/pan_genomics/g1/cancel')
    expect(apiPostMock).toHaveBeenCalledWith('/api/phylo/jobs/y1/cancel')
    expect(apiPostMock).toHaveBeenCalledWith('/api/blast/stop/b_99')

    expect(taskCenter.activeCount).toBe(0)

    expect(taskCenter.drawerOpen).toBe(false)
    taskCenter.openDrawer()
    expect(taskCenter.drawerOpen).toBe(true)
    taskCenter.toggleDrawer()
    expect(taskCenter.drawerOpen).toBe(false)
    taskCenter.closeDrawer()
    expect(taskCenter.drawerOpen).toBe(false)
  })

  it('终态保护：任务已完成/失败/取消后，迟到的 running 进度或陈旧队列快照不得回退状态', async () => {
    apiGetMock.mockResolvedValue({})
    const taskCenter = useTaskCenterStore()
    await taskCenter.init()

    emitWs('assembly_progress', { task_id: 'asm_race', progress: 60, step: 'K-mer 建图', status: 'running' })
    emitWs('assembly_progress', { task_id: 'asm_race', progress: 100, step: '组装完成', status: 'success' })
    expect(taskCenter.tasks.find((t) => t.uid === 'assembly:asm_race')?.status).toBe('completed')
    expect(taskCenter.tasks.find((t) => t.uid === 'assembly:asm_race')?.canCancel).toBe(false)

    // 模拟 broadcast_sync 跨线程乱序：迟到的 100% running 包
    emitWs('assembly_progress', { task_id: 'asm_race', progress: 100, step: '组装完成', status: 'running' })
    const afterLateProgress = taskCenter.tasks.find((t) => t.uid === 'assembly:asm_race')
    expect(afterLateProgress?.status).toBe('completed')
    expect(afterLateProgress?.canCancel).toBe(false)
    expect(afterLateProgress?.progress).toBe(100)

    // 模拟竞态窗口内仍包含该任务的陈旧队列快照
    emitWs('assembly_queue_status', {
      running_tasks: [{ id: 'asm_race', name: '1_asm', status: 'running', progress: 100, last_step: '组装完成' }],
      waiting_tasks: [],
    })
    const afterStaleSnap = taskCenter.tasks.find((t) => t.uid === 'assembly:asm_race')
    expect(afterStaleSnap?.status).toBe('completed')
    expect(afterStaleSnap?.canCancel).toBe(false)
    expect(taskCenter.runningCount).toBe(0)
  })

  it('打开任务中心抽屉时应自动触发一次 refreshAll 同步最新状态', async () => {
    apiGetMock.mockResolvedValue({})
    const taskCenter = useTaskCenterStore()
    expect(apiGetMock).toHaveBeenCalledTimes(0)

    taskCenter.openDrawer()
    await vi.waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    await vi.waitFor(() => expect(taskCenter.isRefreshing).toBe(false))

    apiGetMock.mockClear()
    taskCenter.closeDrawer()
    taskCenter.toggleDrawer()
    await vi.waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    await vi.waitFor(() => expect(taskCenter.isRefreshing).toBe(false))

    // 空对象 {}（缺少队列字段）不应把活跃任务误标为 completed
    await taskCenter.init()
    emitWs('assembly_progress', { task_id: 'asm_keep', progress: 30, step: '建图中', status: 'running' })
    await taskCenter.refreshAll()
    expect(taskCenter.tasks.find((t) => t.uid === 'assembly:asm_keep')?.status).toBe('running')
  })
})
