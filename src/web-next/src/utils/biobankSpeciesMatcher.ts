import type { StrainRecord } from '../stores/strain'

export const UNKNOWN_SPECIES_KEY = '__unknown__'
export const UNKNOWN_SPECIES_LABEL = '未标注种属'

export interface SpeciesFilterOption {
  key: string
  label: string
  count: number
  isMatched: boolean
}

export interface TargetSpeciesResolution {
  options: SpeciesFilterOption[]
  defaultKey: string
  matchedLabel: string
  prefixLabelMap: Map<string, string>
}

interface MutableGroup {
  key: string
  label: string
  count: number
  prefixPairs: Set<string>
  isMatched: boolean
}

/**
 * 从标准菌株/噬菌体编号提取「地域/项目 + 种属」配对编码，例如：
 * SMBS0015 / SMPS0001 -> SM:S；HJBV0001 / HJPV0001 -> HJ:V；YLBE0013 / YLPE0001 -> YL:E。
 */
export function extractGenusCodePair(raw: string | null | undefined): string | null {
  const cleaned = String(raw || '').trim()
  if (!cleaned) return null
  const match = /^([A-Za-z]{2})[BP]([A-Za-z])\d/i.exec(cleaned)
  if (!match) return null
  return `${match[1]!.toUpperCase()}:${match[2]!.toUpperCase()}`
}

/** 归一化样本物种名称：剥离“噬菌体 / phage”后缀以便与宿主菌种属互相匹配 */
export function normalizeHostSpeciesName(raw: string | null | undefined): string {
  const cleaned = String(raw || '').trim()
  if (!cleaned) return ''
  const zhStripped = cleaned
    .replace(/(?:烈性噬菌体|温和噬菌体|溶解性噬菌体|裂解性噬菌体|噬菌体|病毒)+$/u, '')
    .trim()
  const enStripped = zhStripped
    .replace(/\s+(?:bacteriophage|phage)(?:\s+.*)?$/i, '')
    .trim()
  return enStripped || cleaned
}

function buildPrefixLabelMap(records: readonly StrainRecord[]): Map<string, string> {
  const counts = new Map<string, Map<string, number>>()
  for (const record of records) {
    const pair = extractGenusCodePair(record.sampleCode || record.name)
    const norm = normalizeHostSpeciesName(record.species)
    if (!pair || !norm) continue
    let labelMap = counts.get(pair)
    if (!labelMap) {
      labelMap = new Map<string, number>()
      counts.set(pair, labelMap)
    }
    labelMap.set(norm, (labelMap.get(norm) || 0) + 1)
  }

  const resolved = new Map<string, string>()
  for (const [pair, labelMap] of counts.entries()) {
    let bestLabel = ''
    let bestCount = -1
    for (const [label, cnt] of labelMap.entries()) {
      if (cnt > bestCount) {
        bestCount = cnt
        bestLabel = label
      }
    }
    if (bestLabel) {
      resolved.set(pair, bestLabel)
    }
  }
  return resolved
}

export function resolveRecordSpeciesKey(
  record: StrainRecord,
  prefixLabelMap: ReadonlyMap<string, string>
): { key: string; label: string; prefixPair: string | null } {
  const pair = extractGenusCodePair(record.sampleCode || record.name)
  const norm = normalizeHostSpeciesName(record.species)
  if (norm) {
    return { key: norm, label: norm, prefixPair: pair }
  }
  if (pair) {
    const mapped = prefixLabelMap.get(pair)
    if (mapped) {
      return { key: mapped, label: mapped, prefixPair: pair }
    }
    const fallbackLabel = pair.replace(':', '·')
    return { key: `code:${pair}`, label: `${fallbackLabel}（编码推算）`, prefixPair: pair }
  }
  return { key: UNKNOWN_SPECIES_KEY, label: UNKNOWN_SPECIES_LABEL, prefixPair: null }
}

function isLooseSpeciesMatch(anchorNorm: string, groupLabel: string): boolean {
  if (!anchorNorm || !groupLabel) return false
  const a = anchorNorm.toLowerCase()
  const b = groupLabel.toLowerCase()
  if (a === b) return true
  if (a.length < 3 || b.length < 3) return false
  return b.startsWith(`${a} `) || a.startsWith(`${b} `)
}

/**
 * 构建候选池的种属筛选项，并根据发起对象自动匹配默认种属（对应种属无数据时回落全部）。
 */
export function buildTargetSpeciesOptions(
  targetPool: readonly StrainRecord[],
  anchorRecord: StrainRecord | null,
  anchorFallbackName?: string
): TargetSpeciesResolution {
  const combinedForMap = anchorRecord ? [...targetPool, anchorRecord] : targetPool
  const prefixLabelMap = buildPrefixLabelMap(combinedForMap)
  const groups = new Map<string, MutableGroup>()

  for (const record of targetPool) {
    const info = resolveRecordSpeciesKey(record, prefixLabelMap)
    let group = groups.get(info.key)
    if (!group) {
      group = {
        key: info.key,
        label: info.label,
        count: 0,
        prefixPairs: new Set<string>(),
        isMatched: false,
      }
      groups.set(info.key, group)
    }
    group.count += 1
    if (info.prefixPair) {
      group.prefixPairs.add(info.prefixPair)
    }
  }

  const anchorPrefix = extractGenusCodePair(
    anchorRecord?.sampleCode || anchorRecord?.name || anchorFallbackName
  )
  const anchorNorm = normalizeHostSpeciesName(anchorRecord?.species)

  const allGroups = [...groups.values()]
  let matchedGroup: MutableGroup | undefined
  if (anchorPrefix) {
    matchedGroup = allGroups.find((g) => g.prefixPairs.has(anchorPrefix))
  }
  if (!matchedGroup && anchorNorm) {
    const anchorLower = anchorNorm.toLowerCase()
    matchedGroup = allGroups.find((g) => g.label.toLowerCase() === anchorLower)
  }
  if (!matchedGroup && anchorNorm) {
    matchedGroup = allGroups.find(
      (g) => g.key !== UNKNOWN_SPECIES_KEY && isLooseSpeciesMatch(anchorNorm, g.label)
    )
  }

  if (matchedGroup) {
    matchedGroup.isMatched = true
  }

  const options: SpeciesFilterOption[] = allGroups
    .sort((a, b) => {
      if (a.isMatched !== b.isMatched) return a.isMatched ? -1 : 1
      if (a.key === UNKNOWN_SPECIES_KEY && b.key !== UNKNOWN_SPECIES_KEY) return 1
      if (b.key === UNKNOWN_SPECIES_KEY && a.key !== UNKNOWN_SPECIES_KEY) return -1
      return b.count - a.count || a.label.localeCompare(b.label, 'zh-Hans-CN')
    })
    .map((g) => ({
      key: g.key,
      label: g.label,
      count: g.count,
      isMatched: g.isMatched,
    }))

  return {
    options,
    defaultKey: matchedGroup ? matchedGroup.key : '',
    matchedLabel: matchedGroup ? matchedGroup.label : '',
    prefixLabelMap,
  }
}

export function recordMatchesSpeciesKey(
  record: StrainRecord,
  speciesKey: string,
  prefixLabelMap: ReadonlyMap<string, string>
): boolean {
  if (!speciesKey) return true
  return resolveRecordSpeciesKey(record, prefixLabelMap).key === speciesKey
}
