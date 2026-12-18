/**
 * 保藏载荷、台账记录与标签数据项之间的纯前端映射及双列排布辅助函数。
 */
import type {
  LabelElement,
  LabelPrintLayoutMode,
  LabelPrintRecord,
  LabelRepeatMode,
} from '../../../../../bridge/domains/biobankLabelPrint'
import type { LabelPrintPayload } from '../../../../../bridge/domains/biobankPreservation'
import type { StrainRecord } from '../../../../../stores/strain'
import { extractLogicalBoxName, parseTubeSlotLabels } from '../../../../../stores/strain/freezerNaming'
import { isPhageType, normalizeSampleType } from '../../../../../stores/strain/sampleTypeUtils'
import { formatTiterScientific } from '../../../../../utils/titerFormat'
import type { ComputedMediaSpec } from './mediaSpecs'
import { interpolateLabelText } from './canvasRenderer'

const CJK_RE = /[\u4e00-\u9fff]/
const PAREN_PAIR_RE = /^([^(（]+)[(（]([^)）]+)[)）]$/
const LATIN_TAIL_RE = /^(.+?[\u4e00-\u9fff])[\s(/|·-]+([A-Za-z][A-Za-z0-9.\-\s]+)\)?$/

export function splitSpeciesCnLatin(
  species = '',
  speciesCn = '',
  speciesLatin = ''
): { cn: string; latin: string } {
  const cn = String(speciesCn || '').trim()
  const latin = String(speciesLatin || '').trim()
  const raw = String(species || '').trim()

  if (cn && latin) return { cn, latin }
  if (!raw) return { cn, latin }

  if (!cn && !latin) {
    const mParen = PAREN_PAIR_RE.exec(raw)
    if (mParen) {
      const left = (mParen[1] || '').trim()
      const right = (mParen[2] || '').trim()
      if (CJK_RE.test(left) && !CJK_RE.test(right)) return { cn: left, latin: right }
      if (CJK_RE.test(right) && !CJK_RE.test(left)) return { cn: right, latin: left }
    }
    const mTail = LATIN_TAIL_RE.exec(raw)
    if (mTail) {
      return { cn: (mTail[1] || '').trim(), latin: (mTail[2] || '').trim() }
    }
    if (CJK_RE.test(raw)) return { cn: raw, latin: '' }
    return { cn: raw, latin: '' }
  }

  return {
    cn: cn || raw,
    latin: latin || (!CJK_RE.test(raw) && raw !== (cn || raw) ? raw : ''),
  }
}

export function buildPhageSubtitle(params: {
  host: string
  titer: string
  phageOriginalCode: string
  speciesLatin: string
}): string {
  if (params.host && params.titer) return `H:${params.host} T:${params.titer}`
  if (params.host) return `宿主:${params.host}`
  if (params.titer) return `效价:${params.titer}`
  if (params.phageOriginalCode) return params.phageOriginalCode
  return params.speciesLatin
}

function resolveRecordSampleType(rawType: string | undefined, sampleCode: string): string {
  const clean = String(rawType || '').trim()
  if (clean) return normalizeSampleType(clean)
  if (/^[A-Z]{2}P[A-Z]/i.test(sampleCode.trim())) return 'Phage'
  return 'Bacteria'
}

function formatSingleTubeLocation(boxCode: string, position: string, slot: string): string {
  const cleanSlot = String(slot || '').trim()
  const cleanBox = String(boxCode || '').trim()
  if (cleanBox && cleanSlot) {
    if (cleanSlot.toUpperCase().startsWith(cleanBox.toUpperCase())) return cleanSlot
    return `${cleanBox}-${cleanSlot}`
  }
  return cleanSlot || position || cleanBox
}

const PASSAGE_PREFIX_RE = /^[pP](\d+)$/

/**
 * 将样本代数规范化为 P1/P2 等形式；无有效代数（含库表默认 0）返回空串。
 */
export function formatPassageLabel(rawValue: unknown): string {
  const raw = String(rawValue ?? '').trim()
  if (!raw || raw === '0' || raw === '-' || raw.toLowerCase() === 'none') {
    return ''
  }
  if (/^\d+$/.test(raw)) {
    const num = parseInt(raw, 10)
    return num > 0 ? `P${num}` : ''
  }
  const matched = PASSAGE_PREFIX_RE.exec(raw)
  if (matched) {
    const num = parseInt(matched[1] || '0', 10)
    return num > 0 ? `P${num}` : ''
  }
  return raw
}

function pickPassageValue(...candidates: unknown[]): string {
  for (const cand of candidates) {
    const formatted = formatPassageLabel(cand)
    if (formatted) return formatted
  }
  return ''
}

export function preservationPayloadToLabelRecords(
  payload: LabelPrintPayload,
  expandTubes = true
): LabelPrintRecord[] {
  const records: LabelPrintRecord[] = []
  for (const job of payload.jobs || []) {
    const sampleCode = String(job.sample_code || '').trim()
    const sampleType = resolveRecordSampleType(job.sample_type, sampleCode)
    const isPhage = isPhageType(sampleType)
    const { cn, latin: rawLatin } = splitSpeciesCnLatin('', job.species_cn, job.species_latin)
    const displayName = cn || rawLatin || sampleCode
    const cleanLatin = rawLatin && rawLatin !== displayName ? rawLatin : ''
    const position = String(job.position || '').trim()
    const boxCode = extractLogicalBoxName(position, job.box_id || '')
    const phageOriginalCode = String(job.phage_original_code || (isPhage ? job.original_code : '') || '').trim()
    const originalCode = String(job.original_code || phageOriginalCode || '').trim()
    const initialHost = String(job.initial_host_code || '').trim()
    const optimalHost = String(job.optimal_host_code || '').trim()
    const hostVal = String(job.host || optimalHost || initialHost || '').trim()
    const titerVal = formatTiterScientific(String(job.storage_titer || job.max_titer || ''))
    const storageMedium = String(job.storage_medium || '').trim()
    const lifestyle = String(job.lifestyle || '').trim()
    const passageVal = pickPassageValue(job.passage)
    const subtitle = isPhage
      ? buildPhageSubtitle({
          host: hostVal,
          titer: titerVal,
          phageOriginalCode: phageOriginalCode || originalCode,
          speciesLatin: cleanLatin,
        })
      : (cleanLatin || originalCode)
    const latin = cleanLatin || (isPhage ? subtitle : '')
    const extraFields = {
      sample_type: sampleType,
      host: hostVal,
      initial_host: initialHost,
      optimal_host: optimalHost,
      titer: titerVal,
      storage_medium: storageMedium,
      lifestyle,
      phage_original_code: phageOriginalCode,
      subtitle,
    }
    const tubeSlots =
      Array.isArray(job.tube_slots) && job.tube_slots.length > 0
        ? job.tube_slots.map((s) => String(s || '').trim()).filter(Boolean)
        : parseTubeSlotLabels(position)

    if (expandTubes && tubeSlots.length > 0) {
      const total = tubeSlots.length
      tubeSlots.forEach((slot, idx) => {
        const loc = formatSingleTubeLocation(boxCode, position, slot)
        records.push({
          name: displayName,
          latin_name: latin,
          vial_id: sampleCode,
          code: sampleCode,
          sn: sampleCode,
          date: job.storage_date || '',
          location: loc,
          passage: passageVal,
          tube_order: `${idx + 1}/${total}`,
          tube_index: idx + 1,
          tube_total: total,
          tube_slot: slot,
          original_code: originalCode,
          source_flag: job.source_flag || '-',
          title: displayName,
          user: loc,
          sample_code: sampleCode,
          box_code: boxCode,
          ...extraFields,
        })
      })
    } else {
      const loc = position || boxCode
      records.push({
        name: displayName,
        latin_name: latin,
        vial_id: sampleCode,
        code: sampleCode,
        sn: sampleCode,
        date: job.storage_date || '',
        location: loc,
        passage: passageVal,
        tube_order: tubeSlots.length <= 1 ? '1/1' : `${tubeSlots.length}支`,
        original_code: originalCode,
        source_flag: job.source_flag || '-',
        title: displayName,
        user: loc,
        sample_code: sampleCode,
        box_code: boxCode,
        ...extraFields,
      })
    }
  }
  return records
}

export function strainRecordsToLabelRecords(
  rows: StrainRecord[],
  expandTubes = true
): LabelPrintRecord[] {
  const records: LabelPrintRecord[] = []
  for (const row of rows) {
    const meta = (row.metadata || {}) as Record<string, unknown>
    const sampleCode = String(row.sampleCode || row.name || row.accession || '').trim()
    const sampleType = resolveRecordSampleType(row.sampleType, sampleCode)
    const isPhage = isPhageType(sampleType)
    const { cn, latin: rawLatin } = splitSpeciesCnLatin(
      row.species || '',
      String(meta.speciesCn || ''),
      String(meta.speciesLatin || '')
    )
    const rawName = String(row.name || '').trim()
    const displayName = cn || (rawName && rawName !== sampleCode ? rawName : '') || rawLatin || sampleCode
    const cleanLatin = rawLatin && rawLatin !== displayName ? rawLatin : ''
    const position = String(row.position || meta.rawLocation || '').trim()
    const boxCode = extractLogicalBoxName(position, row.boxId || '', meta)
    const storageDate = String(row.collectionDate || meta.storageDate || '').trim()
    const phageOriginalCode = String(meta.phageOriginalCode || '').trim()
    const originalCode = String(row.strain || meta.originalCode || phageOriginalCode || '').trim()
    const effectivePhageOriginal = phageOriginalCode || (isPhage ? originalCode : '')
    const initialHost = String(meta.initialHostCode || '').trim()
    const optimalHost = String(meta.optimalHostCode || '').trim()
    const hostVal = String(optimalHost || row.host || meta.hostStrain || initialHost || '').trim()
    const titerVal = formatTiterScientific(
      String(meta.storageTiter || meta.maxTiter || meta.titer || meta.potency || '')
    )
    const storageMedium = String(meta.storageMedium || '').trim()
    const lifestyle = String(meta.lifestyle || '').trim()
    const subtitle = isPhage
      ? buildPhageSubtitle({
          host: hostVal,
          titer: titerVal,
          phageOriginalCode: effectivePhageOriginal,
          speciesLatin: cleanLatin,
        })
      : (cleanLatin || originalCode)
    const latin = cleanLatin || (isPhage ? subtitle : '')
    const sourceFlag = String(row.codeSource || meta.sourceFlag || '-').trim() || '-'
    const rawPassage = pickPassageValue(meta.passageNumber, meta.passage, row.codePassage)
    const tubeSlots = parseTubeSlotLabels(position, meta)
    const extraFields = {
      sample_type: sampleType,
      code_genus: row.codeGenus || '',
      host: hostVal,
      initial_host: initialHost,
      optimal_host: optimalHost,
      titer: titerVal,
      storage_medium: storageMedium,
      lifestyle,
      phage_original_code: effectivePhageOriginal,
      subtitle,
    }

    if (expandTubes && tubeSlots.length > 1) {
      const total = tubeSlots.length
      tubeSlots.forEach((slot, idx) => {
        const loc = formatSingleTubeLocation(boxCode, position, slot)
        records.push({
          name: displayName,
          latin_name: latin,
          vial_id: sampleCode,
          code: sampleCode,
          sn: sampleCode,
          date: storageDate,
          location: loc,
          passage: rawPassage,
          tube_order: `${idx + 1}/${total}`,
          tube_index: idx + 1,
          tube_total: total,
          tube_slot: slot,
          original_code: originalCode,
          source_flag: sourceFlag,
          title: displayName,
          user: loc,
          sample_code: sampleCode,
          box_code: boxCode,
          ...extraFields,
        })
      })
    } else {
      const singleLoc =
        tubeSlots.length === 1 && boxCode
          ? formatSingleTubeLocation(boxCode, position, tubeSlots[0]!)
          : position || boxCode || '未分配'
      records.push({
        name: displayName,
        latin_name: latin,
        vial_id: sampleCode,
        code: sampleCode,
        sn: sampleCode,
        date: storageDate,
        location: singleLoc,
        passage: rawPassage,
        tube_order: tubeSlots.length <= 1 ? '1/1' : `${tubeSlots.length}支`,
        original_code: originalCode,
        source_flag: sourceFlag,
        title: displayName,
        user: singleLoc,
        sample_code: sampleCode,
        box_code: boxCode,
        ...extraFields,
      })
    }
  }
  return records
}

export function expandLabelCopies(
  items: LabelPrintRecord[],
  copies = 1,
  repeatMode: LabelRepeatMode = 'item_first'
): LabelPrintRecord[] {
  const safeCopies = Math.max(1, Math.round(copies || 1))
  if (items.length === 0 || safeCopies <= 1) {
    return items.map((it) => ({ ...it }))
  }
  const expanded: LabelPrintRecord[] = []
  if (repeatMode === 'set_first') {
    for (let c = 0; c < safeCopies; c++) {
      for (const item of items) expanded.push({ ...item })
    }
  } else {
    for (const item of items) {
      for (let c = 0; c < safeCopies; c++) expanded.push({ ...item })
    }
  }
  return expanded
}

export interface LabelPrintPair {
  left: LabelPrintRecord | null
  right: LabelPrintRecord | null
}

export function pairLabelRecords(
  items: LabelPrintRecord[],
  mode: LabelPrintLayoutMode = 'dual_sequential',
  columns = 2
): LabelPrintPair[] {
  if (items.length === 0) return []
  if (columns <= 1) {
    return items.map((it) => ({ left: it, right: null }))
  }
  const pairs: LabelPrintPair[] = []
  if (mode === 'dual_sequential') {
    for (let i = 0; i < items.length; i += 2) {
      pairs.push({ left: items[i] ?? null, right: items[i + 1] ?? null })
    }
  } else if (mode === 'dual_duplicate') {
    for (const item of items) pairs.push({ left: item, right: item })
  } else if (mode === 'left_only') {
    for (const item of items) pairs.push({ left: item, right: null })
  } else {
    for (const item of items) pairs.push({ left: null, right: item })
  }
  return pairs
}

export function buildNativeZplPreview(
  spec: ComputedMediaSpec,
  elements: LabelElement[],
  sampleData: Partial<LabelPrintRecord>
): string {
  const lines = [
    '^XA',
    `^PW${spec.total_width_dots}`,
    `^LL${spec.single_height_dots}`,
    `^PR${spec.speed}`,
    `~SD${String(spec.darkness).padStart(2, '0')}`,
    '^PON',
  ]
  for (const el of elements) {
    if (el.hidden) continue
    const x = Math.round(el.x || 0) + spec.offset_x_dots
    const y = Math.round(el.y || 0) + spec.offset_y_dots
    const content = interpolateLabelText(el.content, sampleData)
    if (el.type === 'text') {
      const sz = Math.round(el.size || 14)
      lines.push(`^FO${x},${y}^A0N,${sz},${sz}^FD${content}^FS`)
    } else if (el.type === 'barcode') {
      const bh = Math.round(el.h || 40)
      lines.push(`^FO${x},${y}^BY2,3,${bh}^BCN,${bh},${el.show_text === false ? 'N' : 'Y'},N,N^FD${content}^FS`)
    } else if (el.type === 'qr') {
      lines.push(`^FO${x},${y}^BQN,2,${Math.round(el.mag || 3)}^FDLA,${content}^FS`)
    } else if (el.type === 'datamatrix') {
      const mod = Math.max(2, Math.min(10, Math.floor(Math.round(el.size || 36) / 16)))
      lines.push(`^FO${x},${y}^BXN,${mod},200^FD${content}^FS`)
    } else if (el.type === 'rect') {
      const w = Math.round(el.w || 100)
      const h = Math.round(el.h || 60)
      const t = Math.round(el.thickness || el.width || 1)
      lines.push(`^FO${x},${y}^GB${w},${h},${el.filled ? Math.min(w, h) : t},B,0^FS`)
    }
  }
  lines.push('^XZ')
  return lines.join('\n')
}
