import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { mockGetMatchingSimilarity } = vi.hoisted(() => ({
  mockGetMatchingSimilarity: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    getMatchingSimilarity: mockGetMatchingSimilarity,
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
}))

import CoverageAndBridgePanel from '../modules/matching/components/CoverageAndBridgePanel.vue'
import PhenotypeSimilarityPanel from '../modules/matching/components/PhenotypeSimilarityPanel.vue'

describe('PhenotypeSimilarityPanel 湿实验表型相似度与受体推测', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockGetMatchingSimilarity.mockResolvedValue({
      panel_id: 'panel_01',
      entity_type: 'host',
      host_species: null,
      min_lysis_score: 2,
      min_eop: 0.01,
      min_similarity: 0.9,
      min_shared_positives: 2,
      total_entities: 123,
      evaluated_entities: 32,
      excluded_low_positive_count: 91,
      clusters: [
        {
          cluster_id: 'host_cluster_1',
          member_count: 3,
          members: [
            { id: 'h1', name: 'HJBV0019', species: '溶藻弧菌', positive_count: 14 },
            { id: 'h2', name: 'HJBV0020', species: '溶藻弧菌', positive_count: 14 },
            { id: 'h3', name: 'HJBV0024', species: '溶藻弧菌', positive_count: 14 },
          ],
          avg_similarity_pct: 99.8,
          avg_jaccard_pct: 100.0,
          avg_cosine_pct: 99.6,
          core_shared_targets: ['HJPV0031', 'HJPV0032', 'HJPV0033', 'HJPV0034', 'HJPV0035', 'HJPV0036'],
          core_shared_count: 14,
          cross_species: false,
          hint: '敏感谱相近，可能共享表面受体',
        },
        {
          cluster_id: 'host_cluster_2',
          member_count: 2,
          members: [
            { id: 'h4', name: 'HJBV0004', species: '溶藻弧菌', positive_count: 8 },
            { id: 'h5', name: 'HJBV0005', species: '蓝色弧菌', positive_count: 8 },
          ],
          avg_similarity_pct: 100.0,
          avg_jaccard_pct: 100.0,
          avg_cosine_pct: 100.0,
          core_shared_targets: ['HJPV0037', 'HJPV0038'],
          core_shared_count: 8,
          cross_species: true,
          hint: '跨种敏感谱相近，提示保守表面受体',
        },
      ],
      pairs: [
        {
          entity_a_id: 'h1',
          entity_a_name: 'HJBV0019',
          entity_a_species: '溶藻弧菌',
          entity_b_id: 'h2',
          entity_b_name: 'HJBV0020',
          entity_b_species: '溶藻弧菌',
          similarity_pct: 99.8,
          jaccard_pct: 100.0,
          cosine_pct: 99.6,
          shared_positives: 14,
          only_a_positives: 0,
          only_b_positives: 0,
          shared_tested: 25,
          shared_targets_preview: ['HJPV0031', 'HJPV0032'],
          cross_species: false,
          hint: '敏感谱高度一致，可能共享表面受体',
        },
        {
          entity_a_id: 'h4',
          entity_a_name: 'HJBV0004',
          entity_a_species: '溶藻弧菌',
          entity_b_id: 'h5',
          entity_b_name: 'HJBV0005',
          entity_b_species: '蓝色弧菌',
          similarity_pct: 100.0,
          jaccard_pct: 100.0,
          cosine_pct: 100.0,
          shared_positives: 8,
          only_a_positives: 0,
          only_b_positives: 0,
          shared_tested: 25,
          shared_targets_preview: ['HJPV0037', 'HJPV0038'],
          cross_species: true,
          hint: '跨种敏感谱一致，提示保守共同受体',
        },
      ],
      total_pairs: 2,
    })
  })

  it('默认按分组紧凑呈现，纯同种去重物种名，支持组内按需展开配对与切换全部配对视图', async () => {
    const wrapper = mount(PhenotypeSimilarityPanel, {
      props: {
        panelId: 'panel_01',
        hostSpecies: '',
        minLysisScore: 2,
        minEop: 0.01,
        readinessById: {},
      },
    })
    await flushPromises()

    expect(mockGetMatchingSimilarity).toHaveBeenCalledWith(
      expect.objectContaining({
        entity_type: 'phage',
        panel_id: 'panel_01',
        min_similarity: 0.9,
      })
    )

    // 默认按分组展示，不在下方平铺全部配对表
    const clusterRows = wrapper.findAll('[data-testid="sim-cluster-row"]')
    expect(clusterRows).toHaveLength(2)
    expect(wrapper.find('[data-testid="sim-pairs-table"]').exists()).toBe(false)

    // 纯同种分组 #1 的物种名仅在组头出现一次，不重复印在成员标签上
    const firstRow = clusterRows[0]!
    expect(firstRow.findAll('.member-sp')).toHaveLength(0)
    expect(firstRow.text()).toContain('溶藻弧菌')
    // 跨种分组 #2 保留跨种徽标并在成员上标注物种
    const secondRow = clusterRows[1]!
    expect(secondRow.find('.cross-badge').exists()).toBe(true)
    expect(secondRow.findAll('.member-sp')).toHaveLength(2)

    // 共同靶标默认折叠至前 4 株，点击展开后显示第 6 株
    expect(firstRow.text()).not.toContain('HJPV0036')
    await firstRow.get('[data-testid="toggle-targets-host_cluster_1"]').trigger('click')
    expect(firstRow.text()).toContain('HJPV0036')

    // 点击展开组内配对明细
    await firstRow.get('[data-testid="toggle-pairs-host_cluster_1"]').trigger('click')
    expect(firstRow.findAll('[data-testid="cluster-inner-pairs-table"] tbody tr')).toHaveLength(1)

    // 切换为「全部配对」视图，展示完整配对表且不包含重复的「推测提示」列
    await wrapper.get('[data-testid="sim-view-pairs"]').trigger('click')
    const pairsTable = wrapper.get('[data-testid="sim-pairs-table"]')
    expect(pairsTable.findAll('tbody tr')).toHaveLength(2)
    expect(pairsTable.text()).not.toContain('推测提示')
    expect(pairsTable.text()).toContain('差异')

    // 切换视角与阈值重算
    await wrapper.get('[data-testid="sim-entity-host"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="sim-threshold-input"]').setValue('75')
    await wrapper.get('[data-testid="sim-recalc-btn"]').trigger('click')
    await flushPromises()
    expect(mockGetMatchingSimilarity).toHaveBeenLastCalledWith(
      expect.objectContaining({ entity_type: 'host', min_similarity: 0.75 })
    )
  })

  it('覆盖度页默认不请求表型相似度，仅切换至表型相似推测二级页后才按需加载', async () => {
    const wrapper = mount(CoverageAndBridgePanel, {
      props: {
        panelId: 'panel_01',
        coverageReport: {
          panel_id: 'panel_01',
          total_phages: 3,
          total_hosts: 5,
          total_assays: 15,
          positive_assays: 8,
          covered_hosts_count: 4,
          total_covered: 4,
          coverage_pct: 80,
          phage_stats: [],
          host_stats: [],
          refractory_hosts: [],
          recommended_set: [],
        },
        genomicBridge: null,
        phages: [],
        hosts: [],
        selectedPhageIds: [],
        selectedHostIds: [],
        selectedPhageArtifact: null,
        selectedHostArtifact: null,
        readinessById: {},
        availableSpecies: [],
        hasAssayData: true,
        loading: false,
      },
    })
    await flushPromises()

    expect(mockGetMatchingSimilarity).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="subview-tab-similarity"]').trigger('click')
    await flushPromises()
    expect(mockGetMatchingSimilarity).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="phenotype-similarity-panel"]').exists()).toBe(true)
  })

  it('当噬菌体相似配对具备尾丝同源缓存时，自动展示尾丝同源列进行表型-序列双验证', async () => {
    mockGetMatchingSimilarity.mockResolvedValueOnce({
      panel_id: 'panel_01',
      entity_type: 'phage',
      host_species: null,
      min_lysis_score: 2,
      min_eop: 0.01,
      min_similarity: 0.9,
      min_shared_positives: 2,
      total_entities: 4,
      evaluated_entities: 2,
      excluded_low_positive_count: 2,
      clusters: [],
      pairs: [
        {
          entity_a_id: 'p1',
          entity_a_name: 'HJPV0001',
          entity_a_species: '',
          entity_b_id: 'p2',
          entity_b_name: 'HJPV0002',
          entity_b_species: '',
          similarity_pct: 96.5,
          jaccard_pct: 95.0,
          cosine_pct: 98.8,
          shared_positives: 10,
          only_a_positives: 0,
          only_b_positives: 1,
          shared_tested: 20,
          shared_targets_preview: ['HJBV0001', 'HJBV0002'],
          cross_species: false,
          hint: '谱型高度一致，可能共享尾丝/结合受体',
          rbp_homology_pct: 92.4,
          rbp_c_term_matched: true,
          rbp_n_term_only: false,
        },
      ],
      total_pairs: 1,
    })

    const wrapper = mount(PhenotypeSimilarityPanel, {
      props: { panelId: 'panel_01', minLysisScore: 2, minEop: 0.01 },
    })
    await flushPromises()
    await wrapper.get('[data-testid="sim-view-pairs"]').trigger('click')
    const table = wrapper.get('[data-testid="sim-pairs-table"]')
    expect(table.text()).toContain('尾丝同源')
    expect(table.text()).toContain('92.4%')
  })
})
