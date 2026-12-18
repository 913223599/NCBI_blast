import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import UnifiedBioInput from '../UnifiedBioInput.vue'
import BatchDirectoryPicker, { type BatchDirectoryFileItem } from '../BatchDirectoryPicker.vue'
import SearchableSampleSelect, { type SampleOption } from '../../common/SearchableSampleSelect.vue'
import ContigSelector, { type BioContigMetaItem } from '../ContigSelector.vue'

const mockBridge = {
  request_file_load: vi.fn(),
  get_path_for_file: vi.fn(),
  upload_file: vi.fn(),
}

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
}))

describe('UnifiedBioInput & SearchableSampleSelect & ContigSelector', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    delete (window as Window & { electronAPI?: unknown }).electronAPI
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('支持切换上传/粘贴/历史模式，并在粘贴输入时触发 450ms 防抖预检', async () => {
    vi.useFakeTimers()
    const wrapper = mount(UnifiedBioInput, {
      props: {
        mode: 'upload',
        fastaPath: '',
        fastaContent: '',
        pasteDebounceMs: 450,
        pasteMinLength: 10,
      },
    })

    const pasteTab = wrapper.findAll('button.wb-tab-btn').find((b) => b.text().includes('粘贴'))
    expect(pasteTab).toBeDefined()
    await pasteTab!.trigger('click')
    expect(wrapper.emitted('update:mode')?.[0]).toEqual(['paste'])

    // 模拟受控模式切至 paste 后输入 FASTA
    await wrapper.setProps({ mode: 'paste' })
    const textarea = wrapper.find('textarea')
    expect(textarea.exists()).toBe(true)

    await textarea.setValue('>Contig_1\nATGCATGCATGCATGCATGC')
    expect(wrapper.emitted('inspect')).toBeUndefined()

    await vi.advanceTimersByTimeAsync(460)
    expect(wrapper.emitted('inspect')?.[0]).toEqual([
      { fasta_content: '>Contig_1\nATGCATGCATGCATGCATGC' },
    ])
  })

  it('在浏览器环境下拖拽上传文件时通过 bridge.upload_file 解析路径并触发 inspect', async () => {
    mockBridge.get_path_for_file.mockReturnValue('')
    mockBridge.upload_file.mockResolvedValue({ success: true, path: 'uploads/test_phage.fasta' })

    const wrapper = mount(UnifiedBioInput, {
      props: {
        mode: 'upload',
        fastaPath: '',
        fastaContent: '',
      },
    })

    const file = new File(['>seq1\nATGCATGC'], 'test_phage.fasta', { type: 'text/plain' })
    const dropZone = wrapper.find('.wb-drop-zone')
    await dropZone.trigger('drop', {
      dataTransfer: { files: [file] },
    })
    await flushPromises()

    expect(mockBridge.upload_file).toHaveBeenCalledWith(file)
    expect(wrapper.emitted('update:fastaPath')?.[0]).toEqual(['uploads/test_phage.fasta'])
    expect(wrapper.emitted('file-resolved')?.[0]).toEqual([
      { path: 'uploads/test_phage.fasta', fileName: 'test_phage.fasta', stem: 'test_phage' },
    ])
    expect(wrapper.emitted('inspect')?.[0]).toEqual([
      { fasta_path: 'uploads/test_phage.fasta' },
    ])
  })

  it('在历史模式下通过 SearchableSampleSelect 搜索过滤并选中组装历史任务', async () => {
    const historyOptions: SampleOption[] = [
      { id: 'asm_01', name: 'E_coli_Strain_A', type: 'BACTERIA', createdAt: '2026-11-28 10:00' },
      { id: 'asm_02', name: 'Phage_T4_Sample', type: 'PHAGE', createdAt: '2026-11-29 12:00' },
    ]

    const wrapper = mount(UnifiedBioInput, {
      props: {
        mode: 'assembly',
        fastaPath: '',
        fastaContent: '',
        historyOptions,
        selectedTaskId: '',
      },
    })

    const selectComp = wrapper.findComponent(SearchableSampleSelect)
    expect(selectComp.exists()).toBe(true)

    await selectComp.find('.select-trigger').trigger('click')
    const searchInput = selectComp.find('input.search-input')
    await searchInput.setValue('Phage_T4')

    const items = selectComp.findAll('.option-item')
    expect(items).toHaveLength(1)
    await items[0]!.trigger('click')

    expect(wrapper.emitted('update:selectedTaskId')?.[0]).toEqual(['asm_02'])
    expect(wrapper.emitted('history-selected')?.[0]?.[0]).toBe('asm_02')
  })

  it('当检测到多条 Contig 时内嵌 ContigSelector 并同步筛选结果', async () => {
    const contigs: BioContigMetaItem[] = [
      { id: 'c1', description: 'chr1', length_bp: 50000, gc_content: 49.2, selected: true },
      { id: 'c2', description: 'plasmid', length_bp: 1200, gc_content: 42.1, selected: true },
    ]

    const wrapper = mount(UnifiedBioInput, {
      props: {
        mode: 'upload',
        fastaPath: 'uploads/multi.fasta',
        fastaContent: '',
        inspectedContigs: contigs,
        inspectTotalLength: 51200,
        inspectGc: 49.0,
      },
    })

    const selector = wrapper.findComponent(ContigSelector)
    expect(selector.exists()).toBe(true)

    const emittedSelection = wrapper.emitted('update:selectedContigs')
    expect(emittedSelection?.[0]).toEqual([['c1', 'c2']])

    // 取消勾选第 2 条
    const checkboxes = selector.findAll('tbody input[type="checkbox"]')
    expect(checkboxes).toHaveLength(2)
    await checkboxes[1]!.trigger('change')

    const latest = wrapper.emitted('update:selectedContigs')
    expect(latest?.[latest.length - 1]).toEqual([['c1']])
  })

  it('BatchDirectoryPicker 支持关键词筛选、子目录统计与文件勾选', async () => {
    const files: BatchDirectoryFileItem[] = [
      {
        path: 'E:\\data\\BC01\\a.fasta',
        relative_path: 'BC01/a.fasta',
        name: 'a.fasta',
        parent_dir: 'BC01',
        size_bytes: 2048,
        format: 'fasta',
      },
      {
        path: 'E:\\data\\BC02\\b.gbk',
        relative_path: 'BC02/b.gbk',
        name: 'b.gbk',
        parent_dir: 'BC02',
        size_bytes: 4096,
        format: 'genbank',
      },
    ]

    const wrapper = mount(BatchDirectoryPicker, {
      props: {
        directoryPath: 'E:\\data',
        recursive: true,
        isScanning: false,
        truncated: false,
        scanError: '',
        files,
        selectedPaths: ['E:\\data\\BC01\\a.fasta', 'E:\\data\\BC02\\b.gbk'],
      },
    })

    expect(wrapper.text()).toContain('BC01/a.fasta')
    expect(wrapper.text()).toContain('BC02/b.gbk')
    expect(wrapper.text()).toContain('分布于 2 个子目录')

    const checkboxes = wrapper.findAll('[data-testid="phage-dir-file-checkbox"]')
    expect(checkboxes).toHaveLength(2)
    await checkboxes[0]!.setValue(false)
    expect(wrapper.emitted('update:selectedPaths')?.[0]).toEqual([['E:\\data\\BC02\\b.gbk']])
  })
})
