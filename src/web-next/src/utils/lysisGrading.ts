/**
 * 点滴法裂解等级 ⇄ 裂解评分统一口径。
 *
 * 等级枚举与取值范围对齐后端 `src/backend/services/biobank/matching_analytics.py`
 * 的 `SPOT_GRADE_TO_SCORE`（CL = 5、+++ = 4、++ = 3、+ = 2、± = 1、- = 0），
 * 供配型谱工作台与噬菌体 ⇄ 菌株裂解关联登记弹窗共用，避免出现两套并行等级。
 */

export type SpotGrade = 'CL' | '+++' | '++' | '+' | '±' | '-'

export interface SpotGradeOption {
  value: SpotGrade
  /** 对应的裂解评分（0-5） */
  score: number
  label: string
}

/** 与后端 SPOT_GRADE_TO_SCORE 完全一致的分值映射 */
export const SPOT_GRADE_SCORE_MAP: Record<string, number> = {
  CL: 5,
  '+++': 4,
  '++': 3,
  '+': 2,
  '±': 1,
  '+/-': 1,
  '-': 0,
}

/** 按分值从高到低的等级选项，供下拉选择器直接渲染（全站统一 0-5 口径） */
export const SPOT_GRADE_OPTIONS: readonly SpotGradeOption[] = [
  { value: 'CL', score: 5, label: '5分 · CL（全裂解）' },
  { value: '+++', score: 4, label: '4分 · +++（强裂解）' },
  { value: '++', score: 3, label: '3分 · ++（中等裂解）' },
  { value: '+', score: 2, label: '2分 · +（弱裂解）' },
  { value: '±', score: 1, label: '1分 · ±（临界裂解）' },
  { value: '-', score: 0, label: '0分 · -（无裂解）' },
]

/** 将外部传入的等级文本规范化为标准枚举；非法或空值返回 null */
export function normalizeSpotGrade(grade: unknown): SpotGrade | null {
  const cleaned = String(grade ?? '').trim()
  if (!cleaned) return null
  if (cleaned.toUpperCase() === 'CL') return 'CL'
  if (cleaned === '+/-' || cleaned === '±') return '±'
  return Object.prototype.hasOwnProperty.call(SPOT_GRADE_SCORE_MAP, cleaned)
    ? (cleaned as SpotGrade)
    : null
}

/** 等级转裂解评分；无法识别时返回 null */
export function spotGradeToScore(grade: unknown): number | null {
  const normalized = normalizeSpotGrade(grade)
  if (!normalized) return null
  const score = SPOT_GRADE_SCORE_MAP[normalized]
  return typeof score === 'number' ? score : null
}

/** 裂解评分回推对应等级（0-5 一一对应） */
export function scoreToSpotGrade(score: unknown): SpotGrade {
  const num = Number(score)
  if (!Number.isFinite(num)) return '-'
  if (num >= 5) return 'CL'
  if (num >= 4) return '+++'
  if (num >= 3) return '++'
  if (num >= 2) return '+'
  if (num >= 1) return '±'
  return '-'
}

/** 等级展示文本（含评分），用于徽标悬浮与列表回显 */
export function formatSpotGrade(grade: unknown): string {
  const normalized = normalizeSpotGrade(grade)
  if (!normalized) return '-'
  const score = spotGradeToScore(normalized)
  return score === null ? normalized : `${normalized}（评分 ${score}）`
}

/** 判定测定记录是否具备实际裂解能力（0 分 '-' 且无正 EOP 视为无裂解） */
export function isLyticAssay(item: {
  is_lytic?: boolean | null
  lysis_score?: number | null
  eop?: number | null
  spot_grade?: string | null
}): boolean {
  if (typeof item.is_lytic === 'boolean') return item.is_lytic
  if (typeof item.lysis_score === 'number' && Number.isFinite(item.lysis_score) && item.lysis_score > 0) {
    return true
  }
  if (typeof item.eop === 'number' && Number.isFinite(item.eop) && item.eop > 0) {
    return true
  }
  if (item.lysis_score === null || item.lysis_score === undefined) {
    const score = spotGradeToScore(item.spot_grade)
    if (score !== null && score > 0) return true
  }
  return false
}
