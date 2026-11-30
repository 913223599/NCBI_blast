/**
 * pangenomeVariants.ts - 泛基因组学变异形态探测与功能分类计算引擎
 * 提供全基因组同源基因家族众数长度计算、微观变异类型判别、氨基酸差异分析及分类归一化。
 */
import {
  CATEGORY_ALIAS_MAP,
  FUNCTIONAL_CATEGORIES,
  normalizeCategoryName,
  resolveFeatureCategory,
} from '../../../../../utils/genomeTrackKernel'
import type { GenePresenceEntry, OrthologCluster } from '../types'

export { CATEGORY_ALIAS_MAP, normalizeCategoryName }

export interface ClusterVariantInfo {
  type: 'conserved' | 'truncated' | 'extended' | 'absent'
  className: string
  title: string
  style: Record<string, string>
  variantLabel: string
}

export interface AminoAcidVariationResult {
  type: 'baseline' | 'identical' | 'deletion' | 'insertion' | 'absent'
  badgeText: string
  badgeClass: string
  diffDetail: string
  lengthDelta: number
}

export const CATEGORY_ORDER: Record<string, number> = {
  'Tail & Host Interaction': 1,
  Lysis: 2,
  'Defense & Host Interaction': 3,
  'Head & Packaging': 4,
  'Integration & Excision': 5,
  'Replication & Repair': 6,
  'Transcription & Regulation': 7,
  'Metabolism & AMG': 8,
  'Other Functional': 9,
  Hypothetical: 10
}

export const CATEGORY_CHINESE_MAP: Record<string, string> = {
  'Head & Packaging': '头部与衣壳包装',
  'Tail & Host Interaction': '尾部与尾丝吸附',
  Lysis: '宿主裂解系统',
  'Defense & Host Interaction': '宿主防御与互作',
  'Integration & Excision': '溶原整合与切除',
  'Replication & Repair': 'DNA复制与重组修复',
  'Transcription & Regulation': '转录调控与开关',
  'Metabolism & AMG': '辅助代谢基因',
  'Other Functional': '其他功能蛋白',
  Hypothetical: '假定蛋白与未表征'
}

export function getCategoryChinese(cat?: string): string {
  if (!cat) return '假定蛋白与未表征'
  const norm = normalizeCategoryName(cat)
  return CATEGORY_CHINESE_MAP[norm] || CATEGORY_CHINESE_MAP[cat] || cat
}

export function inferClusterCategory(c: OrthologCluster | null | undefined): string {
  if (!c) return 'Hypothetical'
  const prod = c.representative_product || c.representative_annotation?.product || c.cluster_name || ''
  const notes = c.notes || c.representative_annotation?.notes || ''
  return resolveFeatureCategory(c.category, prod, notes)
}

export function getCatColor(cat: string): string {
  const norm = normalizeCategoryName(cat)
  if (FUNCTIONAL_CATEGORIES[norm]) {
    return FUNCTIONAL_CATEGORIES[norm].color
  }
  return '#94a3b8'
}

export function getClusterConsensusLen(c: OrthologCluster | null | undefined): number {
  if (!c?.presence_map) return 0
  const lens: number[] = Object.values(c.presence_map)
    .map((m) => (m && typeof m === 'object' ? Number((m as GenePresenceEntry).length_aa || 0) : 0))
    .filter((l: number) => l > 0)
  if (lens.length === 0) return 0

  const counts: Record<number, number> = {}
  let maxCount = 0
  let modeLen = lens[0] || 0
  for (const l of lens) {
    counts[l] = (counts[l] || 0) + 1
    if (counts[l] > maxCount) {
      maxCount = counts[l]
      modeLen = l
    }
  }
  return modeLen
}

export function getClusterVariantInfo(
  c: OrthologCluster,
  rowId: string,
  precalculatedConsensusLen?: number,
  precalculatedCategory?: string
): ClusterVariantInfo {
  const rawItem = c.presence_map?.[rowId]
  if (!rawItem) {
    return {
      type: 'absent',
      className: '',
      title: '该样本缺失此 CDS',
      style: {},
      variantLabel: '缺失'
    }
  }
  const item: GenePresenceEntry = typeof rawItem === 'object' ? rawItem : {}

  const consensusLen = precalculatedConsensusLen ?? (c._consensusLen ?? getClusterConsensusLen(c))
  const len = Number(item.length_aa || 0)
  const effectiveCat = precalculatedCategory || c._inferredCategory || inferClusterCategory(c)
  const catColor = getCatColor(effectiveCat)

  // 1. 完全等长保守
  if (!consensusLen || len === consensusLen) {
    return {
      type: 'conserved',
      className: 'sq-conserved',
      title: `${c.group_id} (${effectiveCat}): ${c.representative_product || item.product || ''} · [等长保守] ${len} aa (与群体众数长度一致)`,
      style: {
        backgroundColor: catColor
      },
      variantLabel: '等长保守'
    }
  }

  const delta = len - consensusLen
  // 2. 缺失截短变异 (Truncated / Deletion)
  if (delta < 0) {
    const absDelta = Math.abs(delta)
    const pct = ((absDelta / consensusLen) * 100).toFixed(0)
    return {
      type: 'truncated',
      className: 'sq-truncated',
      title: `${c.group_id} (${effectiveCat}): ${c.representative_product || item.product || ''} · [序列截短] -${absDelta} aa (截短 ${pct}%，当前 ${len} aa / 众数 ${consensusLen} aa)`,
      style: {
        backgroundColor: catColor
      },
      variantLabel: `序列截短 (-${absDelta} aa)`
    }
  }

  // 3. 插入延长变异 (Extended / Insertion)
  const pct = ((delta / consensusLen) * 100).toFixed(0)
  return {
    type: 'extended',
    className: 'sq-extended',
    title: `${c.group_id} (${effectiveCat}): ${c.representative_product || item.product || ''} · [序列延伸] +${delta} aa (延伸 ${pct}%，当前 ${len} aa / 众数 ${consensusLen} aa)`,
    style: {
      backgroundColor: catColor
    },
    variantLabel: `序列延伸 (+${delta} aa)`
  }
}

export function getAminoAcidVariation(
  cluster: OrthologCluster | null | undefined,
  sid: string,
  baselineSid: string
): AminoAcidVariationResult {
  if (!cluster) {
    return { type: 'absent', badgeText: '缺失', badgeClass: 'var-absent', diffDetail: '—', lengthDelta: 0 }
  }

  const rawItem = cluster.presence_map?.[sid]
  const rawBaseItem = cluster.presence_map?.[baselineSid]
  const item: GenePresenceEntry | null = rawItem && typeof rawItem === 'object' ? rawItem : null
  const baseItem: GenePresenceEntry | null = rawBaseItem && typeof rawBaseItem === 'object' ? rawBaseItem : null

  // 1. 参考样本自身
  if (sid === baselineSid) {
    const len = item?.length_aa || 0
    return {
      type: 'baseline',
      badgeText: '[参考] 参照基准',
      badgeClass: 'var-baseline',
      diffDetail: `参考序列 (${len} aa)`,
      lengthDelta: 0
    }
  }

  // 2. 当前样本缺失此基因
  if (!item) {
    const baseLen = Number(baseItem?.length_aa || 0)
    return {
      type: 'absent',
      badgeText: '基因缺失',
      badgeClass: 'var-absent',
      diffDetail: baseLen ? `较参考株缺失该基因 (-${baseLen} aa)` : '该样本未检出此 CDS',
      lengthDelta: -baseLen
    }
  }

  const targetLen = Number(item.length_aa || 0)
  const baseLen = Number(baseItem?.length_aa || 0)

  // 3. 参考株缺失但当前株存在
  if (!baseItem || baseLen === 0) {
    return {
      type: 'identical',
      badgeText: '特有基因',
      badgeClass: 'var-present',
      diffDetail: `${targetLen} aa (参考株无对应同源基因)`,
      lengthDelta: targetLen
    }
  }

  const delta = targetLen - baseLen

  // 4. 缺失 / 截短 (Deletion / Truncation)
  if (delta < 0) {
    const absDelta = Math.abs(delta)
    const pct = ((absDelta / baseLen) * 100).toFixed(1)
    return {
      type: 'deletion',
      badgeText: `序列截短 (-${absDelta} aa)`,
      badgeClass: 'var-deletion',
      diffDetail: `较参考株截短 ${absDelta} aa (${pct}%)`,
      lengthDelta: delta
    }
  }

  // 5. 插入 / 延长 (Insertion / Extension)
  if (delta > 0) {
    const pct = ((delta / baseLen) * 100).toFixed(1)
    return {
      type: 'insertion',
      badgeText: `序列延伸 (+${delta} aa)`,
      badgeClass: 'var-insertion',
      diffDetail: `较参考株延伸 +${delta} aa (+${pct}%)`,
      lengthDelta: delta
    }
  }

  // 6. 等长同源 (Identical / Point Mutation candidate)
  return {
    type: 'identical',
    badgeText: '等长保守',
    badgeClass: 'var-identical',
    diffDetail: `长度一致 (${targetLen} aa) · 同源序列保守`,
    lengthDelta: 0
  }
}
