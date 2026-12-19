import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import type { PhageStructureResult, StructureTaskHistoryItem } from '../Analysis/modules/phage_structure/types'
import type { PanGenomicsAnalysisResult } from '../Analysis/modules/pan_genomics/types'
import type { StudioRenderResponse } from '../../modules/figure_studio/types/studio'

const mockGetPanGenomicsSamples = vi.fn()
const mockRunPanGenomics = vi.fn()

vi.mock('../../bridge', () => ({
  setupBridge: vi.fn().mockResolvedValue({}),
  getBridge: () => ({
    get_pan_genomics_samples: mockGetPanGenomicsSamples,
    run_pan_genomics: mockRunPanGenomics,
    get_phage_structure_gbk: vi.fn().mockResolvedValue({ gbkText: '', taskName: '' }),
  }),
  getClientId: () => 'test-client-w3',
  onEvent: () => () => {},
}))

import { useWorkflowBusStore } from '../../stores/workflowBus'
import { usePhyloStore } from '../../modules/phylo/stores/usePhyloStore'
import { studioApi } from '../../modules/figure_studio/api/studioApi'
import StructureResults from '../Analysis/modules/phage_structure/components/StructureResults.vue'
import PanGenomicsModule from '../Analysis/modules/pan_genomics/PanGenomicsModule.vue'
import SampleFilterPopover from '../Analysis/modules/pan_genomics/components/subcomponents/SampleFilterPopover.vue'
import PhyloWorkbench from '../../modules/phylo/components/PhyloWorkbench.vue'
import PublicationFigurePreview from '../../modules/phylo/components/PublicationFigurePreview.vue'
import VisualStylePanel from '../../modules/phylo/components/VisualStylePanel.vue'
import StudioPreviewStage from '../../modules/figure_studio/components/StudioPreviewStage.vue'
import GenomeMapTool from '../../modules/figure_studio/components/GenomeMapTool.vue'
import SyntenyRibbonTool from '../../modules/figure_studio/components/SyntenyRibbonTool.vue'
import GenomeViewerModule from '../Analysis/modules/viewer/GenomeViewerModule.vue'

function makeStructureTask(): StructureTaskHistoryItem {
  return {
    task_id: 'STR_001',
    task_name: 'Phage_T5_Struct',
    source_mode: 'annotation',
    status: 'completed',
    progress: 100,
    created_at: '2026-11-30T10:00:00Z',
  }
}

function makeStructureResult(tierVariant: 'tier1' | 'tier2' | 'tier3'): PhageStructureResult {
  const isTier1 = tierVariant === 'tier1'
  const isTier3 = tierVariant === 'tier3'
  return {
    task_id: 'STR_001',
    task_name: 'Phage_T5_Struct',
    created_at: '2026-11-30T10:00:00Z',
    source_mode: 'annotation',
    elapsed_sec: 4.2,
    total_bp: 48000,
    contig_count: 1,
    files: { gbk: '/tmp/phage_t5.gbk' },
    summary: {
      primary_morphotype: isTier3 ? 'Incomplete' : 'Siphoviridae-like',
      primary_confidence: isTier1 ? 0.96 : isTier3 ? 0.35 : 0.72,
    },
    primary_prediction: {
      morphotype_code: isTier3 ? 'Incomplete' : 'Siphoviridae-like',
      morphotype_label_cn: isTier3 ? '证据不足' : '长尾形态 (Siphoviridae-like)',
      tail_feature_tag: 'Long non-contractile tail',
      confidence: isTier1 ? 0.96 : isTier3 ? 0.35 : 0.72,
      class_scores: { 'Siphoviridae-like': isTier3 ? 1 : 12 },
      decision_basis: 'MCP + Portal + TMP + Tail Fiber',
      lifestyle_hint: 'Lytic',
      estimated_tail_length_nm: isTier3 ? null : 165,
      estimated_tail_range_nm: isTier3 ? [] : [150, 180],
      evidence_chain: isTier1
        ? [
            { rule: 'R1', target_morphotype: 'Siphoviridae-like', weight: 4, detail: 'MCP detected', loci: ['gp01'] },
            { rule: 'R2', target_morphotype: 'Siphoviridae-like', weight: 4, detail: 'TMP detected', loci: ['gp10'] },
            { rule: 'R3', target_morphotype: 'Siphoviridae-like', weight: 3, detail: 'RBP detected', loci: ['gp15'] },
          ]
        : [],
      warnings: [],
    },
    contigs: [
      {
        contig_id: 'contig_1',
        length_bp: 48000,
        gc_percent: 45.2,
        total_orfs: 60,
        hmm_matched_orfs: isTier3 ? 1 : 12,
        completeness: {
          status: isTier1 ? 'complete' : isTier3 ? 'incomplete' : 'partial_or_truncated',
          score: isTier1 ? 99 : isTier3 ? 25 : 65,
          checkv_quality: isTier1 ? 'Complete' : isTier3 ? 'Low-quality' : 'Medium-quality',
          checkv_completeness: isTier1 ? 100 : isTier3 ? 20 : 62,
        },
        phold_3d_triggered: isTier1,
        phold_3d_rescued_orfs: isTier1 ? 2 : 0,
        ai_prediction: isTier1
          ? {
              predicted_morphotype: 'Siphoviridae-like',
              confidence: 0.94,
              calibrated_probs: { 'Siphoviridae-like': 0.94, 'Myoviridae-like': 0.04 },
              mode: 'dual_modal_fusion',
              model_version: 'v4.2',
              agreement_with_rules: true,
              abstained: false,
              conflict_note: '',
              deep_tail_prob_max: 0.95,
              deep_head_prob_max: 0.91,
            }
          : null,
        prediction: {
          morphotype_code: isTier3 ? 'Incomplete' : 'Siphoviridae-like',
          morphotype_label_cn: isTier3 ? '证据不足' : '长尾形态 (Siphoviridae-like)',
          tail_feature_tag: 'Long non-contractile tail',
          confidence: isTier1 ? 0.96 : isTier3 ? 0.35 : 0.72,
          class_scores: { 'Siphoviridae-like': isTier3 ? 1 : 12 },
          decision_basis: 'MCP + Portal + TMP + Tail Fiber',
          lifestyle_hint: 'Lytic',
          estimated_tail_length_nm: isTier3 ? null : 165,
          estimated_tail_range_nm: isTier3 ? [] : [150, 180],
          evidence_chain: isTier1
            ? [
                { rule: 'R1', target_morphotype: 'Siphoviridae-like', weight: 4, detail: 'MCP detected', loci: ['gp01'] },
                { rule: 'R2', target_morphotype: 'Siphoviridae-like', weight: 4, detail: 'TMP detected', loci: ['gp10'] },
                { rule: 'R3', target_morphotype: 'Siphoviridae-like', weight: 3, detail: 'RBP detected', loci: ['gp15'] },
              ]
            : [],
          warnings: [],
        },
        connector_profile: {
          type_hint: 'Type_1_Sipho_Myo',
          type_label_cn: 'Type 1 连接器',
          portal_count: isTier3 ? 0 : 1,
          ad1_count: 1,
          ad2_count: 0,
          ad3_count: 0,
          hc1_count: 0,
          hc2_count: 0,
          hc3_count: 0,
          neck1_count: 0,
          tail_terminator_count: 0,
          collar_podo_count: 0,
          general_connector_count: 0,
        },
        module_matrix: {
          head_packaging_count: isTier3 ? 0 : 3,
          connector_count: isTier3 ? 0 : 2,
          tail_sheath_count: 0,
          tail_tube_count: 0,
          major_tail_count: isTier3 ? 0 : 1,
          tail_assembly_chaperone_count: 0,
          tape_measure_count: isTier3 ? 0 : 1,
          tail_tubular_ab_count: 0,
          internal_virion_count: 0,
          tail_needle_count: 0,
          baseplate_count: 0,
          tail_fiber_rbp_count: isTier1 ? 2 : 0,
          lysis_count: isTier1 ? 1 : 0,
          integrase_count: 0,
          non_tailed_marker_count: 0,
          t6ss_confounder_count: 0,
        },
        ptf_tail_protein_count: isTier1 ? 3 : 0,
        ptf_tail_clusters: [],
        tmp_analyses: isTier3
          ? []
          : [
              {
                locus_tag: 'gp10',
                contig_id: 'contig_1',
                product: 'tape measure protein',
                phrog_id: 'PHROG_10',
                evidence_kind: 'confirmed_tmp',
                confidence: 0.95,
                start_bp: 12000,
                end_bp: 15300,
                strand: '+',
                length_aa: 1100,
                est_tail_length_nm: 165,
                est_tail_range_nm: [150, 180],
                polyx_count: 1,
                polyx_total_aa: 20,
                polyx_fraction_pct: 1.8,
                polyx_aa_summary: { G: 12 },
                tr_count: 1,
                tr_total_aa: 40,
                tr_fraction_pct: 3.6,
                max_tr_period_aa: 10,
                polyx_regions: [],
                tandem_repeats: [],
                hydrophobic_segments: [],
                hydropathy_profile: [0.1, -0.2, 0.3],
                interpretation: 'Typical Siphoviridae TMP',
              },
            ],
        structural_proteins: [
          {
            locus_tag: 'gp01',
            contig_id: 'contig_1',
            start: 1000,
            end: 2200,
            strand: '+',
            length_aa: 400,
            product: 'major capsid protein',
            phrog_id: 'PHROG_1',
            phrog_category: 'head and packaging',
            structural_role: 'MCP',
            role_label_cn: '主衣壳蛋白',
            hmm_score: 210,
            hmm_evalue: 1e-60,
            evidence_source: 'pyhmmer',
            ptf_is_tail: false,
            ptf_tail_prob: 0.05,
            ptf_pfam: '',
            ptf_pfam_desc: '',
            translation: 'MKTLL',
          },
          {
            locus_tag: 'gp10',
            contig_id: 'contig_1',
            start: 12000,
            end: 15300,
            strand: '+',
            length_aa: 1100,
            product: 'tape measure protein',
            phrog_id: 'PHROG_10',
            phrog_category: 'tail',
            structural_role: 'TMP',
            role_label_cn: '尾长卷尺蛋白',
            hmm_score: 180,
            hmm_evalue: 1e-45,
            evidence_source: 'pyhmmer',
            ptf_is_tail: true,
            ptf_tail_prob: 0.96,
            ptf_pfam: 'PF06737',
            ptf_pfam_desc: 'TMP',
            translation: 'MAGGG',
          },
        ],
      },
    ],
  }
}

function makePanResult(): PanGenomicsAnalysisResult {
  return {
    task_id: 'PAN_001',
    sample_names: { S1: 'Phage_Alpha', S2: 'Phage_Beta' },
    ani_matrix: { S1: { S1: 100, S2: 92.4 }, S2: { S1: 92.4, S2: 100 } },
    tail_identity_matrix: { S1: { S1: 100, S2: 81.0 }, S2: { S1: 81.0, S2: 100 } },
    lysis_identity_matrix: { S1: { S1: 100, S2: 95.0 }, S2: { S1: 95.0, S2: 100 } },
    clusters: [],
    lifestyles: [
      { sample_id: 'S1', lifestyle: 'Lytic', is_safe_for_therapy: true },
      { sample_id: 'S2', lifestyle: 'Lytic', is_safe_for_therapy: true },
    ],
    arms_race_matrix: {},
    tail_proteins: [],
    lysis_proteins: [],
    amg_genes: [],
  }
}

function makeStudioRender(id: string, title: string, isDemo = false): StudioRenderResponse {
  return {
    render_id: id,
    tool_id: 'genome_map',
    title,
    created_at: 1700000000,
    figures: [
      {
        filename: `${id}.png`,
        format: 'png',
        size_bytes: 4096,
        download_url: `/api/figure-studio/files/${id}/${id}.png`,
      },
    ],
    metadata: { is_demo: isDemo },
  }
}

describe('Phase 3 Wave 3C W3.4 五大工作台精修与联动测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockGetPanGenomicsSamples.mockResolvedValue({
      success: true,
      data: [
        { sample_id: 'S1', sample_name: 'Phage_Alpha', cds_count: 45, annotated_count: 40, sample_type: 'PHAGE' },
        { sample_id: 'S2', sample_name: 'Phage_Beta', cds_count: 50, annotated_count: 42, sample_type: 'PHAGE' },
      ],
    })
    mockRunPanGenomics.mockResolvedValue({
      success: true,
      data: makePanResult(),
    })
    vi.spyOn(studioApi, 'getSources').mockResolvedValue({
      phylo_jobs: [],
      annotation_tasks: [
        { task_id: 'ANNO_1', task_name: 'Phage_1', sample_type: 'PHAGE', feature_count: 45, genome_length: 45000, created_at: '2026-11-30' },
        { task_id: 'ANNO_2', task_name: 'Phage_2', sample_type: 'PHAGE', feature_count: 48, genome_length: 47000, created_at: '2026-11-30' },
      ],
      sample_presets: [],
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('1. StructureResults: 4 Tab 切换、T3.2 三档证据、4子图联动、SendToMenu 与 3D defaultResidueRange', async () => {
    const Modal3DStub = defineComponent({
      name: 'Protein3DViewerModal',
      props: ['open', 'context'],
      render() {
        return h('div', { 'data-testid': 'stub-3d-modal' }, this.context?.defaultResidueRange || 'none')
      },
    })

    const tier1Wrapper = mount(StructureResults, {
      props: { task: makeStructureTask(), result: makeStructureResult('tier1'), isLoading: false },
      global: { stubs: { Protein3DViewerModal: Modal3DStub } },
    })
    await flushPromises()

    // T3.2 Tier 1
    expect(tier1Wrapper.find('[data-testid="structure-evidence-tier"]').text()).toContain('Tier 1')
    expect(tier1Wrapper.find('.send-to-menu').exists()).toBe(true)

    // 4 Tab 切换
    expect(tier1Wrapper.find('[data-testid="structure-tab-overview"]').classes()).toContain('active')
    await tier1Wrapper.find('[data-testid="callout-head"]').trigger('click')
    expect(tier1Wrapper.find('[data-testid="structure-selected-locus-pill"]').text()).toContain('gp01')

    await tier1Wrapper.find('[data-testid="structure-tab-operon"]').trigger('click')
    expect(tier1Wrapper.find('[data-testid="operon-selected-banner"]').text()).toContain('gp01')

    // 在操纵子点击 gp10 同步到 TMP 标尺与蛋白明细表
    await tier1Wrapper.find('path[data-locus="gp10"]').trigger('click')
    expect(tier1Wrapper.find('[data-testid="structure-selected-locus-pill"]').text()).toContain('gp10')

    await tier1Wrapper.find('[data-testid="structure-tab-tmp"]').trigger('click')
    expect(tier1Wrapper.find('[data-testid="tmp-focus-locus-btn"]').classes()).toContain('active')

    await tier1Wrapper.find('[data-testid="structure-tab-proteins"]').trigger('click')
    const selectedRow = tier1Wrapper.find('tr[data-locus="gp10"]')
    expect(selectedRow.attributes('data-selected')).toBe('true')

    // 打开 3D 视图传入 defaultResidueRange: "1-1100"
    await tier1Wrapper.find('[data-testid="open-3d-gp10"]').trigger('click')
    await flushPromises()
    expect(tier1Wrapper.find('[data-testid="stub-3d-modal"]').text()).toBe('1-1100')

    // T3.2 Tier 2 与 Tier 3 校验
    const tier2Wrapper = mount(StructureResults, {
      props: { task: makeStructureTask(), result: makeStructureResult('tier2'), isLoading: false },
      global: { stubs: { Protein3DViewerModal: true } },
    })
    expect(tier2Wrapper.find('[data-testid="structure-evidence-tier"]').text()).toContain('Tier 2')

    const tier3Wrapper = mount(StructureResults, {
      props: { task: makeStructureTask(), result: makeStructureResult('tier3'), isLoading: false },
      global: { stubs: { Protein3DViewerModal: true } },
    })
    expect(tier3Wrapper.find('[data-testid="structure-evidence-tier"]').text()).toContain('Tier 3')
  })

  it('2. PanGenomicsModule 结果就绪自动折叠、workflowBus 消费、SendToMenu 与 SampleFilterPopover 外点/Esc 关闭', async () => {
    const bus = useWorkflowBusStore()
    bus.dispatchTo(
      'pan_genomics',
      {
        kind: 'sample_ids',
        label: 'Test_Samples',
        sourceModule: 'strain',
        sampleIds: ['S1', 'S2'],
      },
      { navigate: false }
    )

    const panWrapper = mount(PanGenomicsModule, {
      global: {
        stubs: {
          WorkspacePopulationLandscape: true,
          WorkspaceCocktailDeRedundancy: true,
          WorkspaceGenomeArchitecture: true,
          WorkspaceBiologicalInterpretation: true,
        },
      },
    })
    await flushPromises()
    expect(bus.peek('pan_genomics')).toBeNull()

    // 点击运行分析，结果就绪后自动折叠样本面板
    await panWrapper.find('button.btn-run-action').trigger('click')
    await flushPromises()

    const selectorWrap = panWrapper.find('[data-testid="pan-sample-selector-wrap"]')
    expect((selectorWrap.element as HTMLElement).style.display).toBe('none')
    expect(panWrapper.find('.send-to-menu').exists()).toBe(true)

    // 手动展开样本配置
    await panWrapper.find('[data-testid="pan-toggle-samples-btn"]').trigger('click')
    expect((selectorWrap.element as HTMLElement).style.display).not.toBe('none')

    // SampleFilterPopover mousedown 外部与 Escape 关闭
    let openState = true
    const popoverWrapper = mount(SampleFilterPopover, {
      props: {
        isOpen: true,
        orderedSampleIds: ['S1', 'S2'],
        hiddenSampleIds: new Set<string>(),
        sampleNames: { S1: 'Phage_A', S2: 'Phage_B' },
        selectedPair: null,
        'onUpdate:isOpen': (v: boolean) => {
          openState = v
        },
      },
      attachTo: document.body,
    })

    document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }))
    expect(openState).toBe(false)

    openState = true
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(openState).toBe(false)
    popoverWrapper.unmount()
  })

  it('3. PhyloWorkbench 4 步 Stepper、统一样式实时联动 PublicationFigurePreview、workflowBus 与 SendToMenu', async () => {
    const phyloStore = usePhyloStore()
    vi.spyOn(phyloStore, 'init').mockResolvedValue(undefined)
    vi.spyOn(phyloStore, 'dispose').mockImplementation(() => {})

    const bus = useWorkflowBusStore()
    bus.dispatchTo(
      'phylo',
      {
        kind: 'newick',
        label: 'Upstream_Tree',
        sourceModule: 'pan_genomics',
        newickText: '(Phage_A:0.1,Phage_B:0.2);',
      },
      { navigate: false }
    )

    const wbWrapper = mount(PhyloWorkbench, {
      global: {
        stubs: {
          DataIntakePanel: true,
          PhageAniPanel: true,
          ReferenceCurationPanel: true,
          PipelineConfigPanel: true,
          DeliveryQcPanel: true,
          VisualStylePanel: true,
          HistoryPanel: true,
          JobProgressBanner: true,
          TreeViewport: true,
        },
      },
    })
    await flushPromises()

    // 消费了上游 Newick 并自动进入第 4 步审阅
    expect(bus.peek('phylo')).toBeNull()
    expect(phyloStore.hasTree).toBe(true)
    expect(wbWrapper.find('[data-testid="phylo-step-btn-review"]').classes()).toContain('active')
    expect(wbWrapper.find('.send-to-menu').exists()).toBe(true)

    // 4 步 Stepper 均可切换，且全程保持右侧画布双栏铺满
    await wbWrapper.find('[data-testid="phylo-step-btn-input"]').trigger('click')
    expect(wbWrapper.find('[data-testid="phylo-step-btn-input"]').classes()).toContain('active')
    expect(wbWrapper.find('.wb-canvas').exists()).toBe(true)
    await wbWrapper.find('[data-testid="phylo-step-btn-strategy"]').trigger('click')
    expect(wbWrapper.find('[data-testid="phylo-step-btn-strategy"]').classes()).toContain('active')
    expect(wbWrapper.find('.wb-canvas').exists()).toBe(true)
    await wbWrapper.find('[data-testid="phylo-step-btn-execute"]').trigger('click')
    expect(wbWrapper.find('[data-testid="phylo-step-btn-execute"]').classes()).toContain('active')
    expect(wbWrapper.find('.wb-canvas').exists()).toBe(true)
    await wbWrapper.find('[data-testid="phylo-step-btn-review"]').trigger('click')
    expect(wbWrapper.find('.wb-canvas').exists()).toBe(true)

    // 侧栏支持收起与展开以最大化画布面积
    const toggleBtn = wbWrapper.find('[data-testid="phylo-toggle-sidebar-btn"]')
    expect(toggleBtn.exists()).toBe(true)
    expect(toggleBtn.text()).toBe('收起栏')
    await toggleBtn.trigger('click')
    expect(toggleBtn.text()).toBe('展开栏')
    expect(wbWrapper.find('.wb-sidebar').isVisible()).toBe(false)
    await wbWrapper.find('[data-testid="phylo-toggle-sidebar-btn"]').trigger('click')
    expect(wbWrapper.find('[data-testid="phylo-toggle-sidebar-btn"]').text()).toBe('收起栏')
    expect(wbWrapper.find('.wb-sidebar').attributes('style') || '').not.toContain('display: none')

    // 单一样式事实源联动：VisualStylePanel -> store.visual -> buildPublicationRequest & stale banner
    const styleWrapper = mount(VisualStylePanel)
    phyloStore.currentJob = {
      job_id: 'job_pub_test',
      title: 'Pub Test',
      status: 'completed',
      resolved_track: 'phage_taxonomy',
      config: phyloStore.config,
      profile: null,
      stages: [],
      progress: 100,
      current_stage: 'done',
      message: '',
      error: null,
      created_at: 0,
      started_at: 0,
      finished_at: 0,
      elapsed_sec: 1,
      newick: phyloStore.rawNewick,
      metrics: null,
      job_dir: '',
      artifacts: {
        publication_figures: [
          {
            filename: 'publication_circular.png',
            format: 'png',
            layout: 'circular',
            size_bytes: 2048,
            download_url: '/api/phylo/jobs/job_pub_test/export/figure/publication_circular.png',
          },
        ],
      },
    }
    phyloStore.markPublicationRendered(phyloStore.rawNewick)

    const pubWrapper = mount(PublicationFigurePreview)
    expect(pubWrapper.find('[data-testid="pub-stale-banner"]').exists()).toBe(false)
    expect(pubWrapper.find('[data-testid="pub-scale-bar"]').exists()).toBe(false)
    expect(pubWrapper.find('[data-testid="pub-unified-style-bar"]').exists()).toBe(false)

    await styleWrapper.find('[data-testid="phylo-style-theme-select"]').setValue('lancet')
    await styleWrapper.find('[data-testid="phylo-style-font-select"]').setValue('serif')
    await styleWrapper.find('[data-testid="phylo-style-fontsize-input"]').setValue('17')
    await nextTick()

    expect(phyloStore.visual.journalTheme).toBe('lancet')
    expect(phyloStore.visual.fontFamily).toBe('serif')
    expect(phyloStore.visual.fontSize).toBe(17)
    const pubReq = phyloStore.buildPublicationRequest()
    expect(pubReq.palette).toBe('lancet')
    expect(pubReq.font_family).toBe('serif')
    expect(pubReq.font_scale).toBeCloseTo(17 / 13, 2)
    expect(pubWrapper.find('[data-testid="pub-stale-banner"]').exists()).toBe(true)

    wbWrapper.unmount()
    styleWrapper.unmount()
    pubWrapper.unmount()
  })

  it('4. Figure Studio: GenomeMap/Synteny 轨道重排与配色、workflowBus 预填、StudioPreviewStage 快照对比历史条', async () => {
    const bus = useWorkflowBusStore()
    bus.dispatchTo(
      'studio_genome_map',
      {
        kind: 'gbk',
        label: 'Phage_Bus.gbk',
        sourceModule: 'phage_structure',
        gbkPath: '/data/phage_bus.gbk',
      },
      { navigate: false }
    )

    const genomeTool = mount(GenomeMapTool)
    await flushPromises()
    expect(bus.peek('studio_genome_map')).toBeNull()
    expect((genomeTool.find('button.btn-primary').element as HTMLButtonElement).disabled).toBe(false)
    expect(genomeTool.find('[data-testid="genome-track-item-0"]').text()).toContain('Phage_Bus.gbk')

    // 切换配色
    const paletteSel = genomeTool.find('[data-testid="genome-palette-select"]')
    await paletteSel.setValue('okabe_ito')
    expect((paletteSel.element as HTMLSelectElement).value).toBe('okabe_ito')

    // Synteny 工具轨道重排与配色
    const syntenyTool = mount(SyntenyRibbonTool)
    await flushPromises()
    expect(syntenyTool.find('[data-testid="synteny-track-item-0"]').text()).toContain('Phage_1')
    expect(syntenyTool.find('[data-testid="synteny-track-item-1"]').text()).toContain('Phage_2')
    await syntenyTool.find('[data-testid="synteny-track-down-0"]').trigger('click')
    expect(syntenyTool.find('[data-testid="synteny-track-item-0"]').text()).toContain('Phage_2')
    expect(syntenyTool.find('[data-testid="synteny-track-item-1"]').text()).toContain('Phage_1')
    await syntenyTool.find('[data-testid="synteny-palette-select"]').setValue('lancet')
    expect((syntenyTool.find('[data-testid="synteny-palette-select"]').element as HTMLSelectElement).value).toBe('lancet')

    // StudioPreviewStage 快照历史（最多 6 条，回放与对比模式）
    const stage = mount(StudioPreviewStage, {
      props: { result: makeStudioRender('R1', 'Render 1', false), loading: false },
    })
    for (let i = 2; i <= 7; i++) {
      await stage.setProps({ result: makeStudioRender(`R${i}`, `Render ${i}`, i === 2) })
    }
    const bar = stage.find('[data-testid="studio-snapshot-bar"]')
    expect(bar.exists()).toBe(true)
    expect(bar.findAll('.snap-chip')).toHaveLength(6)
    // 回放 R2 (is_demo: true)
    await stage.find('[data-testid="snapshot-item-R2"] .snap-main-btn').trigger('click')
    expect(stage.find('[data-testid="studio-demo-watermark"]').exists()).toBe(true)
    // 对比 R3
    await stage.find('[data-testid="snapshot-compare-R3"]').trigger('click')
    expect(stage.find('[data-testid="studio-compare-view"]').exists()).toBe(true)
    // 清空
    await stage.find('[data-testid="snapshot-clear-btn"]').trigger('click')
    expect(stage.find('[data-testid="studio-snapshot-bar"]').exists()).toBe(false)
  })

  it('5. GenomeViewerModule: 线性模式居中自适应、workflowBus 消费与侧栏折叠扩展', async () => {
    vi.useFakeTimers()
    const bus = useWorkflowBusStore()
    const gbk = [
      'LOCUS       Viewer_Phage            3000 bp    DNA     linear   PHG 30-NOV-2026',
      'FEATURES             Location/Qualifiers',
      '     CDS             200..900',
      '                     /locus_tag="VP_0001"',
      '                     /product="major capsid protein"',
      'ORIGIN',
      `        1 ${'ATGCGTACGT'.repeat(300)}`,
      '//',
    ].join('\n')

    bus.dispatchTo(
      'viewer',
      {
        kind: 'gbk',
        label: 'Viewer_Phage.gbk',
        sourceModule: 'phage_structure',
        sequenceText: gbk,
      },
      { navigate: false }
    )

    const viewer = mount(GenomeViewerModule)
    await vi.advanceTimersByTimeAsync(100)
    await flushPromises()

    expect(bus.peek('viewer')).toBeNull()
    expect(viewer.find('.file-name').text()).toBe('Viewer_Phage.gbk')

    // 切换至 linear 线性视图
    const linearBtn = viewer.findAll('.view-mode-tabs button').find((b) => b.text().includes('Linear'))
    expect(linearBtn).toBeDefined()
    await linearBtn!.trigger('click')
    await nextTick()

    const linearGroup = viewer.find('[data-testid="linear-viewport-group"]')
    expect(linearGroup.exists()).toBe(true)
    const transformAttr = linearGroup.attributes('transform') || ''
    expect(transformAttr).toContain('translate(')
    expect(transformAttr).not.toContain('scale(')

    // 侧栏折叠与展开
    const sidebar = viewer.find('[data-testid="viewer-features-sidebar"]')
    expect(sidebar.classes()).not.toContain('is-collapsed')
    await viewer.find('[data-testid="viewer-sidebar-toggle"]').trigger('click')
    await nextTick()
    expect(sidebar.classes()).toContain('is-collapsed')

    const expandBtn = viewer.find('[data-testid="viewer-sidebar-expand"]')
    expect(expandBtn.exists()).toBe(true)
    await expandBtn.trigger('click')
    await nextTick()
    expect(sidebar.classes()).not.toContain('is-collapsed')

    viewer.unmount()
  })
})
