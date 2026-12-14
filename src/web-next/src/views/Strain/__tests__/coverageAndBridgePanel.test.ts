import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import type { CoverageReportResponse } from '../../../bridge/domains/biobankMatching'
import { buildSpeciesGroups } from '../../../utils/hostSpeciesGroups'
import CoverageAndBridgePanel from '../modules/matching/components/CoverageAndBridgePanel.vue'
import type { NormalizedGenomicSample } from '../modules/matching/composables/useMatchingWorkspace'

function buildCoverageReport(): CoverageReportResponse {
  const refractoryHosts = [
    ...Array.from({ length: 20 }, (_, i) => ({
      host_key: `h_va_${i}`,
      host_name: `HJBV${String(i + 1).padStart(4, '0')}`,
      host_species: '溶藻弧菌',
      tested_phages_count: 25,
      max_lysis_score: 0,
      max_eop: null,
    })),
    ...Array.from({ length: 12 }, (_, i) => ({
      host_key: `h_sm_${i}`,
      host_name: `SMBS${String(i + 1).padStart(4, '0')}`,
      host_species: '沙门氏菌',
      tested_phages_count: 22,
      max_lysis_score: 0,
      max_eop: null,
    })),
    ...Array.from({ length: 4 }, (_, i) => ({
      host_key: `h_eu_${i}`,
      host_name: `EUBV${String(i + 1).padStart(4, '0')}`,
      host_species: '欧文斯弧菌',
      tested_phages_count: 18,
      max_lysis_score: 0,
      max_eop: null,
    })),
  ]

  const speciesBreakdown = Array.from({ length: 12 }, (_, i) => ({
    species: `测试物种_${i + 1}`,
    genus_code: i < 8 ? 'HJBV' : 'SMBS',
    total_phages: 25,
    total_hosts: 10,
    covered_hosts_count: 5,
    coverage_pct: 50,
    total_assays: 100,
    positive_assays: 20,
    positive_rate_pct: 20,
  }))
  const speciesGenera = Object.fromEntries(speciesBreakdown.map((item) => [item.species, item.genus_code]))

  const newlyCovered15 = Array.from({ length: 15 }, (_, i) => `HJBV${String(100 + i).padStart(4, '0')}`)

  return {
    panel_id: 'panel_cov_01',
    total_hosts: 142,
    covered_hosts_count: 64,
    total_covered: 64,
    coverage_pct: 45.1,
    total_assays: 3621,
    positive_assays: 380,
    refractory_hosts: refractoryHosts,
    available_species: speciesBreakdown.map((s) => s.species),
    species_genera: speciesGenera,
    species_breakdown: speciesBreakdown,
    cross_genus_warning: true,
    recommended_set: [
      {
        step: 1,
        phage_sample_id: 'ph_1',
        phage_name: 'HJPV0050',
        newly_covered_hosts: newlyCovered15,
        newly_covered_count: 15,
        gain_mean_lysis_score: 4.2,
        alternatives: [{ phage_sample_id: 'ph_alt', phage_name: 'HJPV0049', overlap_pct: 93.3 }],
        similar_to_steps: [],
        cumulative_covered: 15,
        cumulative_coverage_pct: 10.6,
      },
      {
        step: 2,
        phage_sample_id: 'ph_2',
        phage_name: 'SMPS0002',
        newly_covered_hosts: ['SMBS0001', 'SMBS0002'],
        newly_covered_count: 2,
        gain_mean_lysis_score: 3.5,
        alternatives: [],
        similar_to_steps: [{ step: 1, phage_name: 'HJPV0050', jaccard_pct: 75.0 }],
        cumulative_covered: 17,
        cumulative_coverage_pct: 12.0,
      },
    ],
  }
}

function buildNormalizedSamples(count: number, role: 'phage' | 'host'): NormalizedGenomicSample[] {
  return Array.from({ length: count }, (_, i) => ({
    sampleId: `${role}_${i + 1}`,
    name: `${role === 'phage' ? 'HJPV' : 'HJBV'}${String(i + 1).padStart(4, '0')}`,
    role,
    species: role === 'host' ? '溶藻弧菌' : 'Vibrio phage',
    isLinked: true,
    sequenceCount: 1,
    hasWgs: true,
    seqLen: 50000,
    gcContent: 45.2,
    readinessLevel: 'full',
    phageMorphotype: null,
    phageLifestyle: null,
    checkvCompleteness: null,
    defenseCount: 2,
  }))
}

describe('CoverageAndBridgePanel 整理收纳与按需展开', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('难治菌株超过 6 株时默认按物种分组折叠收纳，支持单组展开、关键词过滤与全部展开', async () => {
    const wrapper = mount(CoverageAndBridgePanel, {
      props: {
        coverageReport: buildCoverageReport(),
        genomicBridge: null,
        phages: buildNormalizedSamples(4, 'phage'),
        hosts: buildNormalizedSamples(45, 'host'),
        selectedPhageIds: [],
        selectedHostIds: [],
        selectedPhageArtifact: null,
        selectedHostArtifact: null,
        availableSpecies: [],
        hasAssayData: true,
        loading: false,
      },
    })

    // 默认折叠：3 个物种分组（紧凑网格不跨整行），0 个难治菌株红药丸直接铺开
    expect(wrapper.findAll('[data-testid^="refractory-group-"]')).toHaveLength(3)
    expect(wrapper.findAll('.refractory-group-card.expanded')).toHaveLength(0)
    expect(wrapper.findAll('[data-testid="refractory-host-chip"]')).toHaveLength(0)
    // KPI 难治菌株占比文案应展示
    expect(wrapper.text()).toContain('占当前宿主')

    // 点击「溶藻弧菌」分组展开 20 株且该卡片切换为跨整行展开态
    await wrapper.get('[data-testid="refractory-group-溶藻弧菌"]').trigger('click')
    expect(wrapper.findAll('.refractory-group-card.expanded')).toHaveLength(1)
    expect(wrapper.findAll('[data-testid="refractory-host-chip"]')).toHaveLength(20)

    // 关键词过滤 SMBS0012：自动展开命中的沙门氏菌分组并仅渲染 1 株
    await wrapper.get('[data-testid="refractory-search-input"]').setValue('SMBS0012')
    expect(wrapper.findAll('[data-testid="refractory-host-chip"]')).toHaveLength(1)
    expect(wrapper.get('[data-testid="refractory-host-chip"]').text()).toContain('SMBS0012')

    // 清空搜索并点击「全部展开」显示全部 36 株，再次点击收起
    await wrapper.get('[data-testid="refractory-search-input"]').setValue('')
    await wrapper.get('[data-testid="refractory-toggle-all-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="refractory-host-chip"]')).toHaveLength(36)
    await wrapper.get('[data-testid="refractory-toggle-all-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="refractory-host-chip"]')).toHaveLength(0)
  })

  it('物种快捷胶囊、推荐组合长宿主列表与测序清单均支持默认收纳并按需展开', async () => {
    const wrapper = mount(CoverageAndBridgePanel, {
      props: {
        coverageReport: buildCoverageReport(),
        genomicBridge: null,
        phages: buildNormalizedSamples(4, 'phage'),
        hosts: buildNormalizedSamples(45, 'host'),
        selectedPhageIds: [],
        selectedHostIds: [],
        selectedPhageArtifact: null,
        selectedHostArtifact: null,
        availableSpecies: [],
        hasAssayData: true,
        loading: false,
      },
    })

    // 1. 物种快捷胶囊默认显示 1(全部种属) + 8 = 9 个，点击展开后显示 13 个
    const chipsContainer = wrapper.get('[data-testid="coverage-species-chips"]')
    expect(chipsContainer.findAll('.species-pill-btn')).toHaveLength(9)
    await wrapper.get('[data-testid="toggle-species-pills-btn"]').trigger('click')
    expect(chipsContainer.findAll('.species-pill-btn')).toHaveLength(13)

    // 2. 推荐组合第 1 步有 15 株新增宿主，默认折叠不渲染第 15 株，点击展开后完整显示；并展示平替株、跨属提示与谱型相近提示
    expect(wrapper.find('[data-testid="cross-genus-warning"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="step-alternatives"]').text()).toContain('HJPV0049')
    expect(wrapper.get('[data-testid="step-similar-hint"]').text()).toContain('#1')
    expect(wrapper.text()).not.toContain('HJBV0114')
    await wrapper.get('[data-testid="toggle-step-hosts-1"]').trigger('click')
    expect(wrapper.text()).toContain('HJBV0114')

    // 3. 宿主测序清单共 45 株，默认按需渲染前 30 行，点击展开后渲染全部 45 行
    expect(wrapper.findAll('[data-testid="bridge-hosts-table"] tbody tr')).toHaveLength(30)
    await wrapper.get('[data-testid="toggle-bridge-hosts-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="bridge-hosts-table"] tbody tr')).toHaveLength(45)
  })

  it('勾选属后种属筛选计数不为0，按宿主种属切换试算仅展示已选种属且不出现展开0个按钮', async () => {
    const report = buildCoverageReport()
    // 1. 验证 buildSpeciesGroups 在未传 counts 时正确使用 fallback.total_hosts
    const groups = buildSpeciesGroups(
      report.available_species ?? [],
      report.species_genera,
      undefined,
      report.species_breakdown
    )
    expect(groups.find((g) => g.code === 'HJBV')?.count).toBe(80)
    expect(groups.find((g) => g.code === 'SMBS')?.count).toBe(40)

    const wrapper = mount(CoverageAndBridgePanel, {
      props: {
        coverageReport: report,
        genomicBridge: null,
        phages: buildNormalizedSamples(4, 'phage'),
        hosts: buildNormalizedSamples(10, 'host'),
        selectedPhageIds: [],
        selectedHostIds: [],
        selectedPhageArtifact: null,
        selectedHostArtifact: null,
        availableSpecies: [],
        hasAssayData: true,
        loading: false,
      },
    })

    // 触发器应展示总宿主数 120 而非 0
    const trigger = wrapper.get('[data-testid="coverage-species-select"]')
    expect(trigger.text()).toContain('120')

    // 勾选 HJBV 属（包含 测试物种_1 ~ 测试物种_8，共 80 株宿主），下拉面板应采用右对齐且支持 Escape 收起
    await trigger.trigger('click')
    const dropdownPanel = wrapper.get('[data-testid="coverage-species-select-panel"]')
    expect(dropdownPanel.classes()).toContain('align-right')
    expect(dropdownPanel.text()).toContain('HJBV')
    expect(dropdownPanel.text()).toContain('80')
    await wrapper.get('[data-testid="coverage-species-select-genus-HJBV"]').setValue(true)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="coverage-species-select-panel"]').exists()).toBe(false)

    // 下拉触发器应显示已选 8 种（80）
    expect(trigger.text()).toContain('已选 8 种（80）')

    // 下方「按宿主种属切换试算」不应再展示无关的 SMBS 物种（测试物种_9 ~ 12），也不应显示「展开其余 0 个种属」
    const chipsContainer = wrapper.get('[data-testid="coverage-species-chips"]')
    expect(chipsContainer.text()).toContain('测试物种_1')
    expect(chipsContainer.text()).toContain('测试物种_8')
    expect(chipsContainer.text()).not.toContain('测试物种_9')
    expect(chipsContainer.text()).not.toContain('测试物种_12')
    expect(wrapper.find('[data-testid="toggle-species-pills-btn"]').exists()).toBe(false)
  })

  it('覆盖度页下方宿主菌测序清单联动上方已选种属筛选并标注范围', async () => {
    const report = buildCoverageReport()
    const mixedHosts: NormalizedGenomicSample[] = [
      ...Array.from({ length: 3 }, (_, i) => ({
        sampleId: `h_t1_${i}`,
        name: `HJBV000${i + 1}`,
        role: 'host' as const,
        species: '测试物种_1',
        isLinked: true,
        sequenceCount: 1,
        hasWgs: true,
        seqLen: 5000000,
        gcContent: 45,
        readinessLevel: 'full' as const,
        phageMorphotype: null,
        phageLifestyle: null,
        checkvCompleteness: null,
        defenseCount: 3,
      })),
      ...Array.from({ length: 2 }, (_, i) => ({
        sampleId: `h_t9_${i}`,
        name: `SMBS000${i + 1}`,
        role: 'host' as const,
        species: '测试物种_9',
        isLinked: true,
        sequenceCount: 0,
        hasWgs: false,
        seqLen: null,
        gcContent: null,
        readinessLevel: 'unsequenced' as const,
        phageMorphotype: null,
        phageLifestyle: null,
        checkvCompleteness: null,
        defenseCount: null,
      })),
    ]

    const wrapper = mount(CoverageAndBridgePanel, {
      props: {
        coverageReport: report,
        genomicBridge: null,
        phages: buildNormalizedSamples(2, 'phage'),
        hosts: mixedHosts,
        selectedPhageIds: [],
        selectedHostIds: [],
        selectedPhageArtifact: null,
        selectedHostArtifact: null,
        availableSpecies: [],
        hasAssayData: true,
        loading: false,
      },
    })

    // 未选种属时展示全部 5 株宿主
    expect(wrapper.findAll('[data-testid="bridge-hosts-table"] tbody tr')).toHaveLength(5)
    expect(wrapper.find('[data-testid="bridge-hosts-scope-tag"]').exists()).toBe(false)

    // 勾选 HJBV 属（测试物种_1 ~ 测试物种_8），下方仅保留 3 株 HJBV 宿主，隐藏 SMBS 宿主
    await wrapper.get('[data-testid="coverage-species-select"]').trigger('click')
    await wrapper.get('[data-testid="coverage-species-select-genus-HJBV"]').setValue(true)

    expect(wrapper.find('[data-testid="bridge-hosts-scope-tag"]').exists()).toBe(true)
    const hostTableText = wrapper.get('[data-testid="bridge-hosts-table"]').text()
    expect(wrapper.findAll('[data-testid="bridge-hosts-table"] tbody tr')).toHaveLength(3)
    expect(hostTableText).toContain('HJBV0001')
    expect(hostTableText).not.toContain('SMBS0001')
  })
})
