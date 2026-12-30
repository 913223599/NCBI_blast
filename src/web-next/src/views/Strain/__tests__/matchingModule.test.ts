import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { STATIC_LOCALES } from '../../../locales'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
const {
  mockPush,
  mockListMatchingPanels,
  mockCreateMatchingPanel,
  mockUpdateMatchingPanel,
  mockDeleteMatchingPanel,
  mockGetMatchingMatrix,
  mockBatchUpsertMatchingAssays,
  mockSaveAssayOdCurve,
  mockResolveMatchingEntities,
  mockAutoCreateMissingEntities,
  mockGetMatchingCoverage,
  mockGetMatchingGenomicBridge,
  mockExportWetDryDataset,
  mockListBiobankAttachments,
  mockUploadBiobankAttachment,
  mockGetBiobankAttachmentUrl,
  mockDeleteBiobankAttachment,
  mockListBiobankConnectors,
  mockPushMatchingToConnector,
} = vi.hoisted(() => ({
  mockPush: vi.fn().mockResolvedValue(undefined),
  mockListMatchingPanels: vi.fn(),
  mockCreateMatchingPanel: vi.fn(),
  mockUpdateMatchingPanel: vi.fn(),
  mockDeleteMatchingPanel: vi.fn(),
  mockGetMatchingMatrix: vi.fn(),
  mockBatchUpsertMatchingAssays: vi.fn(),
  mockSaveAssayOdCurve: vi.fn(),
  mockResolveMatchingEntities: vi.fn(),
  mockAutoCreateMissingEntities: vi.fn(),
  mockGetMatchingCoverage: vi.fn(),
  mockGetMatchingGenomicBridge: vi.fn(),
  mockExportWetDryDataset: vi.fn(),
  mockListBiobankAttachments: vi.fn(),
  mockUploadBiobankAttachment: vi.fn(),
  mockGetBiobankAttachmentUrl: vi.fn((id: string) => `http://127.0.0.1:8765/api/biobank/attachments/${id}/file`),
  mockDeleteBiobankAttachment: vi.fn(),
  mockListBiobankConnectors: vi.fn().mockResolvedValue({ connectors: [] }),
  mockPushMatchingToConnector: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({
    push: mockPush,
  }),
}))

vi.mock('../../../bridge', () => ({
  onEvent: vi.fn(() => vi.fn()),
  getBridge: () => ({
    listMatchingPanels: mockListMatchingPanels,
    createMatchingPanel: mockCreateMatchingPanel,
    updateMatchingPanel: mockUpdateMatchingPanel,
    deleteMatchingPanel: mockDeleteMatchingPanel,
    getMatchingMatrix: mockGetMatchingMatrix,
    batchUpsertMatchingAssays: mockBatchUpsertMatchingAssays,
    saveAssayOdCurve: mockSaveAssayOdCurve,
    resolveMatchingEntities: mockResolveMatchingEntities,
    autoCreateMissingEntities: mockAutoCreateMissingEntities,
    getMatchingCoverage: mockGetMatchingCoverage,
    getMatchingGenomicBridge: mockGetMatchingGenomicBridge,
    exportWetDryDataset: mockExportWetDryDataset,
    listBiobankAttachments: mockListBiobankAttachments,
    uploadBiobankAttachment: mockUploadBiobankAttachment,
    getBiobankAttachmentUrl: mockGetBiobankAttachmentUrl,
    deleteBiobankAttachment: mockDeleteBiobankAttachment,
    listBiobankConnectors: mockListBiobankConnectors,
    pushMatchingToConnector: mockPushMatchingToConnector,
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
}))

import MatchingModule from '../modules/matching/MatchingModule.vue'

function setupEmptyMocks(): void {
  mockListMatchingPanels.mockResolvedValue({ items: [], total: 0 })
  mockGetMatchingMatrix.mockResolvedValue({
    panel_id: null,
    metric: 'lysis_score',
    aggregation: 'mean',
    row_labels: [],
    row_ids: [],
    col_labels: [],
    col_ids: [],
    col_groups: [],
    values: [],
    cell_meta: [],
    matrix_csv: '',
    row_newick: null,
    col_newick: null,
    assay_count: 0,
  })
  mockGetMatchingCoverage.mockResolvedValue({
    panel_id: null,
    total_phages: 0,
    total_hosts: 0,
    total_assays: 0,
    positive_assays: 0,
    phage_stats: [],
    host_stats: [],
    refractory_hosts: [],
    recommended_set: [],
    total_covered: 0,
    coverage_pct: 0,
  })
  mockGetMatchingGenomicBridge.mockResolvedValue({
    panel_id: null,
    phages: [],
    hosts: [],
    summary: {
      total_phages: 0,
      sequenced_phages: 0,
      total_hosts: 0,
      sequenced_hosts: 0,
      both_sequenced_pairs: 0,
      total_assays: 0,
    },
  })
  mockExportWetDryDataset.mockResolvedValue({
    panel_id: null,
    format: 'json',
    count: 0,
    rows: [],
  })
  mockListBiobankAttachments.mockResolvedValue({ items: [], total: 0 })
}

function setupPopulatedMocks(): void {
  mockListMatchingPanels.mockResolvedValue({
    items: [
      {
        id: 'panel_kp_01',
        name: '肺炎克雷伯菌宿主谱面板',
        description: '临床耐药菌株交叉配型',
        assay_method: 'spot',
        default_metric: 'lysis_score',
        default_conditions: { moi: 0.1 },
        connector_id: null,
        last_synced_at: null,
        is_local_archived: true,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
        assay_count: 4,
      },
    ],
    total: 1,
  })

  mockGetMatchingMatrix.mockResolvedValue({
    panel_id: 'panel_kp_01',
    metric: 'lysis_score',
    aggregation: 'mean',
    row_ids: ['smp_phage_1', 'smp_phage_2'],
    row_labels: ['Phage_Alpha', 'Phage_Beta'],
    col_ids: ['smp_host_1', 'smp_host_2', 'ext:KP-Refractory'],
    col_labels: ['KP-101', 'KP-102', 'KP-Refractory'],
    col_groups: ['Klebsiella pneumoniae', 'Klebsiella pneumoniae', 'Klebsiella pneumoniae'],
    values: [
      [4, 2, 0],
      [1, 3, 0],
    ],
    cell_meta: [
      [
        {
          assay_ids: ['assay_11'],
          count: 1,
          spot_grade: 'CL',
          eop: 1.0,
          lysis_score: 4,
          plaque_diameter_mm: 2.5,
          halo_diameter_mm: 6.2,
          growth_inhibition_pct: 78.5,
          auc_ratio: 0.215,
          has_od_curve: true,
          source_type: 'manual',
        },
        {
          assay_ids: ['assay_12'],
          count: 1,
          spot_grade: '+',
          eop: 0.05,
          lysis_score: 2,
          plaque_diameter_mm: 1.2,
          halo_diameter_mm: null,
          growth_inhibition_pct: null,
          auc_ratio: null,
          has_od_curve: false,
          source_type: 'manual',
        },
        {
          assay_ids: ['assay_13'],
          count: 1,
          spot_grade: '-',
          eop: 0,
          lysis_score: 0,
          plaque_diameter_mm: null,
          halo_diameter_mm: null,
          growth_inhibition_pct: null,
          auc_ratio: null,
          has_od_curve: false,
          source_type: 'manual',
        },
      ],
      [
        {
          assay_ids: ['assay_21'],
          count: 1,
          spot_grade: '±',
          eop: 0.001,
          lysis_score: 1,
          plaque_diameter_mm: null,
          halo_diameter_mm: null,
          growth_inhibition_pct: null,
          auc_ratio: null,
          has_od_curve: false,
          source_type: 'manual',
        },
        {
          assay_ids: ['assay_22'],
          count: 1,
          spot_grade: '++',
          eop: 0.4,
          lysis_score: 3,
          plaque_diameter_mm: 1.8,
          halo_diameter_mm: 4.1,
          growth_inhibition_pct: 62.0,
          auc_ratio: 0.38,
          has_od_curve: true,
          source_type: 'manual',
        },
        {
          assay_ids: ['assay_23'],
          count: 1,
          spot_grade: '-',
          eop: 0,
          lysis_score: 0,
          plaque_diameter_mm: null,
          halo_diameter_mm: null,
          growth_inhibition_pct: null,
          auc_ratio: null,
          has_od_curve: false,
          source_type: 'manual',
        },
      ],
    ],
    matrix_csv: 'Phage,KP-101,KP-102,KP-Refractory\nPhage_Alpha,4,2,0\nPhage_Beta,1,3,0',
    row_newick: '(Phage_Alpha:0.5,Phage_Beta:0.5);',
    col_newick: null,
    assay_count: 6,
  })

  mockGetMatchingCoverage.mockResolvedValue({
    panel_id: 'panel_kp_01',
    available_species: ['Klebsiella pneumoniae', 'Escherichia coli'],
    total_phages: 2,
    total_hosts: 3,
    total_assays: 6,
    positive_assays: 3,
    species_breakdown: [
      {
        species: 'Klebsiella pneumoniae',
        total_phages: 2,
        total_hosts: 2,
        covered_hosts_count: 1,
        coverage_pct: 50,
        total_assays: 4,
        positive_assays: 2,
        positive_rate_pct: 50,
      },
      {
        species: 'Escherichia coli',
        total_phages: 2,
        total_hosts: 1,
        covered_hosts_count: 1,
        coverage_pct: 100,
        total_assays: 2,
        positive_assays: 1,
        positive_rate_pct: 50,
      },
    ],
    phage_stats: [
      {
        phage_id: 'smp_phage_1',
        phage_name: 'Phage_Alpha',
        covered_hosts_count: 2,
        tested_hosts_count: 3,
        coverage_rate: 66.7,
        mean_lysis_score: 2.0,
        mean_eop: 0.35,
        covered_hosts: ['KP-101', 'KP-102'],
      },
    ],
    host_stats: [],
    refractory_hosts: [
      {
        host_key: 'KP-Refractory',
        host_name: 'KP-Refractory',
        host_species: 'Klebsiella pneumoniae',
        covering_phages_count: 0,
        tested_phages_count: 2,
        is_refractory: true,
      },
    ],
    recommended_set: [
      {
        step: 1,
        phage_id: 'smp_phage_1',
        phage_name: 'Phage_Alpha',
        newly_covered_hosts: ['KP-101', 'KP-102'],
        cumulative_covered: 2,
        cumulative_coverage_pct: 66.7,
      },
    ],
    best_effect_set: {
      min_score_floor: 2,
      metric: 'lysis_score',
      steps: [
        {
          step: 1,
          phage_sample_id: 'smp_phage_1',
          phage_name: 'Phage_Alpha',
          newly_covered_hosts: ['KP-101'],
          newly_covered_count: 1,
          gain_mean_lysis_score: 4,
          newly_covered_host_scores: [
            { host_name: 'KP-101', best_score: 4, spot_grade: '+++' },
          ],
          score_breakdown: { '5': 0, '4': 1, '3': 0, '2': 0 },
          cumulative_covered: 1,
          total_hosts: 3,
          cumulative_coverage_pct: 33.33,
        },
        {
          step: 2,
          phage_sample_id: 'smp_phage_2',
          phage_name: 'Phage_Beta',
          newly_covered_hosts: ['KP-102'],
          newly_covered_count: 1,
          gain_mean_lysis_score: 3,
          newly_covered_host_scores: [
            { host_name: 'KP-102', best_score: 3, spot_grade: '++' },
          ],
          score_breakdown: { '5': 0, '4': 0, '3': 1, '2': 0 },
          cumulative_covered: 2,
          total_hosts: 3,
          cumulative_coverage_pct: 66.67,
        },
      ],
      phage_ids: ['smp_phage_1', 'smp_phage_2'],
      total_covered: 2,
      total_hosts: 3,
      coverage_pct: 66.67,
      refractory_hosts_count: 1,
      mean_best_lysis_score: 3.5,
      score_tier_counts: { '5': 0, '4': 1, '3': 1, '2': 0 },
      upgraded_host_count: 1,
    },
    best_effect_sets: {
      '2': {
        min_score_floor: 2,
        metric: 'lysis_score',
        steps: [
          {
            step: 1,
            phage_sample_id: 'smp_phage_1',
            phage_name: 'Phage_Alpha',
            newly_covered_hosts: ['KP-101'],
            newly_covered_count: 1,
            gain_mean_lysis_score: 4,
            newly_covered_host_scores: [
              { host_name: 'KP-101', best_score: 4, spot_grade: '+++' },
            ],
            score_breakdown: { '5': 0, '4': 1, '3': 0, '2': 0 },
            cumulative_covered: 1,
            total_hosts: 3,
            cumulative_coverage_pct: 33.33,
          },
          {
            step: 2,
            phage_sample_id: 'smp_phage_2',
            phage_name: 'Phage_Beta',
            newly_covered_hosts: ['KP-102'],
            newly_covered_count: 1,
            gain_mean_lysis_score: 3,
            newly_covered_host_scores: [
              { host_name: 'KP-102', best_score: 3, spot_grade: '++' },
            ],
            score_breakdown: { '5': 0, '4': 0, '3': 1, '2': 0 },
            cumulative_covered: 2,
            total_hosts: 3,
            cumulative_coverage_pct: 66.67,
          },
        ],
        phage_ids: ['smp_phage_1', 'smp_phage_2'],
        total_covered: 2,
        total_hosts: 3,
        coverage_pct: 66.67,
        refractory_hosts_count: 1,
        mean_best_lysis_score: 3.5,
        score_tier_counts: { '5': 0, '4': 1, '3': 1, '2': 0 },
        upgraded_host_count: 1,
      },
      '3': {
        min_score_floor: 3,
        metric: 'lysis_score',
        steps: [
          {
            step: 1,
            phage_sample_id: 'smp_phage_1',
            phage_name: 'Phage_Alpha',
            newly_covered_hosts: ['KP-101'],
            newly_covered_count: 1,
            gain_mean_lysis_score: 4,
            newly_covered_host_scores: [
              { host_name: 'KP-101', best_score: 4, spot_grade: '+++' },
            ],
            score_breakdown: { '5': 0, '4': 1, '3': 0, '2': 0 },
            cumulative_covered: 1,
            total_hosts: 3,
            cumulative_coverage_pct: 33.33,
          },
          {
            step: 2,
            phage_sample_id: 'smp_phage_2',
            phage_name: 'Phage_Beta',
            newly_covered_hosts: ['KP-102'],
            newly_covered_count: 1,
            gain_mean_lysis_score: 3,
            newly_covered_host_scores: [
              { host_name: 'KP-102', best_score: 3, spot_grade: '++' },
            ],
            score_breakdown: { '5': 0, '4': 0, '3': 1, '2': 0 },
            cumulative_covered: 2,
            total_hosts: 3,
            cumulative_coverage_pct: 66.67,
          },
        ],
        phage_ids: ['smp_phage_1', 'smp_phage_2'],
        total_covered: 2,
        total_hosts: 3,
        coverage_pct: 66.67,
        refractory_hosts_count: 1,
        mean_best_lysis_score: 3.5,
        score_tier_counts: { '5': 0, '4': 1, '3': 1, '2': 0 },
        upgraded_host_count: 1,
      },
      '4': {
        min_score_floor: 4,
        metric: 'lysis_score',
        steps: [
          {
            step: 1,
            phage_sample_id: 'smp_phage_1',
            phage_name: 'Phage_Alpha',
            newly_covered_hosts: ['KP-101'],
            newly_covered_count: 1,
            gain_mean_lysis_score: 4,
            newly_covered_host_scores: [
              { host_name: 'KP-101', best_score: 4, spot_grade: '+++' },
            ],
            score_breakdown: { '5': 0, '4': 1, '3': 0, '2': 0 },
            cumulative_covered: 1,
            total_hosts: 3,
            cumulative_coverage_pct: 33.33,
          },
        ],
        phage_ids: ['smp_phage_1'],
        total_covered: 1,
        total_hosts: 3,
        coverage_pct: 33.33,
        refractory_hosts_count: 2,
        mean_best_lysis_score: 4.0,
        score_tier_counts: { '5': 0, '4': 1, '3': 0, '2': 0 },
        upgraded_host_count: 0,
      },
    },
    total_covered: 2,
    coverage_pct: 66.7,
  })

  mockGetMatchingGenomicBridge.mockResolvedValue({
    panel_id: 'panel_kp_01',
    phages: [
      {
        sample_id: 'smp_phage_1',
        name: 'Phage_Alpha',
        sample_type: 'phage',
        species: 'Klebsiella phage',
        sequence_count: 1,
        has_wgs: true,
        seq_len: 46210,
        gc_content: 51.2,
        readiness_level: 'full',
        analysis_links: {},
        phage_morphotype: 'Podovirus',
        phage_lifestyle: 'virulent',
        checkv_completeness: 99.5,
      },
      {
        sample_id: 'smp_phage_2',
        name: 'Phage_Beta',
        sample_type: 'phage',
        species: 'Klebsiella phage',
        sequence_count: 1,
        has_wgs: true,
        seq_len: 52100,
        gc_content: 49.8,
        readiness_level: 'sequence_only',
        analysis_links: {},
      },
    ],
    hosts: [
      {
        sample_id: 'smp_host_1',
        name: 'KP-101',
        sample_type: 'bacteria',
        species: 'Klebsiella pneumoniae',
        sequence_count: 1,
        has_wgs: true,
        seq_len: 5400000,
        gc_content: 57.1,
        readiness_level: 'full',
        analysis_links: {},
        defense_count: 5,
      },
      {
        sample_id: 'ext:KP-Refractory',
        name: 'KP-Refractory',
        sample_type: 'bacteria',
        species: 'Klebsiella pneumoniae',
        sequence_count: 0,
        has_wgs: false,
        seq_len: 0,
        gc_content: null,
        readiness_level: 'unsequenced',
        analysis_links: {},
      },
    ],
    summary: {
      total_phages: 2,
      sequenced_phages: 2,
      total_hosts: 2,
      sequenced_hosts: 1,
      both_sequenced_pairs: 2,
      total_assays: 6,
    },
  })

  mockExportWetDryDataset.mockResolvedValue({
    panel_id: 'panel_kp_01',
    format: 'json',
    count: 2,
    rows: [
      {
        phage_sample_id: 'smp_phage_1',
        phage_name: 'Phage_Alpha',
        host_strain_id: 'smp_host_1',
        host_name: 'KP-101',
        host_species: 'Klebsiella pneumoniae',
        lysis_score: 4,
        spot_grade: 'CL',
        eop: 1.0,
        growth_inhibition_pct: 78.5,
        auc_ratio: 0.215,
        moi: 0.1,
      },
    ],
  })

  mockListBiobankAttachments.mockResolvedValue({
    items: [
      {
        id: 'att_01',
        entity_type: 'assay',
        entity_id: 'assay_11',
        file_name: 'spot_plate_kp101.png',
        file_ext: '.png',
        mime_type: 'image/png',
        size_bytes: 20480,
        sha256: 'abc',
        relative_path: 'assay/att_01.png',
        notes: '双层琼脂平板',
        created_at: '2026-12-01T00:00:00Z',
      },
    ],
    total: 1,
  })
}

describe('MatchingModule 菌株-噬菌体配型谱工作台', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockPush.mockResolvedValue(undefined)
    mockDeleteBiobankAttachment.mockResolvedValue({ success: true, id: 'att_01' })
  })

  it('无任何实测数据时展示诚实空态且不伪造矩阵数据，支持跳转数据连接器', async () => {
    setupEmptyMocks()
    const wrapper = mount(MatchingModule)
    await flushPromises()

    expect(wrapper.text()).toContain(STATIC_LOCALES.zh_CN['strain.matching.empty_title'])
    expect(wrapper.text()).toContain(STATIC_LOCALES.zh_CN['strain.matching.empty_desc'])
    expect(wrapper.find('[data-testid="matching-matrix-table"]').exists()).toBe(false)

    await wrapper.find('[data-testid="goto-connectors-btn"]').trigger('click')
    expect(mockPush).toHaveBeenCalledWith('/strain/connectors')
  })

  it('渲染二维配型矩阵、基因组就绪指示点、微角标，并支持指标切换与行列转置', async () => {
    setupPopulatedMocks()
    const wrapper = mount(MatchingModule)
    await flushPromises()

    const table = wrapper.find('[data-testid="matching-matrix-table"]')
    expect(table.exists()).toBe(true)
    expect(table.text()).toContain('Phage_Alpha')
    expect(table.text()).toContain('KP-101')

    // 验证基因组就绪指示点 (full / sequence_only)
    const alphaDot = wrapper.find('[data-testid="readiness-dot-smp_phage_1"]')
    expect(alphaDot.classes()).toContain('full')
    expect(alphaDot.attributes('title')).toContain('46210')
    expect(alphaDot.attributes('title')).toContain('Podovirus')

    const betaDot = wrapper.find('[data-testid="readiness-dot-smp_phage_2"]')
    expect(betaDot.classes()).toContain('sequence_only')

    // 验证 OD 与 H 微角标
    const firstCell = wrapper.find('[data-testid="matrix-cell-0-0"]')
    expect(firstCell.text()).toContain('4')
    expect(firstCell.text()).toContain('OD')
    expect(firstCell.text()).toContain('H')

    // 切换指标为 eop 并开启行聚类
    await wrapper.find('[data-testid="metric-select"]').setValue('eop')
    await flushPromises()
    expect(mockGetMatchingMatrix).toHaveBeenLastCalledWith(
      expect.objectContaining({
        panel_id: 'panel_kp_01',
        metric: 'eop',
      })
    )

    // 单按钮点击轮换聚类树：关闭 -> 双进化树 -> 仅行树
    const cycleBtn = wrapper.find('[data-testid="cluster-tree-cycle-btn"]')
    expect(cycleBtn.text()).toContain('关闭')
    await cycleBtn.trigger('click')
    await flushPromises()
    expect(mockGetMatchingMatrix).toHaveBeenLastCalledWith(
      expect.objectContaining({
        cluster_rows: true,
        cluster_cols: true,
      })
    )
    expect(cycleBtn.text()).toContain('双进化树')

    await cycleBtn.trigger('click')
    await flushPromises()
    expect(mockGetMatchingMatrix).toHaveBeenLastCalledWith(
      expect.objectContaining({
        cluster_rows: true,
        cluster_cols: false,
      })
    )
    expect(cycleBtn.text()).toContain('仅行树')

    // 行列转置切换
    await wrapper.find('[data-testid="transpose-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="matching-matrix-table"]').attributes('data-transposed')).toBe('true')
  })

  it('支持点击单元格打开抽屉，联动点滴等级保存测定，保存 OD600 曲线并删除附件确认', async () => {
    setupPopulatedMocks()
    mockBatchUpsertMatchingAssays.mockResolvedValue({
      success: true,
      saved_count: 1,
      items: [
        {
          id: 'assay_11',
          panel_id: 'panel_kp_01',
          phage_sample_id: 'smp_phage_1',
          phage_name: 'Phage_Alpha',
          host_strain_id: 'smp_host_1',
          host_name: 'KP-101',
          host_species: 'Klebsiella pneumoniae',
          assay_type: 'spot',
          lysis_score: 3,
          spot_grade: '++',
          eop: 1.0,
          plaque_diameter_mm: 2.5,
          halo_diameter_mm: 6.2,
          moi: 0.1,
          replicate_index: 1,
          growth_inhibition_pct: 78.5,
          auc_ratio: 0.215,
          od_curve: null,
          condition: {},
          assay_date: '2026-12-01',
          operator: 'Tester',
          notes: '',
          source_type: 'manual',
          source_connector_id: null,
          external_row_key: null,
          synced_at: null,
          is_verified: true,
          created_at: null,
          updated_at: null,
        },
      ],
    })
    mockSaveAssayOdCurve.mockResolvedValue({
      success: true,
      item: {
        id: 'assay_11',
        auc_ratio: 0.28,
        growth_inhibition_pct: 72.0,
        od_curve: [
          { time_h: 0, treated_od: 0.1, control_od: 0.1 },
          { time_h: 4, treated_od: 0.2, control_od: 0.8 },
        ],
      },
    })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    await wrapper.find('[data-testid="matrix-cell-0-0"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="assay-cell-drawer"]').exists()).toBe(true)
    expect(mockListBiobankAttachments).toHaveBeenCalledWith({
      entity_type: 'assay',
      entity_id: 'assay_11',
    })

    // 下拉选项应展示统一的 0-5 评分与等级标注（CL=5, +++=4, ++=3 ... -=0）
    const spotSelect = wrapper.find('[data-testid="spot-grade-select"]')
    const optionTexts = spotSelect.findAll('option').map((opt) => opt.text())
    expect(optionTexts).toContain('5分 · CL（全裂解）')
    expect(optionTexts).toContain('4分 · +++（强裂解）')
    expect(optionTexts).toContain('3分 · ++（中等裂解）')
    expect(optionTexts).toContain('0分 · -（无裂解）')

    // 点滴等级切换为 CL 自动联动 lysis_score = 5，切换为 ++ 自动联动 3
    await spotSelect.setValue('CL')
    const scoreInput = wrapper.find('[data-testid="lysis-score-input"]').element as HTMLInputElement
    expect(scoreInput.value).toBe('5')

    await spotSelect.setValue('++')
    expect(scoreInput.value).toBe('3')

    await wrapper.find('[data-testid="save-assay-btn"]').trigger('click')
    await flushPromises()
    // 覆盖已有读数前应弹出冲突确认
    const saveConfirm = useConfirmDialog()
    expect(saveConfirm.activeRequest.value?.title).toBe('覆盖已有读数')
    expect(saveConfirm.activeRequest.value?.message).toContain('Phage_Alpha')
    saveConfirm.settle(true)
    await flushPromises()
    expect(mockBatchUpsertMatchingAssays).toHaveBeenCalledWith(
      expect.objectContaining({
        default_panel_id: 'panel_kp_01',
        items: [
          expect.objectContaining({
            id: 'assay_11',
            spot_grade: '++',
            lysis_score: 3,
          }),
        ],
      })
    )

    // 粘贴 OD600 CSV 并解析绘制 SVG
    await wrapper.find('[data-testid="od-csv-textarea"]').setValue('0,0.10,0.10\n2,0.12,0.45\n4,0.14,0.85')
    await wrapper.find('[data-testid="parse-od-csv-btn"]').trigger('click')
    await flushPromises()

    const svg = wrapper.find('[data-testid="od-curve-svg"]')
    expect(svg.exists()).toBe(true)
    expect(svg.findAll('polyline').length).toBeGreaterThanOrEqual(2)

    await wrapper.find('[data-testid="save-od-curve-btn"]').trigger('click')
    await flushPromises()

    expect(mockSaveAssayOdCurve).toHaveBeenCalledWith(
      expect.objectContaining({
        assay_id: 'assay_11',
        points: expect.arrayContaining([
          expect.objectContaining({ time_h: 0, treated_od: 0.1, control_od: 0.1 }),
          expect.objectContaining({ time_h: 4, treated_od: 0.14, control_od: 0.85 }),
        ]),
      })
    )
    expect(wrapper.find('[data-testid="od-metrics-summary"]').text()).toContain('72')

    // 附件删除确认
    const confirmDialog = useConfirmDialog()
    const deleteBtn = wrapper.find('[data-testid="delete-att-att_01"]')
    await deleteBtn.trigger('click')
    expect(confirmDialog.activeRequest.value).not.toBeNull()
    confirmDialog.settle(true)
    await flushPromises()
    expect(mockDeleteBiobankAttachment).toHaveBeenCalledWith('att_01')
  })

  it('支持自动解析实体弹窗并一键逻辑建档绑定', async () => {
    setupPopulatedMocks()
    mockResolveMatchingEntities.mockResolvedValue({
      success: true,
      auto_linked_count: 1,
      unresolved_phages: [
        {
          role: 'phage',
          raw_name: 'Phage_Gamma',
          assay_ids: ['assay_99'],
          suggested_species: 'Klebsiella phage',
        },
      ],
      unresolved_hosts: [
        {
          role: 'host',
          raw_name: 'KP-Refractory',
          assay_ids: ['assay_13'],
          suggested_species: 'Klebsiella pneumoniae',
        },
      ],
    })
    mockAutoCreateMissingEntities.mockResolvedValue({
      success: true,
      created_count: 2,
      linked_assay_count: 2,
      created_records: [
        { id: 'smp_new_1', name: 'Phage_Gamma', role: 'phage' },
        { id: 'smp_new_2', name: 'KP-Refractory', role: 'host' },
      ],
    })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    await wrapper.find('[data-testid="resolve-entities-btn"]').trigger('click')
    await flushPromises()

    expect(mockResolveMatchingEntities).toHaveBeenCalledWith('panel_kp_01')
    const modal = wrapper.find('[data-testid="entity-resolve-modal"]')
    expect(modal.exists()).toBe(true)
    expect(modal.text()).toContain('Phage_Gamma')
    expect(modal.text()).toContain('KP-Refractory')

    await wrapper.find('[data-testid="auto-create-entities-btn"]').trigger('click')
    await flushPromises()

    expect(mockAutoCreateMissingEntities).toHaveBeenCalledWith(
      expect.arrayContaining([
        expect.objectContaining({ role: 'phage', raw_name: 'Phage_Gamma' }),
        expect.objectContaining({ role: 'host', raw_name: 'KP-Refractory' }),
      ])
    )
  })

  it('展示覆盖度统计、难治宿主与鸡尾酒推荐，支持导出干湿宽表与流转至 Figure Studio / Pan-Genomics', async () => {
    setupPopulatedMocks()
    mockExportWetDryDataset.mockImplementation(async (params?: { fmt?: string }) => {
      if (params?.fmt === 'tsv') {
        return { success: true, format: 'tsv', text: 'phage_name\thost_name\nPhage_Alpha\tKP-101\n' }
      }
      return {
        panel_id: 'panel_kp_01',
        format: 'json',
        count: 1,
        rows: [{ phage_name: 'Phage_Alpha', host_name: 'KP-101', lysis_score: 4 }],
      }
    })

    const createObjectUrlSpy = vi.fn(() => 'blob:mock-url')
    const revokeObjectUrlSpy = vi.fn()
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: createObjectUrlSpy,
      revokeObjectURL: revokeObjectUrlSpy,
    })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    // 1. 顶栏一键跳转 Figure Studio (studio_host_matrix)
    const workflowBus = useWorkflowBusStore()
    await wrapper.find('[data-testid="send-to-studio-btn"]').trigger('click')
    await flushPromises()

    const studioPending = workflowBus.peek('studio_host_matrix')
    expect(studioPending).not.toBeNull()
    expect(studioPending?.kind).toBe('host_matrix')
    expect(studioPending?.sourceModule).toBe('biobank_matching')
    expect(studioPending?.matrixCsv).toContain('Phage,KP-101,KP-102,KP-Refractory')
    expect(studioPending?.metadata?.colGroups).toEqual([
      'Klebsiella pneumoniae',
      'Klebsiella pneumoniae',
      'Klebsiella pneumoniae',
    ])

    // 2. 切换至覆盖度与干湿联动 Tab
    await wrapper.find('[data-testid="tab-btn-bridge"]').trigger('click')
    await flushPromises()

    const bridgePanel = wrapper.find('[data-testid="coverage-bridge-panel"]')
    expect(bridgePanel.exists()).toBe(true)
    expect(bridgePanel.text()).toContain('66.7%')
    expect(bridgePanel.text()).toContain('KP-Refractory')
    expect(bridgePanel.text()).toContain('Phage_Alpha')

    const covSpeciesSelect = wrapper.find('[data-testid="coverage-species-select"]')
    expect(covSpeciesSelect.exists()).toBe(true)
    await covSpeciesSelect.trigger('click')
    const speciesPanel = wrapper.get('[data-testid="coverage-species-select-panel"]')
    await speciesPanel.get('[data-testid="coverage-species-select-expand-其他"]').trigger('click')
    await speciesPanel.get('[data-testid="coverage-species-select-species-Klebsiella pneumoniae"]').setValue(true)
    await flushPromises()
    expect(mockGetMatchingCoverage).toHaveBeenCalledWith(
      expect.objectContaining({
        panel_id: 'panel_kp_01',
        host_species: 'Klebsiella pneumoniae',
      })
    )

    // 3. 下载 TSV 宽表
    await wrapper.find('[data-testid="export-tsv-btn"]').trigger('click')
    await flushPromises()
    expect(mockExportWetDryDataset).toHaveBeenCalledWith({
      panel_id: 'panel_kp_01',
      fmt: 'tsv',
    })
    expect(createObjectUrlSpy).toHaveBeenCalledTimes(1)

    // 4. 勾选已测序噬菌体并通过 SendToMenu 流转到 pan_genomics
    await wrapper.find('[data-testid="bridge-phage-check-smp_phage_1"]').setValue(true)
    await flushPromises()

    const sendTrigger = wrapper.find('[data-testid="bridge-phage-send-menu"] .send-to-trigger')
    await sendTrigger.trigger('click')
    await flushPromises()

    const menuItems = wrapper.findAll('[data-testid="bridge-phage-send-menu"] [role="menuitem"]')
    const panItem = menuItems.find((item) => item.text().includes('泛基因组分析'))
    expect(panItem).toBeDefined()
    await panItem!.trigger('click')
    await flushPromises()

    const panArtifact = workflowBus.peek('pan_genomics')
    expect(panArtifact).not.toBeNull()
    expect(panArtifact?.kind).toBe('sample_ids')
    expect(panArtifact?.sampleIds).toEqual(['smp_phage_1'])

    vi.unstubAllGlobals()
  })

  it('支持内联新建面板（含 IME 组字态回车守卫）与实验明细表筛选编辑', async () => {
    setupPopulatedMocks()
    mockCreateMatchingPanel.mockResolvedValue({
      success: true,
      item: {
        id: 'panel_new_02',
        name: '鲍曼不动杆菌交叉谱',
        description: '',
        assay_method: 'spot',
        default_metric: 'lysis_score',
        default_conditions: {},
        connector_id: null,
        last_synced_at: null,
        is_local_archived: true,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
        assay_count: 0,
      },
    })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    await wrapper.find('[data-testid="toggle-create-panel-btn"]').trigger('click')
    const nameInput = wrapper.find('[data-testid="new-panel-name-input"]')
    await nameInput.setValue('鲍曼不动杆菌交叉谱')

    // IME 组字态按 Enter 应被拦截，不触发创建
    await nameInput.trigger('keydown', { key: 'Enter', isComposing: true })
    expect(mockCreateMatchingPanel).not.toHaveBeenCalled()

    // 非组字态按 Enter 触发创建
    await nameInput.trigger('keydown', { key: 'Enter', isComposing: false })
    await flushPromises()
    expect(mockCreateMatchingPanel).toHaveBeenCalledWith(
      expect.objectContaining({
        name: '鲍曼不动杆菌交叉谱',
      })
    )

    // 切换至 Tab 2 实验明细与曲线
    await wrapper.find('[data-testid="tab-btn-assays"]').trigger('click')
    await flushPromises()

    const detailTable = wrapper.find('[data-testid="assays-detail-table"]')
    expect(detailTable.exists()).toBe(true)
    expect(detailTable.text()).toContain('Phage_Alpha')
    expect(detailTable.text()).toContain('KP-101')

    await detailTable.find('button').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="assay-cell-drawer"]').exists()).toBe(true)
  })

  it('支持矩阵密度三档切换（极简/紧凑/舒适）与持久化，并可展开在线表格同步条', async () => {
    window.localStorage.removeItem('biobank_matching_matrix_density')
    setupPopulatedMocks()

    const wrapper = mount(MatchingModule)
    await flushPromises()

    const table = wrapper.find('[data-testid="matching-matrix-table"]')
    expect(table.attributes('data-density')).toBe('compact')
    expect(table.attributes('data-header-orientation')).toBe('vertical')

    await wrapper.find('[data-testid="density-btn-ultra"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="matching-matrix-table"]').attributes('data-density')).toBe('ultra')
    expect(wrapper.find('[data-testid="matching-matrix-table"]').attributes('data-header-orientation')).toBe('vertical')
    expect(window.localStorage.getItem('biobank_matching_matrix_density')).toBe('ultra')

    await wrapper.find('[data-testid="density-btn-comfortable"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="matching-matrix-table"]').attributes('data-density')).toBe('comfortable')
    expect(wrapper.find('[data-testid="matching-matrix-table"]').attributes('data-header-orientation')).toBe('horizontal')

    await wrapper.find('[data-testid="toggle-online-sync-btn"]').trigger('click')
    await flushPromises()
    const syncBar = wrapper.find('[data-testid="matching-online-sync-bar"]')
    expect(syncBar.exists()).toBe(true)
    expect(syncBar.text()).toContain('下载配型表格 (.xlsx)')
  })

  it('在线推送遇远端冲突时弹窗确认并支持选择覆盖提交，且全部分属显示人类可读标签', async () => {
    setupPopulatedMocks()
    mockListBiobankConnectors.mockResolvedValue({
      connectors: [
        {
          id: 'conn_match_01',
          name: '腾讯文档-配型谱',
          plugin_id: 'tencent_docs_browser',
          target_type: 'matching_assays',
          enabled: true,
          auto_sync_sheet_id: '__all_matching_sheets__',
          last_sync_at: '2026-12-07T06:00:00Z',
        },
      ],
    })
    mockPushMatchingToConnector
      .mockResolvedValueOnce({
        ok: false,
        conflict: true,
        error_code: 'remote_conflict',
        message: '检测到远端「SMBS-明细」已有未同步变更',
      })
      .mockResolvedValueOnce({
        ok: true,
        updated_cells: 4,
        message: '已增量写入 4 个变更单元格',
      })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    await wrapper.find('[data-testid="toggle-online-sync-btn"]').trigger('click')
    await flushPromises()

    const selectEl = wrapper.find('[data-testid="matching-connector-select"]')
    expect(selectEl.text()).toContain('全部分属配型')
    expect(selectEl.text()).not.toContain('__all_matching_sheets__')

    const archiveBtn = wrapper.find('[data-testid="download-matching-archive-btn"]')
    expect(archiveBtn.exists()).toBe(true)

    const pushBtn = wrapper.find('[data-testid="push-matching-remote-btn"]')
    expect(pushBtn.exists()).toBe(true)

    const confirmDialog = useConfirmDialog()
    await pushBtn.trigger('click')
    await flushPromises()

    expect(mockPushMatchingToConnector).toHaveBeenCalledTimes(1)
    expect(mockPushMatchingToConnector).toHaveBeenNthCalledWith(1, 'conn_match_01', {
      panel_id: 'panel_kp_01',
      sync_matrix_sheet: true,
    })
    expect(confirmDialog.activeRequest.value).not.toBeNull()
    confirmDialog.settle(true)
    await flushPromises()

    expect(mockPushMatchingToConnector).toHaveBeenCalledTimes(2)
    expect(mockPushMatchingToConnector).toHaveBeenNthCalledWith(2, 'conn_match_01', {
      panel_id: 'panel_kp_01',
      sync_matrix_sheet: true,
      force_overwrite: true,
    })
  })

  it('9. 首屏仅按需加载当前 Tab 数据，实验明细表按页渲染不一次性挂载全量行', async () => {
    setupPopulatedMocks()
    const bigRows = Array.from({ length: 120 }, (_, i) => ({
      assay_id: `a_${i + 1}`,
      phage_sample_id: `ph_${i + 1}`,
      phage_name: `SMPS${String(i + 1).padStart(4, '0')}`,
      host_strain_id: `h_${i + 1}`,
      host_name: `SMBS${String(i + 1).padStart(4, '0')}`,
      host_species: '沙门氏菌',
      spot_grade: i % 2 === 0 ? '++' : '-',
      lysis_score: i % 2 === 0 ? 3 : 0,
      eop: null,
      plaque_diameter_mm: null,
      halo_diameter_mm: null,
      growth_inhibition_pct: null,
      auc_ratio: null,
      has_od_curve: false,
    }))
    mockExportWetDryDataset.mockResolvedValue({ success: true, rows: bigRows })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    // 默认在二维配型矩阵 Tab，不应在首屏立即拉取 3621 行实验明细与覆盖度
    expect(mockGetMatchingMatrix).toHaveBeenCalledTimes(1)
    expect(mockExportWetDryDataset).not.toHaveBeenCalled()
    expect(mockGetMatchingCoverage).not.toHaveBeenCalled()

    // 切到「实验明细与曲线」Tab 才按需拉取，且默认仅渲染前 50 行
    await wrapper.get('[data-testid="tab-btn-assays"]').trigger('click')
    await flushPromises()
    expect(mockExportWetDryDataset).toHaveBeenCalledTimes(1)
    expect(wrapper.findAll('[data-testid="assays-detail-table"] tbody tr')).toHaveLength(50)
    expect(wrapper.get('[data-testid="assays-pagination"]').text()).toContain('第 1 / 3 页')

    // 翻至第 3 页仅剩 20 行
    await wrapper.get('[data-testid="assays-page-next"]').trigger('click')
    await wrapper.get('[data-testid="assays-page-next"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[data-testid="assays-detail-table"] tbody tr')).toHaveLength(20)
    expect(wrapper.get('[data-testid="assays-pagination"]').text()).toContain('第 3 / 3 页')

    // 切到「覆盖度与基因组关联」Tab 才按需拉取覆盖度
    await wrapper.get('[data-testid="tab-btn-bridge"]').trigger('click')
    await flushPromises()
    expect(mockGetMatchingCoverage).toHaveBeenCalledTimes(1)
  })

  it('10. 选中面板后展示面板说明与方法/指标，支持行内编辑保存并在发送 Figure Studio 时附带说明', async () => {
    setupPopulatedMocks()
    mockUpdateMatchingPanel.mockResolvedValue({
      success: true,
      item: {
        id: 'panel_kp_01',
        name: '肺炎克雷伯菌宿主谱面板',
        description: '补充 2026Q4 临床复测备注',
        assay_method: 'spot',
        default_metric: 'lysis_score',
        default_conditions: { moi: 0.1 },
        connector_id: null,
        last_synced_at: null,
        is_local_archived: true,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-14T00:00:00Z',
        assay_count: 4,
      },
    })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    const metaBar = wrapper.get('[data-testid="active-panel-meta-bar"]')
    expect(metaBar.text()).toContain('点滴法')
    expect(metaBar.text()).toContain('裂解评分')
    expect(wrapper.get('[data-testid="active-panel-description"]').text()).toContain('临床耐药菌株交叉配型')

    // 点击编辑说明并保存
    await wrapper.get('[data-testid="edit-panel-desc-btn"]').trigger('click')
    await wrapper.get('[data-testid="edit-panel-desc-input"]').setValue('补充 2026Q4 临床复测备注')
    await wrapper.get('[data-testid="save-panel-desc-btn"]').trigger('click')
    await flushPromises()

    expect(mockUpdateMatchingPanel).toHaveBeenCalledWith(
      'panel_kp_01',
      expect.objectContaining({
        name: '肺炎克雷伯菌宿主谱面板',
        description: '补充 2026Q4 临床复测备注',
      })
    )
    expect(wrapper.get('[data-testid="active-panel-description"]').text()).toContain('补充 2026Q4 临床复测备注')

    // 发送至 Figure Studio 时 metadata 携带最新面板说明
    const workflowBus = useWorkflowBusStore()
    await wrapper.get('[data-testid="send-to-studio-btn"]').trigger('click')
    await flushPromises()
    const pending = workflowBus.peek('studio_host_matrix')
    expect(pending?.metadata?.panelDescription).toBe('补充 2026Q4 临床复测备注')
  })

  it('11. 在线同步条当推送返回 verified=false 时绝不弹出绿色成功提示', async () => {
    const { useAppStore } = await import('../../../stores/app')
    setupPopulatedMocks()
    mockListBiobankConnectors.mockResolvedValue({
      connectors: [
        {
          id: 'conn_match_unverified',
          name: '腾讯文档配型谱',
          plugin_id: 'tencent_docs_browser',
          target_type: 'matching_assays',
          enabled: true,
          auto_sync_sheet_id: '__all_matching_sheets__',
          last_sync_at: '2026-12-07T06:00:00Z',
        },
      ],
    })
    mockPushMatchingToConnector.mockResolvedValueOnce({
      ok: true,
      verified: false,
      message: '回读未通过核验',
    })

    const wrapper = mount(MatchingModule)
    await flushPromises()
    const appStore = useAppStore()
    const notifySpy = vi.spyOn(appStore, 'showNotification')

    await wrapper.find('[data-testid="toggle-online-sync-btn"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="push-matching-remote-btn"]').trigger('click')
    await flushPromises()

    expect(notifySpy).toHaveBeenCalled()
    expect(notifySpy).not.toHaveBeenCalledWith(expect.any(String), 'success')
    expect(notifySpy).toHaveBeenCalledWith(expect.stringContaining('核验'), 'warning')
  })

  it('12. 覆盖度与鸡尾酒页签始终默认展示最优最大覆盖推荐，支持切换 ≥2/≥3/≥4 分底线并复制全量清单', async () => {
    setupPopulatedMocks()
    const writeTextSpy = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextSpy },
      configurable: true,
    })

    const wrapper = mount(MatchingModule)
    await flushPromises()

    await wrapper.get('[data-testid="tab-btn-bridge"]').trigger('click')
    await flushPromises()

    // 已彻底移除无意义的最简模式切换按钮，默认直接展示最优推荐摘要条与分值
    expect(wrapper.find('[data-testid="recommend-mode-threshold-btn"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="recommend-mode-best-btn"]').exists()).toBe(false)

    const summaryBar = wrapper.get('[data-testid="best-effect-summary-bar"]')
    expect(summaryBar.text()).toContain('2 / 3')
    expect(summaryBar.text()).toContain('3.50')
    expect(summaryBar.text()).not.toContain('较当前阈值方案')
    expect(wrapper.text()).toContain('KP-101(4分)')
    expect(wrapper.text()).toContain('KP-102(3分)')

    const copyBtn = wrapper.get('[data-testid="copy-best-effect-list-btn"]')
    expect(copyBtn.attributes('type')).toBe('button')
    await copyBtn.trigger('click')
    await flushPromises()
    expect(writeTextSpy).toHaveBeenCalledTimes(1)
    expect(writeTextSpy.mock.calls[0]?.[0]).toContain('Phage_Alpha')
    expect(writeTextSpy.mock.calls[0]?.[0]).toContain('Phage_Beta')

    // 切换至 >=4 分底线，同步更新覆盖数、难治门槛、分档芯片与复制内容
    const floor4Btn = wrapper.get('[data-testid="best-floor-btn-4"]')
    const floor3Btn = wrapper.get('[data-testid="best-floor-btn-3"]')
    const floor2Btn = wrapper.get('[data-testid="best-floor-btn-2"]')
    expect(floor2Btn.attributes('type')).toBe('button')
    expect(floor3Btn.attributes('type')).toBe('button')
    expect(floor4Btn.attributes('type')).toBe('button')

    await floor4Btn.trigger('click')
    await flushPromises()
    const summary4 = wrapper.get('[data-testid="best-effect-summary-bar"]')
    expect(summary4.text()).toContain('1 / 3')
    expect(summary4.text()).toContain('最高<4分')
    expect(summary4.text()).not.toContain('+(2分)')
    expect(summary4.text()).not.toContain('++(3分)')
    expect(wrapper.text()).not.toContain('KP-102(3分)')

    await copyBtn.trigger('click')
    await flushPromises()
    expect(writeTextSpy.mock.calls[1]?.[0]).toContain('Phage_Alpha')
    expect(writeTextSpy.mock.calls[1]?.[0]).not.toContain('Phage_Beta')

    await floor3Btn.trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="best-effect-summary-bar"]').text()).toContain('2 / 3')
    expect(wrapper.get('[data-testid="best-effect-summary-bar"]').text()).toContain('最高<3分')
  })

  it('13. 二维配型矩阵支持行/列搜索、双轴勾选、仅展示勾选数据并与工作台顶栏选中态联动', async () => {
    setupPopulatedMocks()
    const wrapper = mount(MatchingModule)
    await flushPromises()

    // 初始 2 行 x 3 列
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(3)

    // 搜索行：Phage_Alpha -> 1 行；点击勾选匹配
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('Phage_Alpha')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(1)
    await wrapper.get('[data-testid="matrix-row-select-matched-btn"]').trigger('click')
    await flushPromises()

    // 搜索列：KP-102 -> 1 列；直接点表头复选框勾选
    await wrapper.get('[data-testid="matrix-col-search-input"]').setValue('KP-102')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(1)
    await wrapper.get('[data-testid="col-check-smp_host_2"]').setValue(true)
    await flushPromises()

    // 清空搜索词后，开启「仅展示已勾选」-> 精准展示 1 行 (Phage_Alpha) x 1 列 (KP-102)
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('')
    await wrapper.get('[data-testid="matrix-col-search-input"]').setValue('')
    await wrapper.get('[data-testid="matrix-show-selected-only-btn"]').trigger('click')
    await flushPromises()

    const table = wrapper.get('[data-testid="matching-matrix-table"]')
    expect(table.findAll('tbody tr')).toHaveLength(1)
    expect(table.findAll('thead th.host-col-header')).toHaveLength(1)
    expect(table.text()).toContain('Phage_Alpha')
    expect(table.text()).toContain('KP-102')
    expect(table.text()).not.toContain('Phage_Beta')
    expect(table.text()).not.toContain('KP-101')

    // 顶栏应同步出现「发送选中噬菌体」与「发送选中宿主」流转菜单
    expect(wrapper.text()).toContain('发送选中噬菌体')
    expect(wrapper.text()).toContain('发送选中宿主')
  })
})
