/**
 * lifestyleDisplay.ts - 泛基因组生活史四态与治疗生物安全三态统一展示工具
 *
 * 为全景图谱、多组学综合看板、鸡尾酒去冗余、Canvas/SVG 导出器提供单一可信源，
 * 避免各组件对 Lytic/Temperate/Uncertain/Unknown 及 AMR/VF 安全门控逻辑重复定义。
 */
import type { ArmsRaceEntry, LifestyleMarkerEntry, PhageLifestyleEntry } from '../types'

export type NormalizedLifestyle = 'Lytic' | 'Temperate' | 'Uncertain' | 'Unknown'
export type NormalizedSafetyStatus = 'safe' | 'caution' | 'risk'

export interface LifestyleDisplayMeta {
  code: NormalizedLifestyle
  shortLabel: string
  fullLabel: string
  strategyLabel: string
  badgeClass: string
  tableBadgeClass: string
  cocktailClass: string
  fillColor: string
}

export interface SafetyDisplayMeta {
  status: NormalizedSafetyStatus
  isSafe: boolean
  shortLabel: string
  fullLabel: string
  badgeClass: string
  pillClass: string
  fillColor: string
  reasonSummary: string
}

const LIFESTYLE_META_MAP: Record<NormalizedLifestyle, LifestyleDisplayMeta> = {
  Lytic: {
    code: 'Lytic',
    shortLabel: '烈性',
    fullLabel: '专性烈性 (Lytic)',
    strategyLabel: '标准吸附型',
    badgeClass: 'bg-lytic',
    tableBadgeClass: 'badge-lytic',
    cocktailClass: 'lytic',
    fillColor: '#10b981',
  },
  Uncertain: {
    code: 'Uncertain',
    shortLabel: '疑似',
    fullLabel: '疑似温和 (Uncertain)',
    strategyLabel: '疑似溶源/待核查',
    badgeClass: 'bg-uncertain',
    tableBadgeClass: 'badge-uncertain',
    cocktailClass: 'uncertain',
    fillColor: '#d97706',
  },
  Temperate: {
    code: 'Temperate',
    shortLabel: '温和',
    fullLabel: '温和型 (Temperate)',
    strategyLabel: '溶源整合型',
    badgeClass: 'bg-temperate',
    tableBadgeClass: 'badge-temperate',
    cocktailClass: 'temperate',
    fillColor: '#ea580c',
  },
  Unknown: {
    code: 'Unknown',
    shortLabel: '未知',
    fullLabel: '序列不全 (Unknown)',
    strategyLabel: '序列不全/待补充',
    badgeClass: 'bg-unknown',
    tableBadgeClass: 'badge-unknown',
    cocktailClass: 'unknown',
    fillColor: '#64748b',
  },
}

export function normalizeLifestyle(raw?: string | null): NormalizedLifestyle {
  const val = (raw || '').trim().toLowerCase()
  if (val === 'temperate') return 'Temperate'
  if (val === 'uncertain') return 'Uncertain'
  if (val === 'unknown') return 'Unknown'
  if (val === 'lytic') return 'Lytic'
  return 'Unknown'
}

export function getLifestyleMeta(raw?: string | null): LifestyleDisplayMeta {
  return LIFESTYLE_META_MAP[normalizeLifestyle(raw)]
}

export function resolveAmrCount(life?: PhageLifestyleEntry | null, armsRace?: ArmsRaceEntry | null): number {
  const fromLife = typeof life?.amr_count === 'number' ? life.amr_count : 0
  const fromArms = typeof armsRace?.amr_count === 'number' ? armsRace.amr_count : 0
  return Math.max(fromLife, fromArms)
}

export function resolveVfCount(life?: PhageLifestyleEntry | null, armsRace?: ArmsRaceEntry | null): number {
  const fromLife = typeof life?.vf_count === 'number' ? life.vf_count : 0
  const fromArms = typeof armsRace?.vf_count === 'number' ? armsRace.vf_count : 0
  return Math.max(fromLife, fromArms)
}

export function resolveSafetyStatus(
  life?: PhageLifestyleEntry | null,
  armsRace?: ArmsRaceEntry | null
): NormalizedSafetyStatus {
  if (!life) return 'caution'
  const code = normalizeLifestyle(life.lifestyle)
  const amr = resolveAmrCount(life, armsRace)
  const vf = resolveVfCount(life, armsRace)
  const hasBiologicalRisk =
    amr > 0 ||
    vf > 0 ||
    Boolean(life.has_toxin) ||
    Boolean(life.has_integrase) ||
    code === 'Temperate'

  if (life.safety_status === 'risk' || hasBiologicalRisk) return 'risk'
  if (life.safety_status === 'caution' || code === 'Uncertain' || code === 'Unknown') return 'caution'
  if (life.is_safe_for_therapy === false) return 'risk'
  if (code === 'Lytic' && amr === 0 && vf === 0) return 'safe'
  return 'caution'
}

export function getSafetyMeta(
  life?: PhageLifestyleEntry | null,
  armsRace?: ArmsRaceEntry | null
): SafetyDisplayMeta {
  const status = resolveSafetyStatus(life, armsRace)
  const code = normalizeLifestyle(life?.lifestyle)
  const amr = resolveAmrCount(life, armsRace)
  const vf = resolveVfCount(life, armsRace)

  if (status === 'safe') {
    return {
      status: 'safe',
      isSafe: true,
      shortLabel: '安全',
      fullLabel: '安全合规',
      badgeClass: 'bg-safe',
      pillClass: 'pill-safe',
      fillColor: '#0284c7',
      reasonSummary: '专性烈性且未检出耐药 (AMR) 与毒力因子 (VF)',
    }
  }

  if (status === 'caution') {
    const label = code === 'Unknown' ? '待补充' : '需核查'
    const reason =
      life?.risk_reasons?.join('；') ||
      (code === 'Unknown' ? '基因组完整度不足，建议补全序列后再评估' : '检出转座/阻遏或截短整合信号，建议人工核查')
    return {
      status: 'caution',
      isSafe: false,
      shortLabel: '复核',
      fullLabel: label,
      badgeClass: 'bg-caution',
      pillClass: 'pill-caution',
      fillColor: '#d97706',
      reasonSummary: reason,
    }
  }

  const hasAmrOrVf = amr > 0 || vf > 0 || Boolean(life?.has_toxin)
  const hasLysogeny = code === 'Temperate' || Boolean(life?.has_integrase)
  let fullLabel = '存在生物安全风险'
  if (hasLysogeny && hasAmrOrVf) {
    fullLabel = '溶原+毒力/耐药风险'
  } else if (hasLysogeny) {
    fullLabel = '存在溶原风险'
  } else if (hasAmrOrVf) {
    fullLabel = '检出 AMR/毒力基因'
  }

  const reason =
    life?.risk_reasons?.join('；') ||
    life?.explanation ||
    '存在温和溶原元件、耐药基因或毒力因子，严禁直接用于临床治疗'

  return {
    status: 'risk',
    isSafe: false,
    shortLabel: '警示',
    fullLabel,
    badgeClass: 'bg-risk',
    pillClass: 'pill-risk',
    fillColor: '#f43f5e',
    reasonSummary: reason,
  }
}

function formatMarkerLine(marker: LifestyleMarkerEntry): string {
  const locus = marker.locus_tag || '-'
  const product = marker.product || '-'
  const lenSuffix = typeof marker.length_aa === 'number' && marker.length_aa > 0 ? ` (${marker.length_aa} aa)` : ''
  return `- ${locus}: ${product}${lenSuffix}`
}

export function buildLifestyleTooltip(life?: PhageLifestyleEntry | null): string {
  if (!life) return '暂无该样本生活史注释数据'
  const meta = getLifestyleMeta(life.lifestyle)
  const parts: string[] = [meta.fullLabel]
  if (life.explanation) {
    parts.push(life.explanation)
  }
  const markers = Array.isArray(life.markers) ? life.markers : []
  if (markers.length > 0) {
    parts.push('触发证据基因:\n' + markers.slice(0, 5).map(formatMarkerLine).join('\n'))
  }
  return parts.join('\n')
}

export function buildSafetyTooltip(
  life?: PhageLifestyleEntry | null,
  armsRace?: ArmsRaceEntry | null
): string {
  const safety = getSafetyMeta(life, armsRace)
  const amr = resolveAmrCount(life, armsRace)
  const vf = resolveVfCount(life, armsRace)
  const parts: string[] = [
    `治疗安全评级: ${safety.fullLabel}`,
    `耐药基因 (AMR): ${amr} 个 | 毒力因子 (VF): ${vf} 个`,
    safety.reasonSummary,
  ]
  const markers = Array.isArray(life?.markers) ? life.markers : []
  if (markers.length > 0) {
    parts.push('关键位点:\n' + markers.slice(0, 4).map(formatMarkerLine).join('\n'))
  }
  return parts.join('\n')
}
