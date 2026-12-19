/**
 * 已申领属下新增待手动分配冻存盒识别（前后端单一事实源口径）。
 * - 仅在存在至少 1 台物理冰箱时启用；
 * - 扫描尚未绑定物理冰箱槽位、具备合法逻辑盒号与有效孔位的记录，按逻辑盒号聚合；
 * - 仅纳入所属属码已在物理冰箱存在（claimedGenera）或显式携带 pendingPhysicalPlacement 标记的盒，
 *   避免未认领的历史存量属混入挪盒角标。
 */
import { parseTubeSlotLabels } from './freezerNaming'
import type { Freezer, StrainRecord } from './types'

const GENUS_CODE_RE = /^[A-Z][A-Z0-9]{1,11}$/
const LOGICAL_BOX_WITH_DASH_RE = /^[A-Z][A-Z0-9]{1,11}-[A-Z0-9]+$/
const DEFAULT_RACK_RE = /^[^-]+-L\d+-R\d+$/i

export interface PendingUnplacedBox {
  logicalBoxCode: string
  genusCode: string
  sampleCount: number
  tubeCount: number
  recordIds: string[]
  sampleCodes: string[]
  explicitPending: boolean
}

function asMetaRecord(raw: unknown): Record<string, unknown> {
  return raw && typeof raw === 'object' && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : {}
}

function isValidGenusToken(token: string): boolean {
  const upper = token.trim().toUpperCase()
  if (!upper || upper === 'BOX' || DEFAULT_RACK_RE.test(upper)) return false
  return GENUS_CODE_RE.test(upper)
}

function extractGenusFromSampleCode(sampleCode: string): string {
  const upper = sampleCode.trim().toUpperCase()
  const match = upper.match(/^([A-Z]{2,12})/)
  return match?.[1] ?? ''
}

/** 从记录的 metadata.boxCode、position 或 boxId 提取标准大写逻辑盒号 */
export function extractLogicalBoxCode(
  position?: string | null,
  boxId?: string | null,
  metadata?: Record<string, unknown> | null,
): string {
  const meta = asMetaRecord(metadata)
  const rawMetaBox = String(meta.boxCode ?? meta.box_code ?? '').trim().toUpperCase()
  const rawPos = String(position || '').trim().toUpperCase()
  if (rawPos) {
    const posBoxMatch = rawPos.match(/^([A-Z0-9]+-[A-Z0-9]+)(?:-\d{1,3}(?:\s*[~-]\s*\d{1,3})?|$)/)
    if (posBoxMatch?.[1]) {
      return posBoxMatch[1]
    }
  }
  const rawBoxId = String(boxId || '').trim().toUpperCase()
  if (rawMetaBox.includes('-')) return rawMetaBox
  if (LOGICAL_BOX_WITH_DASH_RE.test(rawBoxId)) return rawBoxId
  if (rawMetaBox && rawBoxId && rawMetaBox.length <= 3 && !rawBoxId.includes('-')) {
    return ''
  }
  return rawMetaBox || rawBoxId
}

function extractGenusCode(record: StrainRecord, logicalBoxCode: string): string {
  const meta = asMetaRecord(record.metadata)
  const direct = String(
    record.codeGenus ?? meta.genusCode ?? meta.genus_code ?? '',
  ).trim().toUpperCase()
  if (isValidGenusToken(direct)) return direct
  const dashIdx = logicalBoxCode.indexOf('-')
  if (dashIdx > 0) {
    const prefix = logicalBoxCode.slice(0, dashIdx).trim().toUpperCase()
    if (isValidGenusToken(prefix)) return prefix
  }
  const fromSample = extractGenusFromSampleCode(String(record.sampleCode || record.name || ''))
  return isValidGenusToken(fromSample) ? fromSample : ''
}

function hasExplicitPendingFlag(metadata: Record<string, unknown>): boolean {
  return Boolean(metadata.pendingPhysicalPlacement || metadata.pending_physical_placement)
}

function collectExistingPhysicalBoxNames(freezers: Freezer[]): Set<string> {
  const names = new Set<string>()
  for (const freezer of freezers) {
    for (const shelf of freezer.shelves || []) {
      for (const cabinet of shelf.cabinets || []) {
        for (const drawer of cabinet.drawers || []) {
          for (const box of drawer.boxes || []) {
            const name = String(box.name || '').trim().toUpperCase()
            if (name) names.add(name)
          }
        }
      }
    }
  }
  return names
}

/** 汇总已在任意物理冰箱中存在（已申领）的属码集合 */
export function computeClaimedGenera(records: StrainRecord[], freezers: Freezer[]): Set<string> {
  const genera = new Set<string>()
  if (freezers.length === 0) return genera

  for (const freezer of freezers) {
    for (const shelf of freezer.shelves || []) {
      for (const cabinet of shelf.cabinets || []) {
        const cabName = String(cabinet.name || '').trim().toUpperCase()
        if (isValidGenusToken(cabName)) {
          genera.add(cabName)
        }
        for (const drawer of cabinet.drawers || []) {
          for (const box of drawer.boxes || []) {
            const boxName = String(box.name || '').trim().toUpperCase()
            const dashIdx = boxName.indexOf('-')
            if (dashIdx > 0) {
              const prefix = boxName.slice(0, dashIdx).trim().toUpperCase()
              if (isValidGenusToken(prefix)) {
                genera.add(prefix)
              }
            }
          }
        }
      }
    }
  }

  for (const rec of records) {
    if (!String(rec.freezerId || '').trim() || !String(rec.boxId || '').trim()) continue
    const meta = asMetaRecord(rec.metadata)
    const logicalBox = extractLogicalBoxCode(rec.position, rec.boxId, meta)
    const genus = extractGenusCode(rec, logicalBox)
    if (genus) genera.add(genus)
  }

  return genera
}

/** 计算待手动分配至物理冰箱空槽位的新增冻存盒清单 */
export function computePendingUnplacedBoxes(
  records: StrainRecord[],
  freezers: Freezer[],
): PendingUnplacedBox[] {
  if (freezers.length === 0 || records.length === 0) return []

  const claimedGenera = computeClaimedGenera(records, freezers)
  const existingBoxNames = collectExistingPhysicalBoxNames(freezers)
  const grouped = new Map<string, PendingUnplacedBox>()

  for (const rec of records) {
    if (String(rec.freezerId || '').trim()) continue
    const meta = asMetaRecord(rec.metadata)
    const logicalBox = extractLogicalBoxCode(rec.position, rec.boxId, meta)
    if (!logicalBox) continue
    if (existingBoxNames.has(logicalBox)) continue

    const tubeSlots = parseTubeSlotLabels(rec.position, meta)
    if (tubeSlots.length === 0) continue

    const explicitPending = hasExplicitPendingFlag(meta)
    const genusCode = extractGenusCode(rec, logicalBox)
    const isClaimedGenus = Boolean(genusCode && claimedGenera.has(genusCode))
    if (!explicitPending && !isClaimedGenus) continue

    const sampleCode = String(rec.sampleCode || rec.name || rec.id).trim()
    const existing = grouped.get(logicalBox)
    if (existing) {
      existing.sampleCount += 1
      existing.tubeCount += tubeSlots.length
      existing.recordIds.push(rec.id)
      existing.sampleCodes.push(sampleCode)
      existing.explicitPending = existing.explicitPending || explicitPending
    } else {
      grouped.set(logicalBox, {
        logicalBoxCode: logicalBox,
        genusCode,
        sampleCount: 1,
        tubeCount: tubeSlots.length,
        recordIds: [rec.id],
        sampleCodes: [sampleCode],
        explicitPending,
      })
    }
  }

  return Array.from(grouped.values()).sort((a, b) =>
    a.logicalBoxCode.localeCompare(b.logicalBoxCode),
  )
}
