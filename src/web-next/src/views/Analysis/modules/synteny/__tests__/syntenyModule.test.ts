import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const {
  mockGetSources,
  mockGetHistory,
  mockGetQueue,
  mockSubmitTask,
  mockGetResult,
  mockRenameTask,
  mockDeleteTask,
  mockCancelTask,
  mockExtractRegion,
  mockOnEvent,
} = vi.hoisted(() => ({
  mockGetSources: vi.fn(),
  mockGetHistory: vi.fn(),
  mockGetQueue: vi.fn(),
  mockSubmitTask: vi.fn(),
  mockGetResult: vi.fn(),
  mockRenameTask: vi.fn(),
  mockDeleteTask: vi.fn(),
  mockCancelTask: vi.fn(),
  mockExtractRegion: vi.fn(),
  mockOnEvent: vi.fn(() => () => {}),
}))

vi.mock('../../../../../bridge', () => ({
  getBridge: () => ({
    get_synteny_sources: mockGetSources,
    get_synteny_history: mockGetHistory,
    get_synteny_queue_status: mockGetQueue,
    pause_synteny_queue: vi.fn().mockResolvedValue({ success: true, data: { is_paused: true } }),
    resume_synteny_queue: vi.fn().mockResolvedValue({ success: true, data: { is_paused: false } }),
    submit_synteny_task: mockSubmitTask,
    get_synteny_result: mockGetResult,
    rename_synteny_task: mockRenameTask,
    delete_synteny_task: mockDeleteTask,
    cancel_synteny_task: mockCancelTask,
    extract_synteny_region: mockExtractRegion,
    request_file_load: vi.fn().mockResolvedValue(null),
    get_ui_translations: vi.fn((cb: (s: string) => void) => cb('{}')),
    sync_event: { connect: vi.fn() },
  }),
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
}))

vi.mock('../../../../../bridge/electron-bridge', () => ({
  API_BASE: '',
  apiGet: vi.fn().mockResolvedValue({ success: true }),
  apiPost: vi.fn().mockResolvedValue({ success: true }),
  apiDelete: vi.fn().mockResolvedValue({ success: true }),
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
}))

import { useWorkflowBusStore } from '../../../../../stores/workflowBus'
import SearchableSampleSelect from '../../../../../components/common/SearchableSampleSelect.vue'
import SyntenyRibbonTool from '../../../../../modules/figure_studio/components/SyntenyRibbonTool.vue'
import { studioApi } from '../../../../../modules/figure_studio/api/studioApi'
import SyntenyModule from '../SyntenyModule.vue'
import SyntenyLinearCanvas from '../components/SyntenyLinearCanvas.vue'
import type { SyntenyFeature, SyntenyResult, SyntenySourcesResponse } from '../types'

const SAMPLE_SOURCES: SyntenySourcesResponse = {
  assemblies: [
    {
      task_id: 'asm_01',
      name: 'Aeromonas_A1',
      sample_id: 'S001',
      sample_type: 'BACTERIA',
      tech: 'ILLUMINA',
      engine: 'NGCS',
      total_length: 4800000,
      contigs: 18,
      n50: 420000,
      gc_percent: 61.2,
      is_circular: false,
      standardized: false,
      fasta_path: 'results/assembly/asm_01/assembly.fasta',
      created_at: 1733000000,
    },
    {
      task_id: 'asm_02',
      name: 'Aeromonas_A2',
      sample_id: 'S002',
      sample_type: 'BACTERIA',
      tech: 'ILLUMINA',
      engine: 'SPAdes',
      total_length: 4750000,
      contigs: 24,
      n50: 360000,
      gc_percent: 61.0,
      is_circular: false,
      standardized: false,
      fasta_path: 'results/assembly/asm_02/assembly.fasta',
      created_at: 1733001000,
    },
  ],
  annotations: [
    {
      task_id: 'anno_01',
      task_name: 'Phage_T5_Anno',
      sample_type: 'PHAGE',
      feature_count: 142,
      genome_length: 121000,
      created_at: '2026-12-20 10:00:00',
    },
  ],
  biobank_samples: [
    {
      sample_id: 'BIO_01',
      name: 'Ecoli_K12',
      species: 'Escherichia coli',
      sample_type: 'BACTERIA',
      linked_module: 'assembly',
      seq_length: 4600000,
    },
  ],
  capabilities: {
    blastn: 'blastn.exe',
    tblastx: 'tblastx.exe',
    blastp: 'blastp.exe',
    makeblastdb: 'makeblastdb.exe',
    pyrodigal: true,
    edlib: true,
  },
}

const SAMPLE_RESULT: SyntenyResult = {
  task_id: 'syn_demo_01',
  task_name: 'Aeromonas_A1 vs Aeromonas_A2',
  created_at: '2026-12-30 00:30:00',
  reference_genome_id: 'asm_01',
  align_mode: 'blastn',
  comparison_scope: 'adjacent',
  summary: {
    genome_count: 2,
    pair_count: 1,
    align_mode_used: 'blastn',
    engine_used: 'blast+ blastn',
    total_blocks: 3,
    collinear_blocks: 2,
    inversion_blocks: 1,
    translocation_blocks: 0,
    island_count: 1,
    mean_coverage_pct: 91.5,
    mean_identity: 96.4,
    reordered_contigs_count: 2,
    flipped_contigs_count: 1,
    duration_seconds: 2.35,
  },
  genomes: [
    {
      genome_id: 'asm_01',
      label: 'Aeromonas_A1',
      source_kind: 'assembly',
      source_id: 'asm_01',
      sample_id: 'S001',
      sample_type: 'BACTERIA',
      source_path: 'results/assembly/asm_01/assembly.fasta',
      total_length: 24000,
      contig_count: 1,
      n50: 24000,
      gc_percent: 61.2,
      has_annotation: false,
      orf_predicted: false,
      is_reference: true,
      contigs: [
        {
          contig_id: 'c1',
          original_index: 0,
          display_order: 0,
          length: 24000,
          gc_percent: 61.2,
          depth: 80,
          is_circular: false,
          offset_start: 0,
          offset_end: 24000,
          orientation: '+',
          flipped: false,
          unplaced: false,
          circular_shift_bp: 0,
        },
      ],
      features: [],
    },
    {
      genome_id: 'asm_02',
      label: 'Aeromonas_A2',
      source_kind: 'assembly',
      source_id: 'asm_02',
      sample_id: 'S002',
      sample_type: 'BACTERIA',
      source_path: 'results/assembly/asm_02/assembly.fasta',
      total_length: 26000,
      contig_count: 2,
      n50: 23000,
      gc_percent: 61.0,
      has_annotation: false,
      orf_predicted: false,
      is_reference: false,
      contigs: [
        {
          contig_id: 'q1',
          original_index: 1,
          display_order: 0,
          length: 23000,
          gc_percent: 61.0,
          depth: 75,
          is_circular: false,
          offset_start: 0,
          offset_end: 23000,
          orientation: '-',
          flipped: true,
          unplaced: false,
          circular_shift_bp: 0,
          ref_anchor_start: 1,
          ref_anchor_end: 23000,
        },
        {
          contig_id: 'q_plasmid',
          original_index: 0,
          display_order: 1,
          length: 3000,
          gc_percent: 54.0,
          depth: 120,
          is_circular: true,
          offset_start: 23000,
          offset_end: 26000,
          orientation: '+',
          flipped: false,
          unplaced: true,
          circular_shift_bp: 0,
        },
      ],
      features: [],
    },
  ],
  pair_metrics: [
    {
      genome_a: 'asm_01',
      genome_b: 'asm_02',
      is_adjacent: true,
      block_count: 3,
      collinear_count: 2,
      inversion_count: 1,
      translocation_count: 0,
      aligned_bp_a: 22000,
      aligned_bp_b: 22000,
      coverage_a_pct: 91.67,
      coverage_b_pct: 84.62,
      inversion_bp: 5500,
      inversion_pct: 21.15,
      mean_identity: 96.4,
      ani: 96.8,
      af: 88.2,
      taxonomy_call: '同种株系',
    },
  ],
  blocks: [
    {
      block_id: 'p1_b0001',
      query_genome_id: 'asm_02',
      target_genome_id: 'asm_01',
      query_contig: 'q1',
      target_contig: 'c1',
      q_start: 1,
      q_end: 7000,
      t_start: 1,
      t_end: 7000,
      strand: '+',
      event_type: 'collinear',
      identity: 98.1,
      length_bp: 7000,
      hit_count: 2,
      is_adjacent_pair: true,
    },
    {
      block_id: 'p1_b0002',
      query_genome_id: 'asm_02',
      target_genome_id: 'asm_01',
      query_contig: 'q1',
      target_contig: 'c1',
      q_start: 7100,
      q_end: 12600,
      t_start: 7100,
      t_end: 12600,
      strand: '-',
      event_type: 'inversion',
      identity: 95.2,
      length_bp: 5500,
      hit_count: 1,
      is_adjacent_pair: true,
    },
    {
      block_id: 'p1_b0003',
      query_genome_id: 'asm_02',
      target_genome_id: 'asm_01',
      query_contig: 'q1',
      target_contig: 'c1',
      q_start: 13000,
      q_end: 22500,
      t_start: 13000,
      t_end: 22500,
      strand: '+',
      event_type: 'collinear',
      identity: 96.0,
      length_bp: 9500,
      hit_count: 2,
      is_adjacent_pair: true,
    },
  ],
  hits: [],
  islands: [
    {
      island_id: 'p1_isl0001',
      genome_id: 'asm_02',
      partner_genome_id: 'asm_01',
      contig_id: 'q_plasmid',
      start: 23001,
      end: 26000,
      length_bp: 3000,
      island_kind: 'unique_insertion',
      gc_percent: 54.0,
      feature_count: 2,
      feature_products: ['plasmid replication protein', 'beta-lactamase'],
    },
  ],
  ani_matrix: {
    asm_01: { asm_01: 100, asm_02: 96.8 },
    asm_02: { asm_01: 96.8, asm_02: 100 },
  },
  af_matrix: {
    asm_01: { asm_01: 100, asm_02: 88.2 },
    asm_02: { asm_01: 88.2, asm_02: 100 },
  },
  suggested_order: ['asm_01', 'asm_02'],
  warnings: [],
  metadata: {},
}

describe('基因组共线性分析工作台 (SyntenyModule)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockGetSources.mockResolvedValue({ success: true, data: SAMPLE_SOURCES })
    mockGetHistory.mockResolvedValue({ success: true, data: [] })
    mockGetQueue.mockResolvedValue({
      success: true,
      data: {
        is_busy: false,
        is_paused: false,
        current_task_id: null,
        running_count: 0,
        queued_count: 0,
        waiting_count: 0,
        running_tasks: [],
        waiting_tasks: [],
      },
    })
    mockSubmitTask.mockResolvedValue({
      success: true,
      task_id: 'syn_new_01',
      status: 'queued',
      queue_position: 1,
      is_busy: false,
      is_paused: false,
    })
    mockGetResult.mockResolvedValue({ success: true, data: SAMPLE_RESULT })
    mockExtractRegion.mockResolvedValue({
      success: true,
      data: { fasta: '>Aeromonas_A2|q_plasmid:1-3000\nATGCATGCATGC\n' },
    })
  })

  it('1. 应支持勾选多份拼接任务、编排顺序并提交分析，且全部非提交按钮声明 type="button"', async () => {
    const wrapper = mount(SyntenyModule)
    await flushPromises()

    const asmCards = wrapper.findAll('[data-testid="synteny-source-item-assembly"]')
    expect(asmCards).toHaveLength(2)

    await asmCards[0]!.trigger('click')
    await asmCards[1]!.trigger('click')

    const selectedItems = wrapper.findAll('[data-testid="synteny-selected-genome"]')
    expect(selectedItems).toHaveLength(2)

    const submitBtn = wrapper.find('[data-testid="synteny-submit-btn"]')
    expect((submitBtn.element as HTMLButtonElement).disabled).toBe(false)

    // 校验所有按钮显式 type="button"
    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    await submitBtn.trigger('click')
    await flushPromises()
    expect(mockSubmitTask).toHaveBeenCalledTimes(1)
    const callArg = mockSubmitTask.mock.calls[0]?.[0]
    expect(callArg.genomes).toHaveLength(2)
    expect(callArg.genomes[0].source_kind).toBe('assembly')
    expect(callArg.genomes.map((g: { source_id: string }) => g.source_id).sort()).toEqual(['asm_01', 'asm_02'])
    expect(callArg.primary_only).toBe(true)
  })

  it('1b. 应支持取消勾选 1-对-1 主共线性过滤以保留全部重复匹配，并在结果页展示过滤统计与环状对齐数', async () => {
    const wrapper = mount(SyntenyModule)
    await flushPromises()

    const asmCards = wrapper.findAll('[data-testid="synteny-source-item-assembly"]')
    await asmCards[0]!.trigger('click')
    await asmCards[1]!.trigger('click')

    const primaryCheckbox = wrapper.find('[data-testid="synteny-primary-only-checkbox"]')
    expect(primaryCheckbox.exists()).toBe(true)
    expect((primaryCheckbox.element as HTMLInputElement).checked).toBe(true)

    await primaryCheckbox.setValue(false)
    await wrapper.find('[data-testid="synteny-submit-btn"]').trigger('click')
    await flushPromises()
    expect(mockSubmitTask).toHaveBeenCalledTimes(1)
    expect(mockSubmitTask.mock.calls[0]?.[0]?.primary_only).toBe(false)

    // 校验结果页头部显示重复过滤计数与环状对齐计数
    mockGetResult.mockResolvedValueOnce({
      success: true,
      data: {
        ...SAMPLE_RESULT,
        summary: {
          ...SAMPLE_RESULT.summary,
          primary_only: true,
          filtered_repeat_blocks_count: 128,
          circular_shifted_contigs_count: 1,
        },
      },
    })
    mockGetHistory.mockResolvedValueOnce({
      success: true,
      data: [
        {
          task_id: 'syn_demo_01',
          task_name: 'Aeromonas_A1 vs Aeromonas_A2',
          genome_count: 2,
          status: 'completed',
          progress: 100,
          created_at: '2026-12-30 00:30:00',
        },
      ],
    })
    const resWrapper = mount(SyntenyModule)
    await flushPromises()
    const headerText = resWrapper.text()
    expect(headerText).toContain('已过滤重复交叉 128 处')
    expect(headerText).toContain('环状对齐 1 条')
  })

  it('2. 应单次消费来自拼接工作台批量对比的 workflowBus 载荷并自动预选待比对基因组', async () => {
    const bus = useWorkflowBusStore()
    bus.dispatchTo(
      'synteny',
      {
        kind: 'fasta',
        label: '2 份拼接基因组',
        sourceModule: 'assembly',
        metadata: {
          genomes: [
            { source_kind: 'assembly', source_id: 'asm_01', label: 'Aeromonas_A1' },
            { source_kind: 'assembly', source_id: 'asm_02', label: 'Aeromonas_A2' },
          ],
        },
      },
      { navigate: false }
    )

    const wrapper = mount(SyntenyModule)
    await flushPromises()

    expect(bus.peek('synteny')).toBeNull()
    expect(wrapper.findAll('[data-testid="synteny-selected-genome"]')).toHaveLength(2)
  })

  it('3. 载入结果后应正确渲染线性共线性图、点阵图、区块/特异岛表，并支持发往绘图工坊与提取特异岛发往 BLAST', async () => {
    mockGetHistory.mockResolvedValue({
      success: true,
      data: [
        {
          task_id: 'syn_demo_01',
          task_name: 'Aeromonas_A1 vs Aeromonas_A2',
          genome_count: 2,
          status: 'completed',
          progress: 100,
          created_at: '2026-12-30 00:30:00',
          summary: SAMPLE_RESULT.summary,
        },
      ],
    })

    const bus = useWorkflowBusStore()
    const pushMock = vi.fn().mockResolvedValue(undefined)
    bus.registerRouter({ push: pushMock })

    const wrapper = mount(SyntenyModule)
    await flushPromises()

    // 自动加载最新已完成结果并展示 3 条共线性丝带
    expect(wrapper.findAll('[data-testid="synteny-ribbon-path"]')).toHaveLength(3)

    // 发送到科研绘图工坊出版出图
    await wrapper.find('[data-testid="synteny-send-studio-btn"]').trigger('click')
    expect(pushMock).toHaveBeenCalledWith('/studio/synteny')
    const studioPayload = bus.consume('studio_synteny')
    expect(studioPayload?.sourceTaskId).toBe('syn_demo_01')

    // 切换至点阵图视图
    await wrapper.find('[data-testid="synteny-tab-dotplot"]').trigger('click')
    expect(wrapper.find('[data-testid="synteny-dotplot-svg"]').exists()).toBe(true)

    // 切换至区块与特异岛表，点击特异岛一键发 BLAST
    await wrapper.find('[data-testid="synteny-tab-tables"]').trigger('click')
    await wrapper.find('[data-testid="synteny-subtab-islands"]').trigger('click')
    const blastBtn = wrapper.find('[data-testid="synteny-island-blast-btn"]')
    expect(blastBtn.exists()).toBe(true)
    await blastBtn.trigger('click')
    await flushPromises()

    expect(mockExtractRegion).toHaveBeenCalledTimes(1)
    expect(pushMock).toHaveBeenCalledWith('/sequence/blast')
    const blastPayload = bus.consume('blast')
    expect(blastPayload?.sequenceText).toContain('>Aeromonas_A2|q_plasmid:1-3000')
  })

  it('4. 公共组件 SearchableSampleSelect (inline 模式) 应展示引擎/类型/N50/GC 卡片并支持搜索、分类过滤与排序切换', async () => {
    const toggled: string[] = []
    const wrapper = mount(SearchableSampleSelect, {
      props: {
        displayMode: 'inline',
        multiple: true,
        showSort: true,
        categories: [
          { value: 'ALL', label: '全部' },
          { value: 'BACTERIA', label: '细菌' },
          { value: 'PHAGE', label: '噬菌体' },
        ],
        options: [
          {
            id: 'asm_old',
            name: 'HP75_5_asm',
            type: 'BACTERIA',
            timestamp: 1733000000,
            tags: [{ label: 'NGCS', tone: 'slate' }, { label: 'BACTERIA', tone: 'blue' }],
            stats: [{ label: 'Contigs', value: '31' }, { label: 'N50', value: '276.49 kb' }],
          },
          {
            id: 'asm_new',
            name: 'HP75_5_asm',
            type: 'PHAGE',
            timestamp: 1733009000,
            tags: [{ label: 'SPAdes', tone: 'purple' }, { label: 'PHAGE', tone: 'blue' }],
            stats: [{ label: 'Contigs', value: '36' }, { label: 'GC', value: '32.79%' }],
          },
        ],
        selectedIds: ['asm_old'],
        onToggle: (opt) => toggled.push(opt.id),
      },
    })

    // 默认最新优先：asm_new 在前，包含 SPAdes / GC 指标
    let cards = wrapper.findAll('[data-testid="sample-select-card"]')
    expect(cards).toHaveLength(2)
    expect(cards[0]!.text()).toContain('SPAdes')
    expect(cards[0]!.text()).toContain('32.79%')
    expect(cards[1]!.classes()).toContain('is-selected')

    // 切换时间排序：最早优先
    await wrapper.find('.sss-tool-btn').trigger('click')
    cards = wrapper.findAll('[data-testid="sample-select-card"]')
    expect(cards[0]!.text()).toContain('NGCS')

    // 按分类筛选仅看噬菌体
    const phageBtn = wrapper.findAll('.sss-cat-btn').find((b) => b.text() === '噬菌体')
    expect(phageBtn).toBeTruthy()
    await phageBtn!.trigger('click')
    expect(wrapper.findAll('[data-testid="sample-select-card"]')).toHaveLength(1)

    // 恢复全部并按关键词搜索引擎
    const allBtn = wrapper.findAll('.sss-cat-btn').find((b) => b.text() === '全部')
    await allBtn!.trigger('click')
    await wrapper.find('.search-input').setValue('SPAdes')
    cards = wrapper.findAll('[data-testid="sample-select-card"]')
    expect(cards).toHaveLength(1)
    await cards[0]!.trigger('click')
    expect(toggled).toEqual(['asm_new'])
  })

  it('5. 科研绘图工坊 SyntenyRibbonTool 应复用 SearchableSampleSelect 展示拼接历史记录卡片并区分同名任务', async () => {
    vi.spyOn(studioApi, 'getSources').mockResolvedValue({
      phylo_jobs: [],
      annotation_tasks: [],
      synteny_tasks: [],
      assembly_tasks: [
        {
          task_id: 'Assembly_1798559865819',
          name: 'HP75_5_asm',
          sample_type: 'BACTERIA',
          engine: 'NGCS',
          contigs: 31,
          total_length: 2844457,
          n50: 276490,
          gc_percent: 32.76,
          is_circular: false,
          standardized: false,
          created_at: 1733001000,
        },
        {
          task_id: 'Assembly_1798561570921',
          name: 'HP75_5_asm',
          sample_type: 'PHAGE',
          engine: 'SPAdes',
          contigs: 36,
          total_length: 2844457,
          n50: 288060,
          gc_percent: 32.79,
          is_circular: true,
          standardized: true,
          created_at: 1733002000,
        },
      ],
    })
    const renderSpy = vi.spyOn(studioApi, 'renderSynteny').mockResolvedValue({
      render_id: 'r_asm_01',
      tool: 'synteny',
      title: 'Comparative Genome Synteny',
      figures: [{ format: 'svg', filename: 'a.svg', url: '/a.svg', size_bytes: 120 }],
      metadata: { is_demo: false },
    })

    const wrapper = mount(SyntenyRibbonTool, {
      global: { stubs: { StudioPreviewStage: true } },
    })
    await flushPromises()

    // 自动切换到拼接来源并通过 SearchableSampleSelect 展示带引擎/N50/GC 的历史记录卡片
    const cards = wrapper.findAll('[data-testid="studio-assembly-task-card"]')
    expect(cards).toHaveLength(2)
    expect(cards[0]!.text()).toContain('SPAdes')
    expect(cards[0]!.text()).toContain('32.79%')
    expect(cards[1]!.text()).toContain('NGCS')

    // 轨道列表附带引擎/类型徽章以便区分同名任务
    const track0 = wrapper.find('[data-testid="synteny-track-item-0"]').text()
    expect(track0).toContain('HP75_5_asm')
    expect(track0).toContain('NGCS')

    // 主按钮应可用并携带 assembly_task_ids
    const submitBtn = wrapper.find('button.btn-primary')
    expect((submitBtn.element as HTMLButtonElement).disabled).toBe(false)
    await submitBtn.trigger('click')
    await flushPromises()
    expect(renderSpy).toHaveBeenCalledTimes(1)
    expect(renderSpy.mock.calls[0]?.[0]?.assembly_task_ids).toEqual([
      'Assembly_1798559865819',
      'Assembly_1798561570921',
    ])
  })

  it('6. 线性共线性图面对数千个细菌基因时应覆盖全基因组长度而非截断前 700 个，且缩放后半段应逐个渲染箭头', async () => {
    const totalLen = 2_400_000
    const denseFeatures: SyntenyFeature[] = Array.from({ length: 2400 }, (_, i) => ({
      locus_tag: `ORF_${String(i + 1).padStart(4, '0')}`,
      contig_id: 'c1',
      start: i * 1000 + 50,
      end: i * 1000 + 850,
      contig_start: i * 1000 + 50,
      contig_end: i * 1000 + 850,
      strand: i % 2 === 0 ? '+' : '-',
      feature_type: 'CDS',
      product: `protein_${i + 1}`,
      category: '',
      predicted: true,
    }))

    const largeResult: SyntenyResult = {
      ...SAMPLE_RESULT,
      genomes: [
        {
          ...SAMPLE_RESULT.genomes[0]!,
          total_length: totalLen,
          n50: totalLen,
          orf_predicted: true,
          contigs: [
            {
              ...SAMPLE_RESULT.genomes[0]!.contigs[0]!,
              length: totalLen,
              offset_end: totalLen,
            },
          ],
          features: denseFeatures,
        },
        {
          ...SAMPLE_RESULT.genomes[1]!,
          total_length: totalLen,
          n50: totalLen,
          contigs: [
            {
              ...SAMPLE_RESULT.genomes[1]!.contigs[0]!,
              length: totalLen,
              offset_end: totalLen,
            },
          ],
          features: [],
        },
      ],
    }

    const wrapper = mount(SyntenyLinearCanvas, {
      props: { result: largeResult },
    })

    // 1x 全览时应以高密度聚合区段覆盖全长（末尾 2,399,050 bp 区域同样被渲染，不再止步于前 700 个基因）
    const geneItems = wrapper.findAll('[data-testid="synteny-gene-item"]')
    expect(geneItems.length).toBeGreaterThan(100)
    expect(geneItems.length).toBeLessThanOrEqual(900)
    const allTitles = geneItems.map((el) => el.find('title').text()).join('\n')
    expect(allTitles).toContain('ORF_0001')
    expect(allTitles).toContain('ORF_2400')

    // 连续放大至局部窗口（可见基因 <= 900）后应无缝切回逐个基因箭头渲染
    const zoomInBtn = wrapper.findAll('.zoom-group .tb-btn').find((b) => b.text() === '放大')
    expect(zoomInBtn).toBeTruthy()
    for (let k = 0; k < 5; k++) {
      await zoomInBtn!.trigger('click')
    }
    const zoomedArrows = wrapper.findAll('[data-testid="synteny-gene-item"][data-render-mode="arrow"]')
    expect(zoomedArrows.length).toBeGreaterThan(50)
  })

  it('复用历史任务应完整恢复 align_mode / comparison_scope / reference_index / min_identity 并在结果页显式展示', async () => {
    const historyItem = {
      task_id: 'syn_hist_all',
      task_name: '五株全两两比较',
      genome_count: 2,
      status: 'completed' as const,
      progress: 100,
      created_at: '2026-12-31 09:42:00',
      params: {
        genomes: [
          { source_kind: 'assembly' as const, source_id: 'asm_1', label: 'A1' },
          { source_kind: 'assembly' as const, source_id: 'asm_2', label: 'A2' },
        ],
        reference_index: 1,
        align_mode: 'tblastx' as const,
        comparison_scope: 'all_vs_all' as const,
        primary_only: false,
        min_identity: 42,
      },
      summary: { total_blocks: 5, inversion_blocks: 2 },
    }
    mockGetHistory.mockResolvedValue({ success: true, data: [historyItem] })
    const allVsAllResult = {
      ...SAMPLE_RESULT,
      task_id: 'syn_hist_all',
      align_mode: 'blastn',
      comparison_scope: 'all_vs_all',
      summary: {
        ...SAMPLE_RESULT.summary,
        genome_count: 3,
        align_mode_used: 'blastn',
        pair_count: 10,
      },
      genomes: [
        ...SAMPLE_RESULT.genomes,
        {
          ...SAMPLE_RESULT.genomes[0]!,
          genome_id: 'asm_03',
          label: 'Aeromonas_A3',
          source_id: 'asm_03',
          is_reference: false,
        },
      ],
      pair_metrics: [
        ...SAMPLE_RESULT.pair_metrics,
        {
          ...SAMPLE_RESULT.pair_metrics[0]!,
          genome_a: 'asm_01',
          genome_b: 'asm_03',
          is_adjacent: false,
          block_count: 0,
        },
      ],
    }
    mockGetResult.mockReset()
    mockGetResult.mockResolvedValue({
      success: true,
      data: allVsAllResult,
    })

    const wrapper = mount(SyntenyModule)
    await flushPromises()
    // 显式点击左侧历史卡，确保切换至目标 all_vs_all 结果
    const histCard = wrapper.findAll('.wb-hcard').find((c) => c.text().includes('五株全两两比较'))
    expect(histCard).toBeDefined()
    await histCard!.trigger('click')
    await flushPromises()

    // 结果页应明确展示实际比对模式与比对范围（含总对数与非相邻提示）
    expect(wrapper.text()).toContain('核酸全基因组')
    expect(wrapper.text()).toContain('全两两比对')
    expect(wrapper.text()).toContain('10 对')
    expect(wrapper.text()).toContain('点阵图')

    // 点阵图面对“已执行直接比对但 0 区块”的基因组对，不应误导提示“请新建全两两比对”
    await wrapper.find('[data-testid="synteny-tab-dotplot"]').trigger('click')
    await flushPromises()
    const selects = wrapper.findAll('.dot-select')
    expect(selects.length).toBe(2)
    await selects[0]!.setValue('asm_01')
    await selects[1]!.setValue('asm_03')
    await flushPromises()
    const notice = wrapper.find('[data-testid="dotplot-empty-notice"]')
    expect(notice.exists()).toBe(true)
    expect(notice.text()).toContain('已完成')
    expect(notice.text()).not.toContain('在新建任务时选择「全两两比对」')

    // 点阵图面对“未执行直接比对”的基因组对，应给出 warning 提示
    await selects[0]!.setValue('asm_02')
    await selects[1]!.setValue('asm_03')
    await flushPromises()
    const uncomparedNotice = wrapper.find('[data-testid="dotplot-empty-notice"]')
    expect(uncomparedNotice.exists()).toBe(true)
    expect(uncomparedNotice.text()).toContain('未执行直接比对')

    // 点击历史卡片“复用”后重新提交，应保留 tblastx / all_vs_all / ref=1 / primary_only=false / min_identity=42
    const reuseBtn = wrapper.findAll('button').find((b) => b.text() === '复用')
    expect(reuseBtn).toBeDefined()
    await reuseBtn!.trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="synteny-submit-btn"]').trigger('click')
    await flushPromises()
    expect(mockSubmitTask).toHaveBeenCalled()
    const payload = mockSubmitTask.mock.calls.at(-1)?.[0]
    expect(payload.align_mode).toBe('tblastx')
    expect(payload.comparison_scope).toBe('all_vs_all')
    expect(payload.reference_index).toBe(1)
    expect(payload.primary_only).toBe(false)
    expect(payload.min_identity).toBe(42)
  })
})
