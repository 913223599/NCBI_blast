/**
 * 菌株 / 噬菌体范围选株器的纯函数工具：自然排序、属码解析、属/种分组与筛选、编号区间解析。
 */
import type { GenusOption } from '../components/GenusFilterSelect.vue'

export interface RangePickerRecord {
  id: string
  name: string
  sampleCode?: string
  species: string
  strain?: string
  accession?: string
  codeGenus?: string
  /** 可选附加信息（如单株覆盖数） */
  metaText?: string
  /** 可选状态短标签（如「难治」） */
  tagText?: string
  tagTone?: 'danger' | 'info' | 'success'
}

export function recordLabel(record: { name: string; sampleCode?: string }): string {
  return record.sampleCode || record.name
}

export function compareRecordCode(a: { name: string; sampleCode?: string }, b: { name: string; sampleCode?: string }): number {
  const codeA = String(a.sampleCode || a.name || '').trim()
  const codeB = String(b.sampleCode || b.name || '').trim()
  return codeA.localeCompare(codeB, 'zh-Hans-CN', { numeric: true, sensitivity: 'base' })
}

/** 属码：优先用台账 codeGenus，其次取编号前缀（SMPS0001 -> SMPS、HJBV0001 -> HJBV） */
export function genusOf(record: Pick<RangePickerRecord, 'name' | 'sampleCode' | 'codeGenus'>): string {
  if (record.codeGenus && String(record.codeGenus).trim()) {
    return String(record.codeGenus).trim().toUpperCase()
  }
  const code = (record.sampleCode || record.name || '').toUpperCase()
  const match = code.match(/^([A-Z]{2,6})/)
  return match?.[1] ?? '其他'
}

/** 属/种筛选：选属=整属，选种=仅该种；都为空=全部 */
export function matchesGenusFilter(
  record: Pick<RangePickerRecord, 'name' | 'sampleCode' | 'species' | 'codeGenus'>,
  genera: string[],
  speciesNames: string[]
): boolean {
  if (genera.length === 0 && speciesNames.length === 0) return true
  if (genera.includes(genusOf(record))) return true
  return Boolean(record.species && speciesNames.includes(record.species))
}

function normalizeDigitSegment(digits: string): string {
  return digits.replace(/^0+/, '') || '0'
}

/**
 * 对单个可见文本字段执行精准检索：
 * - 纯数字查询（如 "05"、"16"、"0002"）：仅当文本中的独立数字段按数值相等时命中，
 *   避免补零拼接错位（如 "05" 误命中 "HJBV0050"）或跨位包含（如 "16" 误命中 "HJPV0160"）。
 * - 非纯数字查询：执行严格按顺序的大小写不敏感连续子串匹配。
 */
export function matchesVisibleTextToken(text: string, tokenLower: string): boolean {
  if (!text || !tokenLower) return false
  if (/^\d+$/.test(tokenLower)) {
    const targetDigits = normalizeDigitSegment(tokenLower)
    const segments = text.match(/\d+/g)
    if (!segments) return false
    return segments.some((seg) => normalizeDigitSegment(seg) === targetDigits)
  }
  return text.toLowerCase().includes(tokenLower)
}

export function filterPickerRecords(records: RangePickerRecord[], keyword: string): RangePickerRecord[] {
  const q = keyword.trim().toLowerCase()
  if (!q) return records
  const isPureDigits = /^\d+$/.test(q)
  return records.filter((r) => {
    const primaryFields = [r.name, r.sampleCode, r.species, r.strain, r.accession]
    const fields = isPureDigits ? primaryFields : [...primaryFields, r.metaText]
    return fields.filter(Boolean).some((v) => matchesVisibleTextToken(String(v), q))
  })
}

export function buildGenusGroups(records: RangePickerRecord[]): GenusOption[] {
  const map = new Map<string, GenusOption>()
  for (const record of records) {
    const code = genusOf(record)
    const entry = map.get(code) ?? { code, count: 0, species: [] }
    entry.count += 1
    const speciesName = (record.species || '').trim()
    if (speciesName) {
      const existing = entry.species.find((item) => item.name === speciesName)
      if (existing) existing.count += 1
      else entry.species.push({ name: speciesName, count: 1 })
    }
    map.set(code, entry)
  }
  for (const group of map.values()) {
    group.species.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
  }
  return [...map.values()].sort((a, b) => a.code.localeCompare(b.code))
}

export function compareCodeText(a: string, b: string): number {
  const ma = a.match(/^(.*?)(\d+)$/)
  const mb = b.match(/^(.*?)(\d+)$/)
  if (ma && mb && (ma[1] ?? '').toUpperCase() === (mb[1] ?? '').toUpperCase()) {
    return Number(ma[2] ?? 0) - Number(mb[2] ?? 0)
  }
  return a.localeCompare(b)
}

/** 解析编号区间：优先用 `~`/`～`/`至`/`到` 分隔，其次用 `-`；第二段可只写数字（如 HJBV0001-10）。 */
export function parseCodeRange(text: string): { start: string; end: string } | null {
  const cleaned = text.trim()
  if (!cleaned) return null
  const explicitSep = /\s*(?:~|～|至|到)\s*/.test(cleaned)
  const parts = explicitSep
    ? cleaned.split(/\s*(?:~|～|至|到)\s*/).filter(Boolean)
    : cleaned.split(/\s*-\s*/).filter(Boolean)
  const first = parts[0]
  if (!first) return null
  if (parts.length === 1) return { start: first.toUpperCase(), end: first.toUpperCase() }
  if (parts.length !== 2) return null
  const second = parts[1]
  if (!second) return null
  const firstMatch = first.match(/^(.*?)(\d+)$/)
  const secondDigits = second.match(/^(\d+)$/)
  const start = first.toUpperCase()
  let end = second.toUpperCase()
  if (
    firstMatch &&
    secondDigits &&
    firstMatch[1] !== undefined &&
    firstMatch[2] !== undefined &&
    secondDigits[1] !== undefined
  ) {
    end = `${firstMatch[1]}${secondDigits[1].padStart(firstMatch[2].length, '0')}`.toUpperCase()
  }
  return { start, end }
}
