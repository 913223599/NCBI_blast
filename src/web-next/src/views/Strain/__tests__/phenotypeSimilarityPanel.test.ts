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
      entity_type: 'phage',
      host_species: null,
      min_lysis_score: 2,
      min_eop: 0.01,
      min_similarity: 0.9,
      min_shared_positives: 2,
      total_entities: 10,
      evaluated_entities: 8,
      excluded_low_positive_count: 2,
      clusters: [
        {
          cluster_id: 'phage_cluster_1',
          member_count: 3,
          members: [
            { id: 'p1', name: 'HJPV0033', species: '', positive_count: 14 },
            { id: 'p2', name: 'HJPV0034', species: '', positive_count: 14 },
            { id: 'p3', name: 'HJPV0035', species: '', positive_count: 13 },
          ],
          avg_similarity_pct: 95.4,
          avg_jaccard_pct: 93.2,
          avg_cosine_pct: 98.6,
          core_shared_targets: ['HJBV0013', 'HJBV0015', 'HJBV0016'],
          core_shared_count: 13,
          cross_species: false,
          hint: '谱型相近，可能共享尾丝/结合受体',
        },
      ],
      pairs: [
        {
          entity_a_id: 'p1',
          entity_a_name: 'HJPV0033',
          entity_a_species: '',
          entity_b_id: 'p2',
          entity_b_name: 'HJPV0034',
          entity_b_species: '',
          similarity_pct: 98.0,
          jaccard_pct: 96.7,
          cosine_pct: 100.0,
          shared_positives: 14,
          only_a_positives: 0,
          only_b_positives: 0,
          shared_tested: 123,
          shared_targets_preview: ['HJBV0013', 'HJBV0015'],
          cross_species: false,
          hint: '谱型高度一致，可能共享尾丝/结合受体',
        },
      ],
      total_pairs: 1,
    })
  })

  it('默认阈值 90% 拉取噬菌体相似度，支持切换宿主视角与调整阈值重算', async () => {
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
    expect(wrapper.findAll('[data-testid="sim-cluster-card"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('HJPV0033')
    expect(wrapper.text()).toContain('可能共享尾丝/结合受体')
    expect(wrapper.findAll('[data-testid="sim-pairs-table"] tbody tr')).toHaveLength(1)

    // 切换为宿主视角并调整阈值到 75%
    await wrapper.get('[data-testid="sim-entity-host"]').trigger('click')
    await flushPromises()
    expect(mockGetMatchingSimilarity).toHaveBeenLastCalledWith(
      expect.objectContaining({ entity_type: 'host', min_similarity: 0.9 })
    )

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
})
