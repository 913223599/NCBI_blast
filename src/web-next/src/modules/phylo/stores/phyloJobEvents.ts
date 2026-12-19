/**
 * phyloJobEvents.ts - 系统发育树任务实时事件归约与元数据合并纯函数模块
 */
import type { Ref } from 'vue'
import type { NodeMetadata, PhyloJobRecord, PhyloQueueJobItem, StageState } from '../types/phylo'

export function mergeNodeMetadata(
  prevMap?: Record<string, NodeMetadata>,
  nextMap?: Record<string, NodeMetadata>
): Record<string, NodeMetadata> | undefined {
  if (!prevMap && !nextMap) return undefined
  const merged: Record<string, NodeMetadata> = {}
  for (const [k, v] of Object.entries(prevMap || {})) {
    merged[k] = { ...v }
  }
  for (const [k, v] of Object.entries(nextMap || {})) {
    const cur = merged[k] || {}
    merged[k] = {
      ...cur,
      ...v,
      description: v.description || cur.description,
      genus: v.genus || cur.genus,
      family: v.family || cur.family,
      host: v.host || cur.host,
    }
  }
  return merged
}

export function readPrunedLeafNames(job: PhyloJobRecord | null): string[] {
  const raw = job?.artifacts?.pruned_leaf_names
  return Array.isArray(raw) ? raw.filter((name): name is string => typeof name === 'string') : []
}

export interface PhyloEventContext {
  activeJob: Ref<PhyloJobRecord | null>
  queuedJobs: Ref<PhyloQueueJobItem[]>
  liveLogs: Ref<string[]>
  isCancelling: Ref<boolean>
  terminatedJobIds: Set<string>
  refreshHistory: () => Promise<void>
  refreshQueueStatus: () => Promise<void>
  loadNewickIntoViewer: (newick: string, job: PhyloJobRecord | null) => void
  notify: (message: string, type: 'success' | 'info' | 'warning' | 'error') => void
}

export function applyPhyloSocketEvent(
  ctx: PhyloEventContext,
  eventType: string,
  data: Record<string, unknown>
): void {
  if (!data) return
  if (eventType === 'phylo_queue_update') {
    ctx.queuedJobs.value = Array.isArray(data.queued_jobs)
      ? (data.queued_jobs as PhyloQueueJobItem[])
      : []
    return
  }

  const jid = typeof data.job_id === 'string' ? data.job_id : ''
  if (eventType === 'phylo_log') {
    if (ctx.activeJob.value && ctx.activeJob.value.job_id === jid && data.line) {
      ctx.liveLogs.value.push(String(data.line))
      if (ctx.liveLogs.value.length > 500) ctx.liveLogs.value.shift()
    }
    return
  }

  if (eventType === 'phylo_eta') {
    if (ctx.activeJob.value && ctx.activeJob.value.job_id === jid) {
      const rawEta = data.eta_seconds
      ctx.activeJob.value = {
        ...ctx.activeJob.value,
        eta_seconds: typeof rawEta === 'number' ? rawEta : null,
        eta_updated_at:
          typeof data.eta_updated_at === 'number'
            ? data.eta_updated_at
            : ctx.activeJob.value.eta_updated_at ?? null,
        substage_label: String(data.substage_label || ''),
        rate_text: String(data.rate_text || ''),
      }
    }
    return
  }

  if (eventType === 'phylo_stage') {
    if (jid && ctx.queuedJobs.value.some((q) => q.job_id === jid)) {
      ctx.queuedJobs.value = ctx.queuedJobs.value.filter((q) => q.job_id !== jid)
    }
    if (ctx.activeJob.value && ctx.activeJob.value.job_id === jid) {
      const hasEta = 'eta_seconds' in data
      ctx.activeJob.value = {
        ...ctx.activeJob.value,
        status: 'running',
        current_stage: String(data.stage || ctx.activeJob.value.current_stage),
        progress: Number(data.progress ?? ctx.activeJob.value.progress),
        message: String(data.message || ''),
        elapsed_sec: Number(data.elapsed_sec ?? ctx.activeJob.value.elapsed_sec),
        eta_seconds: hasEta
          ? typeof data.eta_seconds === 'number'
            ? data.eta_seconds
            : null
          : ctx.activeJob.value.eta_seconds ?? null,
        eta_updated_at:
          typeof data.eta_updated_at === 'number'
            ? data.eta_updated_at
            : ctx.activeJob.value.eta_updated_at ?? null,
        substage_label:
          'substage_label' in data
            ? String(data.substage_label || '')
            : ctx.activeJob.value.substage_label || '',
        rate_text:
          'rate_text' in data ? String(data.rate_text || '') : ctx.activeJob.value.rate_text || '',
        stages: (data.stages as StageState[]) || ctx.activeJob.value.stages,
      }
    }
    return
  }

  if (eventType === 'phylo_finished') {
    if (jid) {
      ctx.terminatedJobIds.add(jid)
      ctx.queuedJobs.value = ctx.queuedJobs.value.filter((q) => q.job_id !== jid)
    }
    void ctx.refreshHistory()
    void ctx.refreshQueueStatus()
    if (!ctx.activeJob.value || ctx.activeJob.value.job_id !== jid) return
    const rec = data.record as PhyloJobRecord
    ctx.activeJob.value = null
    ctx.isCancelling.value = false
    if (rec?.newick) {
      ctx.loadNewickIntoViewer(rec.newick, rec)
    }
    ctx.notify(
      `进化树构建完成 (${rec?.metrics?.leaf_count || 0} 叶节点, 耗时 ${rec?.elapsed_sec || 0}s)`,
      'success'
    )
    return
  }

  if (eventType === 'phylo_cancelled') {
    if (jid) {
      ctx.terminatedJobIds.add(jid)
      ctx.queuedJobs.value = ctx.queuedJobs.value.filter((q) => q.job_id !== jid)
    }
    void ctx.refreshHistory()
    void ctx.refreshQueueStatus()
    if (!ctx.activeJob.value || ctx.activeJob.value.job_id !== jid) return
    ctx.activeJob.value = null
    ctx.isCancelling.value = false
    ctx.notify('进化树分析任务已终止，相关进程已清理', 'warning')
    return
  }

  if (eventType === 'phylo_error') {
    if (jid) {
      ctx.terminatedJobIds.add(jid)
      ctx.queuedJobs.value = ctx.queuedJobs.value.filter((q) => q.job_id !== jid)
    }
    void ctx.refreshHistory()
    void ctx.refreshQueueStatus()
    if (!ctx.activeJob.value || ctx.activeJob.value.job_id !== jid) return
    ctx.activeJob.value = null
    ctx.isCancelling.value = false
    ctx.notify(`分析失败: ${String(data.error || '未知错误')}`, 'error')
  }
}
