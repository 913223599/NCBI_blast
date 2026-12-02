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
    return { cn: raw, latin: raw }
  }

  return {
    cn: cn || raw,
    latin: latin || (!CJK_RE.test(raw) ? raw : ''),
  }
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

export function preservationPayloadToLabelRecords(
  payload: LabelPrintPayload,
  expandTubes = true
): LabelPrintRecord[] {
  const records: LabelPrintRecord[] = []
  for (const job of payload.jobs || []) {
    const sampleCode = String(job.sample_code || '').trim()
    const { cn, latin } = splitSpeciesCnLatin('', job.species_cn, job.species_latin)
    const displayName = cn || latin || sampleCode
    const position = String(job.position || '').trim()
    const boxCode = extractLogicalBoxName(position, job.box_id || '')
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
          passage: `${idx + 1}/${total}`,
          tube_index: idx + 1,
          tube_total: total,
          tube_slot: slot,
          original_code: job.original_code || '',
          source_flag: job.source_flag || '-',
          title: displayName,
          user: loc,
          sample_code: sampleCode,
          box_code: boxCode,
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
        passage: `${Math.max(1, tubeSlots.length)}管`,
        original_code: job.original_code || '',
        source_flag: job.source_flag || '-',
        title: displayName,
        user: loc,
        sample_code: sampleCode,
        box_code: boxCode,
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
    const { cn, latin } = splitSpeciesCnLatin(row.species || '')
    const rawName = String(row.name || '').trim()
    const displayName = cn || (rawName && rawName !== sampleCode ? rawName : '') || latin || sampleCode
    const position = String(row.position || meta.rawLocation || '').trim()
    const boxCode = extractLogicalBoxName(position, row.boxId || '', meta)
    const storageDate = String(row.collectionDate || meta.storageDate || '').trim()
    const originalCode = String(row.strain || meta.originalCode || '').trim()
    const sourceFlag = String(row.codeSource || meta.sourceFlag || '-').trim() || '-'
    const rawPassage = String(meta.passageNumber || meta.passage || '').trim()
    const tubeSlots = parseTubeSlotLabels(position, meta)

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
          passage: rawPassage || `${idx + 1}/${total}`,
          tube_index: idx + 1,
          tube_total: total,
          tube_slot: slot,
          original_code: originalCode,
          source_flag: sourceFlag,
          title: displayName,
          user: loc,
          sample_code: sampleCode,
          box_code: boxCode,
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
        passage: rawPassage || (tubeSlots.length <= 1 ? '1/1' : `${tubeSlots.length}管`),
        original_code: originalCode,
        source_flag: sourceFlag,
        title: displayName,
        user: singleLoc,
        sample_code: sampleCode,
        box_code: boxCode,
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
