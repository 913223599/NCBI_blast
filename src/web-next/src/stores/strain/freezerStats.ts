import type { Freezer } from './types'

export function getTotalCabinets(freezer: Freezer): number {
  let total = 0
  for (const shelf of freezer.shelves) {
    total += shelf.cabinets.length
  }
  return total
}

export function getTotalDrawers(freezer: Freezer): number {
  let total = 0
  for (const shelf of freezer.shelves) {
    for (const cabinet of shelf.cabinets) {
      total += cabinet.drawers.length
    }
  }
  return total
}

export interface FreezerOccupancySummary {
  occupiedSlots: number
  totalSlots: number
  sampleCount: number
  usedBoxes: number
  totalBoxes: number
}

export function getFreezerOccupancySummary(freezer: Freezer): FreezerOccupancySummary {
  let occupiedSlots = 0
  let totalSlots = 0
  let usedBoxes = 0
  let totalBoxes = 0
  const distinctSamples = new Set<string>()
  let untaggedOccupied = 0

  for (const shelf of freezer.shelves) {
    for (const cabinet of shelf.cabinets) {
      for (const drawer of cabinet.drawers) {
        for (const box of drawer.boxes) {
          totalBoxes += 1
          totalSlots += box.rows * box.cols
          let boxHasOccupied = false
          for (const pos of box.positions) {
            if (pos.occupied) {
              occupiedSlots += 1
              boxHasOccupied = true
              const sid = String(pos.sampleId || '').trim()
              if (sid) {
                distinctSamples.add(sid)
              } else {
                untaggedOccupied += 1
              }
            }
          }
          if (boxHasOccupied) {
            usedBoxes += 1
          }
        }
      }
    }
  }

  return {
    occupiedSlots,
    totalSlots,
    sampleCount: distinctSamples.size + untaggedOccupied,
    usedBoxes,
    totalBoxes,
  }
}

export function getTotalBoxes(freezer: Freezer): number {
  return getFreezerOccupancySummary(freezer).totalSlots
}
