import { useConfirmDialog } from './useConfirmDialog'
import { createLogger } from '../utils/logger'

const logger = createLogger('AppCloseConfirm')

export interface RegisterAppCloseConfirmOptions {
  getActiveTaskCount: () => number
}

export function buildAppCloseConfirmMessage(activeTaskCount: number): string {
  const safeCount = Math.max(0, Math.floor(activeTaskCount))
  if (safeCount > 0) {
    return `当前有 ${safeCount} 个后台任务正在运行或排队，退出软件将中止这些任务并自动清理在线文档登录记录。确定要退出吗？`
  }
  return '关闭软件将停止本地计算服务并自动清理在线文档登录记录。确定要退出吗？'
}

export function registerAppCloseConfirmHandler(
  options: RegisterAppCloseConfirmOptions
): () => void {
  if (typeof window === 'undefined' || !window.electronAPI?.onCloseRequested) {
    return () => {}
  }

  const confirmDialog = useConfirmDialog()
  let isPrompting = false

  const unsubscribe = window.electronAPI.onCloseRequested(() => {
    const api = window.electronAPI
    if (!api) return
    api.ackCloseRequest?.()
    if (isPrompting) return
    isPrompting = true

    void (async () => {
      let confirmed = false
      try {
        const message = buildAppCloseConfirmMessage(options.getActiveTaskCount())
        confirmed = await confirmDialog.confirm({
          title: '确认退出软件',
          message,
          confirmText: '确认退出',
          cancelText: '继续使用',
          danger: true,
        })
      } catch (err) {
        logger.warn('弹出退出二次确认框失败，已安全取消退出:', err)
        confirmed = false
      } finally {
        try {
          await api.confirmAppClose?.(confirmed)
        } catch (err) {
          logger.error('通知主进程退出确认结果失败:', err)
        }
        isPrompting = false
      }
    })()
  })

  return typeof unsubscribe === 'function' ? unsubscribe : () => {}
}
