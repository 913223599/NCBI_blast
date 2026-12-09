import { describe, expect, it } from 'vitest'

import {
  buildRowCounts,
  countDisplayColumns,
  estimatePlates,
  generateLayout,
  generateRaggedLayout,
  generateRoundLayout,
  generateRowLayout,
  generateSquareLayout,
  gridLabel,
  guessSquareGrid,
  moveVerticalIndex,
  orderPointsForDisplay,
  orderPointsForFill,
  transformPoint,
  transformPoints,
  type ViewTransform,
} from '../plateLayout'

describe('plateLayout square / round generation', () => {
  it('方皿 36 点生成 6×6 网格并带 A1..F6 标签', () => {
    const layout = generateSquareLayout(36)
    expect(layout.shape).toBe('square')
    expect(layout.capacity).toBe(36)
    expect(layout.points).toHaveLength(36)
    expect(layout.points[0].label).toBe('A1')
    expect(layout.points[35].label).toBe('F6')
    expect(layout.points.every((p) => p.row !== null && p.col !== null)).toBe(true)
    expect(layout.points.every((p) => p.x >= 0.1 && p.x <= 0.9 && p.y >= 0.1 && p.y <= 0.9)).toBe(true)
  })

  it('方皿 80 点生成 8×10 网格', () => {
    const layout = generateSquareLayout(80)
    expect(layout.capacity).toBe(80)
    const rows = new Set(layout.points.map((p) => p.row))
    const cols = new Set(layout.points.map((p) => p.col))
    expect(rows.size).toBe(8)
    expect(cols.size).toBe(10)
    expect(layout.points[79].label).toBe('H10')
  })

  it('自定义数量就近取整到规则网格', () => {
    const layout = generateSquareLayout(24)
    expect(layout.capacity).toBe(24)
    expect(guessSquareGrid(24)).toEqual({ rows: 4, cols: 6 })
    const odd = generateSquareLayout(13)
    expect(odd.capacity).toBeGreaterThanOrEqual(13)
    expect(odd.capacity).toBeLessThanOrEqual(20)
  })

  it('圆皿 24 点生成 4×6 行列网格并整体内嵌于圆内', () => {
    const layout = generateRoundLayout(24)
    expect(layout.shape).toBe('round')
    expect(layout.capacity).toBe(24)
    expect(new Set(layout.points.map((p) => `${p.x},${p.y}`)).size).toBe(24)
    const rows = new Set(layout.points.map((p) => p.row))
    const cols = new Set(layout.points.map((p) => p.col))
    expect(rows.size).toBe(4)
    expect(cols.size).toBe(6)
    expect(layout.points[0].label).toBe('A1')
    expect(layout.points[23].label).toBe('D6')
    expect(layout.points.every((p) => Math.hypot(p.x - 0.5, p.y - 0.5) <= 0.46)).toBe(true)
  })

  it('圆皿奇数点数同样走行列网格，不再使用中心+环布点', () => {
    const layout = generateRoundLayout(7)
    expect(layout.capacity).toBe(9)
    expect(new Set(layout.points.map((p) => p.row)).size).toBe(3)
    expect(new Set(layout.points.map((p) => p.col)).size).toBe(3)
    expect(layout.points.every((p) => p.row !== null && p.col !== null)).toBe(true)
  })

  it('圆皿 96 点仍是行列网格且全部落在圆内', () => {
    const layout = generateRoundLayout(96)
    expect(layout.capacity).toBe(96)
    expect(new Set(layout.points.map((p) => p.col)).size).toBe(12)
    expect(layout.points.every((p) => Math.hypot(p.x - 0.5, p.y - 0.5) <= 0.46)).toBe(true)
  })

  it('generateLayout 按板型分派并保留告警', () => {
    expect(generateLayout('square', 36).shape).toBe('square')
    expect(generateLayout('round', 24).shape).toBe('round')
  })
})

describe('plateLayout view transforms', () => {
  const point = { x: 0.2, y: 0.35 }

  it('恒等变换保持不变', () => {
    expect(transformPoint(point, { rotate: 0, mirror: false })).toEqual(point)
  })

  it('180 度旋转两次回到原点', () => {
    const once = transformPoint(point, { rotate: 180, mirror: false })
    const twice = transformPoint(once, { rotate: 180, mirror: false })
    expect(twice.x).toBeCloseTo(point.x, 6)
    expect(twice.y).toBeCloseTo(point.y, 6)
  })

  it('90 度与 270 度互逆', () => {
    const rotated = transformPoint(point, { rotate: 90, mirror: false })
    const back = transformPoint(rotated, { rotate: 270, mirror: false })
    expect(back.x).toBeCloseTo(point.x, 6)
    expect(back.y).toBeCloseTo(point.y, 6)
  })

  it('镜像两次回到原点', () => {
    const once = transformPoint(point, { rotate: 0, mirror: true })
    const twice = transformPoint(once, { rotate: 0, mirror: true })
    expect(twice.x).toBeCloseTo(point.x, 6)
    expect(twice.y).toBeCloseTo(point.y, 6)
  })

  it('8 种视图变换结果始终落在 0..1 内', () => {
    const layout = generateRoundLayout(24)
    const transforms: ViewTransform[] = [
      { rotate: 0, mirror: false },
      { rotate: 90, mirror: false },
      { rotate: 180, mirror: false },
      { rotate: 270, mirror: false },
      { rotate: 0, mirror: true },
      { rotate: 90, mirror: true },
      { rotate: 180, mirror: true },
      { rotate: 270, mirror: true },
    ]
    for (const transform of transforms) {
      const points = transformPoints(layout, transform)
      expect(points).toHaveLength(layout.points.length)
      expect(points.every((p) => p.x >= 0 && p.x <= 1 && p.y >= 0 && p.y <= 1)).toBe(true)
    }
  })
})

describe('plateLayout fill order and estimation', () => {
  it('行优先与列优先给出不同的填充序列', () => {
    const layout = generateSquareLayout(36)
    const byRow = orderPointsForFill(layout, 'row')
    const byCol = orderPointsForFill(layout, 'col')
    expect(byRow[0]).toBe(0)
    expect(byRow[1]).toBe(1)
    expect(byCol[1]).toBe(6)
    expect(byRow).not.toEqual(byCol)
  })

  it('圆皿按编号顺序填充', () => {
    const layout = generateRoundLayout(24)
    expect(orderPointsForFill(layout, 'row')).toEqual(layout.points.map((_, i) => i))
  })

  it('镜像后视觉顺序为逐行反向，旋转 90° 后按视觉列优先', () => {
    const layout = generateSquareLayout(36)
    const identity = orderPointsForDisplay(layout, { rotate: 0, mirror: false })
    expect(identity).toEqual(layout.points.map((_, i) => i))

    const mirrored = orderPointsForDisplay(layout, { rotate: 0, mirror: true })
    const expectedMirror: number[] = []
    for (let row = 0; row < 6; row += 1) {
      for (let col = 5; col >= 0; col -= 1) expectedMirror.push(row * 6 + col)
    }
    expect(mirrored).toEqual(expectedMirror)

    const rotated = orderPointsForDisplay(layout, { rotate: 90, mirror: false })
    const expectedRotate: number[] = []
    for (let col = 0; col < 6; col += 1) {
      for (let row = 5; row >= 0; row -= 1) expectedRotate.push(row * 6 + col)
    }
    expect(rotated).toEqual(expectedRotate)
  })

  it('视觉列数与视图无关', () => {
    const layout = generateSquareLayout(36)
    expect(countDisplayColumns(layout, { rotate: 0, mirror: false })).toBe(6)
    expect(countDisplayColumns(layout, { rotate: 90, mirror: true })).toBe(6)
  })

  it('逐行点数可不等长（如第一行 6 个、第二行 8 个）', () => {
    const layout = generateRaggedLayout([6, 8])
    expect(layout.capacity).toBe(14)
    const firstRow = layout.points.filter((p) => p.row === 0)
    const secondRow = layout.points.filter((p) => p.row === 1)
    expect(firstRow).toHaveLength(6)
    expect(secondRow).toHaveLength(8)
    expect(firstRow[5]?.label).toBe('A6')
    expect(secondRow[7]?.label).toBe('B8')
    // 同一行内等距分布
    const xs = firstRow.map((p) => p.x)
    expect(xs[0]).toBeCloseTo(0.1 + (0.5 / 6) * 0.8, 6)
    expect(layout.points.every((p) => p.x >= 0.1 && p.x <= 0.9)).toBe(true)
  })

  it('逐行点数非法时给出告警', () => {
    expect(generateRaggedLayout([]).capacity).toBe(0)
    expect(generateRaggedLayout([0, 0]).warnings.length).toBeGreaterThan(0)
    expect(generateRaggedLayout(Array.from({ length: 20 }, () => 6)).capacity).toBe(0)
  })

  it('圆皿支持不等长行并压进圆内', () => {
    const layout = generateRowLayout('round', [4, 8, 12])
    expect(layout.shape).toBe('round')
    expect(layout.capacity).toBe(24)
    expect(layout.points.every((p) => Math.hypot(p.x - 0.5, p.y - 0.5) <= 0.46)).toBe(true)
  })

  it('buildRowCounts 由点位数推导等长行', () => {
    expect(buildRowCounts(36)).toEqual([6, 6, 6, 6, 6, 6])
    expect(buildRowCounts(24)).toEqual([6, 6, 6, 6])
    expect(buildRowCounts(80)).toHaveLength(8)
  })

  it('上下移动按最近 x 落到相邻行，逐行不等长也成立', () => {
    const layout = generateRaggedLayout([3, 5])
    const down = moveVerticalIndex(layout.points, 1, 1)
    expect(down).not.toBeNull()
    expect(layout.points[down as number]?.label).toBe('B3')
    expect(moveVerticalIndex(layout.points, 0, -1)).toBeNull()
    expect(moveVerticalIndex(layout.points, 13, 1)).toBeNull()
  })

  it('板数与点位数估算与后端 preview 规则一致', () => {
    expect(estimatePlates(30, 82, 36, 1)).toEqual({
      blocks: 3,
      totalPlates: 90,
      totalWells: 90 * 36,
      lastFill: 10,
    })
    expect(estimatePlates(2, 5, 4, 1)).toEqual({ blocks: 2, totalPlates: 4, totalWells: 16, lastFill: 1 })
    expect(estimatePlates(0, 5, 4, 1)).toEqual({ blocks: 0, totalPlates: 0, totalWells: 0, lastFill: 0 })
    expect(estimatePlates(3, 10, 5, 2).totalPlates).toBe(12)
  })

  it('行列标签按 行字母 + 列号', () => {
    expect(gridLabel(0, 0)).toBe('A1')
    expect(gridLabel(1, 9)).toBe('B10')
    expect(gridLabel(7, 9)).toBe('H10')
  })
})
