/**
 * Electron Preload Bridge 全局强类型声明
 * 与 electron-shell/preload.js 暴露的 contextBridge 方法保持 1:1 精确对齐。
 */

export interface ElectronDialogFilter {
  name: string
  extensions: string[]
}

export interface ElectronOpenDialogOptions {
  title?: string
  defaultPath?: string
  filters?: ElectronDialogFilter[]
  properties?: string[]
}

export interface ElectronSaveDialogOptions {
  title?: string
  defaultPath?: string
  filters?: ElectronDialogFilter[]
}

export interface ElectronAPI {
  /** 获取拖拽文件的本地绝对路径（适配 Electron Context Isolation） */
  getPathForFile: (file: File) => string
  /** 打开原生文件选择对话框 */
  openFileDialog: (options?: ElectronOpenDialogOptions) => Promise<string[] | null>
  /** 打开原生文件保存对话框 */
  saveFileDialog: (options?: ElectronSaveDialogOptions) => Promise<string | null>
  /** 使用系统默认浏览器打开外部 URL（白名单校验） */
  openExternal: (url: string) => Promise<void>
  /** 使用系统资源管理器打开指定本地目录 */
  openPath: (dirPath: string) => Promise<void>
  /** 异步读取白名单文本文件 */
  readFile: (filePath: string) => Promise<string | null>
  /** 异步写入白名单 UTF-8 文本文件 */
  writeFile: (filePath: string, content: string) => Promise<boolean>
  /** 异步写入白名单 Base64 二进制文件 */
  writeBinaryFile: (filePath: string, base64Data: string) => Promise<boolean>
  /** 获取本地 Python FastAPI 服务端口 */
  getApiPort: () => Promise<number>
  /** 获取当前工作站项目根目录 */
  getProjectRoot: () => Promise<string>
  /** 安全重启 Electron 桌面宿主进程 */
  relaunchApp: () => Promise<boolean | void>
  /** 获取启动阶段 Python 依赖预检告警（可选） */
  getPreflightWarnings?: () => Promise<unknown[]>
  /** 监听主进程发起的窗口关闭二次确认请求，返回解绑函数 */
  onCloseRequested?: (callback: () => void) => () => void
  /** 通知主进程前端已接管退出二次确认弹窗 */
  ackCloseRequest?: () => void
  /** 向主进程回传退出确认结果 */
  confirmAppClose?: (shouldClose: boolean) => Promise<boolean>
  /** 内置专用 AI 协作窗口（替代独立 WebView2 HelperHost） */
  aiHelper?: {
    open: (payload: { platformId: string; url: string }) => Promise<{ ok: boolean; message?: string }>
    runTask: (payload: {
      platformId: string
      url: string
      taskId: string
      prompt: string
      isProbe?: boolean
      token?: string
    }) => Promise<{ ok: boolean; needsLogin?: boolean; message?: string; result?: unknown }>
    status: () => Promise<{ open: boolean; platformId?: string; busy: boolean; message: string }>
    close: () => Promise<{ ok: boolean }>
  }
  /** 统一 AI 网关多平台隔离执行器池 */
  aiGateway?: {
    openLogin: (payload: { provider: string }) => Promise<{ ok: boolean; message?: string }>
    startWorker: (payload: { provider: string }) => Promise<{ ok: boolean; message?: string }>
    stopWorker: (payload: { provider: string }) => Promise<{ ok: boolean; message?: string }>
    status: () => Promise<{
      ok: boolean
      workers: Array<{
        provider: string
        label: string
        url: string
        running: boolean
        windowOpen: boolean
        activeTaskId: string
        needsAttention: boolean
        message: string
        updatedAt: string
      }>
    }>
  }
}

declare global {
  interface Window {
    electronAPI?: ElectronAPI
    handleBridgeEvent?: (event: string, payload?: unknown) => void
    app?: {
      showNotification?: (message: string, type?: string) => void
    }
  }
}

export {}
