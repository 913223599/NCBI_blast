/**
 * 实验室新规范冻存架编码、两位字母盒号顺延与旧命名迁移工具
 * - 弃用旧的 `柜-01` / `Box-01-01-01-01` 命名；
 * - 架名默认 `<冰箱名>-L<层>-R<架>`（可改属码如 `HJBV`），盒名默认 `AA..ZZ`（或 `<属码>-AA`）；
 * - 10x10 盒标准孔位默认采用 `01`~`100` 数字编号以匹配一株三管制（33 株/盒）。
 */
import type { Freezer, FreezerBox, FreezerCabinet } from './types'

const LEGACY_RACK_RE = /^(柜|架|第?\d+柜)-?\d*$/
const LEGACY_BOX_RE = /^Box-\d+(?:-\d+){1,4}$/i
const LEGACY_LETTER_POS_RE = /^[A-Z]{1,2}\d+$/

/** 将 0-based 序号转为两位及以上大写字母盒号（0->AA, 25->AZ, 26->BA） */
export function indexToBoxCode(boxIndex: number): string {
  const safeIdx = Math.max(0, Math.floor(boxIndex))
  const high = Math.floor(safeIdx / 26)
  const low = safeIdx % 26
  const highChar = String.fromCharCode(65 + (high % 26))
  const lowChar = String.fromCharCode(65 + low)
  return `${highChar}${lowChar}`
}

/** 构造新规范冻存架默认编号，如 A1-L1-R1 */
export function formatRackCode(
  freezerName: string,
  shelfIndex: number,
  cabinetIndex: number,
): string {
  const stripped = String(freezerName || '')
    .replace(/\([^)]*\)|（[^）]*）/g, '')
    .trim()
  const base = stripped.split(/\s+/)[0] || 'F1'
  return `${base}-L${shelfIndex}-R${cabinetIndex}`
}

/** 构造新规范冻存盒号，如 AA 或 HJBV-AA */
export function formatBoxCode(boxIndex: number, prefix?: string): string {
  const code = indexToBoxCode(boxIndex)
  const cleanPrefix = String(prefix || '')
    .trim()
    .toUpperCase()
  return cleanPrefix ? `${cleanPrefix}-${code}` : code
}

/** 生成 01~100 标准数字孔位列表（适配一株三管制） */
export function generateBoxPositions(
  rows: number,
  cols: number,
): FreezerBox['positions'] {
  const safeRows = Math.max(1, rows)
  const safeCols = Math.max(1, cols)
  const positions: FreezerBox['positions'] = []
  let seq = 1
  for (let r = 0; r < safeRows; r++) {
    for (let c = 1; c <= safeCols; c++) {
      positions.push({
        row: r,
        col: c,
        label: seq < 100 ? String(seq).padStart(2, '0') : String(seq),
        occupied: false,
      })
      seq += 1
    }
  }
  return positions
}

export function isLegacyRackName(name: string): boolean {
  const trimmed = String(name || '').trim()
  return LEGACY_RACK_RE.test(trimmed) || /^(柜|架)-\d+$/.test(trimmed) || /^第\d+柜$/.test(trimmed)
}

export function isLegacyBoxName(name: string): boolean {
  return LEGACY_BOX_RE.test(String(name || '').trim())
}

/** 将某冻存架内所有盒子按顺序重排为 `<prefix>-AA`, `<prefix>-AB`...（无 prefix 则为 `AA`, `AB`） */
export function applyGenusPrefixToRackBoxes(
  cabinet: FreezerCabinet,
  prefix: string,
): void {
  let boxIdx = 0
  for (const drawer of cabinet.drawers) {
    for (const box of drawer.boxes) {
      box.name = formatBoxCode(boxIdx, prefix)
      boxIdx += 1
    }
  }
}

/**
 * 幂等迁移旧冰箱内的旧架名（柜-XX / 架-XX）、旧盒名（Box-01-01-01-01）
 * 以及全空盒中的旧字母孔位（A1..J10 -> 01..100）；绝不覆写已占用样本孔位标签。
 */
export function migrateLegacyFreezerNaming(freezer: Freezer): {
  freezer: Freezer
  migrated: boolean
} {
  let migrated = false

  const nextShelves = freezer.shelves.map((shelf, sIdx) => {
    const nextCabinets = shelf.cabinets.map((cabinet, cIdx) => {
      let cabName = cabinet.name
      if (isLegacyRackName(cabName)) {
        cabName = formatRackCode(freezer.name, sIdx + 1, cIdx + 1)
        migrated = true
      }

      let rackBoxIdx = 0
      const nextDrawers = cabinet.drawers.map((drawer) => {
        const nextBoxes = drawer.boxes.map((box) => {
          let boxName = box.name
          if (isLegacyBoxName(boxName)) {
            boxName = formatBoxCode(rackBoxIdx)
            migrated = true
          }
          rackBoxIdx += 1

          const hasOccupied = box.positions.some((p) => p.occupied)
          let nextPositions = box.positions
          if (
            !hasOccupied &&
            box.positions.length > 0 &&
            box.positions.every((p) => LEGACY_LETTER_POS_RE.test(p.label))
          ) {
            nextPositions = generateBoxPositions(box.rows, box.cols)
            migrated = true
          }

          return {
            ...box,
            name: boxName,
            positions: nextPositions,
          }
        })
        return { ...drawer, boxes: nextBoxes }
      })

      return { ...cabinet, name: cabName, drawers: nextDrawers }
    })
    return { ...shelf, cabinets: nextCabinets }
  })

  if (!migrated) {
    return { freezer, migrated: false }
  }

  return {
    migrated: true,
    freezer: {
      ...freezer,
      shelves: nextShelves,
      updatedAt: new Date().toISOString(),
    },
  }
}
