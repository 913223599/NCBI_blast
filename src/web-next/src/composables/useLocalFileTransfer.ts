/**
 * useLocalFileTransfer - 跨 Electron / 浏览器统一文件与路径解析 Composable
 * 消除 UniversalUpload / UnifiedBioInput / StructureSetup 等多处重复的原生路径提取与 HTTP 上传逻辑。
 */
import { getBridge } from '../bridge'

export interface UploadResponseLike {
  success?: boolean
  path?: string
  file_path?: string
  paths?: string[]
  error?: string
}

export interface FileTransferBridge {
  get_path_for_file?: (file: File) => string
  request_file_load?: (type: string | string[], multiple?: boolean) => Promise<string[] | null>
  upload_file?: (file: File) => Promise<UploadResponseLike>
  upload_files_batch?: (files: File[]) => Promise<UploadResponseLike[]>
}

export interface SingleFileResolveResult {
  path: string
  paths?: string[]
  error?: string
}

export interface BatchFileResolveEntry {
  file: File
  path: string
  paths?: string[]
  error?: string
}

function extractUploadedPaths(res: UploadResponseLike | null | undefined): {
  primary: string
  all: string[]
} {
  if (!res || res.success === false) {
    return { primary: '', all: [] }
  }
  const primary =
    (typeof res.path === 'string' && res.path.trim()) ||
    (typeof res.file_path === 'string' && res.file_path.trim()) ||
    ''
  const list: string[] = []
  if (primary) list.push(primary)
  if (Array.isArray(res.paths)) {
    for (const p of res.paths) {
      if (typeof p === 'string' && p.trim() && !list.includes(p.trim())) {
        list.push(p.trim())
      }
    }
  }
  return { primary: primary || list[0] || '', all: list }
}

export function useLocalFileTransfer(bridgeOverride?: FileTransferBridge) {
  function resolveBridge(): FileTransferBridge {
    return bridgeOverride ?? (getBridge() as unknown as FileTransferBridge)
  }

  function resolveNativeFilePath(file: File): string {
    const b = resolveBridge()
    const fromBridge = b.get_path_for_file?.(file) || ''
    if (fromBridge) return fromBridge
    const electronLegacy = (file as File & { path?: string }).path || ''
    return typeof electronLegacy === 'string' ? electronLegacy : ''
  }

  async function openNativeFileDialog(
    fileType: string | string[],
    multiple: boolean = false
  ): Promise<string[] | null> {
    if (typeof window === 'undefined' || !window.electronAPI) {
      return null
    }
    const b = resolveBridge()
    if (!b.request_file_load) return null
    return await b.request_file_load(fileType, multiple)
  }

  async function resolveSingleFilePath(file: File): Promise<SingleFileResolveResult> {
    const nativePath = resolveNativeFilePath(file)
    if (nativePath) {
      return { path: nativePath, paths: [nativePath] }
    }
    const b = resolveBridge()
    if (!b.upload_file) {
      return { path: '', error: '当前环境不支持文件上传' }
    }
    try {
      const res = await b.upload_file(file)
      const { primary, all } = extractUploadedPaths(res)
      if (primary) {
        return { path: primary, paths: all }
      }
      return { path: '', error: res?.error || '服务器暂存文件失败' }
    } catch (err: unknown) {
      return { path: '', error: err instanceof Error ? err.message : String(err) }
    }
  }

  async function resolveBatchFilePaths(
    files: File[],
    options: { useBatchEndpoint?: boolean } = {}
  ): Promise<BatchFileResolveEntry[]> {
    const results: BatchFileResolveEntry[] = files.map((file) => ({
      file,
      path: resolveNativeFilePath(file),
    }))

    const pendingIndices: number[] = []
    for (let i = 0; i < results.length; i += 1) {
      if (!results[i]!.path) {
        pendingIndices.push(i)
      }
    }
    if (pendingIndices.length === 0) {
      return results
    }

    const b = resolveBridge()
    const pendingFiles = pendingIndices.map((idx) => files[idx]!)

    if (options.useBatchEndpoint && pendingFiles.length > 1 && b.upload_files_batch) {
      const batchRes = await b.upload_files_batch(pendingFiles)
      for (let i = 0; i < pendingIndices.length; i += 1) {
        const target = results[pendingIndices[i]!]!
        const res = batchRes[i]
        const { primary, all } = extractUploadedPaths(res)
        if (primary) {
          target.path = primary
          target.paths = all
        } else {
          target.error = res?.error || '服务器暂存文件失败'
        }
      }
      return results
    }

    for (const idx of pendingIndices) {
      const single = await resolveSingleFilePath(files[idx]!)
      const target = results[idx]!
      target.path = single.path
      target.paths = single.paths
      target.error = single.error
    }
    return results
  }

  return {
    resolveNativeFilePath,
    openNativeFileDialog,
    resolveSingleFilePath,
    resolveBatchFilePaths,
  }
}
