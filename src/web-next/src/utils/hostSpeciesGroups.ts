/**
 * 宿主物种 → 属表分组工具。
 * 输入后端返回的 available_species / species_genera / species_host_counts，
 * 输出按属码归类的分组，供筛选下拉与统计表使用。
 */
export interface SpeciesGroupItem {
  name: string
  count: number
}

export interface SpeciesGroup {
  code: string
  count: number
  species: SpeciesGroupItem[]
}

export function buildSpeciesGroups(
  labels: string[],
  genera: Record<string, string> | null | undefined,
  counts: Record<string, number> | null | undefined,
  fallback?: Array<{ species: string; genus_code?: string | null; total_hosts?: number }>
): SpeciesGroup[] {
  const genusMap = genera ?? {}
  const countMap = counts ?? {}
  const fallbackGenusMap = new Map<string, string>()
  const fallbackCountMap = new Map<string, number>()
  for (const item of fallback ?? []) {
    const name = (item.species || '').trim()
    if (!name) continue
    if (item.genus_code) fallbackGenusMap.set(name, item.genus_code)
    if (typeof item.total_hosts === 'number' && Number.isFinite(item.total_hosts)) {
      fallbackCountMap.set(name, item.total_hosts)
    }
  }
  const byCode = new Map<string, SpeciesGroup>()
  const seen = new Set<string>()

  const add = (name: string, code: string, count: number): void => {
    if (!name || seen.has(name)) return
    seen.add(name)
    const key = code || '其他'
    const group = byCode.get(key) ?? { code: key, count: 0, species: [] }
    group.count += count
    group.species.push({ name, count })
    byCode.set(key, group)
  }

  for (const label of labels) {
    const rawCount = countMap[label]
    const resolvedCount =
      rawCount !== undefined && Number.isFinite(Number(rawCount))
        ? Number(rawCount)
        : (fallbackCountMap.get(label) ?? 0)
    const resolvedGenus = genusMap[label] || fallbackGenusMap.get(label) || '其他'
    add(label, resolvedGenus, resolvedCount)
  }
  for (const item of fallback ?? []) {
    add(
      item.species,
      item.genus_code || genusMap[item.species] || '其他',
      Number(item.total_hosts ?? countMap[item.species] ?? 0)
    )
  }

  const groups = [...byCode.values()]
  for (const group of groups) {
    group.species.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
  }
  return groups.sort((a, b) => a.code.localeCompare(b.code))
}

/** 已选属码（该属下所有种都被选中时计入） */
export function selectedGenusCodes(groups: SpeciesGroup[], selected: string[]): string[] {
  const selectedSet = new Set(selected)
  return groups
    .filter((group) => group.species.length > 0 && group.species.every((item) => selectedSet.has(item.name)))
    .map((group) => group.code)
}

/** 编码多物种筛选值：若任意物种名含英文逗号则使用 JSON 数组，防止逗号拆分误伤。 */
export function encodeSpeciesFilter(values: string[]): string {
  const cleaned = values.map((item) => item.trim()).filter(Boolean)
  if (cleaned.length === 0) return ''
  if (cleaned.some((item) => item.includes(','))) {
    return JSON.stringify(cleaned)
  }
  return cleaned.join(',')
}

/** 解码多物种筛选值（兼容 JSON 数组与逗号分隔）。 */
export function decodeSpeciesFilter(raw: string | null | undefined): string[] {
  const text = (raw || '').trim()
  if (!text) return []
  if (text.startsWith('[') && text.endsWith(']')) {
    try {
      const parsed: unknown = JSON.parse(text)
      if (Array.isArray(parsed)) {
        return parsed.map((item) => String(item || '').trim()).filter(Boolean)
      }
    } catch {
      // 回落逗号分隔
    }
  }
  return text
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
}
