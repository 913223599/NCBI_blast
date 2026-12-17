import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../../bridge', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  getClientId: () => 'test-client-gmap',
  onEvent: () => () => {},
}))

import { useAppStore } from '../../../stores/app'
import { studioApi } from '../api/studioApi'
import GenomeMapTool from '../components/GenomeMapTool.vue'

describe('GenomeMapTool 最大关键标注数上限与前端校验', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.spyOn(studioApi, 'getSources').mockResolvedValue({
      phylo_jobs: [],
      annotation_tasks: [],
      sample_presets: [],
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('允许提交 max_labels=99 并同步 input max="120"', async () => {
    const renderSpy = vi.spyOn(studioApi, 'renderGenomeMap').mockResolvedValue({
      render_id: 'R_99',
      tool_id: 'genome_map',
      title: 'Phage1',
      created_at: 1,
      figures: [],
    })

    const wrapper = mount(GenomeMapTool)
    await flushPromises()

    const maxInput = wrapper.find('input[type="number"]')
    expect(maxInput.attributes('min')).toBe('6')
    expect(maxInput.attributes('max')).toBe('120')

    await maxInput.setValue('99')

    // 触发示例渲染验证参数传递，以及通过 workflowBus 载入任务走主提交按钮
    await wrapper.find('button.btn-link').trigger('click')
    await flushPromises()

    expect(renderSpy).toHaveBeenCalledTimes(1)
    expect(renderSpy.mock.calls[0]?.[0]?.max_labels).toBe(99)
  })

  it('输入超出 6-120 或为空时应拦截请求并给出清晰范围提示', async () => {
    const appStore = useAppStore()
    const notifySpy = vi.spyOn(appStore, 'showNotification')
    const renderSpy = vi.spyOn(studioApi, 'renderGenomeMap').mockResolvedValue({
      render_id: 'R_OK',
      tool_id: 'genome_map',
      title: 'Phage1',
      created_at: 1,
      figures: [],
    })

    const { useWorkflowBusStore } = await import('../../../stores/workflowBus')
    useWorkflowBusStore().dispatchTo(
      'studio_genome_map',
      {
        kind: 'gbk',
        label: 'phage1.gbk',
        sourceModule: 'annotation',
        gbkPath: '/tmp/phage1.gbk',
      },
      { navigate: false }
    )

    const wrapper = mount(GenomeMapTool)
    await flushPromises()
    notifySpy.mockClear()

    const maxInput = wrapper.find('input[type="number"]')

    await maxInput.setValue('121')
    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()

    expect(renderSpy).not.toHaveBeenCalled()
    expect(notifySpy).toHaveBeenCalled()
    expect(String(notifySpy.mock.calls[0]?.[0] || '')).toContain('6')
    expect(String(notifySpy.mock.calls[0]?.[0] || '')).toContain('120')

    notifySpy.mockClear()
    await maxInput.setValue('')
    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()

    expect(renderSpy).not.toHaveBeenCalled()
    expect(notifySpy).toHaveBeenCalled()
  })
})
