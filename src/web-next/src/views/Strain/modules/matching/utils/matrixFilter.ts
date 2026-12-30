/**
 * 二维配型矩阵的行/列搜索、区间解析、勾选合并与「仅展示已勾选」纯函数工具。
 */
import type { NormalizedGenomicSample } from '../composables/useMatchingWorkspace'
import { compareCodeText, matchesVisibleTextToken, type RangePickerRecord } from './rangePicker'

export interface MatrixAxisItem {
  index: number
  id: string
  label: string
  species?: string
}

export interface ParsedCodeInterval {
  start: string
  end: string
  prefix: string | null
  startNum: number | null
  endNum: number | null
}

export interface MatrixSearchToken {
  raw: string
  lower: string
  range: ParsedCodeInterval | null
}

export type SelectedOnlyScope = 'inactive' | 'both' | 'phage_only' | 'host_only' | 'none'

export type MatrixEmptyReason =
  | 'none'
  | 'no_selection'
  | 'search_no_match'
  | 'selection_search_mismatch'

export interface ResolveVisibleMatrixParams {
  phageItems: MatrixAxisItem[]
  hostItems: MatrixAxisItem[]
  phageQuery: string
  hostQuery: string
  selectedPhageIds: ReadonlySet<string>
  selectedHostIds: ReadonlySet<string>
  showSelectedOnly: boolean
}

export interface ResolvedVisibleMatrix {
  searchedPhageIndices: number[]
  searchedHostIndices: number[]
  visiblePhageIndices: number[]
  visibleHostIndices: number[]
  activeSelectedPhageCount: number
  activeSelectedHostCount: number
  hiddenSelectedPhageBySearch: number
  hiddenSelectedHostBySearch: number
  selectedOnlyScope: SelectedOnlyScope
  emptyReason: MatrixEmptyReason
}

function splitPrefixAndNumber(code: string): { prefix: string; num: number; width: number } | null {
  const match = code.match(/^(.*?)(\d+)$/)
  if (!match || match[1] === undefined || match[2] === undefined) return null
  return {
    prefix: match[1].toUpperCase(),
    num: Number(match[2]),
    width: match[2].length,
  }
}

function buildCodeInterval(rawStart: string, rawEnd: string): ParsedCodeInterval | null {
  const startTrim = rawStart.trim().toUpperCase()
  const endTrim = rawEnd.trim().toUpperCase()
  if (!startTrim || !endTrim) return null

  if (/^\d+$/.test(startTrim) && /^\d+$/.test(endTrim)) {
    const n1 = Number(startTrim)
    const n2 = Number(endTrim)
    const low = Math.min(n1, n2)
    const high = Math.max(n1, n2)
    return {
      start: n1 <= n2 ? startTrim : endTrim,
      end: n1 <= n2 ? endTrim : startTrim,
      prefix: '',
      startNum: low,
      endNum: high,
    }
  }

  const startParts = splitPrefixAndNumber(startTrim)
  let resolvedEnd = endTrim
  if (startParts && /^\d+$/.test(endTrim)) {
    resolvedEnd = `${startParts.prefix}${endTrim.padStart(startParts.width, '0')}`
  }

  const endParts = splitPrefixAndNumber(resolvedEnd)
  if (startParts && endParts && startParts.prefix === endParts.prefix && startParts.prefix !== '') {
    const low = Math.min(startParts.num, endParts.num)
    const high = Math.max(startParts.num, endParts.num)
    const lowCode = startParts.num <= endParts.num ? startTrim : resolvedEnd
    const highCode = startParts.num <= endParts.num ? resolvedEnd : startTrim
    return {
      start: lowCode,
      end: highCode,
      prefix: startParts.prefix,
      startNum: low,
      endNum: high,
    }
  }

  const ordered = compareCodeText(startTrim, resolvedEnd) <= 0
  return {
    start: ordered ? startTrim : resolvedEnd,
    end: ordered ? resolvedEnd : startTrim,
    prefix: null,
    startNum: null,
    endNum: null,
  }
}

/**
 * 仅对明确的区间表达解析为范围，避免把 KP-101 / KP-Refractory 这类含连字符编号误判为区间。
 */
function parseTokenRange(token: string): ParsedCodeInterval | null {
  const explicitSep = /\s*(?:~|～|至|到)\s*/
  if (explicitSep.test(token)) {
    const parts = token.split(explicitSep).filter(Boolean)
    if (parts.length !== 2 || !parts[0] || !parts[1]) return null
    return buildCodeInterval(parts[0], parts[1])
  }

  if (!token.includes('-')) return null

  // 情况 0：纯数字序号区间，如 1-10、05-16
  const pureDigitsMatch = token.match(/^(\d+)-(\d+)$/)
  if (pureDigitsMatch && pureDigitsMatch[1] && pureDigitsMatch[2]) {
    return buildCodeInterval(pureDigitsMatch[1], pureDigitsMatch[2])
  }

  // 情况 1：<前缀+数字>-<纯数字>，如 HJPV0001-10、KP-101-105
  const shortEndMatch = token.match(/^(.+?\d+)-(\d+)$/)
  if (shortEndMatch && shortEndMatch[1] && shortEndMatch[2]) {
    const leftParts = splitPrefixAndNumber(shortEndMatch[1])
    if (leftParts && leftParts.prefix !== '') {
      return buildCodeInterval(shortEndMatch[1], shortEndMatch[2])
    }
  }

  // 情况 2：同前缀两端均以数字结尾，如 HJPV0001-HJPV0010、KP-101-KP-105
  for (let i = 1; i < token.length - 1; i += 1) {
    if (token[i] !== '-') continue
    const left = token.slice(0, i)
    const right = token.slice(i + 1)
    const leftParts = splitPrefixAndNumber(left)
    const rightParts = splitPrefixAndNumber(right)
    if (
      leftParts &&
      rightParts &&
      leftParts.prefix !== '' &&
      leftParts.prefix === rightParts.prefix
    ) {
      return buildCodeInterval(left, right)
    }
  }

  return null
}

export function parseMatrixSearchTokens(query: string): MatrixSearchToken[] {
  const cleaned = query.trim()
  if (!cleaned) return []
  const rawTokens = cleaned
    .split(/[,，;；\s]+/)
    .map((part) => part.trim())
    .filter(Boolean)
  const seen = new Set<string>()
  const tokens: MatrixSearchToken[] = []
  for (const raw of rawTokens) {
    const lower = raw.toLowerCase()
    if (seen.has(lower)) continue
    seen.add(lower)
    tokens.push({
      raw,
      lower,
      range: parseTokenRange(raw),
    })
  }
  return tokens
}

function matchesCodeInterval(labelUpper: string, range: ParsedCodeInterval): boolean {
  if (range.prefix !== null && range.startNum !== null && range.endNum !== null) {
    const parts = splitPrefixAndNumber(labelUpper)
    if (!parts) return false
    if (range.prefix !== '' && parts.prefix !== range.prefix) return false
    return parts.num >= range.startNum && parts.num <= range.endNum
  }
  return compareCodeText(labelUpper, range.start) >= 0 && compareCodeText(labelUpper, range.end) <= 0
}

export function matchesMatrixSearch(item: MatrixAxisItem, tokens: MatrixSearchToken[]): boolean {
  if (tokens.length === 0) return true
  // 仅检索界面可见的编号/名称与物种名，严禁匹配隐藏数据库随机主键（如 rec_xxxx）导致误命中
  const visibleLabel = item.label.trim() || item.id.replace(/^ext:/i, '').trim()
  const visibleSpecies = (item.species ?? '').trim()
  const labelUpper = visibleLabel.toUpperCase()

  return tokens.some((token) => {
    if (matchesVisibleTextToken(visibleLabel, token.lower)) {
      return true
    }
    if (visibleSpecies !== '' && !/^\d+$/.test(token.lower) && matchesVisibleTextToken(visibleSpecies, token.lower)) {
      return true
    }
    if (token.range) {
      return matchesCodeInterval(labelUpper, token.range)
    }
    return false
  })
}

export function filterMatrixAxisIndices(items: MatrixAxisItem[], query: string): number[] {
  const tokens = parseMatrixSearchTokens(query)
  if (tokens.length === 0) {
    return items.map((item) => item.index)
  }
  const matched: number[] = []
  for (const item of items) {
    if (matchesMatrixSearch(item, tokens)) {
      matched.push(item.index)
    }
  }
  return matched
}

export function mergeAxisSelection(
  currentIds: readonly string[],
  targetIds: readonly string[],
  mode: 'add' | 'remove' | 'toggle_all'
): string[] {
  if (targetIds.length === 0) return [...currentIds]
  const currentSet = new Set(currentIds)
  const targetSet = new Set(targetIds)

  if (mode === 'remove') {
    return currentIds.filter((id) => !targetSet.has(id))
  }
  if (mode === 'add') {
    const next = [...currentIds]
    for (const id of targetIds) {
      if (!currentSet.has(id)) {
        currentSet.add(id)
        next.push(id)
      }
    }
    return next
  }

  const allAlreadySelected = targetIds.every((id) => currentSet.has(id))
  if (allAlreadySelected) {
    return currentIds.filter((id) => !targetSet.has(id))
  }
  const next = [...currentIds]
  for (const id of targetIds) {
    if (!currentSet.has(id)) {
      currentSet.add(id)
      next.push(id)
    }
  }
  return next
}

export function resolveVisibleMatrixIndices(
  params: ResolveVisibleMatrixParams
): ResolvedVisibleMatrix {
  const {
    phageItems,
    hostItems,
    phageQuery,
    hostQuery,
    selectedPhageIds,
    selectedHostIds,
    showSelectedOnly,
  } = params

  const searchedPhageIndices = filterMatrixAxisIndices(phageItems, phageQuery)
  const searchedHostIndices = filterMatrixAxisIndices(hostItems, hostQuery)

  const activeSelectedPhageIndices = phageItems
    .filter((item) => selectedPhageIds.has(item.id))
    .map((item) => item.index)
  const activeSelectedHostIndices = hostItems
    .filter((item) => selectedHostIds.has(item.id))
    .map((item) => item.index)

  const activeSelectedPhageCount = activeSelectedPhageIndices.length
  const activeSelectedHostCount = activeSelectedHostIndices.length

  const searchedPhageSet = new Set(searchedPhageIndices)
  const searchedHostSet = new Set(searchedHostIndices)
  const hiddenSelectedPhageBySearch = activeSelectedPhageIndices.filter(
    (idx) => !searchedPhageSet.has(idx)
  ).length
  const hiddenSelectedHostBySearch = activeSelectedHostIndices.filter(
    (idx) => !searchedHostSet.has(idx)
  ).length

  if (!showSelectedOnly) {
    const emptyReason: MatrixEmptyReason =
      searchedPhageIndices.length === 0 || searchedHostIndices.length === 0
        ? 'search_no_match'
        : 'none'
    return {
      searchedPhageIndices,
      searchedHostIndices,
      visiblePhageIndices: searchedPhageIndices,
      visibleHostIndices: searchedHostIndices,
      activeSelectedPhageCount,
      activeSelectedHostCount,
      hiddenSelectedPhageBySearch,
      hiddenSelectedHostBySearch,
      selectedOnlyScope: 'inactive',
      emptyReason,
    }
  }

  if (activeSelectedPhageCount === 0 && activeSelectedHostCount === 0) {
    return {
      searchedPhageIndices,
      searchedHostIndices,
      visiblePhageIndices: [],
      visibleHostIndices: [],
      activeSelectedPhageCount,
      activeSelectedHostCount,
      hiddenSelectedPhageBySearch: 0,
      hiddenSelectedHostBySearch: 0,
      selectedOnlyScope: 'none',
      emptyReason: 'no_selection',
    }
  }

  const filterPhageBySelection = activeSelectedPhageCount > 0
  const filterHostBySelection = activeSelectedHostCount > 0
  const selectedOnlyScope: SelectedOnlyScope =
    filterPhageBySelection && filterHostBySelection
      ? 'both'
      : filterPhageBySelection
        ? 'phage_only'
        : 'host_only'

  const visiblePhageIndices = filterPhageBySelection
    ? searchedPhageIndices.filter((idx) => {
        const item = phageItems[idx]
        return item ? selectedPhageIds.has(item.id) : false
      })
    : searchedPhageIndices

  const visibleHostIndices = filterHostBySelection
    ? searchedHostIndices.filter((idx) => {
        const item = hostItems[idx]
        return item ? selectedHostIds.has(item.id) : false
      })
    : searchedHostIndices

  let emptyReason: MatrixEmptyReason = 'none'
  if (visiblePhageIndices.length === 0 || visibleHostIndices.length === 0) {
    const phageMismatch =
      filterPhageBySelection && visiblePhageIndices.length === 0 && hiddenSelectedPhageBySearch > 0
    const hostMismatch =
      filterHostBySelection && visibleHostIndices.length === 0 && hiddenSelectedHostBySearch > 0
    emptyReason = phageMismatch || hostMismatch ? 'selection_search_mismatch' : 'search_no_match'
  }

  return {
    searchedPhageIndices,
    searchedHostIndices,
    visiblePhageIndices,
    visibleHostIndices,
    activeSelectedPhageCount,
    activeSelectedHostCount,
    hiddenSelectedPhageBySearch,
    hiddenSelectedHostBySearch,
    selectedOnlyScope,
    emptyReason,
  }
}

export function buildMatrixRangePickerRecords(
  items: readonly MatrixAxisItem[],
  readinessById: Record<string, NormalizedGenomicSample>
): RangePickerRecord[] {
  return items.map((item) => {
    const readiness = readinessById[item.id]
    const readinessTag =
      readiness?.readinessLevel === 'full'
        ? { tagText: 'WGS', tagTone: 'success' as const }
        : readiness?.readinessLevel === 'sequence_only'
          ? { tagText: '序列', tagTone: 'info' as const }
          : {}
    return {
      id: item.id,
      name: item.label,
      sampleCode: item.label,
      species: item.species || readiness?.species || '',
      ...readinessTag,
    }
  })
}
