import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../../../../../bridge/electron-bridge', () => ({
  getBridge: () => ({
    get_assembly_history: vi.fn().mockResolvedValue([]),
    request_directory_select: vi.fn().mockResolvedValue(null),
    request_file_load: vi.fn().mockResolvedValue(null),
  }),
}))

import PhageDiscoveryHistory from '../components/PhageDiscoveryHistory.vue'
import PhageDiscoveryResults from '../components/PhageDiscoveryResults.vue'
import PhageDiscoverySetup from '../components/PhageDiscoverySetup.vue'
import PhageOverlayMap from '../components/PhageOverlayMap.vue'
import type {
  PhageContigOverlayData,
  PhageRegionItem,
  PhageScanResultPayload,
  PhageTaskRecord,
} from '../types'

function createSampleRegion(overrides: Partial<PhageRegionItem> = {}): PhageRegionItem {
  return {
    index: 0,
    region_id: 'Phage_001',
    contig_id: 'NC_007795.1',
    start_bp: 1458400,
    end_bp: 1510200,
    start_1based: 1458401,
    end_1based: 1510200,
    length_bp: 51800,
    peak_score: 0.992,
    mean_score: 0.929,
    window_count: 26,
    gc_percent: 33.4,
    orf_count: 56,
    completeness_key: 'high',
    completeness_label: '完整候选前噬菌体 (模型高置信)',
    gate_decision: 'bypass',
    gate_tier: '',
    hallmark_hits: 0,
    non_amg_hits: 0,
    transposase_hits: 0,
    amg_hits: 0,
    matched_titles: [],
    profile: [
      { start_bp: 1456400, end_bp: 1458400, prob: 0.12, in_region: false },
      { start_bp: 1458400, end_bp: 1510200, prob: 0.96, in_region: true },
      { start_bp: 1510200, end_bp: 1512200, prob: 0.15, in_region: false },
    ],
    gbk_file: 'Phage_001.gbk',
    ...overrides,
  }
}

function createFastaOverlayData(): PhageContigOverlayData {
  const region = createSampleRegion()
  return {
    contig_id: 'NC_007795.1',
    length_bp: 2821361,
    gc_percent: 32.9,
    source_format: 'fasta',
    base_tracks: [
      { start_bp: 0, end_bp: 100000, gc_pct: 33.0, gc_skew: 0.05, gene_count: 2 },
      { start_bp: 1400000, end_bp: 1600000, gc_pct: 34.1, gc_skew: -0.04, gene_count: 4 },
    ],
    score_tracks: [
      { start_bp: 0, end_bp: 1458400, max_prob: 0.15, mean_prob: 0.05 },
      { start_bp: 1458400, end_bp: 1510200, max_prob: 0.992, mean_prob: 0.929 },
      { start_bp: 1510200, end_bp: 2821361, max_prob: 0.1, mean_prob: 0.04 },
    ],
    base_features: [
      {
        index: 0,
        type: 'CDS',
        start_bp: 1460000,
        end_bp: 1461500,
        strand: 1,
        locus_tag: 'ORF_0001',
        gene: '',
        product: 'putative predicted ORF (500 aa)',
        note: '',
        source: 'Pyrodigal de novo',
        overlay_region_id: 'Phage_001',
        in_prophage: true,
      },
      {
        index: 1,
        type: 'CDS',
        start_bp: 200000,
        end_bp: 201200,
        strand: -1,
        locus_tag: 'ORF_0002',
        gene: '',
        product: 'putative predicted ORF (400 aa)',
        note: '',
        source: 'Pyrodigal de novo',
        overlay_region_id: null,
        in_prophage: false,
      },
    ],
    regions: [region],
    rejected_candidates: [],
  }
}

function createGenbankOverlayData(withMarkers: boolean): PhageContigOverlayData {
  const base = createFastaOverlayData()
  return {
    ...base,
    source_format: 'genbank',
    base_features: withMarkers
      ? [
          {
            index: 0,
            type: 'CDS',
            start_bp: 1458600,
            end_bp: 1459800,
            strand: 1,
            locus_tag: 'SAOUHSC_01500',
            gene: 'int',
            product: 'phage integrase',
            note: '',
            source: 'GenBank annotation',
            overlay_region_id: 'Phage_001',
            in_prophage: true,
          },
          {
            index: 1,
            type: 'tRNA',
            start_bp: 1458000,
            end_bp: 1458080,
            strand: 1,
            locus_tag: 'SAOUHSC_t01',
            gene: 'trnA',
            product: 'tRNA-Ala',
            note: '',
            source: 'GenBank annotation',
            overlay_region_id: null,
            in_prophage: false,
          },
        ]
      : [
          {
            index: 0,
            type: 'CDS',
            start_bp: 1460000,
            end_bp: 1461500,
            strand: 1,
            locus_tag: 'SAOUHSC_01501',
            gene: '',
            product: 'hypothetical protein',
            note: '',
            source: 'GenBank annotation',
            overlay_region_id: 'Phage_001',
            in_prophage: true,
          },
        ],
  }
}

function createTaskAndResult(): { task: PhageTaskRecord; result: PhageScanResultPayload } {
  const region = createSampleRegion()
  const task: PhageTaskRecord = {
    task_id: 'task_test_001',
    task_name: 'NC_007795.1_Staphylococcus',
    model_id: 'student_v4_2',
    model_version: 'V4.2',
    device: 'cuda',
    apply_protein_gate: false,
    status: 'completed',
    progress: 100,
    current_step: '扫描完成',
    created_at: '2026-11-14T00:00:00Z',
    updated_at: '2026-11-14T00:01:00Z',
    summary: {},
    files: { fasta: 'regions.fasta', tsv: 'regions.tsv' },
    result_path: 'result.json',
  }
  const result: PhageScanResultPayload = {
    task_id: task.task_id,
    task_name: task.task_name,
    summary: {
      contig_count: 1,
      total_bp: 2821361,
      total_windows: 1128,
      raw_region_count: 1,
      region_count: 1,
      rejected_count: 0,
      total_prophage_bp: 51800,
      prophage_fraction_pct: 1.836,
      source_format: 'fasta',
      model_id: 'student_v4_2',
      model_version: 'V4.2',
      model_label: 'Student V4.2',
      device_used: 'cuda',
      apply_protein_gate: false,
      timings_sec: { total_sec: 2.34 },
    },
    contigs: [
      {
        id: 'NC_007795.1',
        length: 2821361,
        gc_percent: 32.9,
        hit_count: 1,
        source_format: 'fasta',
        base_feature_count: 2,
      },
    ],
    regions: [region],
    rejected_candidates: [],
    files: { fasta: 'regions.fasta', tsv: 'regions.tsv' },
  }
  return { task, result }
}

describe('PhageDiscoveryResults 与 PhageOverlayMap 回归测试', () => {
  it('移除与叠图工作台重复的旧边界精细概率曲线卡片并保留清单与联动能力', async () => {
    const { task, result } = createTaskAndResult()
    const overlayData = createFastaOverlayData()

    const wrapper = mount(PhageDiscoveryResults, {
      props: {
        task,
        result,
        isLoading: false,
        overlayData,
        isOverlayLoading: false,
      },
    })

    // 保留新叠图工作台与前噬菌体清单
    expect(wrapper.text()).toContain('目标基因组底图与前噬菌体预测叠图工作台')
    expect(wrapper.text()).toContain('识别前噬菌体清单')

    // 确认已彻底移除重合的旧曲线卡片
    expect(wrapper.text()).not.toContain('边界精细概率曲线 (200bp SubBin 分辨率)')
    expect(wrapper.find('.profile-svg').exists()).toBe(false)

    // 叠图底部的快捷联动按钮应可透传 open-viewer / open-annotation
    const viewerBtn = wrapper.find('[data-testid="active-region-viewer-btn"]')
    const annoBtn = wrapper.find('[data-testid="active-region-anno-btn"]')
    expect(viewerBtn.exists()).toBe(true)
    expect(annoBtn.exists()).toBe(true)

    await viewerBtn.trigger('click')
    await annoBtn.trigger('click')
    expect(wrapper.emitted('open-viewer')?.[0]).toEqual([0])
    expect(wrapper.emitted('open-annotation')?.[0]).toEqual([0])
  })

  it('FASTA + Pyrodigal 模式下不虚构整合酶/转座酶与 tRNA/rRNA 能力，并自适应 badge 宽度防裁切', async () => {
    const overlayData = createFastaOverlayData()
    const wrapper = mount(PhageOverlayMap, {
      props: {
        contigs: [
          {
            id: 'NC_007795.1',
            length: 2821361,
            gc_percent: 32.9,
            hit_count: 1,
            source_format: 'fasta',
            base_feature_count: 2,
          },
        ],
        selectedContigId: 'NC_007795.1',
        overlayData,
        isLoading: false,
        selectedRegionIndex: 0,
      },
    })

    const legendText = wrapper.find('.legend-strip').text()
    expect(legendText).not.toContain('整合酶 / 转座酶')
    expect(legendText).not.toContain('tRNA / rRNA')
    expect(legendText).toContain('区段内 ORF')
    expect(legendText).toContain('宿主 ORF')

    const toggleText = wrapper.find('.layer-toggles').text()
    expect(toggleText).not.toContain('CDS/tRNA')
    expect(toggleText).toContain('底图特征 (ORF)')

    const placeholder = wrapper.find('.feat-search-input').attributes('placeholder') || ''
    expect(placeholder.toLowerCase()).not.toContain('integrase')
    expect(placeholder.toLowerCase()).not.toContain('trna')

    // 校验 Phage_001 线性 badge 背景矩形宽度足够容纳文本不被白色背景截断
    const badgeRect = wrapper.find('[data-region-badge="Phage_001"]')
    expect(badgeRect.exists()).toBe(true)
    expect(Number(badgeRect.attributes('width'))).toBeGreaterThanOrEqual(60)

    // 校验底部当前激活区段的联动按钮触发
    await wrapper.find('[data-testid="active-region-viewer-btn"]').trigger('click')
    await wrapper.find('[data-testid="active-region-anno-btn"]').trigger('click')
    expect(wrapper.emitted('open-region-viewer')?.[0]).toEqual([0])
    expect(wrapper.emitted('open-annotation')?.[0]).toEqual([0])
  })

  it('GenBank 模式且底图真正包含整合酶与 tRNA 注释时按需显示对应图例与开关标签', () => {
    const overlayWithMarkers = createGenbankOverlayData(true)
    const wrapperWithMarkers = mount(PhageOverlayMap, {
      props: {
        contigs: [
          {
            id: 'NC_007795.1',
            length: 2821361,
            gc_percent: 32.9,
            hit_count: 1,
            source_format: 'genbank',
            base_feature_count: 2,
          },
        ],
        selectedContigId: 'NC_007795.1',
        overlayData: overlayWithMarkers,
        isLoading: false,
        selectedRegionIndex: 0,
      },
    })

    const legendWithMarkers = wrapperWithMarkers.find('.legend-strip').text()
    expect(legendWithMarkers).toContain('整合酶 / 转座酶')
    expect(legendWithMarkers).toContain('tRNA / rRNA')
    expect(legendWithMarkers).toContain('区段内基因')
    expect(wrapperWithMarkers.find('.layer-toggles').text()).toContain('CDS/tRNA')

    // GenBank 但无任何 integrase 或 tRNA 注释时，也不误显示这两个图例
    const overlayWithoutMarkers = createGenbankOverlayData(false)
    const wrapperWithoutMarkers = mount(PhageOverlayMap, {
      props: {
        contigs: [
          {
            id: 'NC_007795.1',
            length: 2821361,
            gc_percent: 32.9,
            hit_count: 1,
            source_format: 'genbank',
            base_feature_count: 1,
          },
        ],
        selectedContigId: 'NC_007795.1',
        overlayData: overlayWithoutMarkers,
        isLoading: false,
        selectedRegionIndex: 0,
      },
    })
    const legendWithoutMarkers = wrapperWithoutMarkers.find('.legend-strip').text()
    expect(legendWithoutMarkers).not.toContain('整合酶 / 转座酶')
    expect(legendWithoutMarkers).not.toContain('tRNA / rRNA')
  })

  it('根据模型元数据正确显示 Stage 1.2 名称而非固定写死 V4.2', () => {
    const setupWrapper = mount(PhageDiscoverySetup, {
      props: {
        capabilities: {
          models: [
            {
              model_id: 'student_v4_2',
              label: 'Stage 1.2 边界精修模型',
              version: 'V4.2',
              priority: 1,
              path: 'models/student_v4_2',
              weights_file: 'models/student_v4_2/student_v4.pt',
              params: 3715879,
              feature_profile: 'stage1',
              func_dim: 9,
              has_context_refiner: true,
              has_subbin_refiner: true,
              decoder_defaults: {
                seed_threshold: 0.95,
                extend_threshold: 0.3,
                sub_threshold: 0.35,
                merge_gap_bp: 3000,
                min_region_bp: 3000,
              },
              recommended: true,
            },
          ],
          compute: {
            cpu_cores: 16,
            safe_workers: 14,
            cuda_available: true,
            gpu_name: 'RTX 4070',
            gpu_vram_gb: 12,
            default_device: 'cuda',
          },
          protein_gate: { ready: true, blastp_bin: 'blastp', blast_db: 'phage_refseq_prot' },
          has_model: true,
        },
        isCapabilitiesLoading: false,
        isInspecting: false,
        isSubmitting: false,
        isQueueBusy: false,
        inspectedContigs: [],
        inspectTotalBp: 0,
      },
    })
    expect(setupWrapper.find('.version-pill').text()).toBe('Stage 1.2')
    expect(setupWrapper.text()).toContain('Stage 1.2 边界精修模型')
    expect(setupWrapper.text()).not.toContain('启动 V4.2')
    const taskNameInput = setupWrapper.find('input[placeholder="输入样本或菌株标识"]')
    expect((taskNameInput.element as HTMLInputElement).value).toBe('PhageDiscovery_Stage1_2')
    expect(setupWrapper.html()).not.toContain('PhageDiscovery_V42')
    expect(setupWrapper.html()).not.toContain('自定义 V4.2 模型目录')
    expect(setupWrapper.html()).not.toContain('纯 V4.2 神经引擎')
    expect(setupWrapper.html()).not.toContain('恢复 V4.2 默认')

    const { task, result } = createTaskAndResult()
    task.summary = { model_label: 'Stage 1.2 边界精修模型' }
    result.summary.model_label = 'Stage 1.2 边界精修模型'

    const historyWrapper = mount(PhageDiscoveryHistory, {
      props: { tasks: [task] },
    })
    expect(historyWrapper.find('.tag-badge.version').text()).toBe('Stage 1.2')

    const runningTask = {
      ...task,
      status: 'running' as const,
      model_id: 'stage1_2',
      model_version: 'V4.2',
      summary: {},
    }
    const runningHistoryWrapper = mount(PhageDiscoveryHistory, {
      props: { tasks: [runningTask] },
    })
    expect(runningHistoryWrapper.find('.tag-badge.version').text()).toBe('Stage 1.2')

    const resultsWrapper = mount(PhageDiscoveryResults, {
      props: {
        task,
        result,
        isLoading: false,
        overlayData: null,
        isOverlayLoading: false,
      },
    })
    expect(resultsWrapper.find('.ver-badge').text()).toBe('Stage 1.2')
    expect(resultsWrapper.text()).not.toContain('V4.2 总推理耗时')
  })

  it('存在 Unified V4 模型时在设置页、历史页与结果页准确显示 Unified 徽章与功能分区', async () => {
    const uniSetup = mount(PhageDiscoverySetup, {
      props: {
        capabilities: {
          models: [
            {
              model_id: 'unified',
              label: 'Unified 分化按需模型 (Stage 1.2 DNA底座 + UnifiedJudge)',
              version: 'Unified V4',
              priority: 1,
              path: 'models/full_v4/stage1_2',
              weights_file: 'models/full_v4/stage1_2/stage1_2.pt',
              params: 5400597,
              feature_profile: 'stage1',
              func_dim: 9,
              has_context_refiner: true,
              has_subbin_refiner: true,
              has_unified_judge: true,
              unified_judge_dir: 'models/full_v4/orf_judge_unified',
              unified_models_root: 'models/full_v4',
              decoder_defaults: {
                seed_threshold: 0.95,
                extend_threshold: 0.3,
                sub_threshold: 0.35,
                merge_gap_bp: 3000,
                min_region_bp: 3000,
              },
              recommended: true,
            },
            {
              model_id: 'stage1_2',
              label: 'Stage 1.2 DNA底座模型 (兼容项)',
              version: 'Stage 1.2',
              priority: 2,
              path: 'models/full_v4/stage1_2',
              weights_file: 'models/full_v4/stage1_2/stage1_2.pt',
              params: 3715879,
              feature_profile: 'stage1',
              func_dim: 9,
              has_context_refiner: true,
              has_subbin_refiner: true,
              has_unified_judge: false,
              decoder_defaults: {
                seed_threshold: 0.95,
                extend_threshold: 0.3,
                sub_threshold: 0.35,
                merge_gap_bp: 3000,
                min_region_bp: 3000,
              },
              recommended: false,
            },
          ],
          compute: {
            cpu_cores: 16,
            safe_workers: 14,
            cuda_available: true,
            gpu_name: 'RTX 4070',
            gpu_vram_gb: 8,
            default_device: 'cuda',
          },
          protein_gate: { ready: false, blastp_bin: '', blast_db: '' },
          has_model: true,
        },
        isCapabilitiesLoading: false,
        isInspecting: false,
        isSubmitting: false,
        isQueueBusy: false,
        inspectedContigs: [],
        inspectTotalBp: 0,
      },
    })
    expect(uniSetup.find('.version-pill').text()).toBe('Unified V4')
    expect(uniSetup.text()).toContain('Unified 按需分化蛋白引擎已就绪')
    expect(uniSetup.text()).toContain('统一根目录')
    expect(uniSetup.text()).toContain('models/full_v4')
    expect(uniSetup.text()).toContain('DNA 底座')
    expect(uniSetup.text()).toContain('models/full_v4/stage1_2')
    expect(uniSetup.text()).toContain('分化蛋白引擎')
    expect(uniSetup.text()).toContain('models/full_v4/orf_judge_unified')
    const select = uniSetup.find('#phage-model-select')
    expect(select.exists()).toBe(true)
    expect((select.element as HTMLSelectElement).value).toBe('unified')
    await select.setValue('stage1_2')
    expect(uniSetup.find('.version-pill').text()).toBe('Stage 1.2')
    expect(uniSetup.text()).toContain('模型目录')
    expect(uniSetup.text()).not.toContain('分化蛋白引擎')
    await select.setValue('unified')
    await uniSetup.find('button.sample-btn').trigger('click')
    await uniSetup.find('button.submit-btn').trigger('click')
    const submitted = uniSetup.emitted('submit')?.[0]?.[0] as any
    expect(submitted?.model_id).toBe('unified')
    expect(submitted?.task_name).toBe('Demo_Genome_Unified')

    const { task, result } = createTaskAndResult()
    task.model_id = 'unified'
    task.model_version = 'Unified V4'
    task.summary = { model_label: 'Unified 分化按需模型 (Stage 1.2 DNA底座 + UnifiedJudge)', model_version: 'Unified V4' }
    result.summary.model_id = 'unified'
    result.summary.model_version = 'Unified V4'
    result.summary.model_label = 'Unified 分化按需模型 (Stage 1.2 DNA底座 + UnifiedJudge)'
    result.summary.routing_stats = { protein_skip_ratio: 0.85, unified_judge_mode: true }
    result.regions[0].functional_modules = {
      active_modules: ['head_packaging', 'tail', 'lysis'],
      unified_core_active_count: 3,
    }

    const uniHistory = mount(PhageDiscoveryHistory, { props: { tasks: [task] } })
    expect(uniHistory.find('.tag-badge.version').text()).toBe('Unified V4')

    const uniResults = mount(PhageDiscoveryResults, {
      props: {
        task,
        result,
        isLoading: false,
        overlayData: null,
        isOverlayLoading: false,
      },
    })
    expect(uniResults.find('.ver-badge').text()).toBe('Unified V4')
    expect(uniResults.text()).toContain('85.0%')
    expect(uniResults.text()).toContain('head_packaging')
  })

  it('CheckV 成功时在顶部与明细表展示质量结果，失败时展示原因告警横幅', () => {
    const { task, result } = createTaskAndResult()
    result.summary.checkv = {
      status: 'ok',
      available: true,
      evaluated_count: 1,
      matched_count: 1,
      high_quality_count: 1,
      primary: {
        contig_id: 'Phage_001',
        checkv_quality: 'High-quality',
        completeness: 98.5,
        contamination: 0,
      },
    }
    result.regions[0].checkv = {
      contig_id: 'Phage_001',
      checkv_quality: 'High-quality',
      completeness: 98.5,
      contamination: 0,
    }

    const okWrapper = mount(PhageDiscoveryResults, {
      props: {
        task,
        result,
        isLoading: false,
        overlayData: null,
        isOverlayLoading: false,
      },
    })

    const topBadge = okWrapper.find('[data-testid="phage-checkv-top-badge"]')
    expect(topBadge.exists()).toBe(true)
    expect(topBadge.text()).toContain('CheckV')
    expect(topBadge.text()).toContain('High-quality')
    expect(topBadge.text()).toContain('98.5%')
    expect(okWrapper.find('[data-testid="region-checkv-badge"]').text()).toContain('High-quality')
    expect(okWrapper.find('[data-testid="phage-checkv-status-banner"]').exists()).toBe(false)

    const { task: failTask, result: failResult } = createTaskAndResult()
    failResult.summary.checkv = {
      status: 'failed',
      available: false,
      reason: 'CheckV 未生成有效 quality_summary.tsv: Error: 80 hmmsearch tasks failed.',
      evaluated_count: 0,
      matched_count: 0,
      high_quality_count: 0,
      primary: null,
    }

    const failWrapper = mount(PhageDiscoveryResults, {
      props: {
        task: failTask,
        result: failResult,
        isLoading: false,
        overlayData: null,
        isOverlayLoading: false,
      },
    })

    const failBadge = failWrapper.find('[data-testid="phage-checkv-top-badge"]')
    expect(failBadge.exists()).toBe(true)
    expect(failBadge.text()).toContain('CheckV')
    const failBanner = failWrapper.find('[data-testid="phage-checkv-status-banner"]')
    expect(failBanner.exists()).toBe(true)
    expect(failBanner.text()).toContain('80 hmmsearch tasks failed')
  })
})


