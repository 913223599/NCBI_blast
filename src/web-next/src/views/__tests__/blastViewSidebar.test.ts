import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import BlastView from '../BlastView.vue'
import { useBlastStore } from '../../stores/blast'

let pendingTasksCallback: ((resStr: string) => void) | null = null
const getAllTasksMock = vi.fn((cb: (resStr: string) => void) => {
  pendingTasksCallback = cb
})
const getTaskResultsMock = vi.fn((_taskId: string, cb: (resStr: string) => void) => {
  cb(JSON.stringify({ status: 'done', results: [] }))
})

const mockBridge = {
  get_all_tasks: getAllTasksMock,
  get_task_results: getTaskResultsMock,
  get_blast_status: vi.fn(),
  run_blast_job: vi.fn(),
  open_external_url: vi.fn(),
  get_alignment_visualization_data: vi.fn(),
  get_all_hits_data: vi.fn(),
  rename_task: vi.fn(),
  pause_task: vi.fn(),
  resume_task: vi.fn(),
  stop_task: vi.fn(),
  delete_task: vi.fn(),
  clear_all_history: vi.fn(),
}

vi.mock('../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: vi.fn(() => () => {}),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({
    push: vi.fn(),
  }),
}))

describe('BlastView 侧边栏初始状态与历史异步加载行为', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    pendingTasksCallback = null
    getAllTasksMock.mockClear()
    getTaskResultsMock.mockClear()
  })

  it('进入 BLAST 页面后异步加载历史任务时只静默拉取结果，不自动弹出分析历史侧栏且不重复查询', async () => {
    const wrapper = mount(BlastView, {
      global: {
        stubs: {
          BlastInputPanel: true,
          BlastParamsPanel: true,
          BlastHistoryPanel: true,
          BlastResultsTable: true,
          BlastVisualModal: true,
          BlastDetailDialog: true,
          DiversityAnalysisModal: true,
        },
      },
    })

    // 挂载初期侧栏默认保持收起
    expect(wrapper.find('.blast-sidebar').classes()).toContain('collapsed')
    expect(getAllTasksMock).toHaveBeenCalledTimes(1)

    // 模拟异步历史任务返回
    pendingTasksCallback?.(
      JSON.stringify([
        {
          task_id: 'task_hist_001',
          task_name: '2026-12-01 18:47:07',
          status: 'done',
          progress: 100,
          start_time: '2026-12-01T18:47:07',
        },
      ])
    )
    await flushPromises()

    const blast = useBlastStore()
    expect(blast.activeTaskId).toBe('task_hist_001')
    expect(getTaskResultsMock).toHaveBeenCalledWith('task_hist_001', expect.any(Function))
    // 异步回调后侧栏依然保持收起，不能自动弹出「分析历史」
    expect(wrapper.find('.blast-sidebar').classes()).toContain('collapsed')
    expect(getAllTasksMock).toHaveBeenCalledTimes(1)
  })

  it('用户主动打开序列输入侧栏期间，历史任务异步返回不会强行切换回分析历史；手动点击历史按钮可正常展开收起', async () => {
    const wrapper = mount(BlastView, {
      global: {
        stubs: {
          BlastInputPanel: true,
          BlastParamsPanel: true,
          BlastHistoryPanel: true,
          BlastResultsTable: true,
          BlastVisualModal: true,
          BlastDetailDialog: true,
          DiversityAnalysisModal: true,
        },
      },
    })

    const toolButtons = wrapper.findAll('.tool-btn')
    expect(toolButtons.length).toBe(3)

    // 用户先点「序列输入」展开侧栏
    await toolButtons[0]!.trigger('click')
    expect(wrapper.find('.blast-sidebar').classes()).not.toContain('collapsed')
    expect(toolButtons[0]!.classes()).toContain('active')
    expect(toolButtons[2]!.classes()).not.toContain('active')

    // 此时异步历史返回，不应把「序列输入」顶掉切去「分析历史」
    pendingTasksCallback?.(
      JSON.stringify([
        {
          task_id: 'task_hist_002',
          task_name: '2026-12-02 09:00:00',
          status: 'done',
          progress: 100,
          start_time: '2026-12-02T09:00:00',
        },
      ])
    )
    await flushPromises()

    expect(toolButtons[0]!.classes()).toContain('active')
    expect(toolButtons[2]!.classes()).not.toContain('active')

    // 手动点击「分析历史」可正常切换，再次点击收起
    await toolButtons[2]!.trigger('click')
    expect(toolButtons[2]!.classes()).toContain('active')
    expect(wrapper.find('.blast-sidebar').classes()).not.toContain('collapsed')

    await toolButtons[2]!.trigger('click')
    expect(wrapper.find('.blast-sidebar').classes()).toContain('collapsed')
  })
})
