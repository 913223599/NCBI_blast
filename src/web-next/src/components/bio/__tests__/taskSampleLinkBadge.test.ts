import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'

const { mockListAnalysisLinks, mockSaveAnalysisLink, mockDeleteAnalysisLink } = vi.hoisted(() => ({
  mockListAnalysisLinks: vi.fn(),
  mockSaveAnalysisLink: vi.fn(),
  mockDeleteAnalysisLink: vi.fn(),
}))

const mockStrainState = reactive({
  isInitialized: true,
  initFromDatabase: vi.fn().mockResolvedValue(undefined),
  records: [
    {
      id: 'rec_p1',
      name: 'SMPS0007',
      sampleCode: 'SMPS0007',
      strain: 'JP3',
      species: '沙门氏菌噬菌体',
      sampleType: 'Phage',
      metadata: { originalCode: 'JP3' },
    },
    {
      id: 'rec_p2',
      name: 'SMPS0008',
      sampleCode: 'SMPS0008',
      strain: 'WS99',
      species: '沙门氏菌噬菌体',
      sampleType: 'Phage',
      metadata: { originalCode: 'WS99' },
    },
  ],
})

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    listAnalysisLinks: mockListAnalysisLinks,
    saveAnalysisLink: mockSaveAnalysisLink,
    deleteAnalysisLink: mockDeleteAnalysisLink,
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
}))

vi.mock('../../../stores/strain', () => ({
  useStrainStore: () => mockStrainState,
}))

import TaskSampleLinkBadge from '../TaskSampleLinkBadge.vue'
import { useWorkflowBusStore } from '../../../stores/workflowBus'

describe('TaskSampleLinkBadge 生信分析结果页样本关联胶囊', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockListAnalysisLinks.mockResolvedValue({ items: [], total: 0 })
    mockSaveAnalysisLink.mockResolvedValue({ success: true })
    mockDeleteAnalysisLink.mockResolvedValue({ success: true })
  })

  it('未关联时按任务名置顶推荐样本，选中即可写入关联并切换为已关联徽章', async () => {
    const wrapper = mount(TaskSampleLinkBadge, {
      props: {
        module: 'annotation',
        taskId: 'anno_jp3',
        taskName: 'JP3_asm_ngcs_scaffold_1_Anno',
        sampleTypeHint: 'PHAGE',
      },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="task-sample-link-trigger"]').text()).toContain('关联库内样本')
    await wrapper.get('[data-testid="task-sample-link-trigger"]').trigger('click')
    await flushPromises()

    const firstOption = wrapper.find('[data-testid="task-sample-option-rec_p1"]')
    expect(firstOption.exists()).toBe(true)
    expect(firstOption.text()).toContain('SMPS0007')
    expect(firstOption.text()).toContain('推荐')

    mockListAnalysisLinks.mockResolvedValueOnce({
      items: [
        {
          id: 'link_1',
          sample_id: 'rec_p1',
          sample_code: 'SMPS0007',
          original_code: 'JP3',
          sample_type: 'Phage',
          species: '沙门氏菌噬菌体',
          module: 'annotation',
          task_id: 'anno_jp3',
          task_name: 'JP3_asm_ngcs_scaffold_1_Anno',
          status: 'completed',
        },
      ],
      total: 1,
    })

    await firstOption.trigger('click')
    await flushPromises()

    expect(mockSaveAnalysisLink).toHaveBeenCalledWith(
      expect.objectContaining({
        sample_id: 'rec_p1',
        module: 'annotation',
        task_id: 'anno_jp3',
      })
    )
    expect(wrapper.get('[data-testid="task-sample-link-trigger"]').text()).toContain('SMPS0007')
    expect(wrapper.emitted('links-changed')?.at(-1)?.[0]).toHaveLength(1)
  })

  it('已关联态支持点击跳转样本详情与一键解除关联', async () => {
    const bus = useWorkflowBusStore()
    const routerPush = vi.fn()
    bus.registerRouter({ push: routerPush })

    mockListAnalysisLinks.mockResolvedValue({
      items: [
        {
          id: 'link_1',
          sample_id: 'rec_p1',
          sample_code: 'SMPS0007',
          original_code: 'JP3',
          sample_type: 'Phage',
          species: '沙门氏菌噬菌体',
          module: 'phage_structure',
          task_id: 'ps_jp3',
          task_name: 'JP3_Structure',
          status: 'completed',
        },
      ],
      total: 1,
    })

    const wrapper = mount(TaskSampleLinkBadge, {
      props: {
        module: 'phage_structure',
        taskId: 'ps_jp3',
        taskName: 'JP3_Structure',
        sampleTypeHint: 'PHAGE',
      },
    })
    await flushPromises()

    await wrapper.get('[data-testid="task-sample-link-trigger"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="task-linked-sample-jump"]').trigger('click')
    const artifact = bus.consume('strain')
    expect(artifact?.sampleId).toBe('rec_p1')
    expect(routerPush).toHaveBeenCalledWith('/strain')

    await wrapper.get('[data-testid="task-sample-link-trigger"]').trigger('click')
    mockListAnalysisLinks.mockResolvedValueOnce({ items: [], total: 0 })
    await wrapper.get('[data-testid="task-linked-sample-unbind"]').trigger('click')
    await flushPromises()

    expect(mockDeleteAnalysisLink).toHaveBeenCalledWith('link_1')
    expect(wrapper.get('[data-testid="task-sample-link-trigger"]').text()).toContain('关联库内样本')
  })
})
