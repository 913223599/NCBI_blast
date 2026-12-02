/**
 * 原生 <dialog> 安全弹窗辅助工具
 * 防止在 <KeepAlive> 缓存离屏态或未挂载进 Document 时调用 showModal() 引发 InvalidStateError，
 * 同时在无原生 showModal()/close() 实现的测试环境（如 Vitest jsdom）优雅降级为 open 属性切换。
 */

/**
 * 安全以模态弹出原生 <dialog>
 * @returns 是否成功触发弹出（元素不存在或未挂载于 Document 时返回 false）
 */
export function safeShowModal(dialog: HTMLDialogElement | null | undefined): boolean {
  if (!dialog) return false
  if (typeof dialog.showModal === 'function') {
    if (!dialog.isConnected) return false
    if (!dialog.open) {
      dialog.showModal()
    }
    return true
  }
  if (!dialog.hasAttribute('open')) {
    dialog.setAttribute('open', '')
  }
  return true
}

/**
 * 安全关闭原生 <dialog>
 */
export function safeCloseDialog(
  dialog: HTMLDialogElement | null | undefined,
  returnValue?: string
): void {
  if (!dialog) return
  if (typeof dialog.close === 'function') {
    if (dialog.open) {
      if (returnValue !== undefined) {
        dialog.close(returnValue)
      } else {
        dialog.close()
      }
    } else if (dialog.hasAttribute('open')) {
      dialog.removeAttribute('open')
    }
    return
  }
  if (dialog.hasAttribute('open')) {
    dialog.removeAttribute('open')
  }
}
