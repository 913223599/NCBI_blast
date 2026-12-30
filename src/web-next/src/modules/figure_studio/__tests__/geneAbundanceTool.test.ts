import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import {
  DEMO_GO_DISTRIBUTION_CSV,
  DEMO_PHAGE_FUNCTIONS_CSV,
  parseHighlightTerms,
  summarizeGeneAbundanceCsv,
} from '../utils/geneAbundanceCsv'

const getSourcesMock = vi.fn()
const renderGeneAbundanceMock = vi.fn()

vi.mock('../api/studioApi', () => ({
  studioApi: {
    getSources: (...args: unknown[]) => getSourcesMock(...args),
    renderGeneAbundance: (...args: unknown[]) => renderGeneAbundanceMock(...args),
    getFileUrl: (renderId: string, filename: string) => `/api/figure-studio/files/${renderId}/${filename}`,
  },
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    get_ui_translations: vi.fn((cb: (s: string) => void) => cb('{}')),
    sync_event: { connect: vi.fn() },
  }),
  onEvent: () => () => {},
}))

import GeneAbundanceTool from '../components/GeneAbundanceTool.vue'

describe('基因类别丰度分面条形图工具与表格解析', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    getSourcesMock.mockReset()
    renderGeneAbundanceMock.mockReset()
    getSourcesMock.mockResolvedValue({
      phylo_jobs: [],
      annotation_tasks: [
        {
          task_id: 'ANNO_1',
          task_name: 'z4-27',
          sample_type: 'PHAGE',
          feature_count: 147,
          genome_length: 87213,
          created_at: '2026-12-28 10:00:00',
        },
        {
          task_id: 'ANNO_2',
          task_name: 'k13-2',
          sample_type: 'PHAGE',
          feature_count: 88,
          genome_length: 48910,
          created_at: '2026-12-28 11:00:00',
        },
      ],
      sample_presets: [],
    })
    renderGeneAbundanceMock.mockResolvedValue({
      render_id: 'gene_abundance_001',
      tool_id: 'gene_abundance',
      title: 'GO and Gene distribution of LP124',
      created_at: Date.now() / 1000,
      figures: [
        {
          filename: 'gene_abundance.png',
          format: 'png',
          size_bytes: 20480,
          download_url: '/api/figure-studio/files/gene_abundance_001/gene_abundance.png',
          width: 1800,
          height: 1200,
        },
      ],
      metadata: { is_demo: false, row_count: 30, col_count: 2 },
    })
  })

  it('1. 应准确识别带分组列和无分组列的基因丰度 CSV/TSV 摘要并跳过合计行', () => {
    const goSummary = summarizeGeneAbundanceCsv(DEMO_GO_DISTRIBUTION_CSV)
    expect(goSummary).not.toBeNull()
    expect(goSummary?.hasGroupCol).toBe(true)
    expect(goSummary?.groupCount).toBe(3)
    expect(goSummary?.rowCount).toBe(30)
    expect(goSummary?.colNames).toEqual(['GO Number', 'Gene Number'])

    const phageSummary = summarizeGeneAbundanceCsv(DEMO_PHAGE_FUNCTIONS_CSV)
    expect(phageSummary).not.toBeNull()
    expect(phageSummary?.hasGroupCol).toBe(true)
    expect(phageSummary?.colNames).toEqual(['z4-27', 'k13-2', '3-12'])

    const ungrouped = summarizeGeneAbundanceCsv(
      '功能分类\tz4-27\tk13-2\n头部与包装\t9\t10\n尾部\t20\t12\n合计\t29\t22'
    )
    expect(ungrouped?.hasGroupCol).toBe(false)
    expect(ungrouped?.rowCount).toBe(2)
    expect(ungrouped?.colNames).toEqual(['z4-27', 'k13-2'])
  })

  it('2. 应仅按英文逗号或英文分号分隔高亮条目并去重', () => {
    expect(parseHighlightTerms('antioxidant activity, Lysis; Tail Fiber, lysis')).toEqual([
      'antioxidant activity',
      'Lysis',
      'Tail Fiber',
    ])
    // 中文逗号不作为分隔符，保留在原条目内
    expect(parseHighlightTerms('基因A，说明; 基因B')).toEqual(['基因A，说明', '基因B'])
  })

  it('3. 点击载入 GO 示例与自定义表格渲染应向后端传递正确参数', async () => {
    const wrapper = mount(GeneAbundanceTool, {
      global: {
        stubs: {
          StudioPreviewStage: true,
          SearchableSampleSelect: true,
        },
      },
    })
    await flushPromises()

    // 一键填入 GO 丰度示例表格
    await wrapper.get('[data-testid="fill-go-preset-btn"]').trigger('click')
    const summaryEl = wrapper.get('[data-testid="abundance-csv-summary"]')
    expect(summaryEl.text()).toContain('30')

    // 提交生成
    await wrapper.get('[data-testid="render-gene-abundance-btn"]').trigger('click')
    await flushPromises()

    expect(renderGeneAbundanceMock).toHaveBeenCalledTimes(1)
    const payload = renderGeneAbundanceMock.mock.calls[0]?.[0] as Record<string, unknown>
    expect(payload.source_mode).toBe('table')
    expect(payload.use_demo).toBe(false)
    expect(payload.highlight_terms).toEqual(['antioxidant activity'])
    expect(payload.x_scale_mode).toBe('free')
    expect(payload.formats).toEqual(['pdf', 'svg', 'png'])
  })
})
