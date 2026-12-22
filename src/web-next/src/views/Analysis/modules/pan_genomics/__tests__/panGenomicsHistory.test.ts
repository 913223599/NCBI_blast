import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { PanGenomicsAnalysisResult, PanGenomicsHistoryItem } from '../types'

const mockGetSamples = vi.fn()
const mockRunPanGenomics = vi.fn()
const mockGetHistory = vi.fn()
const mockGetResult = vi.fn()
const mockDeleteTask = vi.fn()
const mockRenameTask = vi.fn()
const mockCancelTask = vi.fn()

const mockConfirm = vi.fn()
const mockPrompt = vi.fn()

type WsListener = (eventType: string, data: unknown) => void
const wsListeners = new Set<WsListener>()

vi.mock('../../../../../bridge', () => ({
  getBridge: () => ({
    get_pan_genomics_samples: mockGetSamples,
    run_pan_genomics: mockRunPanGenomics,
    get_pan_genomics_history: mockGetHistory,
    get_pan_genomics_result: mockGetResult,
    delete_pan_genomics_task: mockDeleteTask,
    rename_pan_genomics_task: mockRenameTask,
    cancel_pan_genomics_task: mockCancelTask,
  }),
  onEvent: (handler: WsListener) => {
    wsListeners.add(handler)
    return () => {
      wsListeners.delete(handler)
    }
  },
}))

vi.mock('../../../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: mockConfirm,
    prompt: mockPrompt,
  }),
}))

import PanGenomicsModule from '../PanGenomicsModule.vue'
import { useWorkflowBusStore } from '../../../../../stores/workflowBus'

function makePanResult(taskId: string, sampleNames: Record<string, string>): PanGenomicsAnalysisResult {
  const ids = Object.keys(sampleNames)
  const aniMatrix: Record<string, Record<string, number | null>> = {}
  const tailMatrix: Record<string, Record<string, number | null>> = {}
  const lysisMatrix: Record<string, Record<string, number | null>> = {}
  for (const a of ids) {
    aniMatrix[a] = {}
    tailMatrix[a] = {}
    lysisMatrix[a] = {}
    for (const b of ids) {
      aniMatrix[a]![b] = a === b ? 100 : 88.5
      tailMatrix[a]![b] = a === b ? 100 : 75.0
      lysisMatrix[a]![b] = a === b ? 100 : 91.0
    }
  }
  return {
    task_id: taskId,
    created_at: '2026-12-22 10:00:00',
    sample_names: sampleNames,
    summary: {
      total_samples: ids.length,
      total_genes: 180,
      total_clusters: 95,
      core_clusters_count: 42,
      accessory_clusters_count: 30,
      unique_clusters_count: 23,
      core_genes_count: 84,
      accessory_genes_count: 60,
      unique_genes_count: 36,
    },
    ani_matrix: aniMatrix,
    tail_identity_matrix: tailMatrix,
    lysis_identity_matrix: lysisMatrix,
    clusters: [],
    lifestyles: ids.map((id) => ({
      sample_id: id,
      sample_name: sampleNames[id],
      lifestyle: 'Lytic',
      is_safe_for_therapy: true,
    })),
    arms_race_matrix: {},
    tail_proteins: [],
    lysis_proteins: [],
    amg_genes: [],
  }
}

function makeHistoryFixtures(): PanGenomicsHistoryItem[] {
  return [
    {
      task_id: 'pan_002',
      task_name: '气单胞菌组 B 对比',
      sample_count: 3,
      status: 'completed',
      progress: 100,
      current_step: '泛基因组比较分析已完成',
      created_at: '2026-12-22 10:30:00',
      params: {
        identity_threshold: 0.7,
        coverage_threshold: 0.5,
        samples: [
          { sample_id: 'S1', sample_name: 'Phage_Alpha', source_type: 'task', task_id: 'S1' },
          { sample_id: 'S2', sample_name: 'Phage_Beta', source_type: 'task', task_id: 'S2' },
          {
            sample_id: 'EXT_99',
            sample_name: 'External_Gamma',
            source_type: 'external_file',
            file_path: '/data/gamma.gbk',
            file_type: 'gbk',
          },
        ],
      },
      summary: {
        total_samples: 3,
        total_genes: 210,
        total_clusters: 112,
        core_clusters_count: 48,
        accessory_clusters_count: 36,
        unique_clusters_count: 28,
        core_genes_count: 144,
        accessory_genes_count: 38,
        unique_genes_count: 28,
      },
    },
    {
      task_id: 'pan_001',
      task_name: '早期基线对比 A',
      sample_count: 2,
      status: 'completed',
      progress: 100,
      current_step: '泛基因组比较分析已完成',
      created_at: '2026-12-20 08:15:00',
      params: {
        identity_threshold: 0.5,
        coverage_threshold: 0.5,
        samples: [
          { sample_id: 'S1', sample_name: 'Phage_Alpha', source_type: 'task', task_id: 'S1' },
          { sample_id: 'S2', sample_name: 'Phage_Beta', source_type: 'task', task_id: 'S2' },
        ],
      },
      summary: {
        total_samples: 2,
        total_genes: 120,
        total_clusters: 75,
        core_clusters_count: 40,
        accessory_clusters_count: 15,
        unique_clusters_count: 20,
        core_genes_count: 80,
        accessory_genes_count: 20,
        unique_genes_count: 20,
      },
    },
    {
      task_id: 'pan_003',
      task_name: '失败对照实验',
      sample_count: 2,
      status: 'failed',
      progress: 35,
      error_msg: '输入蛋白序列为空',
      created_at: '2026-12-21 14:00:00',
      params: {
        identity_threshold: 0.5,
        samples: [
          { sample_id: 'S1', sample_name: 'Phage_Alpha', source_type: 'task', task_id: 'S1' },
          { sample_id: 'S3', sample_name: 'Phage_Delta', source_type: 'task', task_id: 'S3' },
        ],
      },
    },
  ]
}

function mountModule() {
  return mount(PanGenomicsModule, {
    global: {
      stubs: {
        WorkspacePopulationLandscape: true,
        WorkspaceCocktailDeRedundancy: true,
        WorkspaceGenomeArchitecture: true,
        WorkspaceBiologicalInterpretation: true,
      },
    },
  })
}

describe('PanGenomicsModule 历史记录组件与持久化回看闭环', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    wsListeners.clear()
    localStorage.clear()

    mockGetSamples.mockResolvedValue({
      success: true,
      data: [
        { sample_id: 'S1', sample_name: 'Phage_Alpha', cds_count: 60, annotated_count: 50, sample_type: 'PHAGE' },
        { sample_id: 'S2', sample_name: 'Phage_Beta', cds_count: 55, annotated_count: 48, sample_type: 'PHAGE' },
        { sample_id: 'S3', sample_name: 'Phage_Delta', cds_count: 70, annotated_count: 61, sample_type: 'PHAGE' },
      ],
    })
    mockGetHistory.mockResolvedValue({
      success: true,
      data: makeHistoryFixtures(),
    })
    mockGetResult.mockImplementation(async (taskId: string) => ({
      success: true,
      data: makePanResult(
        taskId,
        taskId === 'pan_002'
          ? { S1: 'Phage_Alpha', S2: 'Phage_Beta', EXT_99: 'External_Gamma' }
          : { S1: 'Phage_Alpha', S2: 'Phage_Beta' }
      ),
    }))
    mockRunPanGenomics.mockResolvedValue({
      success: true,
      data: makePanResult('pan_new_004', { S1: 'Phage_Alpha', S2: 'Phage_Beta' }),
    })
    mockDeleteTask.mockResolvedValue({ success: true, task_id: 'pan_002' })
    mockRenameTask.mockImplementation(async (taskId: string, name: string) => ({
      success: true,
      data: {
        ...makeHistoryFixtures().find((t) => t.task_id === taskId),
        task_name: name,
      },
    }))
    mockCancelTask.mockResolvedValue({ success: true, status: 'cancelled' })
    mockConfirm.mockResolvedValue(true)
    mockPrompt.mockResolvedValue('重命名后的对比组')
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('1. 挂载时加载并渲染历史记录卡片（含状态、样本数、阈值、核心/附属/特有统计）', async () => {
    const wrapper = mountModule()
    await flushPromises()

    expect(mockGetHistory).toHaveBeenCalledTimes(1)
    const panel = wrapper.find('[data-testid="pan-history-panel"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('气单胞菌组 B 对比')
    expect(panel.text()).toContain('3 株')
    expect(panel.text()).toContain('70%')
    expect(panel.text()).toContain('核心 48')
    expect(panel.text()).toContain('附属 36')
    expect(panel.text()).toContain('特有 28')
    expect(panel.text()).toContain('失败对照实验')

    wrapper.unmount()
  })

  it('2. 提交新分析携带自定义名称后自动刷新历史列表、高亮当前任务并折叠样本面板', async () => {
    const updatedHistory = [
      {
        task_id: 'pan_new_004',
        task_name: '自定义噬菌体分组',
        sample_count: 2,
        status: 'completed' as const,
        progress: 100,
        created_at: '2026-12-22 12:00:00',
        params: {
          identity_threshold: 0.5,
          samples: [
            { sample_id: 'S1', sample_name: 'Phage_Alpha', source_type: 'task', task_id: 'S1' },
            { sample_id: 'S2', sample_name: 'Phage_Beta', source_type: 'task', task_id: 'S2' },
          ],
        },
      },
      ...makeHistoryFixtures(),
    ]
    mockGetHistory
      .mockResolvedValueOnce({ success: true, data: makeHistoryFixtures() })
      .mockResolvedValueOnce({ success: true, data: updatedHistory })

    const wrapper = mountModule()
    await flushPromises()

    const nameInput = wrapper.find('[data-testid="pan-task-name-input"]')
    expect(nameInput.exists()).toBe(true)
    await nameInput.setValue('自定义噬菌体分组')

    await wrapper.find('button.btn-run-action').trigger('click')
    await flushPromises()

    expect(mockRunPanGenomics).toHaveBeenCalledWith(
      expect.objectContaining({
        task_name: '自定义噬菌体分组',
      })
    )
    expect(mockGetHistory).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[data-testid="pan-history-select-pan_new_004"]').attributes('aria-current')).toBe('true')
    const selectorWrap = wrapper.find('[data-testid="pan-sample-selector-wrap"]')
    expect((selectorWrap.element as HTMLElement).style.display).toBe('none')
    expect(wrapper.find('[data-testid="pan-active-record-banner"]').text()).toContain('自定义噬菌体分组')

    wrapper.unmount()
  })

  it('3. 点击已完成历史卡片加载结果，并处理连续快速点击时的请求竞态保护', async () => {
    let resolveFirst: ((val: unknown) => void) | null = null
    let resolveSecond: ((val: unknown) => void) | null = null

    mockGetResult.mockImplementation((taskId: string) => {
      if (taskId === 'pan_001') {
        return new Promise((resolve) => {
          resolveFirst = resolve
        })
      }
      return new Promise((resolve) => {
        resolveSecond = resolve
      })
    })

    const wrapper = mountModule()
    await flushPromises()

    await wrapper.find('[data-testid="pan-history-select-pan_001"]').trigger('click')
    await wrapper.find('[data-testid="pan-history-select-pan_002"]').trigger('click')

    resolveSecond!({
      success: true,
      data: makePanResult('pan_002', { S1: 'Phage_Alpha', S2: 'Phage_Beta', EXT_99: 'External_Gamma' }),
    })
    await flushPromises()

    resolveFirst!({
      success: true,
      data: makePanResult('pan_001', { S1: 'Old_A', S2: 'Old_B' }),
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="pan-history-select-pan_002"]').attributes('aria-current')).toBe('true')
    expect(wrapper.find('[data-testid="pan-active-record-banner"]').text()).toContain('气单胞菌组 B 对比')
    expect(wrapper.text()).not.toContain('Old_A')

    wrapper.unmount()
  })

  it('4. 支持搜索过滤（任务名/样本名）、状态筛选与排序切换', async () => {
    const wrapper = mountModule()
    await flushPromises()

    const initialIds = wrapper
      .findAll('[data-testid^="pan-history-item-"]')
      .map((el) => el.attributes('data-testid'))
    expect(initialIds).toEqual([
      'pan-history-item-pan_002',
      'pan-history-item-pan_003',
      'pan-history-item-pan_001',
    ])

    await wrapper.find('[data-testid="pan-history-sort-btn"]').trigger('click')
    const ascIds = wrapper
      .findAll('[data-testid^="pan-history-item-"]')
      .map((el) => el.attributes('data-testid'))
    expect(ascIds).toEqual([
      'pan-history-item-pan_001',
      'pan-history-item-pan_003',
      'pan-history-item-pan_002',
    ])

    await wrapper.find('[data-testid="pan-history-filter-completed"]').trigger('click')
    const completedIds = wrapper
      .findAll('[data-testid^="pan-history-item-"]')
      .map((el) => el.attributes('data-testid'))
    expect(completedIds).toEqual(['pan-history-item-pan_001', 'pan-history-item-pan_002'])

    await wrapper.find('[data-testid="pan-history-search-input"]').setValue('External_Gamma')
    const matchedIds = wrapper
      .findAll('[data-testid^="pan-history-item-"]')
      .map((el) => el.attributes('data-testid'))
    expect(matchedIds).toEqual(['pan-history-item-pan_002'])

    wrapper.unmount()
  })

  it('5. 支持通过弹窗重命名历史记录并立即更新显示', async () => {
    const wrapper = mountModule()
    await flushPromises()

    await wrapper.find('[data-testid="pan-history-rename-pan_002"]').trigger('click')
    await flushPromises()

    expect(mockPrompt).toHaveBeenCalledTimes(1)
    expect(mockRenameTask).toHaveBeenCalledWith('pan_002', '重命名后的对比组')
    expect(wrapper.find('[data-testid="pan-history-item-pan_002"]').text()).toContain('重命名后的对比组')

    wrapper.unmount()
  })

  it('6. 载入历史配置恢复样本列表（含外部导入样本）与聚类阈值并展开面板', async () => {
    const wrapper = mountModule()
    await flushPromises()

    await wrapper.find('[data-testid="pan-history-select-pan_001"]').trigger('click')
    await flushPromises()
    const selectorWrap = wrapper.find('[data-testid="pan-sample-selector-wrap"]')
    expect((selectorWrap.element as HTMLElement).style.display).toBe('none')

    await wrapper.find('[data-testid="pan-history-reuse-pan_002"]').trigger('click')
    await flushPromises()

    expect((selectorWrap.element as HTMLElement).style.display).not.toBe('none')
    expect(wrapper.find('.stat-badge').text()).toContain('3')
    expect((wrapper.find('.threshold-select').element as HTMLSelectElement).value).toBe('0.7')
    expect(wrapper.text()).toContain('External_Gamma')

    wrapper.unmount()
  })

  it('7. 删除历史记录需二次确认，删除当前查阅记录时同步清空视图，取消确认不调用删除', async () => {
    const wrapper = mountModule()
    await flushPromises()

    await wrapper.find('[data-testid="pan-history-select-pan_002"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('.results-workspace').exists()).toBe(true)

    mockConfirm.mockResolvedValueOnce(false)
    await wrapper.find('[data-testid="pan-history-delete-pan_002"]').trigger('click')
    await flushPromises()
    expect(mockDeleteTask).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="pan-history-item-pan_002"]').exists()).toBe(true)

    mockConfirm.mockResolvedValueOnce(true)
    await wrapper.find('[data-testid="pan-history-delete-pan_002"]').trigger('click')
    await flushPromises()
    expect(mockDeleteTask).toHaveBeenCalledWith('pan_002')
    expect(wrapper.find('[data-testid="pan-history-item-pan_002"]').exists()).toBe(false)
    expect(wrapper.find('.results-workspace').exists()).toBe(false)

    wrapper.unmount()
  })

  it('8. 支持收起与展开历史侧栏并正确维护 aria-expanded 状态', async () => {
    const wrapper = mountModule()
    await flushPromises()

    const panel = wrapper.find('[data-testid="pan-history-panel"]')
    const toggleBtn = wrapper.find('[data-testid="pan-toggle-history-btn"]')
    expect((panel.element as HTMLElement).style.display).not.toBe('none')
    expect(toggleBtn.attributes('aria-expanded')).toBe('true')

    await wrapper.find('[data-testid="pan-history-collapse-btn"]').trigger('click')
    expect((panel.element as HTMLElement).style.display).toBe('none')
    expect(toggleBtn.attributes('aria-expanded')).toBe('false')
    expect(toggleBtn.text()).toContain('3')

    await toggleBtn.trigger('click')
    expect((panel.element as HTMLElement).style.display).not.toBe('none')
    expect(toggleBtn.attributes('aria-expanded')).toBe('true')

    wrapper.unmount()
  })

  it('9. 从菌株库 workflowBus 携带关联 linkId 与 sourceTaskId 进入时自动加载对应历史分析结果', async () => {
    const bus = useWorkflowBusStore()
    bus.dispatchTo(
      'pan_genomics',
      {
        kind: 'fasta',
        label: 'Phage_Alpha',
        sourceModule: 'strain',
        sourceTaskId: 'pan_002',
        sampleId: 'S1',
        sampleIds: ['S1'],
        metadata: {
          linkId: 'link_123',
          module: 'pan_genomics',
          status: 'completed',
        },
      },
      { navigate: false }
    )

    const wrapper = mountModule()
    await flushPromises()

    expect(mockGetResult).toHaveBeenCalledWith('pan_002')
    expect(wrapper.find('.results-workspace').exists()).toBe(true)
    expect(wrapper.find('[data-testid="pan-history-select-pan_002"]').attributes('aria-current')).toBe('true')

    wrapper.unmount()
  })

  it('10. 历史卡片样式防压扁回归校验（flex: 0 0 auto 且无裁切 overflow: hidden）', () => {
    const currentDir = dirname(fileURLToPath(import.meta.url))
    const historyCss = readFileSync(
      resolve(currentDir, '../components/panGenomicsHistoryPanel.css'),
      'utf-8'
    )
    const moduleCss = readFileSync(
      resolve(currentDir, '../panGenomicsModule.css'),
      'utf-8'
    )

    const cardBlock = historyCss.match(/\.ph-card\s*\{[^}]*\}/)?.[0] || ''
    expect(cardBlock).toContain('flex: 0 0 auto;')
    expect(cardBlock).not.toContain('overflow: hidden')

    const headerBlock = historyCss.match(/\.ph-header\s*\{[^}]*\}/)?.[0] || ''
    const controlsBlock = historyCss.match(/\.ph-controls\s*\{[^}]*\}/)?.[0] || ''
    expect(headerBlock).toContain('flex-shrink: 0;')
    expect(controlsBlock).toContain('flex-shrink: 0;')

    const layoutBlock = moduleCss.match(/\.pan-workbench-layout\s*\{[^}]*\}/)?.[0] || ''
    expect(layoutBlock).toContain('padding:')
  })
})
