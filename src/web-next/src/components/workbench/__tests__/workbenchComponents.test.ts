import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../../utils/clipboard', () => ({
  copyTextToClipboard: vi.fn().mockResolvedValue(true),
}))

import { copyTextToClipboard } from '../../../utils/clipboard'
import {
  WorkbenchHistoryCard,
  WorkbenchHistoryList,
  WorkbenchProgressCard,
  WorkbenchQueueCard,
} from '../index'

describe('工作台模式组件库 (components/workbench)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('WorkbenchQueueCard 应展示位次、挂起态、详情网格并触发取消/挂起/恢复/新建事件', async () => {
    const wrapper = mount(WorkbenchQueueCard, {
      props: {
        title: '拼接任务正在排队中',
        pausedTitle: '拼接任务已挂起等待',
        taskName: 'HP75_5_asm',
        position: 2,
        isPaused: false,
        runningTask: { id: 'T_RUN', name: 'Running_Strain' },
        canViewRunning: true,
        details: [
          { label: '任务 ID', value: 'ASM_002', mono: true },
          { label: '引擎', value: 'NGCS' },
        ],
      },
    })

    expect(wrapper.text()).toContain('HP75_5_asm')
    expect(wrapper.text()).toContain('#2')
    expect(wrapper.text()).toContain('Running_Strain')
    expect(wrapper.text()).toContain('ASM_002')

    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    await wrapper.find('[data-testid="wb-queue-view-running"]').trigger('click')
    expect(wrapper.emitted('view-task')?.[0]).toEqual(['T_RUN'])

    await wrapper.find('[data-testid="wb-queue-pause-toggle"]').trigger('click')
    expect(wrapper.emitted('pause')).toBeTruthy()

    await wrapper.setProps({ isPaused: true })
    expect(wrapper.text()).toContain('拼接任务已挂起等待')
    await wrapper.find('[data-testid="wb-queue-pause-toggle"]').trigger('click')
    expect(wrapper.emitted('resume')).toBeTruthy()

    await wrapper.find('[data-testid="wb-queue-cancel"]').trigger('click')
    expect(wrapper.emitted('cancel')).toBeTruthy()

    await wrapper.find('[data-testid="wb-queue-new"]').trigger('click')
    expect(wrapper.emitted('new-task')).toBeTruthy()
  })

  it('WorkbenchProgressCard 应展示进度条、阶段步骤、日志滚动与复制日志并支持中止/查看结果', async () => {
    const wrapper = mount(WorkbenchProgressCard, {
      props: {
        title: '注释分析管线执行中',
        taskId: 'ANNO_99',
        progress: 55,
        currentStep: '正在执行 PHROGs 比对',
        phases: [
          { id: 1, name: '质控', startAt: 0, doneAt: 30 },
          { id: 2, name: '比对', startAt: 30, doneAt: 80 },
          { id: 3, name: '汇总', startAt: 80, doneAt: 100 },
        ],
        logs: [
          { time: '12:00:01', line: '启动管线' },
          { time: '12:00:05', line: '比对完成 55%' },
        ],
        showCopyLogs: true,
        showNewTask: true,
      },
    })

    expect(wrapper.text()).toContain('55%')
    expect(wrapper.text()).toContain('正在执行 PHROGs 比对')
    expect(wrapper.findAll('.wb-phase-item')).toHaveLength(3)
    expect(wrapper.findAll('.wb-phase-item.is-done')).toHaveLength(1)
    expect(wrapper.findAll('.wb-phase-item.is-current')).toHaveLength(1)
    expect(wrapper.findAll('.wb-log-row')).toHaveLength(2)

    await wrapper.find('[data-testid="wb-progress-copy-logs"]').trigger('click')
    await flushPromises()
    expect(copyTextToClipboard).toHaveBeenCalledTimes(1)

    await wrapper.find('[data-testid="wb-progress-cancel"]').trigger('click')
    expect(wrapper.emitted('cancel')).toBeTruthy()

    await wrapper.setProps({ completed: true, progress: 100 })
    await wrapper.find('[data-testid="wb-progress-view-results"]').trigger('click')
    expect(wrapper.emitted('view-results')).toBeTruthy()
  })

  it('WorkbenchHistoryList 与 WorkbenchHistoryCard 应提供搜索、排序、刷新、空态与运行态迷你进度条', async () => {
    const emptyWrap = mount(WorkbenchHistoryList, {
      props: {
        count: 0,
        search: '',
        showSearch: true,
        showSort: true,
        sortOrder: 'desc',
        emptyTitle: '暂无历史记录',
      },
    })
    expect(emptyWrap.text()).toContain('暂无历史记录')
    await emptyWrap.find('[data-testid="wb-history-sort-btn"]').trigger('click')
    expect(emptyWrap.emitted('toggle-sort')).toBeTruthy()
    await emptyWrap.find('[data-testid="wb-history-refresh-btn"]').trigger('click')
    expect(emptyWrap.emitted('refresh')).toBeTruthy()

    const card = mount(WorkbenchHistoryCard, {
      props: {
        title: 'Phage_T5_Run',
        status: 'running',
        statusLabel: '分析中 40%',
        progress: 40,
        active: true,
        timeText: '12-30 01:20',
      },
      slots: {
        badges: '<span class="t-tag">PHAGE</span>',
      },
    })
    expect(card.classes()).toContain('is-active')
    expect(card.text()).toContain('Phage_T5_Run')
    expect(card.text()).toContain('分析中 40%')
    expect(card.find('.wb-hcard-progress-fill').attributes('style')).toContain('40%')
    await card.trigger('click')
    expect(card.emitted('select')).toBeTruthy()
  })
})
