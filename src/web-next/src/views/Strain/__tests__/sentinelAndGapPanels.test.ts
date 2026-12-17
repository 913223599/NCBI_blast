import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'

const {
  mockCreateSentinelPanel,
  mockCreateColdStartPanel,
  mockInferFromSentinelReadings,
  mockPredictMatchingGaps,
  mockPredictNewPhageHostRange,
  mockGetGenomicLinkCandidates,
  mockApplyGenomicLinkCandidates,
  mockBindManualGenomicLink,
  mockListLinkableAnalysisTasks,
  mockSaveAnalysisLink,
  mockGetGenomicFeaturesStatus,
  mockSyncGenomicFeatures,
  mockCreateMatchingPanel,
  mockGetMatchingSimilarity,
} = vi.hoisted(() => ({
  mockCreateSentinelPanel: vi.fn(),
  mockCreateColdStartPanel: vi.fn(),
  mockInferFromSentinelReadings: vi.fn(),
  mockPredictMatchingGaps: vi.fn(),
  mockPredictNewPhageHostRange: vi.fn(),
  mockGetGenomicLinkCandidates: vi.fn(),
  mockApplyGenomicLinkCandidates: vi.fn(),
  mockBindManualGenomicLink: vi.fn(),
  mockListLinkableAnalysisTasks: vi.fn(),
  mockSaveAnalysisLink: vi.fn(),
  mockGetGenomicFeaturesStatus: vi.fn(),
  mockSyncGenomicFeatures: vi.fn(),
  mockCreateMatchingPanel: vi.fn(),
  mockGetMatchingSimilarity: vi.fn(),
}))

const mockStrainState = reactive({
  isInitialized: true,
  initFromDatabase: vi.fn().mockResolvedValue(undefined),
  records: [
    {
      id: 'h1',
      name: 'HJBV0021',
      sampleCode: 'HJBV0021',
      species: '溶藻弧菌',
      sampleType: 'Bacteria',
    },
    {
      id: 'h2',
      name: 'HJBV0005',
      sampleCode: 'HJBV0005',
      species: '蓝色弧菌',
      sampleType: 'Bacteria',
    },
    {
      id: 'qb1',
      name: 'QDBA0001',
      sampleCode: 'QDBA0001',
      species: '维氏气单胞菌',
      sampleType: 'Bacteria',
    },
    {
      id: 'p4',
      name: 'HJPV0004',
      sampleCode: 'HJPV0004',
      species: '弧菌噬菌体',
      sampleType: 'Phage',
    },
  ],
})

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    createSentinelPanel: mockCreateSentinelPanel,
    createColdStartPanel: mockCreateColdStartPanel,
    inferFromSentinelReadings: mockInferFromSentinelReadings,
    predictMatchingGaps: mockPredictMatchingGaps,
    predictNewPhageHostRange: mockPredictNewPhageHostRange,
    getGenomicLinkCandidates: mockGetGenomicLinkCandidates,
    applyGenomicLinkCandidates: mockApplyGenomicLinkCandidates,
    bindManualGenomicLink: mockBindManualGenomicLink,
    listLinkableAnalysisTasks: mockListLinkableAnalysisTasks,
    saveAnalysisLink: mockSaveAnalysisLink,
    getGenomicFeaturesStatus: mockGetGenomicFeaturesStatus,
    syncGenomicFeatures: mockSyncGenomicFeatures,
    createMatchingPanel: mockCreateMatchingPanel,
    getMatchingSimilarity: mockGetMatchingSimilarity,
    listMatchingPlates: vi.fn().mockResolvedValue({ items: [] }),
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
}))

vi.mock('../../../stores/strain', () => ({
  useStrainStore: () => mockStrainState,
}))

import CoverageAndBridgePanel from '../modules/matching/components/CoverageAndBridgePanel.vue'
import ExperimentDesignPanel from '../modules/matching/components/ExperimentDesignPanel.vue'
import SentinelPanelDesigner from '../modules/matching/components/SentinelPanelDesigner.vue'

describe('反向筛选组盘、指纹推断、空白格预测与实验板联动', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()

    mockCreateSentinelPanel.mockResolvedValue({
      panel_id: 'panel_01',
      target_role: 'phage',
      mode: 'hybrid',
      host_species: null,
      anchor_only_applied: true,
      warnings: [],
      summary: {
        selected_count: 2,
        recommended_panel_size: 2,
        auto_sized: true,
        auto_size_reason: '自动推荐 2 株',
        capturable_targets_total: 68,
        covered_targets_count: 58,
        capture_rate_pct: 85.3,
        distinct_fingerprint_groups: 6,
        blind_spot_count: 2,
        unresponsive_probes_count: 35,
        anchor_probes_available: 56,
      },
      panel_probes: [
        {
          step: 1,
          entity_id: 'h1',
          name: 'HJBV0021',
          species: '溶藻弧菌',
          role: 'enrichment_bait',
          is_locked: false,
          is_sequenced: false,
          anchor_coverage_pct: 100,
          total_captured_count: 47,
          newly_captured_count: 47,
          newly_captured_names: ['HJPV0001'],
          cumulative_covered_count: 47,
          cumulative_capture_pct: 69.1,
          cumulative_group_count: 3,
          backup_alternatives: [
            { entity_id: 'h1b', name: 'HJBV0020', species: '溶藻弧菌', similarity_pct: 99.0, is_sequenced: false },
          ],
        },
        {
          step: 2,
          entity_id: 'h2',
          name: 'HJBV0005',
          species: '蓝色弧菌',
          role: 'diagnostic_indicator',
          is_locked: false,
          is_sequenced: true,
          anchor_coverage_pct: 100,
          total_captured_count: 22,
          newly_captured_count: 11,
          newly_captured_names: ['HJPV0037'],
          cumulative_covered_count: 58,
          cumulative_capture_pct: 85.3,
          cumulative_group_count: 6,
          backup_alternatives: [],
        },
      ],
      cluster_barcodes: [],
      blind_spot_targets: [],
      unresponsive_probes: [{ entity_id: 'hr1', name: 'HJBV0099', species: '欧文斯弧菌', tested_count: 25 }],
      loo_validation: {
        evaluated_targets: 68,
        evaluated_cells: 5164,
        accuracy_pct: 94.6,
        precision_pct: 84.8,
        recall_pct: 86.3,
        f1_pct: 85.5,
      },
      size_curve: [
        { panel_size: 2, capture_pct: 85.3, accuracy_pct: 88.5, precision_pct: 73.4, recall_pct: 62.0 },
        { panel_size: 8, capture_pct: 94.1, accuracy_pct: 94.6, precision_pct: 84.8, recall_pct: 86.3 },
      ],
    })

    mockInferFromSentinelReadings.mockResolvedValue({
      target_role: 'phage',
      host_species: null,
      valid_probes_count: 2,
      matched_neighbors: [],
      matched_clusters: [
        {
          cluster_id: 'phage_cluster_1',
          label: '相似簇 #1 (7株)',
          match_score_pct: 96.2,
          supporting_members: 3,
          hint: '共享尾丝特征',
        },
      ],
      predicted_targets: [
        {
          target_id: 'h3',
          target_name: 'HJBV0010',
          species: '溶藻弧菌',
          predicted_positive: true,
          predicted_probability: 0.94,
          estimated_lysis_score: 4.0,
          supporting_positive_neighbors: 3,
          supporting_tested_neighbors: 3,
          confidence: 'high',
        },
      ],
    })

    mockCreateColdStartPanel.mockResolvedValue({
      genus_filter: 'QDBA',
      total_candidates: 165,
      recommended_panel_size: 1,
      auto_sized: true,
      auto_size_reason: '自动推荐 1 株',
      selected_samples: [
        {
          entity_id: 'qb1',
          sample_code: 'QDBA0001',
          name: 'QDBA0001',
          species: '维氏气单胞菌',
          source: '水样',
          country: '安徽',
          selective_plate: 'LB-白',
          commercial_lysis: '',
          is_sequenced: false,
          selection_reason: '新增物种:维氏气单胞菌',
        },
      ],
      coverage_summary: {
        species_covered: 9,
        total_species: 11,
        plate_morphs_covered: 2,
        regions_covered: 5,
        known_host_anchors_used: 1,
      },
    })

    mockPredictMatchingGaps.mockResolvedValue({
      panel_id: 'panel_01',
      host_species: null,
      total_untested_pairs: 7734,
      eligible_compatible_gaps: 3322,
      predicted_positive_count: 1,
      genomic_fusion_active: true,
      phages_with_rbp: 2,
      hosts_with_defense: 1,
      candidates: [
        {
          phage_sample_id: 'p4',
          phage_name: 'HJPV0004',
          host_strain_id: 'h1',
          host_name: 'HJBV0021',
          host_species: '溶藻弧菌',
          host_is_refractory: true,
          predicted_positive: true,
          predicted_probability: 0.86,
          estimated_lysis_score: 4.0,
          supporting_positives: 3,
          supporting_tested: 3,
          top_supporting_phages: ['HJPV0001'],
          evidence: ['3/3 株相似噬菌体可裂解（平均相似 92%，预估 4.0 分）', '已抵消防御：CRISPR-Cas'],
          genomic_evidence: {
            evidence_mode: 'phenotype_and_rbp',
            rbp_similarity_pct: 91.5,
            rbp_c_term_matched: true,
            rbp_n_term_only: false,
            rbp_reference_phages: ['HJPV0001'],
            host_defense_scanned: true,
            countered_defenses: ['CRISPR-Cas'],
            uncountered_defenses: [],
            is_temperate: false,
            defense_modifier: 0.05,
          },
        },
      ],
    })

    mockGetGenomicFeaturesStatus.mockResolvedValue({
      success: true,
      engine: 'blastp',
      total_cached_samples: 3,
      phages_with_rbp: 2,
      hosts_with_defense: 1,
      homology_pairs_cached: 1,
      available_tasks: [
        {
          module: 'annotation',
          task_id: 'ANNO_STANDALONE',
          task_name: 'WildPhage_X9_Anno',
          sample_type: 'PHAGE',
          updated_at: '2026-12-17T01:00:00',
          linked_sample_ids: [],
          summary: {},
        },
      ],
    })
    mockSyncGenomicFeatures.mockResolvedValue({
      success: true,
      extracted_count: 2,
      reused_cached: 1,
      phages_with_rbp: 2,
      hosts_with_defense: 1,
      engine: 'blastp',
      computed_pairs: 1,
      homology_pairs_cached: 1,
    })
    mockBindManualGenomicLink.mockResolvedValue({
      success: true,
      linked: true,
      sample_id: 'p4',
      sample_code: 'HJPV0004',
      module: 'annotation',
      task_id: 'ANNO_STANDALONE',
      task_name: 'WildPhage_X9_Anno',
    })
    mockPredictNewPhageHostRange.mockResolvedValue({
      success: true,
      query_name: 'WildPhage_X9_Anno',
      phage_sample_id: null,
      task_id: 'ANNO_STANDALONE',
      task_module: 'annotation',
      host_species: null,
      engine: 'blastp',
      rbp_count: 1,
      rbp_proteins: [{ locus_tag: 'ST_CDS_01', product: 'tail spike', role: 'TAIL_FIBER_RBP', length_aa: 300, source: 'annotation' }],
      phage_lifestyle: 'Lytic',
      phage_anti_defenses: ['Ocr_T7 (RM)'],
      matched_reference_phages: [
        { phage_sample_id: 'p1', phage_name: 'HJPV0001', rbp_similarity_pct: 94.0, best_pident: 95.0, c_term_matched: true, n_term_only: false, known_positive_hosts: 4 },
      ],
      predicted_hosts: [
        {
          host_strain_id: 'h1',
          host_name: 'HJBV0021',
          host_species: '溶藻弧菌',
          host_is_refractory: false,
          predicted_positive: true,
          predicted_probability: 0.82,
          estimated_lysis_score: 4.0,
          supporting_positives: 1,
          supporting_tested: 1,
          top_supporting_phages: ['HJPV0001'],
          evidence: ['1/1 株尾丝同源参考株可裂解', '已抵消防御：RM'],
          genomic_evidence: {
            evidence_mode: 'rbp_only',
            rbp_similarity_pct: 94.0,
            rbp_c_term_matched: true,
            rbp_n_term_only: false,
            rbp_reference_phages: ['HJPV0001'],
            host_defense_scanned: true,
            countered_defenses: ['RM'],
            uncountered_defenses: [],
            is_temperate: false,
            defense_modifier: 0.05,
          },
        },
      ],
      warnings: [],
    })

    mockGetGenomicLinkCandidates.mockResolvedValue({
      candidates: [
        {
          sample_id: 'p4',
          sample_code: 'HJPV0004',
          sample_name: 'HJPV0004',
          sample_type: 'Phage',
          module: 'annotation',
          task_id: 'ANNO_1',
          task_name: 'HJPV0004_Anno',
          matched_token: 'HJPV0004',
          summary: {},
        },
      ],
      total_candidates: 1,
      existing_links: 0,
    })
    mockApplyGenomicLinkCandidates.mockResolvedValue({ success: true, linked_count: 1 })
    mockListLinkableAnalysisTasks.mockResolvedValue({
      items: [
        {
          module: 'annotation',
          task_id: 'ANNO_STANDALONE',
          task_name: 'WildPhage_X9_Anno',
          sample_type: 'PHAGE',
          updated_at: '2026-12-17T01:00:00',
          linked_sample_ids: [],
          linked_samples: [],
          summary: {},
        },
      ],
      total: 1,
    })
    mockSaveAnalysisLink.mockResolvedValue({ success: true })
    mockCreateMatchingPanel.mockResolvedValue({
      success: true,
      item: { id: 'new_exp_1', name: '反向代表筛选 (2株宿主)', assay_method: 'spot' },
    })
  })

  it('SentinelPanelDesigner 渲染单卡片代表清单、动态切换视角、按需展开试算并推送至实验设计', async () => {
    const wrapper = mount(SentinelPanelDesigner, {
      props: { panelId: 'panel_01', hasAssayData: true },
    })
    await flushPromises()

    expect(mockCreateSentinelPanel).toHaveBeenCalledTimes(1)
    // 首次进入自动按算法计算最合适株数（传 max_panel_size: null）
    expect(mockCreateSentinelPanel).toHaveBeenCalledWith(expect.objectContaining({ max_panel_size: null }))
    expect(wrapper.text()).toContain('挑出 2 株代表宿主')
    expect(wrapper.text()).toContain('HJBV0021')
    expect(wrapper.text()).toContain('94.6%')
    expect(wrapper.text()).toContain('HJBV0020(99%)')
    // 临时模拟试算默认折叠，不占用首屏
    expect(wrapper.find('[data-testid="sentinel-infer-btn"]').exists()).toBe(false)

    // 手动修改株数切为自定义并出现「恢复自动」按钮，点恢复自动再传 null
    await wrapper.get('[data-testid="sentinel-size-input"]').setValue('5')
    await flushPromises()
    expect(mockCreateSentinelPanel).toHaveBeenLastCalledWith(expect.objectContaining({ max_panel_size: 5 }))
    await wrapper.get('[data-testid="sentinel-auto-size-btn"]').trigger('click')
    await flushPromises()
    expect(mockCreateSentinelPanel).toHaveBeenLastCalledWith(expect.objectContaining({ max_panel_size: null }))

    // 切换至「挑代表噬菌体 -> 分型宿主」，验证摘要和表头动态改为噬菌体/宿主名词
    mockCreateSentinelPanel.mockResolvedValueOnce({
      panel_id: 'panel_01',
      target_role: 'host',
      mode: 'hybrid',
      host_species: null,
      anchor_only_applied: false,
      warnings: [],
      summary: {
        selected_count: 1,
        capturable_targets_total: 64,
        covered_targets_count: 20,
        capture_rate_pct: 31.2,
        distinct_fingerprint_groups: 2,
        blind_spot_count: 10,
        unresponsive_probes_count: 0,
        anchor_probes_available: 0,
      },
      panel_probes: [
        {
          step: 1,
          entity_id: 'p4',
          name: 'HJPV0004',
          species: '弧菌噬菌体',
          role: 'enrichment_bait',
          is_locked: false,
          is_sequenced: false,
          anchor_coverage_pct: 80,
          total_captured_count: 20,
          newly_captured_count: 20,
          newly_captured_names: ['HJBV0021'],
          cumulative_covered_count: 20,
          cumulative_capture_pct: 31.2,
          cumulative_group_count: 2,
          backup_alternatives: [],
        },
      ],
      cluster_barcodes: [],
      blind_spot_targets: [{ entity_id: 'hr1', name: 'HJBV0099', species: '欧文斯弧菌', tested_count: 25 }],
      unresponsive_probes: [],
      loo_validation: {
        evaluated_targets: 64,
        evaluated_cells: 1200,
        accuracy_pct: 92.8,
        precision_pct: 83.2,
        recall_pct: 83.6,
        f1_pct: 83.4,
      },
      size_curve: [],
    })
    await wrapper.get('[data-testid="sentinel-mode-host"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('挑出 1 株代表噬菌体')
    expect(wrapper.text()).toContain('已知宿主')
    expect(wrapper.text()).not.toContain('已知噬菌体')

    // 切回宿主代表视角，按需展开底部「临时模拟试算」并验证推算
    await wrapper.get('[data-testid="sentinel-mode-matrix"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="toggle-scratch-infer-btn"]').trigger('click')
    await flushPromises()

    const readingSelects = wrapper.findAll('[data-testid="sentinel-infer-section"] select')
    expect(readingSelects).toHaveLength(2)
    await readingSelects[0]!.setValue('+++')
    await readingSelects[1]!.setValue('-')
    await wrapper.get('[data-testid="sentinel-infer-btn"]').trigger('click')
    await flushPromises()

    expect(mockInferFromSentinelReadings).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('相似簇 #1')
    expect(wrapper.text()).toContain('HJBV0010')

    // 点击「导入实验设计」向外透传选定宿主列表
    await wrapper.get('[data-testid="sentinel-send-design-btn"]').trigger('click')
    const emitted = wrapper.emitted('send-to-design')
    expect(emitted).toBeTruthy()
    expect(emitted?.[0]?.[0]).toMatchObject({
      hostIds: ['h1', 'h2'],
      hostNames: ['HJBV0021', 'HJBV0005'],
    })

    // 切换至「未配型新菌群初筛」，验证选中 QDBA 自动以 max_panel_size: null 运行且不再展示商业制剂列
    await wrapper.get('[data-testid="sentinel-mode-cold-start"]').trigger('click')
    await wrapper.get('[data-testid="cold-start-species-select"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="cold-start-species-select-panel"]').text()).toContain('QDBA')
    await wrapper.get('[data-testid="cold-start-species-select-genus-QDBA"]').setValue(true)
    await flushPromises()
    expect(mockCreateColdStartPanel).toHaveBeenCalledTimes(1)
    expect(mockCreateColdStartPanel).toHaveBeenLastCalledWith(
      expect.objectContaining({ genus_filter: 'QDBA', max_panel_size: null })
    )
    expect(wrapper.text()).toContain('QDBA0001')
    expect(wrapper.text()).not.toContain('商业制剂')
  })

  it('CoverageAndBridgePanel 可切至侵染预测与补测并按分组展示、切换汇总视角与展开关联', async () => {
    const wrapper = mount(CoverageAndBridgePanel, {
      props: {
        panelId: 'panel_01',
        coverageReport: null,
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

    const gapTab = wrapper.get('[data-testid="subview-tab-gaps"]')
    expect(gapTab.text()).toContain('侵染预测与补测')
    await gapTab.trigger('click')
    await flushPromises()

    expect(mockPredictMatchingGaps).toHaveBeenCalledTimes(1)
    expect(mockGetGenomicLinkCandidates).toHaveBeenCalledTimes(1)
    expect(mockGetGenomicFeaturesStatus).toHaveBeenCalledTimes(1)
    const listText = wrapper.get('[data-testid="gap-candidates-list"]').text()
    expect(listText).toContain('含难治菌候选')
    expect(listText).toContain('HJPV0004')
    expect(listText).toContain('HJBV0021')
    expect(listText).toContain('尾丝 91.5%')
    expect(listText).toContain('抵消 CRISPR-Cas')

    // 侵染预测免手工调参：不再展示相似度/支持数/融合开关，自动按全量自动口径调用
    expect(wrapper.find('[data-testid="gap-similarity-input"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="gap-support-input"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="gap-fusion-toggle"]').exists()).toBe(false)
    expect(mockPredictMatchingGaps).toHaveBeenLastCalledWith(
      expect.objectContaining({
        min_similarity: 0.5,
        min_support_neighbors: 1,
        use_genomic_fusion: true,
      })
    )

    // 支持按概率分档快捷筛选（高可能 >=75%）
    await wrapper.get('[data-testid="gap-tier-high"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="gap-candidates-list"]').text()).toContain('HJPV0004')
    await wrapper.get('[data-testid="gap-tier-all"]').trigger('click')

    // 验证按宿主汇总切换
    await wrapper.get('[data-testid="gap-group-host"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="gap-candidates-list"]').text()).toContain('溶藻弧菌')
    await wrapper.get('[data-testid="gap-group-phage"]').trigger('click')
    await flushPromises()

    // 验证顶部共享属别选择条在当前标签页依然可见，且修改最低裂解分并应用后同步重算预测
    expect(wrapper.find('[data-testid="coverage-species-select"]').exists()).toBe(true)
    await wrapper.get('[data-testid="shared-min-lysis-input"]').setValue('3')
    await wrapper.get('[data-testid="apply-shared-scope-btn"]').trigger('click')
    await flushPromises()
    expect(mockPredictMatchingGaps).toHaveBeenLastCalledWith(expect.objectContaining({ min_lysis_score: 3 }))

    // 底部极简状态条可拉起统一批量关联弹窗（批量采纳自动匹配）并支持一键同步特征
    expect(wrapper.find('[data-testid="batch-link-tasks-modal"]').exists()).toBe(false)
    await wrapper.get('[data-testid="bridge-open-batch-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="batch-link-tasks-modal"]').exists()).toBe(true)
    await wrapper.get('[data-testid="batch-apply-auto-btn"]').trigger('click')
    await flushPromises()
    expect(mockApplyGenomicLinkCandidates).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('bridge-linked')).toBeTruthy()

    await wrapper.get('[data-testid="genomic-sync-btn"]').trigger('click')
    await flushPromises()
    expect(mockSyncGenomicFeatures).toHaveBeenCalledTimes(1)

    await wrapper.get('[data-testid="gap-send-design-btn"]').trigger('click')
    const emitted = wrapper.emitted('send-to-design')
    expect(emitted?.[0]?.[0]).toMatchObject({
      hostIds: ['h1'],
      phageIds: ['p4'],
    })

    // 切至「新测序噬菌体预测」，选择独立注释任务预测宿主谱并导入实验设计
    await wrapper.get('[data-testid="gap-mode-new-phage"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="new-phage-task-select"]').setValue('annotation::ANNO_STANDALONE')
    await wrapper.get('[data-testid="new-phage-predict-btn"]').trigger('click')
    await flushPromises()
    expect(mockPredictNewPhageHostRange).toHaveBeenCalledWith(
      expect.objectContaining({ task_id: 'ANNO_STANDALONE', task_module: 'annotation' })
    )
    expect(wrapper.get('[data-testid="new-phage-hosts-list"]').text()).toContain('HJBV0021')
    expect(wrapper.get('[data-testid="new-phage-hosts-list"]').text()).toContain('抵消 RM')
    await wrapper.get('[data-testid="new-phage-send-design-btn"]').trigger('click')
    const emittedAfter = wrapper.emitted('send-to-design')
    expect(emittedAfter?.length).toBeGreaterThanOrEqual(2)
  })

  it('ExperimentDesignPanel 接收 prefillSeed 自动预选宿主且创建新实验时保留预填范围', async () => {
    const wrapper = mount(ExperimentDesignPanel, {
      props: {
        panelId: null,
        panel: null,
        prefillSeed: {
          hostIds: ['h1', 'h2'],
          hostNames: ['HJBV0021', 'HJBV0005'],
          phageIds: [],
          phageNames: [],
          suggestedTitle: '反向代表筛选 (2株宿主)',
          nonce: 1001,
        },
      },
    })
    await flushPromises()

    expect((wrapper.get('[data-testid="new-experiment-name-input"]').element as HTMLInputElement).value).toBe(
      '反向代表筛选 (2株宿主)'
    )
    expect(wrapper.text()).toContain('2/3')

    // 创建实验后切换新 panel（模拟父组件响应 select-panel 更新 panel prop），预填的 2 株宿主须保留
    await wrapper.get('[data-testid="create-experiment-btn"]').trigger('click')
    await flushPromises()
    expect(mockCreateMatchingPanel).toHaveBeenCalledTimes(1)

    await wrapper.setProps({
      panelId: 'new_exp_1',
      panel: { id: 'new_exp_1', name: '反向代表筛选 (2株宿主)', description: '', assay_method: 'spot', default_metric: 'lysis_score', default_conditions: {}, connector_id: null, last_synced_at: null, is_local_archived: true, created_at: null, updated_at: null },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('2/3')
  })
})
