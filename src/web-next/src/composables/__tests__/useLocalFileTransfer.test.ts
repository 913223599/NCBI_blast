import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useLocalFileTransfer } from '../useLocalFileTransfer'

const mockBridge = {
  get_path_for_file: vi.fn(),
  request_file_load: vi.fn(),
  upload_file: vi.fn(),
  upload_files_batch: vi.fn(),
}

vi.mock('../../bridge', () => ({
  getBridge: () => mockBridge,
}))

describe('useLocalFileTransfer 通用文件解析与上传', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    delete (window as Window & { electronAPI?: unknown }).electronAPI
  })

  it('Electron 环境下优先直接返回原生本地路径，不触发 HTTP 上传', async () => {
    mockBridge.get_path_for_file.mockReturnValue('E:\\genomes\\sample1.fasta')
    const transfer = useLocalFileTransfer()
    const file = new File(['>s1\nATGC'], 'sample1.fasta')

    const res = await transfer.resolveSingleFilePath(file)
    expect(res.path).toBe('E:\\genomes\\sample1.fasta')
    expect(res.error).toBeUndefined()
    expect(mockBridge.upload_file).not.toHaveBeenCalled()
  })

  it('浏览器环境下自动通过 upload_file 解析后端路径并兼容 path / file_path', async () => {
    mockBridge.get_path_for_file.mockReturnValue('')
    mockBridge.upload_file.mockResolvedValue({ success: true, file_path: 'uploads/browser_a.fasta' })
    const transfer = useLocalFileTransfer()
    const file = new File(['>s1\nATGC'], 'browser_a.fasta')

    const res = await transfer.resolveSingleFilePath(file)
    expect(res.path).toBe('uploads/browser_a.fasta')
    expect(mockBridge.upload_file).toHaveBeenCalledWith(file)
  })

  it('批量解析混合原生路径与浏览器文件时仅对缺失原生路径的文件发起批量上传', async () => {
    const f1 = new File(['>a\nATGC'], 'native.fasta')
    const f2 = new File(['>b\nATGC'], 'web1.fasta')
    const f3 = new File(['>c\nATGC'], 'web2.fasta')

    mockBridge.get_path_for_file.mockImplementation((f: File) =>
      f.name === 'native.fasta' ? 'D:\\data\\native.fasta' : ''
    )
    mockBridge.upload_files_batch.mockResolvedValue([
      { success: true, path: 'uploads/web1.fasta' },
      { success: false, error: '文件过大' },
    ])

    const transfer = useLocalFileTransfer()
    const results = await transfer.resolveBatchFilePaths([f1, f2, f3], { useBatchEndpoint: true })

    expect(mockBridge.upload_files_batch).toHaveBeenCalledWith([f2, f3])
    expect(results).toHaveLength(3)
    expect(results[0]?.path).toBe('D:\\data\\native.fasta')
    expect(results[1]?.path).toBe('uploads/web1.fasta')
    expect(results[2]?.path).toBe('')
    expect(results[2]?.error).toBe('文件过大')
  })
})
