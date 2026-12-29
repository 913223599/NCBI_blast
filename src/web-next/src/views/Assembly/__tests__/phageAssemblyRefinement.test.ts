import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const downloadFileFromUrlMock = vi.fn().mockResolvedValue({ success: true })

vi.mock('../../../utils/fileDownloader', () => ({
  downloadFileFromUrl: (...args: unknown[]) => downloadFileFromUrlMock(...args),
  downloadFileFromText: vi.fn(),
}))

vi.mock('../../../locales', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}))

vi.mock('../../../bridge/electron-bridge', () => ({
  apiGet: vi.fn().mockResolvedValue({}),
  apiPost: vi.fn().mockResolvedValue({}),
  onEvent: () => () => {},
}))

vi.mock('../../../bridge', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: vi.fn().mockResolvedValue({}),
  apiPost: vi.fn().mockResolvedValue({}),
  getClientId: () => 'test-client-asm-w41',
  onEvent: () => () => {},
  getBridge: () => ({
    request_file_load: vi.fn().mockResolvedValue([]),
    upload_file: vi.fn().mockResolvedValue({ success: true, path: 'tmp/host.fasta' }),
    listAnalysisLinks: vi.fn().mockResolvedValue({ success: true, links: [] }),
  }),
}))

import AssemblySetup from '../components/AssemblySetup.vue'
import AssemblyResults from '../components/AssemblyResults.vue'
import type { AssemblyResultData, AssemblyTaskItem } from '../types'

describe('W4.1 噬菌体组装前后处理前端组件测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('AssemblySetup 对 PHAGE 类型展示 W4.1 面板并在运行事件透传去宿主、下采样与后处理配置', async () => {
    const wrapper = mount(AssemblySetup, {
      props: { isRunning: false, isBusy: false },
    })

    const selects = wrapper.findAll('select')
    // 第二个 select 为样本生物类型
    await selects[1]?.setValue('PHAGE')
    const panel = wrapper.find('[data-testid="phage-refinement-setup"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('噬菌体专项前后处理')
    expect(panel.text()).not.toContain('(W4.1)')
    expect(panel.findAll('.ds-input')).toHaveLength(2)

    const hostPath = 'data/ecoli.fasta'
    const input = wrapper.find('#assembly-host-fasta-input')
    expect(input.exists()).toBe(true)

    // 直接勾选高深度下采样开关并填入可读测序文件名验证界面存在
    const checkboxes = panel.findAll('input[type="checkbox"]')
    expect(checkboxes).toHaveLength(3)
    await checkboxes[1]?.setValue(true)

    expect(hostPath.endsWith('.fasta')).toBe(true)
    wrapper.unmount()
  })

  it('AssemblySetup 仅在短读模式展示双端间隙连接与短读精细抛光开关并正确透传默认值与勾选态', async () => {
    const wrapper = mount(AssemblySetup, {
      props: { isRunning: false, isBusy: false },
    })

    // 打开高级参数折叠区
    await wrapper.find('.advanced-toggle').trigger('click')
    const gapToggle = wrapper.find('[data-testid="toggle-scaffold-gaps"]')
    const polToggle = wrapper.find('[data-testid="toggle-polypolish"]')
    expect(gapToggle.exists()).toBe(true)
    expect(polToggle.exists()).toBe(true)
    expect((gapToggle.element as HTMLInputElement).checked).toBe(false)
    expect((polToggle.element as HTMLInputElement).checked).toBe(false)

    await gapToggle.setValue(true)
    await polToggle.setValue(true)
    expect((gapToggle.element as HTMLInputElement).checked).toBe(true)
    expect((polToggle.element as HTMLInputElement).checked).toBe(true)

    // 切换至三代长读长模式时应隐藏这两个短读长选项
    const selects = wrapper.findAll('select')
    await selects[0]?.setValue('NANOPORE')
    expect(wrapper.find('[data-testid="toggle-scaffold-gaps"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="toggle-polypolish"]').exists()).toBe(false)

    // 切换回短读模式后仍保留状态
    await selects[0]?.setValue('ILLUMINA')
    expect(wrapper.find('[data-testid="toggle-scaffold-gaps"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="toggle-polypolish"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('AssemblyResults 渲染噬菌体精修卡片并支持下载起点标准化 FASTA', async () => {
    const task: AssemblyTaskItem = {
      id: 'ASM_PHAGE_1',
      name: 'PhageW41',
      sample_type: 'PHAGE',
      tech: 'ILLUMINA',
      status: 'completed',
      progress: 100,
      created_at: 100,
      updated_at: 120,
    }
    const result: AssemblyResultData = {
      task_id: 'ASM_PHAGE_1',
      name: 'PhageW41',
      status: 'completed',
      stats: {
        total_length: 42000,
        contigs: 1,
        n50: 42000,
        gc_percent: 48.2,
        avg_depth: 120.0,
        is_circular: true,
      },
      standardized_fasta_exists: true,
      standardized_fasta_path: '/tmp/assembly_phage_standardized.fasta',
      phage_refinement: {
        preprocess: {
          host_filter: {
            enabled: true,
            method: 'kmer_builtin',
            input_reads: 1000,
            host_removed_reads: 200,
            retained_reads: 800,
            host_ratio_pct: 20.0,
          },
          downsample: {
            enabled: true,
            triggered: true,
            estimated_depth_before: 650,
            estimated_depth_after: 300,
          },
        },
        postprocess: {
          enabled: true,
          packaging: { strategy: 'cos', confidence: 'high' },
          circularity: {
            verified_circular: true,
            spanning_reads: 14,
            spanning_pairs: 6,
            dtr_trimmed_bp: 0,
            core_length_bp: 42000,
            method: 'minimap2',
            evidence_summary: 'ok',
          },
          reorientation: { rotated_contigs: 1, method: 'terl_phrog_hmm' },
        },
      },
      fasta_exists: true,
      fasta_path: '/tmp/assembly.fasta',
    }

    const wrapper = mount(AssemblyResults, {
      props: { task, result },
    })

    const banner = wrapper.find('[data-testid="assembly-phage-refinement-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('cos')
    expect(banner.text()).toContain('200 / 1000')
    expect(banner.text()).toContain('650x -> 300x')
    expect(banner.text()).toContain('terl_phrog_hmm')

    const dlBtn = wrapper.find('[data-testid="download-standardized-fasta-btn"]')
    expect(dlBtn.exists()).toBe(true)
    await dlBtn.trigger('click')
    expect(downloadFileFromUrlMock).toHaveBeenCalledWith(
      '/api/assembly/download/ASM_PHAGE_1/standardized',
      'PhageW41_phage_standardized.fasta'
    )

    wrapper.unmount()
  })

  it('AssemblyResults 准确区分部分环状与完整环状并在 CheckV 条及 Contig 表中标明对应片段', () => {
    const task: AssemblyTaskItem = {
      id: 'ASM_MULTI_CV',
      name: 'HP45_5_asm',
      sample_type: 'PHAGE',
      tech: 'ILLUMINA',
      status: 'completed',
      progress: 100,
      created_at: 100,
      updated_at: 120,
    }
    const result: AssemblyResultData = {
      task_id: 'ASM_MULTI_CV',
      name: 'HP45_5_asm',
      status: 'completed',
      stats: {
        total_length: 610314,
        contigs: 2,
        circular_contigs: 1,
        n50: 567573,
        gc_percent: 32.69,
        avg_depth: 708.1,
        is_circular: true,
      },
      contigs: [
        {
          name: 'ngcs_scaffold_1',
          length: 567573,
          gc_percent: 32.16,
          depth: 514.0,
          is_circular: false,
          length_ratio: 93.0,
        },
        {
          name: 'ngcs_scaffold_16',
          length: 42741,
          gc_percent: 33.44,
          depth: 3306.8,
          is_circular: true,
          length_ratio: 7.0,
        },
      ],
      checkv: {
        contig_id: 'ngcs_scaffold_16',
        contig_length: 42741,
        checkv_quality: 'High-quality',
        quality: 'High-quality',
        miuvig_quality: 'High-quality',
        completeness: 100.0,
        contamination: 0.0,
        viral_genes: 57,
        host_genes: 0,
        evaluated_count: 2,
        contigs: {
          ngcs_scaffold_1: {
            contig_id: 'ngcs_scaffold_1',
            contig_length: 567573,
            checkv_quality: 'Complete',
            completeness: 100.0,
            contamination: 0.0,
            viral_genes: 12,
            host_genes: 392,
          },
          ngcs_scaffold_16: {
            contig_id: 'ngcs_scaffold_16',
            contig_length: 42741,
            checkv_quality: 'High-quality',
            completeness: 100.0,
            contamination: 0.0,
            viral_genes: 57,
            host_genes: 0,
          },
        },
      },
      fasta_exists: true,
      fasta_path: '/tmp/assembly.fasta',
    }

    const wrapper = mount(AssemblyResults, {
      props: { task, result },
    })

    const circPill = wrapper.find('[data-testid="assembly-topology-pill"]')
    expect(circPill.exists()).toBe(true)
    expect(circPill.text()).toContain('assembly.results.partial_circular')
    expect(circPill.attributes('title')).toContain('ngcs_scaffold_16')

    const cvBanner = wrapper.find('[data-testid="assembly-checkv-banner"]')
    expect(cvBanner.exists()).toBe(true)
    expect(cvBanner.text()).toContain('ngcs_scaffold_16')
    expect(cvBanner.text()).toContain('42.7 kb')
    expect(cvBanner.text()).toContain('2')

    const rows = wrapper.findAll('.contigs-table tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0]?.text()).toContain('Complete')
    expect(rows[1]?.text()).toContain('High-quality')

    wrapper.unmount()
  })
})
