/**
 * 样本与生信分析任务关联的通用中文标签与名称匹配推荐工具。
 */
import type { StrainRecord } from '../stores/strain/types'

export const ANALYSIS_MODULE_LABELS: Record<string, string> = {
  annotation: '全基因组注释',
  phage_structure: '噬菌体结构',
  phage_discovery: '前噬菌体扫描',
  assembly: '基因组组装',
  pan_genomics: '泛基因组分析',
  phylo: '系统发育树',
  blast: 'BLAST 比对',
}

export const ANALYSIS_MODULE_SHORT_LABELS: Record<string, string> = {
  annotation: '注释',
  phage_structure: '结构',
  phage_discovery: '前噬菌体',
  assembly: '组装',
  pan_genomics: '泛基因',
  phylo: '进化树',
  blast: '比对',
}

export function formatAnalysisModuleLabel(moduleName?: string | null): string {
  const key = (moduleName || '').trim().toLowerCase()
  return ANALYSIS_MODULE_LABELS[key] || moduleName || '生信分析'
}

export function formatAnalysisModuleShortLabel(moduleName?: string | null): string {
  const key = (moduleName || '').trim().toLowerCase()
  return ANALYSIS_MODULE_SHORT_LABELS[key] || moduleName || '分析'
}

export function resolveRecordOriginalCode(record: StrainRecord): string {
  const direct = (record.strain || '').trim()
  if (direct) return direct
  const meta = record.metadata || {}
  const fromMeta = meta.originalCode ?? meta.phageOriginalCode
  return typeof fromMeta === 'string' ? fromMeta.trim() : ''
}

function tokenInText(tokenUpper: string, textUpper: string): boolean {
  if (!tokenUpper || !textUpper) return false
  if (tokenUpper === textUpper) return true
  const idx = textUpper.indexOf(tokenUpper)
  if (idx < 0) return false
  const leftOk = idx === 0 || !/[A-Z0-9]/.test(textUpper[idx - 1] || '')
  const end = idx + tokenUpper.length
  const rightOk = end === textUpper.length || !/[A-Z0-9]/.test(textUpper[end] || '')
  return leftOk && rightOk
}

/**
 * 计算某个菌毒种库样本与给定分析任务名的匹配相关度（用于下拉列表自动置顶推荐）。
 */
export function scoreSampleMatchForTask(record: StrainRecord, taskName: string): number {
  const cleanTask = (taskName || '').trim().toUpperCase()
  if (!cleanTask) return 0

  const orig = resolveRecordOriginalCode(record)
  const rawTokens = [
    (record.sampleCode || '').trim(),
    orig,
    (record.name || '').trim(),
    (record.accession || '').trim(),
  ]

  let best = 0
  for (const tok of rawTokens) {
    const up = tok.toUpperCase()
    if (up.length < 2 || up.startsWith('EXT:')) continue
    if (cleanTask === up) {
      best = Math.max(best, 100 + up.length)
    } else if (tokenInText(up, cleanTask)) {
      best = Math.max(best, 70 + up.length)
    } else if (up.length >= 3 && cleanTask.includes(up)) {
      best = Math.max(best, 35 + up.length)
    }
  }
  return best
}
