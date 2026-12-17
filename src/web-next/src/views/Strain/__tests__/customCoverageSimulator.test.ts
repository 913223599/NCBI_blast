import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { mockEvaluateCustomCoverage } = vi.hoisted(() => ({
  mockEvaluateCustomCoverage: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    evaluateCustomCoverage: mockEvaluateCustomCoverage,
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
  onEvent: () => () => {},
}))

import CoverageAndBridgePanel from '../modules/matching/components/CoverageAndBridgePanel.vue'

function buildCoverageReport() {
  return {
    panel_id: 'panel_01',
    min_lysis_score: 2,
    min_eop: 0.01,
    total_phages: 2,
    total_hosts: 3,
    total_assays: 4,
    positive_assays: 3,
    covered_hosts_count: 2,
    coverage_pct: 66.7,
    available_species: ['溶藻弧菌', '沙门氏菌'],
    species_breakdown: [],
    phage_stats: [
      {
        phage_sample_id: 'p2',
        phage_name: 'HJPV0002',
        covered_hosts_count: 1,
        tested_hosts_count: 2,
        total_hosts: 3,
        coverage_rate: 0.333,
        coverage_pct: 33.3,
        mean_lysis_score: 3.0,
        mean_eop: null,
      },
      {
        phage_sample_id: 'p1',
        phage_name: 'HJPV0001',
        covered_hosts_count: 2,
        tested_hosts_count: 2,
        total_hosts: 3,
        coverage_rate: 0.667,
        coverage_pct: 66.7,
        mean_lysis_score: 4.0,
        mean_eop: null,
      },
    ],
    host_stats: [
      { host_name: 'SMBS0001', host_strain_id: 'h3', host_species: '沙门氏菌', covering_phages_count: 0, tested_phages_count: 0, is_refractory: true },
      { host_name: 'HJBV0002', host_strain_id: 'h2', host_species: '溶藻弧菌', covering_phages_count: 1, tested_phages_count: 2, is_refractory: false },
      { host_name: 'HJBV0001', host_strain_id: 'h1', host_species: '溶藻弧菌', covering_phages_count: 2, tested_phages_count: 2, is_refractory: false },
    ],
    refractory_hosts: [],
    recommended_set: {
      steps: [],
      phage_ids: ['p1', 'p2'],
      total_covered: 2,
      total_hosts: 3,
      coverage_pct: 66.7,
    },
  }
}

describe('自定义噬菌体/宿主组合覆盖率测算独立页签（复用实验设计选株器）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()

    mockEvaluateCustomCoverage.mockResolvedValue({
      panel_id: 'panel_01',
      host_species: null,
      min_lysis_score: 2,
      min_eop: 0.01,
      summary: {
        selected_phages_count: 2,
        target_hosts_count: 3,
        tested_hosts_count: 2,
        covered_hosts_count: 2,
        coverage_pct: 66.7,
        tested_coverage_pct: 100.0,
        multi_hit_hosts_count: 1,
        multi_hit_pct: 33.3,
        single_hit_hosts_count: 1,
        refractory_hosts_count: 0,
        untested_hosts_count: 1,
        mean_best_lysis_score: 3.5,
      },
      phage_contributions: [
        {
          phage_sample_id: 'p1',
          phage_name: 'HJPV0001',
          covered_hosts_count: 2,
          tested_hosts_count: 2,
          coverage_pct: 66.7,
          unique_hosts_count: 1,
          unique_hosts: ['HJBV0002'],
          mean_positive_score: 4.0,
        },
        {
          phage_sample_id: 'p2',
          phage_name: 'HJPV0002',
          covered_hosts_count: 1,
          tested_hosts_count: 2,
          coverage_pct: 33.3,
          unique_hosts_count: 0,
          unique_hosts: [],
          mean_positive_score: 3.0,
        },
      ],
      host_details: [
        {
          host_name: 'HJBV0001',
          host_strain_id: 'h1',
          host_species: '溶藻弧菌',
          status: 'covered_multi',
          covering_phages_count: 2,
          tested_phages_count: 2,
          untested_phages_count: 0,
          best_lysis_score: 4.0,
          covering_phages: [
            { phage_sample_id: 'p1', phage_name: 'HJPV0001', spot_grade: '+++', lysis_score: 4.0, eop: null },
            { phage_sample_id: 'p2', phage_name: 'HJPV0002', spot_grade: '++', lysis_score: 3.0, eop: null },
          ],
        },
        {
          host_name: 'HJBV0002',
          host_strain_id: 'h2',
          host_species: '溶藻弧菌',
          status: 'covered_single',
          covering_phages_count: 1,
          tested_phages_count: 2,
          untested_phages_count: 0,
          best_lysis_score: 4.0,
          covering_phages: [
            { phage_sample_id: 'p1', phage_name: 'HJPV0001', spot_grade: '+++', lysis_score: 4.0, eop: null },
          ],
        },
        {
          host_name: 'SMBS0001',
          host_strain_id: 'h3',
          host_species: '沙门氏菌',
          status: 'untested',
          covering_phages_count: 0,
          tested_phages_count: 0,
          untested_phages_count: 2,
          best_lysis_score: null,
          covering_phages: [],
        },
      ],
      untested_pairs: [
        { phage_sample_id: 'p1', phage_name: 'HJPV0001', host_strain_id: 'h3', host_name: 'SMBS0001', host_species: '沙门氏菌' },
        { phage_sample_id: 'p2', phage_name: 'HJPV0002', host_strain_id: 'h3', host_name: 'SMBS0001', host_species: '沙门氏菌' },
      ],
    })
  })

  async function mountCustomTab() {
    const wrapper = mount(CoverageAndBridgePanel, {
      props: {
        panelId: 'panel_01',
        coverageReport: buildCoverageReport(),
        genomicBridge: null,
        phages: [],
        hosts: [],
        selectedPhageIds: [],
        selectedHostIds: [],
        selectedPhageArtifact: null,
        selectedHostArtifact: null,
        readinessById: {},
        availableSpecies: ['溶藻弧菌', '沙门氏菌'],
        hasAssayData: true,
        loading: false,
      },
    })
    await flushPromises()
    await wrapper.get('[data-testid="subview-tab-custom"]').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('复用实验设计选株器：按编号自然排序，支持编号区间、勾选与整属选中测算覆盖率并导入补测', async () => {
    const wrapper = await mountCustomTab()
    expect(wrapper.find('[data-testid="custom-coverage-simulator"]').exists()).toBe(true)

    // 验证自然排序（与实验设计选株器一致）
    const hostCodes = wrapper
      .get('[data-testid="host-candidate-list"]')
      .findAll('.record-code')
      .map((n) => n.text())
    const phageCodes = wrapper
      .get('[data-testid="phage-candidate-list"]')
      .findAll('.record-code')
      .map((n) => n.text())
    expect(hostCodes).toEqual(['HJBV0001', 'HJBV0002', 'SMBS0001'])
    expect(phageCodes).toEqual(['HJPV0001', 'HJPV0002'])

    // 通过编号区间快速选中噬菌体 HJPV0001-0002（不选宿主时默认测算当前范围全部宿主）
    const phageRange = wrapper.get('[data-testid="phage-range-input"]')
    await phageRange.setValue('HJPV0001-0002')
    await phageRange.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    expect(mockEvaluateCustomCoverage).toHaveBeenLastCalledWith(
      expect.objectContaining({
        phage_ids: ['p1', 'p2'],
        host_names: null,
      })
    )
    expect(wrapper.get('[data-testid="custom-cov-pct"]').text()).toBe('66.7%')
    expect(wrapper.get('[data-testid="custom-multi-pct"]').text()).toBe('33.3%')
    expect(wrapper.get('[data-testid="custom-phage-contrib-table"]').text()).toContain('独家 1 株')
    expect(wrapper.get('[data-testid="custom-phage-contrib-table"]').text()).toContain('可被组内其余噬菌体平替')

    // 使用属筛选「整属选中」HJBV 属宿主，自动切为仅测算所选宿主子集
    await wrapper.get('[data-testid="host-genus-select"]').trigger('click')
    const panel = wrapper.get('[data-testid="host-genus-select-panel"]')
    await panel.get('[data-testid="host-genus-select-option-HJBV"]').setValue(true)
    await wrapper.get('[data-testid="select-host-genus-btn"]').trigger('click')
    await flushPromises()

    expect(mockEvaluateCustomCoverage).toHaveBeenLastCalledWith(
      expect.objectContaining({
        phage_ids: ['p1', 'p2'],
        host_names: ['HJBV0001', 'HJBV0002'],
      })
    )

    // 一键将空白位点导入实验设计
    await wrapper.get('[data-testid="custom-send-untested-btn"]').trigger('click')
    const emitted = wrapper.emitted('send-to-design')
    expect(emitted?.[0]?.[0]).toMatchObject({
      phageIds: ['p1', 'p2'],
      hostNames: ['SMBS0001'],
    })
  })

  it('支持「带入推荐鸡尾酒」与「仅难治菌」快捷操作', async () => {
    const wrapper = await mountCustomTab()

    await wrapper.get('[data-testid="custom-apply-recommended-btn"]').trigger('click')
    await flushPromises()
    expect(mockEvaluateCustomCoverage).toHaveBeenLastCalledWith(
      expect.objectContaining({
        phage_ids: ['p1', 'p2'],
        host_names: null,
      })
    )

    await wrapper.get('[data-testid="custom-select-refractory-btn"]').trigger('click')
    await flushPromises()
    expect(mockEvaluateCustomCoverage).toHaveBeenLastCalledWith(
      expect.objectContaining({
        phage_ids: ['p1', 'p2'],
        host_names: ['SMBS0001'],
      })
    )
  })
})
