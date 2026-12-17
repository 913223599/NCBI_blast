/**
 * HTTP REST 客户端与会话配置底座
 * 统一封装 client_id、API/WebSocket 基址自适应推导、外部 AbortSignal 及 JSON 请求错误处理。
 */
import { createLogger } from '../utils/logger'

const bridgeLog = createLogger('ElectronBridge')

// 生成当前会话的唯一标识符，用于排除广播回环
const MY_CLIENT_ID = 'client_' + Math.random().toString(36).substring(2, 10)

/** 获取当前客户端 ID */
export function getClientId(): string {
  return MY_CLIENT_ID
}

// 默认地址 (Electron 环境)
export let API_BASE = 'http://127.0.0.1:8765'
export let WS_URL = `ws://127.0.0.1:8765/ws?client_id=${MY_CLIENT_ID}`

// 局域网/外部浏览器自适应基址切换
if (typeof window !== 'undefined') {
  const { protocol, port, origin } = window.location
  if (port !== '5173' && (protocol === 'http:' || protocol === 'https:')) {
    bridgeLog.info(`检测到外部浏览器访问，自动切换 API 基址至: ${origin}`)
    API_BASE = origin
    const wsProtocol = protocol === 'https:' ? 'wss:' : 'ws:'
    WS_URL = `${wsProtocol}//${window.location.host}/ws?client_id=${MY_CLIENT_ID}`
  }
}

export interface ApiRequestOptions {
  timeoutMs?: number
  headers?: Record<string, string>
  signal?: AbortSignal
}

function createAbortContext(options?: ApiRequestOptions): {
  signal: AbortSignal | undefined
  cleanup: () => void
  timedOut: () => boolean
} {
  const timeoutMs = options?.timeoutMs && options.timeoutMs > 0 ? options.timeoutMs : 0
  const externalSignal = options?.signal
  if (timeoutMs <= 0) {
    return { signal: externalSignal, cleanup: () => {}, timedOut: () => false }
  }
  if (typeof AbortController === 'undefined') {
    return { signal: externalSignal, cleanup: () => {}, timedOut: () => false }
  }
  const controller = new AbortController()
  let didTimeout = false
  const onExternalAbort = () => controller.abort()
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort()
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true })
    }
  }
  const timer = setTimeout(() => {
    didTimeout = true
    controller.abort()
  }, timeoutMs)

  return {
    signal: controller.signal,
    timedOut: () => didTimeout,
    cleanup: () => {
      clearTimeout(timer)
      externalSignal?.removeEventListener('abort', onExternalAbort)
    },
  }
}

const VALIDATION_LOC_PREFIXES = new Set(['body', 'query', 'path', 'header', 'cookie'])

function formatValidationEntry(entry: unknown): string {
  if (typeof entry === 'string') return entry.trim()
  if (!entry || typeof entry !== 'object') return String(entry ?? '').trim()

  const record = entry as Record<string, unknown>
  const locArr = Array.isArray(record.loc)
    ? record.loc.map((part) => String(part ?? '')).filter((part) => part && !VALIDATION_LOC_PREFIXES.has(part))
    : []
  const fieldPath = locArr.join('.')
  const msg = formatHttpErrorDetail(record.msg ?? record.message ?? record.detail ?? record.error)

  if (fieldPath && msg) return `${fieldPath}: ${msg}`
  if (msg) return msg
  try {
    return JSON.stringify(record)
  } catch {
    return ''
  }
}

export function formatHttpErrorDetail(raw: unknown): string {
  if (raw === null || raw === undefined) return ''
  if (typeof raw === 'string') return raw.trim()
  if (Array.isArray(raw)) {
    const formatted = raw.slice(0, 3).map(formatValidationEntry).filter(Boolean)
    if (raw.length > 3 && formatted.length > 0) {
      formatted.push(`等 ${raw.length} 项校验错误`)
    }
    return formatted.join('; ')
  }
  if (typeof raw === 'object') {
    const record = raw as Record<string, unknown>
    const nested = record.detail ?? record.message ?? record.msg ?? record.error
    if (nested !== undefined && nested !== raw) {
      const text = formatHttpErrorDetail(nested)
      if (text) return text
    }
    try {
      return JSON.stringify(record)
    } catch {
      return ''
    }
  }
  return String(raw).trim()
}

async function extractHttpErrorDetail(response: Response): Promise<string> {
  try {
    const ct = response.headers?.get?.('content-type') || ''
    if (ct.includes('application/json')) {
      const errJson = (await response.json()) as Record<string, unknown>
      return formatHttpErrorDetail(errJson?.detail ?? errJson?.error ?? errJson?.message)
    }
    if (typeof response.text === 'function') {
      return (await response.text()).trim()
    }
  } catch {
    return ''
  }
  return ''
}

export async function apiGet<T = Record<string, unknown>>(
  endpoint: string,
  options?: ApiRequestOptions
): Promise<T> {
  const timeoutMs = options?.timeoutMs && options.timeoutMs > 0 ? options.timeoutMs : 0
  const abortCtx = createAbortContext(options)

  try {
    const response = await fetch(`${API_BASE}${endpoint}`, {
      headers: options?.headers ? { ...options.headers } : undefined,
      signal: abortCtx.signal,
    })
    if (!response.ok) {
      const detail = await extractHttpErrorDetail(response)
      return {
        success: false,
        error: detail ? `HTTP ${response.status}: ${detail}` : `HTTP ${response.status}`,
        status: response.status,
      } as T
    }

    const contentType = response.headers.get('content-type')
    if (contentType && contentType.includes('application/json')) {
      return (await response.json()) as T
    }
    return { success: true, text: await response.text() } as T
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') {
      const timeoutSec = Math.round(timeoutMs / 1000)
      return {
        success: false,
        aborted: !abortCtx.timedOut(),
        error: abortCtx.timedOut()
          ? `请求超时（超过 ${timeoutSec} 秒），请稍后刷新重试。`
          : '请求已取消。',
      } as T
    }
    bridgeLog.error(`GET ${endpoint} 失败:`, err)
    return { success: false, error: String(err) } as T
  } finally {
    abortCtx.cleanup()
  }
}

export type ApiPostOptions = ApiRequestOptions

export async function apiPost<T = Record<string, unknown>>(
  endpoint: string,
  body?: unknown,
  options?: ApiPostOptions
): Promise<T> {
  const timeoutMs = options?.timeoutMs && options.timeoutMs > 0 ? options.timeoutMs : 0
  const abortCtx = createAbortContext(options)

  try {
    const response = await fetch(`${API_BASE}${endpoint}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Client-ID': MY_CLIENT_ID,
        ...(options?.headers ?? {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: abortCtx.signal,
    })

    const contentType = response.headers.get('content-type')
    if (response.ok && contentType && contentType.includes('application/json')) {
      return (await response.json()) as T
    }

    if (!response.ok) {
      const errorText = await extractHttpErrorDetail(response)
      return {
        success: false,
        error: errorText ? `HTTP ${response.status}: ${errorText}` : `HTTP ${response.status}`,
        status: response.status,
      } as T
    }

    return { success: true, text: await response.text() } as T
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') {
      const timeoutSec = Math.round(timeoutMs / 1000)
      return {
        success: false,
        aborted: !abortCtx.timedOut(),
        error: abortCtx.timedOut()
          ? `请求超时（超过 ${timeoutSec} 秒），请稍后刷新核对操作结果。`
          : '请求已取消。',
      } as T
    }
    bridgeLog.error(`POST ${endpoint} 失败:`, err)
    return { success: false, error: String(err) } as T
  } finally {
    abortCtx.cleanup()
  }
}

export async function apiDelete<T = Record<string, unknown>>(
  endpoint: string,
  options?: ApiRequestOptions
): Promise<T> {
  const timeoutMs = options?.timeoutMs && options.timeoutMs > 0 ? options.timeoutMs : 0
  const abortCtx = createAbortContext(options)
  try {
    const response = await fetch(`${API_BASE}${endpoint}`, {
      method: 'DELETE',
      headers: {
        'X-Client-ID': MY_CLIENT_ID,
        ...(options?.headers ?? {}),
      },
      signal: abortCtx.signal,
    })
    if (!response.ok) {
      const detail = await extractHttpErrorDetail(response)
      return {
        success: false,
        error: detail ? `HTTP ${response.status}: ${detail}` : `HTTP ${response.status}`,
        status: response.status,
      } as T
    }
    const contentType = response.headers.get('content-type') || ''
    if (contentType.includes('application/json')) {
      return (await response.json()) as T
    }
    return { success: true } as T
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') {
      const timeoutSec = Math.round(timeoutMs / 1000)
      return {
        success: false,
        aborted: !abortCtx.timedOut(),
        error: abortCtx.timedOut()
          ? `删除请求超时（超过 ${timeoutSec} 秒），请稍后刷新核对。`
          : '请求已取消。',
      } as T
    }
    bridgeLog.error(`DELETE ${endpoint} 失败:`, err)
    return { success: false, error: String(err) } as T
  } finally {
    abortCtx.cleanup()
  }
}
