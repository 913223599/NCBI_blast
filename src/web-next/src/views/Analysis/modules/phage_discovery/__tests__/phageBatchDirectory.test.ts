import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import PhageDiscoverySetup from '../components/PhageDiscoverySetup.vue'
import type { PhageCapabilities } from '../types'

const mockBridge = {
  get_assembly_history: vi.fn(),
  request_directory_select: vi.fn(),
  request_file_load: vi.fn(),
  scan_phage_discovery_directory: vi.fn(),
  run_phage_discovery_batch: vi.fn(),
}

vi.mock('../../../../../bridge/electron-bridge', () => ({
  getBridge: () => mockBridge,
}))

vi.mock('../../../../../bridge', () => ({
  getBridge: () => mockBridge,
}))

function createMockCapabilities(): PhageCapabilities {
  return {
    has_model: true,
    models: [
      {
        model_id: 'unified',
        label: 'Unified 分化按需模型 (Stage 1.2 DNA底座 + UnifiedJudge)',
        version: 'Unified V4.3',
        priority: 1,
        path: 'models/full_v4/stage1_2',
        weights_file: 'models/full_v4/stage1_2/stage1_2.pt',
        params: 5463500,
        feature_profile: 'stage1',
        func_dim: 9,
        has_context_refiner: true,
        has_subbin_refiner: true,
        has_unified_judge: true,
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
      cpu_cores: 16,
      safe_workers: 14,
      cuda_available: true,
      gpu_name: 'RTX 4070',
      gpu_vram_gb: 8,
      default_device: 'cuda',
    },
    protein_gate: { ready: false, blastp_bin: '', blast_db: '' },
  }
}

describe('PhageDiscoverySetup 目录（含子目录）批量导入', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockBridge.get_assembly_history.mockResolvedValue([])
    mockBridge.request_directory_select.mockResolvedValue('E:\\测序数据\\气单胞噬菌体')
    mockBridge.scan_phage_discovery_directory.mockResolvedValue({
      directory_path: 'E:\\测序数据\\气单胞噬菌体',
      recursive: true,
      total_files: 3,
      truncated: false,
      files: [
        {
          path: 'E:\\测序数据\\气单胞噬菌体\\BC01\\BC01-contigs4.fasta',
          relative_path: 'BC01/BC01-contigs4.fasta',
          name: 'BC01-contigs4.fasta',
          parent_dir: 'BC01',
          size_bytes: 69163,
          format: 'fasta',
          suggested_task_name: 'BC01-contigs4_PhageScan',
        },
        {
          path: 'E:\\测序数据\\气单胞噬菌体\\BC02\\BC02_contigs6.fasta',
          relative_path: 'BC02/BC02_contigs6.fasta',
          name: 'BC02_contigs6.fasta',
          parent_dir: 'BC02',
          size_bytes: 69120,
          format: 'fasta',
          suggested_task_name: 'BC02_contigs6_PhageScan',
        },
        {
          path: 'E:\\测序数据\\气单胞噬菌体\\BC02\\sub\\BC02_contigs7.gbk',
          relative_path: 'BC02/sub/BC02_contigs7.gbk',
          name: 'BC02_contigs7.gbk',
          parent_dir: 'BC02/sub',
          size_bytes: 59303,
          format: 'genbank',
          suggested_task_name: 'BC02_contigs7_PhageScan',
        },
      ],
    })
  })

  it('可切换至批量导入目录模式、递归扫描子目录并勾选提交选中文件', async () => {
    const wrapper = mount(PhageDiscoverySetup, {
      props: {
        capabilities: createMockCapabilities(),
        isCapabilitiesLoading: false,
        isInspecting: false,
        isSubmitting: false,
        isQueueBusy: false,
        inspectedContigs: [],
        inspectTotalBp: 0,
      },
    })

    // 切换到「导入目录 (含子目录)」标签
    const dirTab = wrapper.find('[data-testid="bio-input-tab-directory"]')
    expect(dirTab.exists()).toBe(true)
    await dirTab.trigger('click')

    // 点击「浏览目录」触发扫描
    const browseBtn = wrapper.find('[data-testid="phage-dir-browse-btn"]')
    expect(browseBtn.exists()).toBe(true)
    await browseBtn.trigger('click')
    await flushPromises()

    expect(mockBridge.request_directory_select).toHaveBeenCalledTimes(1)
    expect(mockBridge.scan_phage_discovery_directory).toHaveBeenCalledWith({
      directory_path: 'E:\\测序数据\\气单胞噬菌体',
      recursive: true,
    })

    // 3 个文件（含子目录）均应展示且默认全选
    expect(wrapper.text()).toContain('BC01/BC01-contigs4.fasta')
    expect(wrapper.text()).toContain('BC02/sub/BC02_contigs7.gbk')
    expect(wrapper.find('button.submit-btn').text()).toContain('批量加入扫描队列 (3 个文件)')

    // 取消勾选第 2 个文件
    const checkboxes = wrapper.findAll('[data-testid="phage-dir-file-checkbox"]')
    expect(checkboxes).toHaveLength(3)
    await checkboxes[1].setValue(false)
    expect(wrapper.find('button.submit-btn').text()).toContain('批量加入扫描队列 (2 个文件)')

    // 点击批量提交，应触发 submit-batch 事件并只包含选中的 2 个文件
    await wrapper.find('button.submit-btn').trigger('click')
    const emitted = wrapper.emitted('submit-batch')
    expect(emitted).toBeTruthy()
    const payload = emitted?.[0]?.[0] as { files: Array<{ fasta_path: string; task_name: string }> }
    expect(payload.files).toHaveLength(2)
    expect(payload.files[0].fasta_path).toContain('BC01-contigs4.fasta')
    expect(payload.files[1].fasta_path).toContain('BC02_contigs7.gbk')
  })
})
