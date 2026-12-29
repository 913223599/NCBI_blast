/**
 * 全局后台任务中心 (Pinia Store)
 * 聚合 6 大计算队列 (拼接 / 注释 / 前噬菌体扫描 / 噬菌体结构 / 泛基因组 / 系统发育树)
 * 以及 BLAST Store 任务，提供实时进度追踪、队列快照同步、统一取消与抽屉状态控制。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { apiGet, apiPost } from '../bridge/httpClient'
import { onEvent } from '../bridge/wsClient'
import { useBlastStore } from './blast'
import { createLogger } from '../utils/logger'

const logger = createLogger('TaskCenter')

export type TaskEngine =
  | 'assembly'
  | 'annotation'
  | 'phage_discovery'
  | 'phage_structure'
  | 'pan_genomics'
  | 'synteny'
  | 'phylo'
  | 'blast'

export type TaskStatus = 'running' | 'queued' | 'completed' | 'failed' | 'cancelled'

export interface GlobalTaskItem {
  uid: string
  engine: TaskEngine
  engineLabel: string
  taskId: string
  name: string
  status: TaskStatus
  progress: number
  stageText: string
  routePath: string
  canCancel: boolean
  updatedAt: string
}

interface EngineMeta {
  label: string
  routePath: string
}

const ENGINE_META: Record<TaskEngine, EngineMeta> = {
  assembly: { label: '基因组拼接', routePath: '/genome/assembly' },
  annotation: { label: '功能注释', routePath: '/genome/annotation' },
  phage_discovery: { label: '前噬菌体扫描', routePath: '/genome/phage-discovery' },
  phage_structure: { label: '噬菌体结构预测', routePath: '/genome/phage-structure' },
  pan_genomics: { label: '泛基因组分析', routePath: '/comparative/pan-genomics' },
  synteny: { label: '基因组共线性分析', routePath: '/comparative/synteny' },
  phylo: { label: '系统发育树', routePath: '/comparative/phylo' },
  blast: { label: 'BLAST 序列比对', routePath: '/sequence/blast' },
}

const STATUS_SORT_ORDER: Record<TaskStatus, number> = {
  running: 0,
  queued: 1,
  failed: 2,
  completed: 3,
  cancelled: 4,
}

type JsonRecord = Record<string, unknown>

function asRecord(val: unknown): JsonRecord | null {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return null
  return val as JsonRecord
}

function unwrapPayload(res: unknown): JsonRecord | null {
  const obj = asRecord(res)
  if (!obj) return null
  if (obj.success === false && !asRecord(obj.data)) return null
  const nested = asRecord(obj.data)
  return nested ?? obj
}

const QUEUE_SHAPE_KEYS = [
  'running_tasks',
  'running_task',
  'current_task',
  'current_task_id',
  'running',
  'waiting_tasks',
  'queued',
  'queue',
  'running_jobs',
  'queued_jobs',
  'jobs',
  'is_busy',
  'running_count',
  'queued_count',
  'waiting_count',
]

function hasQueueSnapshotShape(rawPayload: unknown): boolean {
  const snap = unwrapPayload(rawPayload)
  if (!snap) return false
  return QUEUE_SHAPE_KEYS.some((key) => Object.prototype.hasOwnProperty.call(snap, key))
}

function readString(obj: JsonRecord | null, keys: string[], fallback = ''): string {
  if (!obj) return fallback
  for (const key of keys) {
    const val = obj[key]
    if (typeof val === 'string' && val.trim()) {
      return val.trim()
    }
  }
  return fallback
}

function clampProgress(val: unknown, fallback = 0): number {
  const num = typeof val === 'number' ? val : typeof val === 'string' ? Number(val) : NaN
  if (!Number.isFinite(num)) return fallback
  return Math.max(0, Math.min(100, Math.round(num)))
}

function normalizeStatus(raw: unknown, fallback: TaskStatus = 'queued'): TaskStatus {
  const s = typeof raw === 'string' ? raw.trim().toLowerCase() : ''
  if (!s) return fallback
  if (s === 'running' || s === 'in_progress' || s === 'processing') return 'running'
  if (s === 'queued' || s === 'pending' || s === 'waiting') return 'queued'
  if (s === 'completed' || s === 'done' || s === 'finished' || s === 'success') return 'completed'
  if (s === 'failed' || s === 'error') return 'failed'
  if (s === 'cancelled' || s === 'canceled' || s === 'aborted' || s === 'stopped') return 'cancelled'
  return fallback
}

function isActiveStatus(status: TaskStatus): boolean {
  return status === 'running' || status === 'queued'
}

function isTerminalStatus(status: TaskStatus): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled'
}

function makeUid(engine: TaskEngine, taskId: string): string {
  return `${engine}:${taskId}`
}

function defaultStageText(status: TaskStatus): string {
  switch (status) {
    case 'running':
      return '正在计算...'
    case 'queued':
      return '排队等待中...'
    case 'completed':
      return '已完成'
    case 'failed':
      return '执行失败'
    case 'cancelled':
      return '已取消'
  }
}

export const useTaskCenterStore = defineStore('taskCenter', () => {
  const remoteTasks = ref<Record<string, GlobalTaskItem>>({})
  const dismissedBlastUids = ref<Set<string>>(new Set())
  const drawerOpen = ref(false)
  const lastError = ref<string | null>(null)
  const isRefreshing = ref(false)
  const initialized = ref(false)

  let unsubscribeWs: (() => void) | null = null

  function upsertTask(
    engine: TaskEngine,
    taskId: string,
    patch: Partial<Omit<GlobalTaskItem, 'uid' | 'engine' | 'engineLabel' | 'taskId' | 'routePath'>>
  ): void {
    const cleanId = taskId.trim()
    if (!cleanId) return
    const uid = makeUid(engine, cleanId)
    const meta = ENGINE_META[engine]
    const prev = remoteTasks.value[uid]
    const nextStatus = patch.status ?? prev?.status ?? 'running'
    // 终态防回退：任务已进入终态后，拒绝迟到的 running/queued 进度事件覆写
    if (prev && isTerminalStatus(prev.status) && isActiveStatus(nextStatus)) {
      return
    }
    const nextProgress =
      patch.progress !== undefined
        ? clampProgress(patch.progress)
        : nextStatus === 'completed'
          ? 100
          : (prev?.progress ?? 0)

    const nextItem: GlobalTaskItem = {
      uid,
      engine,
      engineLabel: meta.label,
      taskId: cleanId,
      name: patch.name || prev?.name || cleanId,
      status: nextStatus,
      progress: nextProgress,
      stageText: patch.stageText !== undefined ? patch.stageText : (prev?.stageText || defaultStageText(nextStatus)),
      routePath: meta.routePath,
      canCancel: patch.canCancel !== undefined ? patch.canCancel : isActiveStatus(nextStatus),
      updatedAt: patch.updatedAt || new Date().toISOString(),
    }

    remoteTasks.value = {
      ...remoteTasks.value,
      [uid]: nextItem,
    }
  }

  function reconcileEngineSnapshot(
    engine: TaskEngine,
    activeEntries: Array<{
      taskId: string
      name?: string
      status: TaskStatus
      progress?: number
      stageText?: string
    }>
  ): void {
    const nextMap = { ...remoteTasks.value }
    const activeUids = new Set<string>()
    const now = new Date().toISOString()

    for (const entry of activeEntries) {
      const cleanId = entry.taskId.trim()
      if (!cleanId) continue
      const uid = makeUid(engine, cleanId)
      activeUids.add(uid)
      const prev = nextMap[uid]
      const meta = ENGINE_META[engine]
      const status = entry.status
      // 终态防回退：本地已确认终态的任务不被陈旧队列快照重新置回活跃态
      if (prev && isTerminalStatus(prev.status) && isActiveStatus(status)) {
        continue
      }
      const progress =
        entry.progress !== undefined
          ? clampProgress(entry.progress)
          : status === 'queued'
            ? 0
            : (prev?.progress ?? 0)

      nextMap[uid] = {
        uid,
        engine,
        engineLabel: meta.label,
        taskId: cleanId,
        name: entry.name || prev?.name || cleanId,
        status,
        progress,
        stageText: entry.stageText || prev?.stageText || defaultStageText(status),
        routePath: meta.routePath,
        canCancel: isActiveStatus(status),
        updatedAt: now,
      }
    }

    for (const [uid, existing] of Object.entries(nextMap)) {
      if (existing.engine !== engine || activeUids.has(uid)) continue
      if (existing.status === 'running') {
        nextMap[uid] = {
          ...existing,
          status: 'completed',
          progress: 100,
          stageText: '已完成',
          canCancel: false,
          updatedAt: now,
        }
      } else if (existing.status === 'queued') {
        delete nextMap[uid]
      }
    }

    remoteTasks.value = nextMap
  }

  function parseQueueSnapshot(
    engine: TaskEngine,
    rawPayload: unknown
  ): Array<{
    taskId: string
    name?: string
    status: TaskStatus
    progress?: number
    stageText?: string
  }> {
    const snap = unwrapPayload(rawPayload)
    if (!snap) return []

    const entries = new Map<
      string,
      {
        taskId: string
        name?: string
        status: TaskStatus
        progress?: number
        stageText?: string
      }
    >()

    const collectItem = (itemRaw: unknown, fallbackStatus: TaskStatus) => {
      if (typeof itemRaw === 'string') {
        const id = itemRaw.trim()
        if (!id) return
        entries.set(id, { taskId: id, status: fallbackStatus })
        return
      }
      const item = asRecord(itemRaw)
      if (!item) return
      const id = readString(item, ['task_id', 'id', 'job_id'])
      if (!id) return
      const status = normalizeStatus(item.status, fallbackStatus)
      const name = readString(item, ['task_name', 'name', 'title'], id)
      const stageText = readString(item, ['current_step', 'last_step', 'step', 'message', 'substage_label'])
      const progress = item.progress !== undefined ? clampProgress(item.progress) : undefined
      entries.set(id, { taskId: id, name, status, progress, stageText })
    }

    const runningTasks = Array.isArray(snap.running_tasks) ? snap.running_tasks : []
    for (const item of runningTasks) {
      collectItem(item, 'running')
    }
    if (snap.running_task) {
      collectItem(snap.running_task, 'running')
    }
    if (snap.current_task) {
      collectItem(snap.current_task, 'running')
    }
    if (Array.isArray(snap.running)) {
      for (const item of snap.running) {
        if (typeof item === 'string' && !entries.has(item.trim())) {
          collectItem(item, 'running')
        }
      }
    }

    const waitingTasks = Array.isArray(snap.waiting_tasks) ? snap.waiting_tasks : []
    for (const item of waitingTasks) {
      collectItem(item, 'queued')
    }
    if (Array.isArray(snap.queued)) {
      for (const item of snap.queued) {
        if (typeof item === 'string' && !entries.has(item.trim())) {
          collectItem(item, 'queued')
        }
      }
    }
    if (Array.isArray(snap.queue)) {
      for (const item of snap.queue) {
        const rec = asRecord(item)
        const id = readString(rec, ['task_id', 'id', 'job_id'])
        if (id && !entries.has(id)) {
          collectItem(item, 'queued')
        }
      }
    }

    if (entries.size === 0 && typeof snap.current_task_id === 'string' && snap.current_task_id.trim()) {
      collectItem({ task_id: snap.current_task_id, status: 'running' }, 'running')
    }

    void engine
    return Array.from(entries.values())
  }

  function parsePhyloSnapshot(
    queuePayload: unknown,
    activeJobsPayload?: unknown
  ): Array<{
    taskId: string
    name?: string
    status: TaskStatus
    progress?: number
    stageText?: string
  }> {
    const detailsMap = new Map<string, JsonRecord>()
    const activeData = unwrapPayload(activeJobsPayload)
    const activeList = Array.isArray(activeData?.jobs) ? activeData.jobs : []
    for (const jobRaw of activeList) {
      const job = asRecord(jobRaw)
      const id = readString(job, ['job_id', 'task_id', 'id'])
      if (id && job) {
        detailsMap.set(id, job)
      }
    }

    const entries = new Map<
      string,
      {
        taskId: string
        name?: string
        status: TaskStatus
        progress?: number
        stageText?: string
      }
    >()

    const snap = unwrapPayload(queuePayload)
    if (snap) {
      const runningJobs = Array.isArray(snap.running_jobs) ? snap.running_jobs : []
      for (const item of runningJobs) {
        const id = typeof item === 'string' ? item.trim() : readString(asRecord(item), ['job_id', 'id'])
        if (!id) continue
        const detail = detailsMap.get(id) ?? asRecord(item)
        entries.set(id, {
          taskId: id,
          name: readString(detail, ['title', 'name', 'task_name'], id),
          status: normalizeStatus(detail?.status, 'running'),
          progress: detail?.progress !== undefined ? clampProgress(detail.progress) : undefined,
          stageText: readString(detail, ['message', 'substage_label', 'current_step']),
        })
      }

      const queuedJobs = Array.isArray(snap.queued_jobs) ? snap.queued_jobs : []
      for (const item of queuedJobs) {
        const rec = asRecord(item)
        const id = typeof item === 'string' ? item.trim() : readString(rec, ['job_id', 'id'])
        if (!id) continue
        const detail = detailsMap.get(id) ?? rec
        entries.set(id, {
          taskId: id,
          name: readString(detail, ['title', 'name', 'task_name'], id),
          status: normalizeStatus(detail?.status, 'queued'),
          progress: detail?.progress !== undefined ? clampProgress(detail.progress) : 0,
          stageText: readString(detail, ['message', 'substage_label', 'current_step']),
        })
      }
    }

    for (const [id, detail] of detailsMap.entries()) {
      if (entries.has(id)) continue
      const status = normalizeStatus(detail.status, 'running')
      if (!isActiveStatus(status)) continue
      entries.set(id, {
        taskId: id,
        name: readString(detail, ['title', 'name', 'task_name'], id),
        status,
        progress: detail.progress !== undefined ? clampProgress(detail.progress) : undefined,
        stageText: readString(detail, ['message', 'substage_label', 'current_step']),
      })
    }

    return Array.from(entries.values())
  }

  function handleWsEvent(eventType: string, rawData: unknown): void {
    let payload: unknown = rawData
    if (typeof rawData === 'string') {
      try {
        payload = JSON.parse(rawData)
      } catch {
        payload = null
      }
    }

    const obj = asRecord(payload)

    switch (eventType) {
      case 'assembly_queue_status':
        reconcileEngineSnapshot('assembly', parseQueueSnapshot('assembly', payload))
        return
      case 'assembly_progress': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'running')
        upsertTask('assembly', id, {
          status,
          progress: status === 'completed' ? 100 : clampProgress(obj?.progress),
          stageText: readString(obj, ['step', 'message', 'current_step'], defaultStageText(status)),
          canCancel: isActiveStatus(status),
        })
        return
      }
      case 'assembly_log': {
        const id = readString(obj, ['task_id', 'id'])
        const line = readString(obj, ['line'])
        if (!id || !line) return
        const existing = remoteTasks.value[makeUid('assembly', id)]
        if (existing && isActiveStatus(existing.status)) {
          upsertTask('assembly', id, {
            stageText: line.length > 80 ? `${line.slice(0, 77)}...` : line,
          })
        }
        return
      }

      case 'annotation_queue_status':
        reconcileEngineSnapshot('annotation', parseQueueSnapshot('annotation', payload))
        return
      case 'annotation_progress': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('annotation', id, {
          status: 'running',
          progress: clampProgress(obj?.progress),
          stageText: readString(obj, ['current_step', 'message', 'log'], '正在执行功能注释...'),
          canCancel: true,
        })
        return
      }
      case 'annotation_completed': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('annotation', id, {
          status: 'completed',
          progress: 100,
          stageText: '功能注释已完成',
          canCancel: false,
        })
        return
      }
      case 'annotation_cancelled': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('annotation', id, {
          status: 'cancelled',
          stageText: readString(obj, ['message', 'error'], '已取消'),
          canCancel: false,
        })
        return
      }
      case 'annotation_error': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('annotation', id, {
          status: 'failed',
          stageText: readString(obj, ['error', 'message'], '注释执行失败'),
          canCancel: false,
        })
        return
      }

      case 'phage_discovery_queue_update':
        reconcileEngineSnapshot('phage_discovery', parseQueueSnapshot('phage_discovery', payload))
        return
      case 'phage_discovery_progress': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'running')
        upsertTask('phage_discovery', id, {
          status,
          progress: clampProgress(obj?.progress),
          stageText: readString(obj, ['message', 'current_step'], defaultStageText(status)),
          canCancel: isActiveStatus(status),
        })
        return
      }
      case 'phage_discovery_done': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('phage_discovery', id, {
          status: 'completed',
          progress: 100,
          stageText: '前噬菌体扫描已完成',
          canCancel: false,
        })
        return
      }
      case 'phage_discovery_error': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'failed')
        upsertTask('phage_discovery', id, {
          status,
          stageText: readString(obj, ['error', 'message'], defaultStageText(status)),
          canCancel: false,
        })
        return
      }

      case 'phage_structure_queue_update':
        reconcileEngineSnapshot('phage_structure', parseQueueSnapshot('phage_structure', payload))
        return
      case 'phage_structure_progress': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'running')
        upsertTask('phage_structure', id, {
          status,
          progress: clampProgress(obj?.progress),
          stageText: readString(obj, ['message', 'current_step'], defaultStageText(status)),
          canCancel: isActiveStatus(status),
        })
        return
      }
      case 'phage_structure_completed': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('phage_structure', id, {
          status: 'completed',
          progress: 100,
          stageText: '噬菌体结构预测已完成',
          canCancel: false,
        })
        return
      }
      case 'phage_structure_error': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'failed')
        upsertTask('phage_structure', id, {
          status,
          stageText: readString(obj, ['error', 'message'], defaultStageText(status)),
          canCancel: false,
        })
        return
      }

      case 'pan_genomics_queue_update':
        reconcileEngineSnapshot('pan_genomics', parseQueueSnapshot('pan_genomics', payload))
        return
      case 'pan_genomics_progress': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'running')
        upsertTask('pan_genomics', id, {
          status,
          progress: clampProgress(obj?.progress),
          stageText: readString(obj, ['message', 'current_step'], defaultStageText(status)),
          canCancel: isActiveStatus(status),
        })
        return
      }
      case 'pan_genomics_completed': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('pan_genomics', id, {
          status: 'completed',
          progress: 100,
          stageText: '泛基因组分析已完成',
          canCancel: false,
        })
        return
      }
      case 'pan_genomics_error': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'failed')
        upsertTask('pan_genomics', id, {
          status,
          stageText: readString(obj, ['error', 'message'], defaultStageText(status)),
          canCancel: false,
        })
        return
      }

      case 'synteny_queue_update':
        reconcileEngineSnapshot('synteny', parseQueueSnapshot('synteny', payload))
        return
      case 'synteny_progress': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'running')
        upsertTask('synteny', id, {
          status,
          progress: clampProgress(obj?.progress),
          stageText: readString(obj, ['message', 'current_step'], defaultStageText(status)),
          canCancel: isActiveStatus(status),
        })
        return
      }
      case 'synteny_completed': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        upsertTask('synteny', id, {
          status: 'completed',
          progress: 100,
          stageText: '共线性比较分析已完成',
          canCancel: false,
        })
        return
      }
      case 'synteny_error': {
        const id = readString(obj, ['task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'failed')
        upsertTask('synteny', id, {
          status,
          stageText: readString(obj, ['error', 'message'], defaultStageText(status)),
          canCancel: false,
        })
        return
      }

      case 'phylo_queue_update':
        reconcileEngineSnapshot('phylo', parsePhyloSnapshot(payload))
        return
      case 'phylo_stage': {
        const id = readString(obj, ['job_id', 'task_id', 'id'])
        if (!id) return
        const status = normalizeStatus(obj?.status, 'running')
        upsertTask('phylo', id, {
          status,
          progress: clampProgress(obj?.progress),
          stageText: readString(obj, ['message', 'substage_label', 'stage'], defaultStageText(status)),
          canCancel: isActiveStatus(status),
        })
        return
      }
      case 'phylo_finished': {
        const id = readString(obj, ['job_id', 'task_id', 'id'])
        if (!id) return
        const record = asRecord(obj?.record)
        upsertTask('phylo', id, {
          name: readString(record, ['title', 'name'], undefined),
          status: 'completed',
          progress: 100,
          stageText: '系统发育树构建完成',
          canCancel: false,
        })
        return
      }
      case 'phylo_cancelled': {
        const id = readString(obj, ['job_id', 'task_id', 'id'])
        if (!id) return
        upsertTask('phylo', id, {
          status: 'cancelled',
          stageText: readString(obj, ['message'], '已取消'),
          canCancel: false,
        })
        return
      }
      case 'phylo_error': {
        const id = readString(obj, ['job_id', 'task_id', 'id'])
        if (!id) return
        upsertTask('phylo', id, {
          status: 'failed',
          stageText: readString(obj, ['error', 'message'], '建树失败'),
          canCancel: false,
        })
        return
      }
      default:
        return
    }
  }

  async function refreshAll(): Promise<void> {
    isRefreshing.value = true
    lastError.value = null

    try {
      const results = await Promise.allSettled([
        apiGet('/api/assembly/queue'),
        apiGet('/api/analysis/annotation/queue/status'),
        apiGet('/api/analysis/phage_discovery/queue/status'),
        apiGet('/api/analysis/phage_structure/queue/status'),
        apiGet('/api/analysis/pan_genomics/queue/status'),
        apiGet('/api/analysis/synteny/queue/status'),
        apiGet('/api/phylo/queue/status'),
        apiGet('/api/phylo/jobs/active'),
      ])

      const [asmRes, annRes, pdRes, psRes, pgRes, synRes, phyloQueueRes, phyloActiveRes] = results

      if (asmRes.status === 'fulfilled') {
        if (hasQueueSnapshotShape(asmRes.value)) {
          reconcileEngineSnapshot('assembly', parseQueueSnapshot('assembly', asmRes.value))
        }
      } else {
        logger.warn('刷新拼接队列失败:', asmRes.reason)
      }

      if (annRes.status === 'fulfilled') {
        if (hasQueueSnapshotShape(annRes.value)) {
          reconcileEngineSnapshot('annotation', parseQueueSnapshot('annotation', annRes.value))
        }
      } else {
        logger.warn('刷新功能注释队列失败:', annRes.reason)
      }

      if (pdRes.status === 'fulfilled') {
        if (hasQueueSnapshotShape(pdRes.value)) {
          reconcileEngineSnapshot('phage_discovery', parseQueueSnapshot('phage_discovery', pdRes.value))
        }
      } else {
        logger.warn('刷新前噬菌体扫描队列失败:', pdRes.reason)
      }

      if (psRes.status === 'fulfilled') {
        if (hasQueueSnapshotShape(psRes.value)) {
          reconcileEngineSnapshot('phage_structure', parseQueueSnapshot('phage_structure', psRes.value))
        }
      } else {
        logger.warn('刷新噬菌体结构队列失败:', psRes.reason)
      }

      if (pgRes.status === 'fulfilled') {
        if (hasQueueSnapshotShape(pgRes.value)) {
          reconcileEngineSnapshot('pan_genomics', parseQueueSnapshot('pan_genomics', pgRes.value))
        }
      } else {
        logger.warn('刷新泛基因组队列失败:', pgRes.reason)
      }

      if (synRes.status === 'fulfilled') {
        if (hasQueueSnapshotShape(synRes.value)) {
          reconcileEngineSnapshot('synteny', parseQueueSnapshot('synteny', synRes.value))
        }
      } else {
        logger.warn('刷新共线性分析队列失败:', synRes.reason)
      }

      const phyloQ = phyloQueueRes.status === 'fulfilled' ? phyloQueueRes.value : null
      const phyloA = phyloActiveRes.status === 'fulfilled' ? phyloActiveRes.value : null
      if (phyloQueueRes.status === 'rejected') {
        logger.warn('刷新系统发育树队列失败:', phyloQueueRes.reason)
      }
      if (phyloActiveRes.status === 'rejected') {
        logger.warn('刷新系统发育树活动任务失败:', phyloActiveRes.reason)
      }
      if (hasQueueSnapshotShape(phyloQ) || hasQueueSnapshotShape(phyloA)) {
        reconcileEngineSnapshot('phylo', parsePhyloSnapshot(phyloQ, phyloA))
      }
    } catch (err) {
      lastError.value = String(err)
      logger.warn('全局任务队列刷新异常:', err)
    } finally {
      isRefreshing.value = false
    }
  }

  async function init(): Promise<void> {
    if (initialized.value) return
    initialized.value = true
    unsubscribeWs = onEvent(handleWsEvent)
    await refreshAll()
  }

  function dispose(): void {
    if (unsubscribeWs) {
      unsubscribeWs()
      unsubscribeWs = null
    }
    initialized.value = false
  }

  async function cancelTask(item: GlobalTaskItem): Promise<boolean> {
    const encodedId = encodeURIComponent(item.taskId)
    let endpoint = ''

    switch (item.engine) {
      case 'assembly':
        endpoint = `/api/assembly/stop/${encodedId}`
        break
      case 'annotation':
        endpoint = `/api/analysis/annotation/${encodedId}/cancel`
        break
      case 'phage_discovery':
        endpoint = `/api/analysis/phage_discovery/${encodedId}/cancel`
        break
      case 'phage_structure':
        endpoint = `/api/analysis/phage_structure/${encodedId}/cancel`
        break
      case 'pan_genomics':
        endpoint = `/api/analysis/pan_genomics/${encodedId}/cancel`
        break
      case 'synteny':
        endpoint = `/api/analysis/synteny/${encodedId}/cancel`
        break
      case 'phylo':
        endpoint = `/api/phylo/jobs/${encodedId}/cancel`
        break
      case 'blast':
        endpoint = `/api/blast/stop/${encodedId}`
        break
    }

    try {
      const res = await apiPost<{ success?: boolean; status?: string; error?: string; detail?: string }>(endpoint)
      if (res && (res.success === false || res.status === 'not_found')) {
        lastError.value = res.error ?? res.detail ?? '取消任务失败'
        logger.warn(`取消任务失败 (${item.uid}):`, lastError.value)
        return false
      }

      if (item.engine === 'blast') {
        const blastStore = useBlastStore()
        blastStore.updateTaskStatus(item.taskId, 'cancelled')
      } else {
        upsertTask(item.engine, item.taskId, {
          status: 'cancelled',
          stageText: '已取消',
          canCancel: false,
        })
      }
      return true
    } catch (err) {
      lastError.value = String(err)
      logger.warn(`取消任务异常 (${item.uid}):`, err)
      return false
    }
  }

  function clearFinished(): void {
    const nextRemote: Record<string, GlobalTaskItem> = {}
    for (const [uid, item] of Object.entries(remoteTasks.value)) {
      if (isActiveStatus(item.status)) {
        nextRemote[uid] = item
      }
    }
    remoteTasks.value = nextRemote

    const blastStore = useBlastStore()
    const nextDismissed = new Set(dismissedBlastUids.value)
    for (const t of blastStore.tasks) {
      const status = normalizeStatus(t.status, 'running')
      if (!isActiveStatus(status)) {
        nextDismissed.add(makeUid('blast', t.taskId))
      }
    }
    dismissedBlastUids.value = nextDismissed
  }

  function openDrawer(): void {
    drawerOpen.value = true
    if (!isRefreshing.value) {
      void refreshAll()
    }
  }

  function closeDrawer(): void {
    drawerOpen.value = false
  }

  function toggleDrawer(): void {
    drawerOpen.value = !drawerOpen.value
    if (drawerOpen.value && !isRefreshing.value) {
      void refreshAll()
    }
  }

  const tasks = computed<GlobalTaskItem[]>(() => {
    const blastStore = useBlastStore()
    const meta = ENGINE_META.blast
    const blastItems: GlobalTaskItem[] = []

    for (const t of blastStore.tasks) {
      const uid = makeUid('blast', t.taskId)
      const status = normalizeStatus(t.status, 'running')
      if (!isActiveStatus(status) && dismissedBlastUids.value.has(uid)) {
        continue
      }
      blastItems.push({
        uid,
        engine: 'blast',
        engineLabel: meta.label,
        taskId: t.taskId,
        name: t.fileName || t.taskId,
        status,
        progress: status === 'completed' ? 100 : clampProgress(t.progress),
        stageText: defaultStageText(status),
        routePath: meta.routePath,
        canCancel: isActiveStatus(status),
        updatedAt: t.endTime || t.startTime || '',
      })
    }

    const merged = [...Object.values(remoteTasks.value), ...blastItems]
    return merged.sort((a, b) => {
      const orderDiff = STATUS_SORT_ORDER[a.status] - STATUS_SORT_ORDER[b.status]
      if (orderDiff !== 0) return orderDiff
      return b.updatedAt.localeCompare(a.updatedAt)
    })
  })

  const activeTasks = computed<GlobalTaskItem[]>(() =>
    tasks.value.filter((t) => isActiveStatus(t.status))
  )

  const runningCount = computed<number>(
    () => tasks.value.filter((t) => t.status === 'running').length
  )

  const queuedCount = computed<number>(
    () => tasks.value.filter((t) => t.status === 'queued').length
  )

  const activeCount = computed<number>(() => runningCount.value + queuedCount.value)

  return {
    drawerOpen,
    lastError,
    isRefreshing,
    tasks,
    activeTasks,
    runningCount,
    queuedCount,
    activeCount,
    init,
    dispose,
    refreshAll,
    cancelTask,
    clearFinished,
    openDrawer,
    closeDrawer,
    toggleDrawer,
  }
})
