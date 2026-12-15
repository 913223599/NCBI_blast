/**
 * 剪贴板安全写入工具
 * 统一封装 navigator.clipboard.writeText 与 execCommand 降级路径，避免未捕获 Promise rejection。
 */
import { createLogger } from './logger'

const log = createLogger('Clipboard')

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch (err) {
      log.warn('navigator.clipboard.writeText 失败，尝试降级复制:', err)
    }
  }

  if (typeof document === 'undefined' || !document.body) {
    return false
  }

  let textarea: HTMLTextAreaElement | null = null
  try {
    textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', 'true')
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    textarea.style.pointerEvents = 'none'
    document.body.appendChild(textarea)
    textarea.select()
    const ok = typeof document.execCommand === 'function' ? document.execCommand('copy') : false
    return Boolean(ok)
  } catch (err) {
    log.warn('降级复制至剪贴板失败:', err)
    return false
  } finally {
    if (textarea && textarea.parentNode) {
      textarea.parentNode.removeChild(textarea)
    }
  }
}
