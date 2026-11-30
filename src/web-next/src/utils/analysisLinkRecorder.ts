/**
 * 样本分析关联记录器
 * 在各生物信息分析任务提交或完成后，将样本与分析任务的关联异步幂等写入菌株库追溯接口。
 * 失败仅记录受控告警日志，绝不阻断主分析工作流。
 */
import { apiPost } from '../bridge/httpClient'
import { createLogger } from './logger'

const logger = createLogger('AnalysisLinkRecorder')

export interface AnalysisLinkPayload {
  sampleId?: string | null
  module: string
  taskId: string
  taskName?: string
  status?: string
  resultPath?: string
  metadata?: Record<string, unknown>
}

const MAX_CACHE_SIZE = 500
const recordedKeys = new Set<string>()
const inflightRequests = new Map<string, Promise<boolean>>()

function buildKey(payload: AnalysisLinkPayload): string {
  return [
    String(payload.sampleId ?? '').trim(),
    payload.module.trim(),
    payload.taskId.trim(),
    (payload.status ?? 'completed').trim(),
  ].join('::')
}

function rememberKey(key: string): void {
  if (recordedKeys.size >= MAX_CACHE_SIZE) {
    const first = recordedKeys.values().next().value
    if (first !== undefined) {
      recordedKeys.delete(first)
    }
  }
  recordedKeys.add(key)
}

export function resetAnalysisLinkRecorderCache(): void {
  recordedKeys.clear()
  inflightRequests.clear()
}

export async function recordSampleAnalysisLink(payload: AnalysisLinkPayload): Promise<boolean> {
  const sampleId = typeof payload.sampleId === 'string' ? payload.sampleId.trim() : ''
  const taskId = typeof payload.taskId === 'string' ? payload.taskId.trim() : ''
  const moduleName = typeof payload.module === 'string' ? payload.module.trim() : ''

  if (!sampleId || !taskId || !moduleName) {
    return false
  }

  const dedupeKey = buildKey({ ...payload, sampleId, taskId, module: moduleName })
  if (recordedKeys.has(dedupeKey)) {
    return true
  }

  const existingInflight = inflightRequests.get(dedupeKey)
  if (existingInflight) {
    return existingInflight
  }

  const requestPromise = (async (): Promise<boolean> => {
    try {
      const res = await apiPost<{ success?: boolean; error?: string }>('/api/strain/links', {
        sample_id: sampleId,
        module: moduleName,
        task_id: taskId,
        task_name: payload.taskName ?? '',
        status: payload.status ?? 'completed',
        result_path: payload.resultPath ?? '',
        metadata: payload.metadata ?? {},
      })

      if (res && res.success === false) {
        logger.warn(`写入样本分析关联失败 (${sampleId} -> ${moduleName}:${taskId}):`, res.error ?? 'unknown error')
        return false
      }

      rememberKey(dedupeKey)
      return true
    } catch (err) {
      logger.warn(`写入样本分析关联异常 (${sampleId} -> ${moduleName}:${taskId}):`, err)
      return false
    } finally {
      inflightRequests.delete(dedupeKey)
    }
  })()

  inflightRequests.set(dedupeKey, requestPromise)
  return requestPromise
}
