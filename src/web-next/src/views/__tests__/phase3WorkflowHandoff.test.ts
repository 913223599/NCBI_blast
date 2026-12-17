import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { KeepAlive, defineComponent, h, nextTick, ref } from 'vue'

const {
  mockApiGet,
  mockApiPost,
  mockApiDelete,
  mockOnEvent,
  mockInspectAnnotationFasta,
  mockGetAnnotationHistory,
  mockGetAnnotationQueue,
  mockRunAnnotationTask,
  mockGetAnnotationResult,
  mockGetAssemblyHistory,
  mockInspectPhageDiscoveryFasta,
  mockGetPhageDiscoveryModels,
  mockGetPhageDiscoveryHistory,
  mockGetPhageDiscoveryQueue,
  mockRunPhageDiscoveryTask,
  mockGetPhageDiscoveryResult,
  mockGetPhageStructureCapabilities,
  mockGetPhageStructureSources,
  mockGetPhageStructureHistory,
  mockGetPhageStructureQueue,
  mockInspectPhageStructureInput,
  mockRunPhageStructureTask,
  mockGetPhageStructureResult,
  mockStudioGetSources,
  mockRenderDiversity,
  mockRenderViridic,
  mockRenderNetwork,
} = vi.hoisted(() => ({
  mockApiGet: vi.fn(),
  mockApiPost: vi.fn(),
  mockApiDelete: vi.fn(),
  mockOnEvent: vi.fn(() => () => {}),
  mockInspectAnnotationFasta: vi.fn(),
  mockGetAnnotationHistory: vi.fn(),
  mockGetAnnotationQueue: vi.fn(),
  mockRunAnnotationTask: vi.fn(),
  mockGetAnnotationResult: vi.fn(),
  mockGetAssemblyHistory: vi.fn(),
  mockInspectPhageDiscoveryFasta: vi.fn(),
  mockGetPhageDiscoveryModels: vi.fn(),
  mockGetPhageDiscoveryHistory: vi.fn(),
  mockGetPhageDiscoveryQueue: vi.fn(),
  mockRunPhageDiscoveryTask: vi.fn(),
  mockGetPhageDiscoveryResult: vi.fn(),
  mockGetPhageStructureCapabilities: vi.fn(),
  mockGetPhageStructureSources: vi.fn(),
  mockGetPhageStructureHistory: vi.fn(),
  mockGetPhageStructureQueue: vi.fn(),
  mockInspectPhageStructureInput: vi.fn(),
  mockRunPhageStructureTask: vi.fn(),
  mockGetPhageStructureResult: vi.fn(),
  mockStudioGetSources: vi.fn(),
  mockRenderDiversity: vi.fn(),
  mockRenderViridic: vi.fn(),
  mockRenderNetwork: vi.fn(),
}))

vi.mock('../../bridge/httpClient', () => ({
  apiGet: (...args: unknown[]) => mockApiGet(...args),
  apiPost: (...args: unknown[]) => mockApiPost(...args),
  apiDelete: (...args: unknown[]) => mockApiDelete(...args),
}))

vi.mock('../../bridge/electron-bridge', () => ({
  apiGet: (...args: unknown[]) => mockApiGet(...args),
  apiPost: (...args: unknown[]) => mockApiPost(...args),
  apiDelete: (...args: unknown[]) => mockApiDelete(...args),
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
  getBridge: () => ({
    get_assembly_history: mockGetAssemblyHistory,
    fetchAssemblyHistory: mockGetAssemblyHistory,
    inspect_annotation_fasta: mockInspectAnnotationFasta,
    get_annotation_history: mockGetAnnotationHistory,
    get_annotation_queue_status: mockGetAnnotationQueue,
    run_annotation_task: mockRunAnnotationTask,
    get_annotation_result: mockGetAnnotationResult,
    inspect_phage_discovery_fasta: mockInspectPhageDiscoveryFasta,
    get_phage_discovery_models: mockGetPhageDiscoveryModels,
    get_phage_discovery_history: mockGetPhageDiscoveryHistory,
    get_phage_discovery_queue_status: mockGetPhageDiscoveryQueue,
    run_phage_discovery_task: mockRunPhageDiscoveryTask,
    get_phage_discovery_result: mockGetPhageDiscoveryResult,
    get_phage_structure_capabilities: mockGetPhageStructureCapabilities,
    get_phage_structure_sources: mockGetPhageStructureSources,
    get_phage_structure_history: mockGetPhageStructureHistory,
    get_phage_structure_queue_status: mockGetPhageStructureQueue,
    inspect_phage_structure_input: mockInspectPhageStructureInput,
    run_phage_structure_task: mockRunPhageStructureTask,
    get_phage_structure_result: mockGetPhageStructureResult,
    request_directory_select: vi.fn().mockResolvedValue(null),
    request_file_load: vi.fn().mockResolvedValue(null),
    get_path_for_file: vi.fn().mockReturnValue(''),
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
}))

vi.mock('../../bridge', () => ({
  setupBridge: vi.fn().mockResolvedValue({
    on_page_ready: vi.fn(),
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
  }),
  getBridge: () => ({
    get_assembly_history: mockGetAssemblyHistory,
    fetchAssemblyHistory: mockGetAssemblyHistory,
    inspect_annotation_fasta: mockInspectAnnotationFasta,
    get_annotation_history: mockGetAnnotationHistory,
    get_annotation_queue_status: mockGetAnnotationQueue,
    run_annotation_task: mockRunAnnotationTask,
    get_annotation_result: mockGetAnnotationResult,
    inspect_phage_discovery_fasta: mockInspectPhageDiscoveryFasta,
    get_phage_discovery_models: mockGetPhageDiscoveryModels,
    get_phage_discovery_history: mockGetPhageDiscoveryHistory,
    get_phage_discovery_queue_status: mockGetPhageDiscoveryQueue,
    run_phage_discovery_task: mockRunPhageDiscoveryTask,
    get_phage_discovery_result: mockGetPhageDiscoveryResult,
    get_phage_structure_capabilities: mockGetPhageStructureCapabilities,
    get_phage_structure_sources: mockGetPhageStructureSources,
    get_phage_structure_history: mockGetPhageStructureHistory,
    get_phage_structure_queue_status: mockGetPhageStructureQueue,
    inspect_phage_structure_input: mockInspectPhageStructureInput,
    run_phage_structure_task: mockRunPhageStructureTask,
    get_phage_structure_result: mockGetPhageStructureResult,
    request_file_load: vi.fn().mockResolvedValue(null),
    get_path_for_file: vi.fn().mockReturnValue(''),
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
  getClientId: () => 'test-client-p3',
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
}))

import DiversityWindowTool from '../../modules/figure_studio/components/DiversityWindowTool.vue'
import GeneNetworkTool from '../../modules/figure_studio/components/GeneNetworkTool.vue'
import ViridicHeatmapTool from '../../modules/figure_studio/components/ViridicHeatmapTool.vue'
import { studioApi } from '../../modules/figure_studio/api/studioApi'
import { useWorkflowBusStore } from '../../stores/workflowBus'
import { resetAnalysisLinkRecorderCache } from '../../utils/analysisLinkRecorder'
import AnnotationModule from '../Analysis/modules/annotation/AnnotationModule.vue'
import AnnotationResults from '../Analysis/modules/annotation/components/AnnotationResults.vue'
import type { AnnotationTaskItem } from '../Analysis/modules/annotation/types'
import PhageDiscoveryModule from '../Analysis/modules/phage_discovery/PhageDiscoveryModule.vue'
import PhageDiscoveryResults from '../Analysis/modules/phage_discovery/components/PhageDiscoveryResults.vue'
import type { PhageScanResultPayload, PhageTaskRecord } from '../Analysis/modules/phage_discovery/types'
import PhageStructureModule from '../Analysis/modules/phage_structure/PhageStructureModule.vue'
import AssemblyResults from '../Assembly/components/AssemblyResults.vue'
import type { AssemblyResultData, AssemblyTaskItem } from '../Assembly/types'
import AssemblyView from '../AssemblyView.vue'

function makeAnnotationTask(sampleType: string, overrides: Partial<AnnotationTaskItem> = {}): AnnotationTaskItem {
  return {
    task_id: `anno_${sampleType}_01`,
    task_name: `Sample_${sampleType}`,
    sample_type: sampleType,
    engine: 'auto',
    status: 'completed',
    progress: 100,
    current_step: '完成',
    created_at: '2026-11-30T10:00:00Z',
    updated_at: '2026-11-30T10:05:00Z',
    files: {
      gbk: `data/annotation/anno_${sampleType}_01/genome.gbk`,
      gff: `data/annotation/anno_${sampleType}_01/genome.gff3`,
      ffn: `data/annotation/anno_${sampleType}_01/genes.ffn`,
    },
    summary: {
      total_length: 48000,
      num_contigs: 1,
      gc_content: 49.5,
      cds_count: 62,
      trna_count: 1,
      rrna_count: 0,
      tmrna_count: 0,
      crispr_count: 0,
      other_count: 1,
      total_features: 63,
      coding_density_pct: 91.0,
      avg_gene_length: 700,
    },
    features: [],
    ...overrides,
  }
}

function makePhageDiscoveryTaskAndResult(): { task: PhageTaskRecord; result: PhageScanResultPayload } {
  const region = {
    index: 0,
    region_id: 'Phage_001',
    contig_id: 'chr1',
    start_bp: 10000,
    end_bp: 52000,
    start_1based: 10001,
    end_1based: 52000,
    length_bp: 42000,
    peak_score: 0.98,
    mean_score: 0.91,
    window_count: 200,
    gc_percent: 49.2,
    orf_count: 54,
    completeness_key: 'high',
    completeness_label: '完整候选前噬菌体',
    gate_decision: 'pass',
    gate_tier: 'T1',
    hallmark_hits: 5,
    non_amg_hits: 10,
    transposase_hits: 0,
    amg_hits: 0,
    matched_titles: [],
    profile: [],
    gbk_file: 'data/phage_discovery/pd_01/Phage_001.gbk',
  }
  const task: PhageTaskRecord = {
    task_id: 'pd_01',
    task_name: 'Host_Scan_01',
    model_id: 'unified',
    model_version: 'Unified V4',
    device: 'cpu',
    apply_protein_gate: false,
    status: 'completed',
    progress: 100,
    current_step: '扫描完成',
    created_at: '2026-11-30 12:00:00',
    updated_at: '2026-11-30 12:01:00',
    summary: { region_count: 1 },
    files: {
      fasta: 'data/phage_discovery/pd_01/prophages.fasta',
      gbk: 'data/phage_discovery/pd_01/prophages.gbk',
    },
    result_path: 'data/phage_discovery/pd_01/result.json',
  }
  const result: PhageScanResultPayload = {
    task_id: task.task_id,
    task_name: task.task_name,
    summary: {
      contig_count: 1,
      total_bp: 2000000,
      total_windows: 1000,
      raw_region_count: 1,
      region_count: 1,
      rejected_count: 0,
      total_prophage_bp: 42000,
      prophage_fraction_pct: 2.1,
      model_id: 'unified',
      model_version: 'Unified V4',
      model_label: 'Unified V4',
      device_used: 'cpu',
      apply_protein_gate: false,
      timings_sec: { total_sec: 1.8 },
    },
    contigs: [
      {
        id: 'chr1',
        length: 2000000,
        gc_percent: 49.2,
        hit_count: 1,
      },
    ],
    regions: [region],
    rejected_candidates: [],
    files: task.files,
  }
  return { task, result }
}

describe('Phase 3 W3.2 全链路跨模块双向流转接线与样本分析关联自动回写', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    resetAnalysisLinkRecorderCache()

    mockApiGet.mockResolvedValue([])
    mockApiPost.mockResolvedValue({ success: true })
    mockGetAssemblyHistory.mockResolvedValue([])
    mockGetAnnotationHistory.mockResolvedValue({ success: true, data: [] })
    mockGetAnnotationQueue.mockResolvedValue({
      success: true,
      data: { is_busy: false, is_paused: false, current_task: null, waiting_count: 0, waiting_tasks: [] },
    })
    mockInspectAnnotationFasta.mockResolvedValue({
      success: true,
      num_contigs: 1,
      total_length: 48000,
      gc_content: 49.5,
      contigs: [{ id: 'contig_1', description: '', length_bp: 48000, gc_content: 49.5, selected: true }],
    })
    mockGetPhageDiscoveryModels.mockResolvedValue({
      models: [
        {
          model_id: 'unified',
          label: 'Unified V4',
          version: 'Unified V4',
          priority: 1,
          path: 'models/unified',
          weights_file: 'models/unified/model.pt',
          params: 1000,
          has_context_refiner: true,
          has_subbin_refiner: true,
          decoder_defaults: {
            seed_threshold: 0.95,
            extend_threshold: 0.3,
            sub_threshold: 0.45,
            merge_gap_bp: 3000,
            min_region_bp: 3000,
          },
          recommended: true,
        },
      ],
      compute: {
        cpu_cores: 8,
        safe_workers: 6,
        cuda_available: false,
        gpu_name: '',
        gpu_vram_gb: 0,
        default_device: 'cpu',
      },
      protein_gate: { ready: false, blastp_bin: '', blast_db: '' },
      has_model: true,
    })
    mockGetPhageDiscoveryHistory.mockResolvedValue({ tasks: [] })
    mockGetPhageDiscoveryQueue.mockResolvedValue({
      max_workers: 1,
      running: [],
      queued: [],
      running_count: 0,
      queued_count: 0,
    })
    mockInspectPhageDiscoveryFasta.mockResolvedValue({
      contigs: [{ id: 'chr1', length: 48000, gc_percent: 49.5 }],
      total_bp: 48000,
    })
    mockGetPhageStructureCapabilities.mockResolvedValue({
      ready: true,
      wsl_pyhmmer_ready: true,
      phold_ready: false,
      phagetailfinder_ready: false,
      structural_hmm_cached: true,
      structural_hmm_path: 'hmm/phrogs',
      all_phrogs_available: false,
      cpu_cores: 8,
      safe_workers: 6,
    })
    mockGetPhageStructureSources.mockResolvedValue({ annotations: [], phage_discoveries: [] })
    mockGetPhageStructureHistory.mockResolvedValue({ tasks: [] })
    mockGetPhageStructureQueue.mockResolvedValue({
      max_workers: 1,
      is_busy: false,
      running: [],
      queued: [],
      running_count: 0,
      queued_count: 0,
    })
    mockInspectPhageStructureInput.mockResolvedValue({
      success: true,
      num_contigs: 1,
      total_length: 45000,
      contigs: [{ id: 'phage_c1', length_bp: 45000, gc_percent: 48.2, cds_count: 60, input_type: 'gbk' }],
    })

    mockStudioGetSources.mockResolvedValue({
      phylo_jobs: [],
      annotation_tasks: [],
      sample_presets: [],
    })
    vi.spyOn(studioApi, 'getSources').mockImplementation((...args) => mockStudioGetSources(...args))
    vi.spyOn(studioApi, 'renderDiversity').mockImplementation((...args) => mockRenderDiversity(...args))
    vi.spyOn(studioApi, 'renderViridic').mockImplementation((...args) => mockRenderViridic(...args))
    vi.spyOn(studioApi, 'renderNetwork').mockImplementation((...args) => mockRenderNetwork(...args))
  })

  it('1. AssemblyResults / AnnotationResults / PhageDiscoveryResults 经 SendToMenu 分发负载且纯细菌不暴露噬菌体流转项', async () => {
    const bus = useWorkflowBusStore()
    const pushMock = vi.fn().mockResolvedValue(undefined)
    bus.registerRouter({ push: pushMock })

    // 1.1 AssemblyResults -> 6 个流转目标 + sampleId 透传
    const asmTask: AssemblyTaskItem & { sample_id?: string } = {
      id: 'asm_handoff_01',
      name: 'Phage_X_Asm',
      sample_id: 'SAMPLE_ASM_01',
      sample_type: 'PHAGE',
      status: 'completed',
      progress: 100,
      created_at: 1732920000,
      updated_at: 1732920100,
    }
    const asmResult: AssemblyResultData = {
      task_id: 'asm_handoff_01',
      name: 'Phage_X_Asm',
      status: 'completed',
      fasta_exists: true,
      fasta_path: 'data/assembly/asm_handoff_01/contigs.fasta',
      stats: {
        total_length: 48500,
        contigs: 1,
        n50: 48500,
        gc_percent: 49.2,
        avg_depth: 100,
        is_circular: true,
      },
    }
    const asmWrapper = mount(AssemblyResults, {
      props: { task: asmTask, result: asmResult },
    })
    const asmTrigger = asmWrapper.find('[data-testid="assembly-send-to-menu"] button.send-to-trigger')
    expect(asmTrigger.exists()).toBe(true)
    await asmTrigger.trigger('click')
    const asmItems = asmWrapper.findAll('[data-testid="assembly-send-to-menu"] button.send-to-item')
    expect(asmItems).toHaveLength(6)
    await asmItems[0]!.trigger('click')
    expect(pushMock).toHaveBeenCalledWith('/genome/annotation')
    const asmArtifact = bus.consume('annotation')
    expect(asmArtifact?.fastaPath).toBe('data/assembly/asm_handoff_01/contigs.fasta')
    expect(asmArtifact?.sampleId).toBe('SAMPLE_ASM_01')

    // 1.2 AnnotationResults 纯细菌隐藏 phage_structure 且噬菌体支持 GBK/GFF3/FASTA 切换流转
    const bacteriaWrapper = mount(AnnotationResults, {
      props: { task: makeAnnotationTask('BACTERIA') },
    })
    expect(bacteriaWrapper.find('.structure-btn').exists()).toBe(false)
    await bacteriaWrapper.find('[data-testid="annotation-send-to-menu"] button.send-to-trigger').trigger('click')
    const bacteriaMenuText = bacteriaWrapper.find('[data-testid="annotation-send-to-menu"] .send-to-popover').text()
    expect(bacteriaMenuText).not.toContain('噬菌体结构预测')
    expect(bacteriaMenuText).toContain('泛基因组分析')
    expect(bacteriaMenuText).toContain('基因组图谱浏览器')

    const phageAnnoTask = makeAnnotationTask('PHAGE', { sample_id: 'SAMPLE_PHAGE_02' } as Partial<AnnotationTaskItem>)
    const phageAnnoWrapper = mount(AnnotationResults, {
      props: { task: phageAnnoTask },
    })
    await phageAnnoWrapper.find('[data-testid="anno-send-fmt-gff3"]').trigger('click')
    await phageAnnoWrapper.find('[data-testid="annotation-send-to-menu"] button.send-to-trigger').trigger('click')
    const phageItems = phageAnnoWrapper.findAll('[data-testid="annotation-send-to-menu"] button.send-to-item')
    expect(phageItems).toHaveLength(7)
    await phageItems[0]!.trigger('click')
    const annoArtifact = bus.consume('phage_structure')
    expect(annoArtifact?.kind).toBe('gff3')
    expect(annoArtifact?.gbkPath).toBe('data/annotation/anno_PHAGE_01/genome.gbk')
    expect(annoArtifact?.sampleId).toBe('SAMPLE_PHAGE_02')

    // 噬菌体注释结果支持一键流转至「配型谱 · 预测宿主谱」
    await phageAnnoWrapper.find('[data-testid="annotation-send-to-menu"] button.send-to-trigger').trigger('click')
    const phageItemsAgain = phageAnnoWrapper.findAll('[data-testid="annotation-send-to-menu"] button.send-to-item')
    await phageItemsAgain[1]!.trigger('click')
    const predictArtifact = bus.consume('matching_predict')
    expect(predictArtifact?.sourceModule).toBe('annotation')
    expect(predictArtifact?.sourceTaskId).toBe('anno_PHAGE_01')

    // 1.3 PhageDiscoveryResults 保留 open-structure 透传，支持区段/整株 FASTA 切换分发
    const { task: pdTask, result: pdResult } = makePhageDiscoveryTaskAndResult()
    const pdWrapper = mount(PhageDiscoveryResults, {
      props: {
        task: pdTask,
        result: pdResult,
        isLoading: false,
        overlayData: null,
        isOverlayLoading: false,
      },
      global: { stubs: { PhageOverlayMap: true } },
    })
    await pdWrapper.find('[data-testid="pd-send-scope-genome"]').trigger('click')
    await pdWrapper.find('[data-testid="phage-discovery-send-to-menu"] button.send-to-trigger').trigger('click')
    const pdItems = pdWrapper.findAll('[data-testid="phage-discovery-send-to-menu"] button.send-to-item')
    expect(pdItems).toHaveLength(3)
    await pdItems[0]!.trigger('click')
    const pdArtifact = bus.consume('annotation')
    expect(pdArtifact?.kind).toBe('fasta')
    expect(pdArtifact?.fastaPath).toBe('data/phage_discovery/pd_01/prophages.fasta')
  })

  it('2. KeepAlive / onActivated 下游单次消费不留脏数据且 FigureStudio 无负载时保持默认禁用', async () => {
    const bus = useWorkflowBusStore()

    // 2.1 AnnotationModule KeepAlive 切换后自动切换 setup、触发预检且清空 bus
    const existingAnno = makeAnnotationTask('PHAGE')
    mockGetAnnotationHistory.mockResolvedValue({ success: true, data: [existingAnno] })
    mockGetAnnotationResult.mockResolvedValue({ success: true, data: existingAnno })

    const showAnno = ref(true)
    const AnnoKeepAliveHost = defineComponent({
      setup() {
        return { showAnno }
      },
      render() {
        return h(KeepAlive, null, {
          default: () =>
            showAnno.value ? h(AnnotationModule) : h('div', { 'data-testid': 'idle-pane' }, 'idle'),
        })
      },
    })
    const annoHost = mount(AnnoKeepAliveHost, {
      global: {
        stubs: {
          AnnotationHistory: true,
          AnnotationResults: true,
          AnnotationProgress: true,
          AnnotationQueueCard: true,
          ContigSelector: true,
        },
      },
    })
    await flushPromises()
    expect(mockInspectAnnotationFasta).not.toHaveBeenCalled()

    // 失活后派发 annotation 负载，再次激活应自动消费并触发 inspect
    showAnno.value = false
    await nextTick()
    bus.dispatchTo(
      'annotation',
      {
        kind: 'fasta',
        label: 'Re_Activated_Contigs.fasta',
        sourceModule: 'assembly',
        fastaPath: 'data/assembly/asm_99/contigs.fasta',
        sampleId: 'SAMPLE_KA_01',
      },
      { navigate: false }
    )
    showAnno.value = true
    await nextTick()
    await flushPromises()

    expect(bus.peek('annotation')).toBeNull()
    expect(mockInspectAnnotationFasta).toHaveBeenCalledTimes(1)
    expect(mockInspectAnnotationFasta).toHaveBeenCalledWith({
      fasta_path: 'data/assembly/asm_99/contigs.fasta',
      fasta_content: undefined,
    })

    // 再次失活后激活不应重复触发 inspect（无脏数据残留）
    showAnno.value = false
    await nextTick()
    showAnno.value = true
    await nextTick()
    await flushPromises()
    expect(mockInspectAnnotationFasta).toHaveBeenCalledTimes(1)
    annoHost.unmount()

    // 2.2 PhageDiscoveryModule 与 PhageStructureModule KeepAlive 单次消费
    const showDiscovery = ref(true)
    const DiscoveryHost = defineComponent({
      render() {
        return h(KeepAlive, null, {
          default: () =>
            showDiscovery.value ? h(PhageDiscoveryModule) : h('div', 'idle'),
        })
      },
    })
    const pdHost = mount(DiscoveryHost, {
      global: {
        stubs: {
          PhageDiscoveryHistory: true,
          PhageDiscoveryResults: true,
          PhageDiscoveryProgress: true,
          PhageDiscoveryQueueCard: true,
          ContigSelector: true,
        },
      },
    })
    await flushPromises()
    showDiscovery.value = false
    await nextTick()
    bus.dispatchTo(
      'phage_discovery',
      {
        kind: 'fasta',
        label: 'Host_Genome.fasta',
        sourceModule: 'assembly',
        fastaPath: 'data/assembly/asm_88/host.fasta',
        sampleId: 'SAMPLE_PD_01',
      },
      { navigate: false }
    )
    showDiscovery.value = true
    await nextTick()
    await flushPromises()
    expect(bus.peek('phage_discovery')).toBeNull()
    expect(mockInspectPhageDiscoveryFasta).toHaveBeenCalledWith({
      fasta_path: 'data/assembly/asm_88/host.fasta',
    })
    pdHost.unmount()

    const showStructure = ref(true)
    const StructureHost = defineComponent({
      render() {
        return h(KeepAlive, null, {
          default: () =>
            showStructure.value ? h(PhageStructureModule) : h('div', 'idle'),
        })
      },
    })
    const psHost = mount(StructureHost, {
      global: {
        stubs: {
          StructureHistory: true,
          StructureResults: true,
          StructureProgress: true,
          StructureQueueCard: true,
          ContigSelector: true,
        },
      },
    })
    await flushPromises()
    showStructure.value = false
    await nextTick()
    bus.dispatchTo(
      'phage_structure',
      {
        kind: 'gbk',
        label: 'Phage_Annotated.gbk',
        sourceModule: 'annotation',
        gbkPath: 'data/annotation/ann_77/phage.gbk',
        sampleId: 'SAMPLE_PS_01',
      },
      { navigate: false }
    )
    showStructure.value = true
    await nextTick()
    await flushPromises()
    expect(bus.peek('phage_structure')).toBeNull()
    expect(mockInspectPhageStructureInput).toHaveBeenCalledWith({
      source_mode: 'file',
      fasta_path: 'data/annotation/ann_77/phage.gbk',
    })
    psHost.unmount()

    // 2.3 FigureStudio 3 大工具：无负载时保持禁用；KeepAlive 注入负载后激活消费一次且可非 demo 渲染
    const showStudio = ref(true)
    const StudioToolsHost = defineComponent({
      render() {
        return h(KeepAlive, null, {
          default: () =>
            showStudio.value
              ? h('div', [h(DiversityWindowTool), h(ViridicHeatmapTool), h(GeneNetworkTool)])
              : h('div', 'away'),
        })
      },
    })
    const studioHost = mount(StudioToolsHost, {
      global: {
        stubs: { StudioPreviewStage: true, SearchableSampleSelect: true },
      },
    })
    await flushPromises()

    const primaryBtnsEmpty = studioHost.findAll('button.btn-primary')
    expect(primaryBtnsEmpty).toHaveLength(3)
    for (const btn of primaryBtnsEmpty) {
      expect((btn.element as HTMLButtonElement).disabled).toBe(true)
    }

    showStudio.value = false
    await nextTick()
    bus.dispatchTo(
      'studio_diversity',
      {
        kind: 'fasta',
        label: 'Aligned_Phages.fasta',
        sourceModule: 'phylo',
        sequenceText: '>P1\nATGCATGC\n>P2\nATGCTTGC',
      },
      { navigate: false }
    )
    bus.dispatchTo(
      'studio_viridic',
      {
        kind: 'tsv',
        label: 'Phylo_ANI_Job',
        sourceModule: 'phylo',
        sourceTaskId: 'phylo_job_09',
      },
      { navigate: false }
    )
    bus.dispatchTo(
      'studio_gene_network',
      {
        kind: 'tsv',
        label: 'Protein_Cluster_Edges',
        sourceModule: 'pan_genomics',
        matrixCsv: 'Phage_A,Phage_B,0.88,Siphoviridae',
      },
      { navigate: false }
    )

    showStudio.value = true
    await nextTick()
    await flushPromises()

    expect(bus.peek('studio_diversity')).toBeNull()
    expect(bus.peek('studio_viridic')).toBeNull()
    expect(bus.peek('studio_gene_network')).toBeNull()

    const divTextarea = studioHost.findComponent(DiversityWindowTool).find('textarea.neo-textarea')
    expect((divTextarea.element as HTMLTextAreaElement).value).toContain('>P1')
    const netTextarea = studioHost.findComponent(GeneNetworkTool).find('textarea.neo-textarea')
    expect((netTextarea.element as HTMLTextAreaElement).value).toContain('Phage_A,Phage_B,0.88')

    const primaryBtnsReady = studioHost.findAll('button.btn-primary')
    for (const btn of primaryBtnsReady) {
      expect((btn.element as HTMLButtonElement).disabled).toBe(false)
    }
    studioHost.unmount()
  })

  it('3. 携带有 sampleId 的任务进入完成结果态时自动幂等回写 sample_analysis_links', async () => {
    const bus = useWorkflowBusStore()

    // 3.1 AssemblyView 完成含 sample_id 的任务自动回写
    const completedAsm: AssemblyTaskItem = {
      id: 'asm_link_01',
      name: 'Sample_Asm_Link',
      sample_id: 'STR_ASM_01',
      status: 'completed',
      progress: 100,
      created_at: 1732920000,
      updated_at: 1732920100,
    }
    mockApiGet.mockImplementation((url: string) => {
      if (url === '/api/assembly/history') return Promise.resolve([completedAsm])
      if (url === '/api/assembly/queue') {
        return Promise.resolve({ running_task: null, waiting_count: 0, waiting_tasks: [], is_busy: false })
      }
      if (url.startsWith('/api/assembly/result/')) {
        return Promise.resolve({
          task_id: 'asm_link_01',
          name: 'Sample_Asm_Link',
          status: 'completed',
          fasta_exists: true,
          fasta_path: 'data/assembly/asm_link_01/contigs.fasta',
          stats: { total_length: 45000, contigs: 1, n50: 45000, gc_percent: 50, avg_depth: 90, is_circular: true },
        })
      }
      return Promise.resolve(null)
    })
    const asmView = mount(AssemblyView, {
      global: {
        stubs: { AssemblyHistory: true, AssemblyResults: true, AssemblySetup: true },
      },
    })
    await flushPromises()
    expect(mockApiPost).toHaveBeenCalledWith(
      '/api/strain/links',
      expect.objectContaining({
        sample_id: 'STR_ASM_01',
        module: 'assembly',
        task_id: 'asm_link_01',
        status: 'completed',
        result_path: 'data/assembly/asm_link_01/contigs.fasta',
      })
    )
    asmView.unmount()

    // 3.2 AnnotationModule 消费 workflowBus sampleId 后提交并在完成时回写
    mockApiPost.mockClear()
    bus.dispatchTo(
      'annotation',
      {
        kind: 'fasta',
        label: 'Strain_Seq.fasta',
        sourceModule: 'strain',
        sampleId: 'STR_ANNO_02',
        sequenceText: '>seq1\nATGCATGCATGCATGCATGCATGC',
      },
      { navigate: false }
    )
    const completedAnno = makeAnnotationTask('PHAGE', {
      task_id: 'anno_link_02',
      task_name: 'Strain_Seq_Anno',
      status: 'completed',
      progress: 100,
    })
    mockRunAnnotationTask.mockResolvedValue({ success: true, task_id: 'anno_link_02', position: 1 })
    mockGetAnnotationHistory.mockResolvedValue({ success: true, data: [completedAnno] })
    mockGetAnnotationResult.mockResolvedValue({ success: true, data: completedAnno })

    const annoView = mount(AnnotationModule, {
      global: {
        stubs: {
          AnnotationHistory: true,
          AnnotationResults: true,
          AnnotationProgress: true,
          AnnotationQueueCard: true,
          ContigSelector: true,
        },
      },
    })
    await flushPromises()
    await annoView.find('button.submit-btn').trigger('click')
    await flushPromises()

    // 模拟任务进度完成事件
    const onEventHandler = mockOnEvent.mock.calls
      .map((call) => call[0])
      .filter((fn): fn is (type: string, data: unknown) => void => typeof fn === 'function')
      .pop()
    expect(onEventHandler).toBeDefined()
    onEventHandler!('annotation_progress', {
      task_id: 'anno_link_02',
      progress: 100,
      current_step: '完成',
    })
    await flushPromises()

    expect(mockApiPost).toHaveBeenCalledWith(
      '/api/strain/links',
      expect.objectContaining({
        sample_id: 'STR_ANNO_02',
        module: 'annotation',
        task_id: 'anno_link_02',
        status: 'completed',
      })
    )
    annoView.unmount()

    // 3.3 PhageDiscoveryModule 与 PhageStructureModule 消费 sampleId 提交并在完成时回写
    mockApiPost.mockClear()
    const { task: completedPdTask, result: completedPdRes } = makePhageDiscoveryTaskAndResult()
    completedPdTask.task_id = 'pd_link_03'
    completedPdRes.task_id = 'pd_link_03'
    mockRunPhageDiscoveryTask.mockResolvedValue({ task_id: 'pd_link_03', queue_position: 1 })
    mockGetPhageDiscoveryHistory.mockResolvedValue({ tasks: [completedPdTask] })
    mockGetPhageDiscoveryResult.mockResolvedValue({ task: completedPdTask, result: completedPdRes })

    bus.dispatchTo(
      'phage_discovery',
      {
        kind: 'fasta',
        label: 'Host_Strain.fasta',
        sourceModule: 'strain',
        sampleId: 'STR_PD_03',
        sequenceText: '>chr1\n' + 'ATGCGTACGTAGCTAGCTAG'.repeat(4),
      },
      { navigate: false }
    )
    const pdView = mount(PhageDiscoveryModule, {
      global: {
        stubs: {
          PhageDiscoveryHistory: true,
          PhageDiscoveryResults: true,
          PhageDiscoveryProgress: true,
          PhageDiscoveryQueueCard: true,
          ContigSelector: true,
        },
      },
    })
    await flushPromises()
    await pdView.find('button.submit-btn').trigger('click')
    await flushPromises()

    const pdEventHandler = mockOnEvent.mock.calls
      .map((call) => call[0])
      .filter((fn): fn is (type: string, data: unknown) => void => typeof fn === 'function')
      .pop()
    expect(pdEventHandler).toBeDefined()
    pdEventHandler!('phage_discovery_done', { task_id: 'pd_link_03' })
    await flushPromises()

    expect(mockApiPost).toHaveBeenCalledWith(
      '/api/strain/links',
      expect.objectContaining({
        sample_id: 'STR_PD_03',
        module: 'phage_discovery',
        task_id: 'pd_link_03',
        status: 'completed',
      })
    )
    pdView.unmount()

    mockApiPost.mockClear()
    mockRunPhageStructureTask.mockResolvedValue({
      task_id: 'ps_link_04',
      task_name: 'Phage_Struct_04',
      is_busy: false,
    })
    mockGetPhageStructureHistory.mockResolvedValue({
      tasks: [
        {
          task_id: 'ps_link_04',
          task_name: 'Phage_Struct_04',
          source_mode: 'file',
          status: 'completed',
          progress: 100,
          created_at: '2026-11-30 12:00:00',
        },
      ],
    })
    mockGetPhageStructureResult.mockResolvedValue({
      task_id: 'ps_link_04',
      task_name: 'Phage_Struct_04',
      created_at: '2026-11-30 12:00:00',
      source_mode: 'file',
      elapsed_sec: 1.2,
      total_bp: 45000,
      contig_count: 1,
      primary_prediction: {
        morphotype_code: 'Siphoviridae-like',
        morphotype_label_cn: '长尾噬菌体样',
        tail_feature_tag: '长柔性尾',
        confidence: 0.9,
        class_scores: {},
        decision_basis: 'rules',
        lifestyle_hint: 'Lytic',
        estimated_tail_length_nm: 140,
        estimated_tail_range_nm: [120, 160],
        evidence_chain: [],
        warnings: [],
      },
      contigs: [],
      summary: { primary_morphotype: 'Siphoviridae-like' },
      files: { json: 'data/phage_structure/ps_link_04/result.json' },
    })

    bus.dispatchTo(
      'phage_structure',
      {
        kind: 'gbk',
        label: 'Phage_Struct.gbk',
        sourceModule: 'annotation',
        gbkPath: 'data/annotation/ann_04/phage.gbk',
        sampleId: 'STR_PS_04',
      },
      { navigate: false }
    )
    const psView = mount(PhageStructureModule, {
      global: {
        stubs: {
          StructureHistory: true,
          StructureResults: true,
          StructureProgress: true,
          StructureQueueCard: true,
          ContigSelector: true,
        },
      },
    })
    await flushPromises()
    await psView.find('.submit-bar button.wb-btn-primary').trigger('click')
    await flushPromises()

    const psEventHandler = mockOnEvent.mock.calls
      .map((call) => call[0])
      .filter((fn): fn is (type: string, data: unknown) => void => typeof fn === 'function')
      .pop()
    expect(psEventHandler).toBeDefined()
    psEventHandler!('phage_structure_completed', { task_id: 'ps_link_04' })
    await flushPromises()

    expect(mockApiPost).toHaveBeenCalledWith(
      '/api/strain/links',
      expect.objectContaining({
        sample_id: 'STR_PS_04',
        module: 'phage_structure',
        task_id: 'ps_link_04',
        status: 'completed',
        result_path: 'data/phage_structure/ps_link_04/result.json',
      })
    )
    psView.unmount()
  })
})
