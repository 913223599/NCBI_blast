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
    add(label, genusMap[label] || '其他', Number(countMap[label] ?? 0))
  }
  for (const item of fallback ?? []) {
    add(item.species, item.genus_code || '其他', Number(item.total_hosts ?? 0))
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
