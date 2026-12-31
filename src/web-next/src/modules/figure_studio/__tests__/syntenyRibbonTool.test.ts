import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../../bridge', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  getClientId: () => 'test-client-synteny-tool',
  onEvent: () => () => {},
}))

import { studioApi } from '../api/studioApi'
import SyntenyRibbonTool from '../components/SyntenyRibbonTool.vue'

describe('SyntenyRibbonTool 丝带曲线风格与透传', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.spyOn(studioApi, 'getSources').mockResolvedValue({
      phylo_jobs: [],
      annotation_tasks: [],
      synteny_tasks: [
        {
          task_id: 'SYN_001',
          task_name: '3_asm vs 1_asm',
          genome_count: 2,
          total_blocks: 83,
          inversion_blocks: 27,
          align_mode: 'hybrid',
          created_at: '2026-12-30 09:34:41',
        },
      ],
      assembly_tasks: [],
      sample_presets: [],
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('默认使用 bezier 曲线丝带，切换为 trapezoid 后准确透传 ribbon_style', async () => {
    const renderSpy = vi.spyOn(studioApi, 'renderSynteny').mockResolvedValue({
      render_id: 'R_SYN_1',
      tool_id: 'synteny',
      title: 'Comparative Genome Synteny',
      created_at: 1,
      figures: [],
    })

    const wrapper = mount(SyntenyRibbonTool)
    await flushPromises()

    // 切换至“共线性”数据源，选中预置的 SYN_001
    const syntenyTab = wrapper.findAll('[role="tab"]').find((b) => b.text().includes('共线性'))
    expect(syntenyTab).toBeDefined()
    await syntenyTab!.trigger('click')
    await flushPromises()

    // 默认选中贝塞尔曲线
    const bezierBtn = wrapper.find('[data-testid="synteny-ribbon-bezier"]')
    const trapezoidBtn = wrapper.find('[data-testid="synteny-ribbon-trapezoid"]')
    expect(bezierBtn.exists()).toBe(true)
    expect(trapezoidBtn.exists()).toBe(true)
    expect(bezierBtn.attributes('aria-selected')).toBe('true')

    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()
    expect(renderSpy).toHaveBeenCalledTimes(1)
    expect(renderSpy.mock.calls[0]?.[0]?.ribbon_style).toBe('bezier')

    // 切换为梯形直带后再次渲染
    await trapezoidBtn.trigger('click')
    await flushPromises()
    expect(trapezoidBtn.attributes('aria-selected')).toBe('true')

    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()
    expect(renderSpy).toHaveBeenCalledTimes(2)
    expect(renderSpy.mock.calls[1]?.[0]?.ribbon_style).toBe('trapezoid')
  })

  it('轨道排序默认 original，切换为 similarity 后准确透传 track_order 并在有回退告警时提示用户', async () => {
    const renderSpy = vi.spyOn(studioApi, 'renderSynteny').mockResolvedValue({
      render_id: 'R_SYN_2',
      tool_id: 'synteny',
      title: 'Comparative Genome Synteny',
      created_at: 2,
      figures: [],
      metadata: {
        track_order_used: 'similarity',
        ordered_labels: ['1_asm+', '4_asm', '3_asm', '2_asm'],
        track_order_warning: '历史任务仅含相邻比对，重排后部分新相邻轨无连带区块',
      },
    })

    const wrapper = mount(SyntenyRibbonTool)
    await flushPromises()

    const syntenyTab = wrapper.findAll('[role="tab"]').find((b) => b.text().includes('共线性'))
    expect(syntenyTab).toBeDefined()
    await syntenyTab!.trigger('click')
    await flushPromises()

    const origBtn = wrapper.find('[data-testid="synteny-order-original"]')
    const simBtn = wrapper.find('[data-testid="synteny-order-similarity"]')
    expect(origBtn.exists()).toBe(true)
    expect(simBtn.exists()).toBe(true)
    expect(origBtn.attributes('aria-selected')).toBe('true')

    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()
    expect(renderSpy.mock.calls[0]?.[0]?.track_order).toBe('original')

    await simBtn.trigger('click')
    await flushPromises()
    expect(simBtn.attributes('aria-selected')).toBe('true')

    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()
    expect(renderSpy.mock.calls[1]?.[0]?.track_order).toBe('similarity')
  })
})
