import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { KeepAlive, defineComponent, h, nextTick, ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

const mockApiGet = vi.fn()
const mockApiPost = vi.fn()
const mockApiDelete = vi.fn()
const mockOnEvent = vi.fn(() => () => {})
const mockInspectAnnotationFasta = vi.fn()
const mockGetAssemblyHistory = vi.fn()
const mockProcessBlastFiles = vi.fn()

vi.mock('../../bridge/electron-bridge', () => ({
  apiGet: (...args: unknown[]) => mockApiGet(...args),
  apiPost: (...args: unknown[]) => mockApiPost(...args),
  apiDelete: (...args: unknown[]) => mockApiDelete(...args),
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
  getBridge: () => ({
    get_assembly_history: mockGetAssemblyHistory,
    inspect_annotation_fasta: mockInspectAnnotationFasta,
    request_directory_select: vi.fn().mockResolvedValue(null),
    request_file_load: vi.fn().mockResolvedValue(null),
    process_blast_files: mockProcessBlastFiles,
  }),
}))

vi.mock('../../bridge', () => ({
  setupBridge: vi.fn().mockResolvedValue({
    on_page_ready: vi.fn(),
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
  }),
  getBridge: () => ({
    get_assembly_history: mockGetAssemblyHistory,
    inspect_annotation_fasta: mockInspectAnnotationFasta,
    request_file_load: vi.fn().mockResolvedValue(null),
    process_blast_files: mockProcessBlastFiles,
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
  getClientId: () => 'test-client-01',
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
}))

import App from '../../App.vue'
import NotificationStack from '../../components/common/NotificationStack.vue'
import PhyloWorkbench from '../../modules/phylo/components/PhyloWorkbench.vue'
import { usePhyloStore } from '../../modules/phylo/stores/usePhyloStore'
import { useAppStore } from '../../stores/app'
import AnalysisView from '../AnalysisView.vue'
import AssemblyView from '../AssemblyView.vue'
import AnnotationResults from '../Analysis/modules/annotation/components/AnnotationResults.vue'
import AnnotationSetup from '../Analysis/modules/annotation/components/AnnotationSetup.vue'
import type { AnnotationTaskItem } from '../Analysis/modules/annotation/types'
import PhageDiscoveryResults from '../Analysis/modules/phage_discovery/components/PhageDiscoveryResults.vue'
import PhageOverlayMap from '../Analysis/modules/phage_discovery/components/PhageOverlayMap.vue'
import type {
  PhageContigOverlayData,
  PhageRegionItem,
  PhageScanResultPayload,
  PhageTaskRecord,
} from '../Analysis/modules/phage_discovery/types'

function createSampleRegion(): PhageRegionItem {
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
      { start_bp: 1458400, end_bp: 1510200, prob: 0.96, in_region: true },
    ],
    gbk_file: 'Phage_001.gbk',
  }
}

function createSampleOverlayData(): PhageContigOverlayData {
  const region = createSampleRegion()
  return {
    contig_id: 'NC_007795.1',
    length_bp: 2821361,
    gc_percent: 32.9,
    source_format: 'genbank',
    base_tracks: [
      { start_bp: 0, end_bp: 1500000, gc_pct: 33.0, gc_skew: 0.05, gene_count: 2 },
      { start_bp: 1500000, end_bp: 2821361, gc_pct: 34.0, gc_skew: -0.05, gene_count: 2 },
    ],
    score_tracks: [
      { start_bp: 0, end_bp: 1458400, max_prob: 0.1, mean_prob: 0.05 },
      { start_bp: 1458400, end_bp: 1510200, max_prob: 0.992, mean_prob: 0.929 },
      { start_bp: 1510200, end_bp: 2821361, max_prob: 0.1, mean_prob: 0.04 },
    ],
    base_features: [
      {
        index: 0,
        type: 'CDS',
        start_bp: 1460000,
        end_bp: 1465000,
        strand: 1,
        locus_tag: 'SAOUHSC_01500',
        gene: 'int',
        product: 'phage integrase',
        note: '',
        source: 'GenBank annotation',
        overlay_region_id: 'Phage_001',
        in_prophage: true,
      },
    ],
    regions: [region],
    rejected_candidates: [],
  }
}

function createPhageTaskAndResult(): { task: PhageTaskRecord; result: PhageScanResultPayload } {
  const region = createSampleRegion()
  const task: PhageTaskRecord = {
    task_id: 'task_phage_01',
    task_name: 'Sample_Phage',
    model_id: 'unified',
    model_version: 'Unified V4',
    device: 'cuda',
    apply_protein_gate: false,
    status: 'completed',
    progress: 100,
    current_step: '扫描完成',
    created_at: '2026-11-30T00:00:00Z',
    updated_at: '2026-11-30T00:01:00Z',
    summary: {},
    files: {},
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
      source_format: 'genbank',
      model_id: 'unified',
      model_version: 'Unified V4',
      model_label: 'Unified V4',
      device_used: 'cuda',
      apply_protein_gate: false,
      timings_sec: { total_sec: 1.5 },
    },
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
    regions: [region],
    rejected_candidates: [],
    files: {},
  }
  return { task, result }
}

function createAnnotationTask(sampleType: string): AnnotationTaskItem {
  return {
    task_id: `anno_${sampleType}`,
    task_name: `Task_${sampleType}`,
    sample_type: sampleType,
    engine: 'auto',
    status: 'completed',
    progress: 100,
    current_step: '完成',
    created_at: '2026-11-30T00:00:00Z',
    updated_at: '2026-11-30T00:01:00Z',
    summary: {
      total_length: 45000,
      num_contigs: 1,
      gc_content: 48.5,
      cds_count: 50,
      trna_count: 0,
      rrna_count: 0,
      tmrna_count: 0,
      crispr_count: 0,
      other_count: 0,
      total_features: 50,
      coding_density_pct: 90,
      avg_gene_length: 800,
    },
    features: [],
  }
}

describe('Phase 0 W0.2 高危前端状态与交互硬 Bug 修复验证', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockApiGet.mockResolvedValue([])
    mockApiPost.mockResolvedValue({ success: true })
    mockGetAssemblyHistory.mockResolvedValue([])
    mockProcessBlastFiles.mockResolvedValue({ success: true, paths: [] })
    mockInspectAnnotationFasta.mockResolvedValue({
      success: true,
      num_contigs: 1,
      total_length: 24,
      gc_content: 50,
      contigs: [{ id: 'seq1', description: '', length_bp: 24, gc_content: 50, selected: true }],
    })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('1. AssemblyView 当选中任务状态为 failed 或 cancelled 时渲染专属失败诊断面板且不渲染组装完成徽章', async () => {
    const failedTask = {
      id: 'ASM_FAIL_01',
      name: 'Failed_Sample',
      status: 'failed',
      tech: 'ILLUMINA',
      sample_type: 'BACTERIA',
      progress: 40,
      last_step: 'SPAdes process exited with code 1',
      error_msg: 'SPAdes exit code 1: out of memory',
      created_at: 1700000000,
      updated_at: 1700000100,
    }
    mockApiGet.mockImplementation((url: string) => {
      if (url === '/api/assembly/history') return Promise.resolve([failedTask])
      if (url === '/api/assembly/queue') return Promise.resolve({ running_task: null, waiting_count: 0, waiting_tasks: [], is_busy: false })
      if (url.startsWith('/api/assembly/result/')) {
        return Promise.resolve({ task_id: 'ASM_FAIL_01', status: 'failed', error_msg: 'SPAdes exit code 1: out of memory' })
      }
      return Promise.resolve(null)
    })

    const failedWrapper = mount(AssemblyView)
    await flushPromises()

    const failedPanel = failedWrapper.find('[data-testid="assembly-failed-panel"]')
    expect(failedPanel.exists()).toBe(true)
    expect(failedPanel.text()).toContain('SPAdes exit code 1: out of memory')
    expect(failedWrapper.text()).not.toContain('组装完成')

    const cancelledTask = {
      id: 'ASM_CANCEL_01',
      name: 'Cancelled_Sample',
      status: 'cancelled',
      tech: 'ILLUMINA',
      sample_type: 'PHAGE',
      progress: 20,
      last_step: '用户手动中止任务',
      created_at: 1700000000,
      updated_at: 1700000100,
    }
    mockApiGet.mockImplementation((url: string) => {
      if (url === '/api/assembly/history') return Promise.resolve([cancelledTask])
      if (url === '/api/assembly/queue') return Promise.resolve({ running_task: null, waiting_count: 0, waiting_tasks: [], is_busy: false })
      if (url.startsWith('/api/assembly/result/')) {
        return Promise.resolve({ task_id: 'ASM_CANCEL_01', status: 'cancelled' })
      }
      return Promise.resolve(null)
    })

    const cancelledWrapper = mount(AssemblyView)
    await flushPromises()

    const cancelledPanel = cancelledWrapper.find('[data-testid="assembly-failed-panel"]')
    expect(cancelledPanel.exists()).toBe(true)
    expect(cancelledWrapper.text()).not.toContain('组装完成')
  })

  it('2. PhageOverlayMap 基因检查器与区域胶囊条共存、支持关闭、增加尾型预测透传且普通滚轮不拦截', async () => {
    const overlayData = createSampleOverlayData()
    const mapWrapper = mount(PhageOverlayMap, {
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
        overlayData,
        isLoading: false,
        selectedRegionIndex: 0,
      },
    })

    const featurePath = mapWrapper.find('svg.linear-svg path.clickable-group')
    expect(featurePath.exists()).toBe(true)
    await featurePath.trigger('click')

    // 选中 feature 后，检查器与 region-pills-bar 应同时存在
    expect(mapWrapper.find('.feature-inspector').exists()).toBe(true)
    expect(mapWrapper.find('.region-pills-bar').exists()).toBe(true)
    const viewerBtn = mapWrapper.find('[data-testid="active-region-viewer-btn"]')
    const structureBtn = mapWrapper.find('[data-testid="active-region-structure-btn"]')
    expect(viewerBtn.exists()).toBe(true)
    expect(structureBtn.exists()).toBe(true)

    await viewerBtn.trigger('click')
    await structureBtn.trigger('click')
    expect(mapWrapper.emitted('open-region-viewer')?.[0]).toEqual([0])
    expect(mapWrapper.emitted('open-structure')?.[0]).toEqual([0])

    // 点击关闭按钮应关闭基因检查器
    const closeBtn = mapWrapper.find('[data-testid="close-feature-inspector-btn"]')
    expect(closeBtn.exists()).toBe(true)
    await closeBtn.trigger('click')
    expect(mapWrapper.find('.feature-inspector').exists()).toBe(false)

    // 再次选中后点击画布空白区域也应关闭基因检查器
    await featurePath.trigger('click')
    expect(mapWrapper.find('.feature-inspector').exists()).toBe(true)
    await mapWrapper.find('svg.linear-svg').trigger('click')
    expect(mapWrapper.find('.feature-inspector').exists()).toBe(false)

    // 普通滚轮不应触发 preventDefault，仅 ctrlKey 时拦截缩放
    const svgEl = mapWrapper.find('svg.linear-svg').element
    const plainWheel = new WheelEvent('wheel', { deltaY: -120, cancelable: true })
    svgEl.dispatchEvent(plainWheel)
    expect(plainWheel.defaultPrevented).toBe(false)

    const ctrlWheel = new WheelEvent('wheel', { deltaY: -120, ctrlKey: true, cancelable: true })
    svgEl.dispatchEvent(ctrlWheel)
    expect(ctrlWheel.defaultPrevented).toBe(true)

    // PhageDiscoveryResults 应透传 open-structure
    const { task, result } = createPhageTaskAndResult()
    const resultsWrapper = mount(PhageDiscoveryResults, {
      props: {
        task,
        result,
        isLoading: false,
        overlayData,
        isOverlayLoading: false,
      },
    })
    await resultsWrapper.find('[data-testid="active-region-structure-btn"]').trigger('click')
    expect(resultsWrapper.emitted('open-structure')?.[0]).toEqual([0])
  })

  it('3. NotificationStack 包含 popover="manual"、支持手动关闭且 error 通知不自动消失', async () => {
    vi.useFakeTimers()
    const appStore = useAppStore()
    const wrapper = mount(NotificationStack)

    const stack = wrapper.find('.notification-stack')
    expect(stack.exists()).toBe(true)
    expect(stack.attributes('popover')).toBe('manual')

    appStore.showNotification('普通提示消息', 'info')
    appStore.showNotification('致命错误详情：服务不可用', 'error')
    await nextTick()

    expect(appStore.notifications).toHaveLength(2)

    vi.advanceTimersByTime(5000)
    await nextTick()

    expect(appStore.notifications).toHaveLength(1)
    expect(appStore.notifications[0]?.type).toBe('error')
    expect(wrapper.text()).toContain('致命错误详情：服务不可用')

    const writeTextMock = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
    })
    const copyBtn = wrapper.find('[data-testid="copy-notification-btn"]')
    expect(copyBtn.exists()).toBe(true)
    await copyBtn.trigger('click')
    expect(writeTextMock).toHaveBeenCalledWith('致命错误详情：服务不可用')

    const dismissBtn = wrapper.find('[data-testid="dismiss-notification-btn"]')
    expect(dismissBtn.exists()).toBe(true)
    await dismissBtn.trigger('click')
    expect(appStore.notifications).toHaveLength(0)
  })

  it('4. App.vue KeepAlive 不排除 FigureStudioView 且无残留 win.treeView 引用', async () => {
    const FigureStudioViewStub = defineComponent({
      name: 'FigureStudioView',
      setup() {
        const count = ref(0)
        return { count }
      },
      render() {
        return h('div', { 'data-testid': 'figure-studio-stub' }, 'FigureStudioView')
      },
    })
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: FigureStudioViewStub },
        { path: '/help', component: { name: 'HelpView', template: '<div>Help</div>' } },
      ],
    })
    await router.push('/')
    await router.isReady()

    const wrapper = mount(App, {
      global: {
        plugins: [router],
        stubs: {
          AppSidebar: true,
          AppHeader: true,
          AppConfirmDialog: true,
          NotificationStack: true,
        },
      },
    })
    await flushPromises()

    const keepAlive = wrapper.findComponent(KeepAlive)
    expect(keepAlive.exists()).toBe(true)
    const excludeProp = keepAlive.props('exclude')
    const excludedList = Array.isArray(excludeProp) ? excludeProp : [excludeProp]
    expect(excludedList).not.toContain('FigureStudioView')
    expect(excludedList).toContain('HelpView')

    const winRecord = window as unknown as Record<string, unknown>
    expect(winRecord.treeView).toBeUndefined()
  })

  it('5. AnnotationResults 对 BACTERIA 隐藏尾部结构预测按钮，AnnotationSetup 接收 initialFasta 自动触发预检', async () => {
    const bacteriaWrapper = mount(AnnotationResults, {
      props: {
        task: createAnnotationTask('BACTERIA'),
      },
    })
    expect(bacteriaWrapper.find('.structure-btn').exists()).toBe(false)
    expect(bacteriaWrapper.text()).not.toContain('尾部形态与结构预测')

    const phageWrapper = mount(AnnotationResults, {
      props: {
        task: createAnnotationTask('PHAGE'),
      },
    })
    const structBtn = phageWrapper.find('.structure-btn')
    expect(structBtn.exists()).toBe(true)
    await structBtn.trigger('click')
    expect(phageWrapper.emitted('open-structure')).toBeTruthy()

    const sampleFasta = '>Phage_Region_1\nATGCATGCATGCATGCATGCATGC'
    mount(AnnotationSetup, {
      props: {
        isRunning: false,
        initialFasta: sampleFasta,
        initialName: 'Phage_001_Anno',
        initialSampleType: 'PHAGE',
      },
    })
    await nextTick()
    await flushPromises()

    expect(mockInspectAnnotationFasta).toHaveBeenCalledTimes(1)
    expect(mockInspectAnnotationFasta).toHaveBeenCalledWith({
      fasta_path: undefined,
      fasta_content: sampleFasta,
    })
  })

  it('6. PhyloWorkbench KeepAlive 失活不销毁状态仅真正卸载时 dispose，AnalysisView 返回列表重置跨模块载荷', async () => {
    const appStore = useAppStore()
    const phyloStore = usePhyloStore()
    const initSpy = vi.spyOn(phyloStore, 'init').mockResolvedValue(undefined)
    const disposeSpy = vi.spyOn(phyloStore, 'dispose').mockImplementation(() => {})

    const showPhylo = ref(true)
    const HostComp = defineComponent({
      setup() {
        return { showPhylo }
      },
      render() {
        return h(KeepAlive, null, {
          default: () =>
            showPhylo.value
              ? h(PhyloWorkbench)
              : h('div', { 'data-testid': 'other-tab' }, 'Other'),
        })
      },
    })

    const phyloHost = mount(HostComp, {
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
    expect(initSpy).toHaveBeenCalledTimes(1)

    // 切出页面触发 deactivated，不应调用 dispose
    appStore.setPageTitle('Other Page')
    showPhylo.value = false
    await nextTick()
    expect(disposeSpy).not.toHaveBeenCalled()

    // 切回页面触发 activated，同步页面标题且不重复 init
    showPhylo.value = true
    await nextTick()
    expect(appStore.pageTitle).toBe('进化树分析与噬菌体分类')
    expect(initSpy).toHaveBeenCalledTimes(1)

    // 真正卸载时调用 dispose
    phyloHost.unmount()
    expect(disposeSpy).toHaveBeenCalledTimes(1)

    // AnalysisView 切回列表或切换工具时重置一次性载荷
    const AnnotationStub = defineComponent({
      name: 'AnnotationModule',
      props: ['initialFasta', 'initialName', 'initialSampleType'],
      render() {
        return h('div', { 'data-testid': 'anno-stub' }, this.initialFasta || 'empty')
      },
    })
    const PhageStub = defineComponent({
      name: 'PhageDiscoveryModule',
      emits: ['open-annotation'],
      render() {
        return h(
          'button',
          {
            'data-testid': 'trigger-open-anno',
            onClick: () =>
              this.$emit('open-annotation', {
                fastaText: '>phage1\nATCG',
                taskName: 'Phage_1',
                sampleType: 'PHAGE',
              }),
          },
          'open'
        )
      },
    })
    const analysisWrapper = mount(AnalysisView, {
      global: {
        stubs: {
          AnnotationModule: AnnotationStub,
          PhageDiscoveryModule: PhageStub,
          GenomeViewerModule: true,
          PhageStructureModule: true,
          PanGenomicsModule: true,
          SangerTraceModule: true,
        },
      },
    })
    // 打开 phage_discovery 并触发 open-annotation
    const cards = analysisWrapper.findAll('button.tool-card')
    await cards[2]!.trigger('click')
    await analysisWrapper.find('[data-testid="trigger-open-anno"]').trigger('click')
    await flushPromises()
    expect(analysisWrapper.find('[data-testid="anno-stub"]').text()).toBe('>phage1\nATCG')

    // 点击返回列表按钮后，再次手动进入功能注释，载荷应已重置为空
    await analysisWrapper.find('button.back-hub-btn, button[class*="back"]').trigger('click')
    await nextTick()
    const cardsAfterBack = analysisWrapper.findAll('button.tool-card')
    await cardsAfterBack[1]!.trigger('click')
    await flushPromises()
    expect(analysisWrapper.find('[data-testid="anno-stub"]').text()).toBe('empty')
  })
})
