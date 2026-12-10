/**
 * plateLayout - 配型实验平板点位布局引擎（方皿 / 圆皿）
 *
 * 约定：
 * - 坐标为归一化值 0..1，原点左上、y 向下，与后端 `matching_plate_wells.pos_x/pos_y` 一致；
 * - 方皿与圆皿都使用「行 × 列」规则网格：圆皿只是把同一张网格等比缩放进圆内，方便人按行列读数，
 *   不再使用同心环布点；
 * - 布局只在此处生成一次，后端仅做结构校验，避免 TS/Python 双份算法漂移；
 * - `transformPoints` 只用于视图旋转/镜像，落库坐标永远使用生成时的规范坐标。
 */

export type DishShape = 'square' | 'round'
export type FillOrder = 'row' | 'col' | 'serpentine'

export interface PlatePoint {
  label: string
  index: number
  row: number | null
  col: number | null
  x: number
  y: number
  /** 占位孔：保留物理位置但不分配噬菌体（用于空孔/预留孔） */
  placeholder?: boolean
}

export interface PlateLayout {
  shape: DishShape
  capacity: number
  points: PlatePoint[]
  warnings: string[]
  /** 自定义点位顺序（标签序列）；缺省时按 fill_order 自动排序 */
  point_order?: string[]
}

export interface ViewTransform {
  rotate: 0 | 90 | 180 | 270
  mirror: boolean
}

/** 单板最大点位数，与后端 MAX_PLATE_CAPACITY 保持一致。 */
export const MAX_PLATE_CAPACITY = 96
/** 方皿有效区边距（归一化）。 */
const SQUARE_PAD = 0.1
/** 圆皿内网格最大外接半径（归一化，0.5 为皿边）。 */
const ROUND_FIT_RADIUS = 0.45
/** 网格长宽比权重：越大越偏好接近正方形的排布。 */
const WASTE_WEIGHT = 0.5

export const PLATE_PRESETS: Record<DishShape, ReadonlyArray<{ capacity: number; label: string }>> = {
  square: [
    { capacity: 36, label: '方皿 36 点 (6×6)' },
    { capacity: 80, label: '方皿 80 点 (8×10)' },
  ],
  round: [{ capacity: 24, label: '圆皿 24 点 (4×6)' }],
}

/** 行列坐标标签：行字母 + 列号，例如 A1、H10。 */
export function gridLabel(row: number, col: number): string {
  const letter = String.fromCharCode(65 + (row % 26))
  const prefix = row >= 26 ? String(Math.floor(row / 26)) : ''
  return `${prefix}${letter}${col + 1}`
}

/**
 * 依据点位数量推荐最接近方形的网格行×列。
 * 评分 = 长宽比偏差 + 空位惩罚，避免 7 个点排成 1×7 这种极端长条。
 */
export function guessSquareGrid(count: number): { rows: number; cols: number } {
  const target = Math.max(1, Math.min(MAX_PLATE_CAPACITY, Math.round(count)))
  let best: { rows: number; cols: number; score: number } | null = null
  for (let rows = 1; rows <= target; rows += 1) {
    const cols = Math.ceil(target / rows)
    if (cols > 26) continue
    const waste = rows * cols - target
    // 取 6 位精度，避免 log 浮点误差让 8×10 与 10×8 反复颠簸
    const aspect = Number(Math.abs(Math.log(cols / rows)).toFixed(6))
    const score = Number((waste * WASTE_WEIGHT + aspect).toFixed(6))
    const current = { rows, cols, score }
    if (
      best === null ||
      score < best.score ||
      (score === best.score && cols > best.cols)
    ) {
      best = current
    }
  }
  return { rows: best?.rows ?? 1, cols: best?.cols ?? target }
}

/** 生成方皿网格布局；`capacity` 以网格总格数为准（不足处为空孔）。 */
export function generateSquareLayout(count: number, rows?: number, cols?: number): PlateLayout {
  const target = Math.max(1, Math.min(MAX_PLATE_CAPACITY, Math.round(count)))
  const guessed = guessSquareGrid(target)
  const r = rows && rows > 0 ? Math.floor(rows) : guessed.rows
  const c = cols && cols > 0 ? Math.floor(cols) : guessed.cols
  if (r * c < target) {
    return generateSquareLayout(target)
  }
  if (r > 26 || c > 26) {
    return { shape: 'square', capacity: 0, points: [], warnings: ['单板行列数不能超过 26'] }
  }

  const points: PlatePoint[] = []
  for (let row = 0; row < r; row += 1) {
    for (let col = 0; col < c; col += 1) {
      points.push({
        label: gridLabel(row, col),
        index: row * c + col,
        row,
        col,
        x: Number((SQUARE_PAD + ((col + 0.5) / c) * (1 - 2 * SQUARE_PAD)).toFixed(6)),
        y: Number((SQUARE_PAD + ((row + 0.5) / r) * (1 - 2 * SQUARE_PAD)).toFixed(6)),
      })
    }
  }
  return { shape: 'square', capacity: points.length, points, warnings: [] }
}

/**
 * 生成圆皿布局：与方皿相同的行×列网格，整体等比缩放进圆内，
 * 保证所有点位落在半径 ROUND_FIT_RADIUS 以内，读数仍按行列进行。
 */
export function generateRoundLayout(count: number): PlateLayout {
  const base = generateSquareLayout(count)
  return fitPointsIntoCircle(base)
}

/** 把网格布局整体等比压缩进圆内（方皿调用时原样返回）。 */
function fitPointsIntoCircle(base: PlateLayout): PlateLayout {
  if (base.points.length === 0) {
    return { shape: 'round', capacity: 0, points: [], warnings: base.warnings }
  }
  const maxDist = Math.max(...base.points.map((p) => Math.hypot(p.x - 0.5, p.y - 0.5)))
  const scale = maxDist > ROUND_FIT_RADIUS ? ROUND_FIT_RADIUS / maxDist : 1
  const points = base.points.map((p) => ({
    ...p,
    x: Number((0.5 + (p.x - 0.5) * scale).toFixed(6)),
    y: Number((0.5 + (p.y - 0.5) * scale).toFixed(6)),
  }))
  const warnings = [...base.warnings]
  if (scale < 0.85) {
    warnings.push('圆皿内网格被明显压缩，建议减少每板点位数')
  }
  return { shape: 'round', capacity: points.length, points, warnings }
}

/** 按每行点数生成布局，支持不等长行（例如 [6, 8, 4]）。 */
export function generateRaggedLayout(rowCounts: number[]): PlateLayout {
  const rows = rowCounts
    .map((count) => Math.max(0, Math.min(26, Math.round(Number(count) || 0))))
    .filter((count) => count > 0)
  if (rows.length === 0) {
    return { shape: 'square', capacity: 0, points: [], warnings: ['请至少保留一行且每行点数大于 0'] }
  }
  const total = rows.reduce((acc, cur) => acc + cur, 0)
  if (total > MAX_PLATE_CAPACITY) {
    return { shape: 'square', capacity: 0, points: [], warnings: [`单板点位数不能超过 ${MAX_PLATE_CAPACITY}`] }
  }
  const rowCount = rows.length
  const points: PlatePoint[] = []
  rows.forEach((countInRow, rowIdx) => {
    const y = SQUARE_PAD + ((rowIdx + 0.5) / rowCount) * (1 - 2 * SQUARE_PAD)
    for (let col = 0; col < countInRow; col += 1) {
      const x = SQUARE_PAD + ((col + 0.5) / countInRow) * (1 - 2 * SQUARE_PAD)
      points.push({
        label: gridLabel(rowIdx, col),
        index: points.length,
        row: rowIdx,
        col,
        x: Number(x.toFixed(6)),
        y: Number(y.toFixed(6)),
      })
    }
  })
  return { shape: 'square', capacity: points.length, points, warnings: [] }
}

/** 按板型 + 逐行点数生成布局；圆皿则把不等长网格整体压进圆内。 */
export function generateRowLayout(shape: DishShape, rowCounts: number[]): PlateLayout {
  const base = generateRaggedLayout(rowCounts)
  if (base.points.length === 0) {
    return { shape, capacity: 0, points: [], warnings: base.warnings }
  }
  return shape === 'round' ? fitPointsIntoCircle(base) : base
}

/** 由目标点位数推导默认逐行点数（接近正方形的等长行）。 */
export function buildRowCounts(count: number): number[] {
  const target = Math.max(1, Math.min(MAX_PLATE_CAPACITY, Math.round(count)))
  const { rows, cols } = guessSquareGrid(target)
  return Array.from({ length: rows }, () => cols)
}

/** 按板型生成布局；自定义数量会就近取整到规则网格。 */
export function generateLayout(shape: DishShape, count: number, opts?: { rows?: number; cols?: number }): PlateLayout {
  return shape === 'round'
    ? generateRoundLayout(count)
    : generateSquareLayout(count, opts?.rows, opts?.cols)
}

/** 单点视图变换：先水平镜像，再顺时针旋转。 */
export function transformPoint(point: { x: number; y: number }, transform: ViewTransform): { x: number; y: number } {
  const x0 = transform.mirror ? 1 - point.x : point.x
  const y0 = point.y
  switch (transform.rotate) {
    case 90:
      return { x: 1 - y0, y: x0 }
    case 180:
      return { x: 1 - x0, y: 1 - y0 }
    case 270:
      return { x: y0, y: 1 - x0 }
    default:
      return { x: x0, y: y0 }
  }
}

/** 应用视图变换到整份布局，返回新的点位数组（不修改入参）。 */
export function transformPoints(layout: PlateLayout, transform: ViewTransform): PlatePoint[] {
  if ((!transform.mirror && transform.rotate === 0) || layout.points.length === 0) {
    return layout.points.map((p) => ({ ...p }))
  }
  return layout.points.map((p) => ({ ...p, ...transformPoint(p, transform) }))
}

/** 方皿填充顺序：返回按行优先/列优先/蛇形排好的点位索引。 */
export function orderPointsForFill(layout: PlateLayout, fillOrder: FillOrder): number[] {
  const indices = layout.points.map((_, i) => i)
  const hasGrid = layout.points.every((p) => p.row !== null && p.col !== null)
  if (!hasGrid) {
    return indices.sort((a, b) => (layout.points[a]?.index ?? a) - (layout.points[b]?.index ?? b))
  }
  if (fillOrder === 'col') {
    return indices.sort((a, b) => {
      const pa = layout.points[a]
      const pb = layout.points[b]
      return (pa?.col ?? 0) - (pb?.col ?? 0) || (pa?.row ?? 0) - (pb?.row ?? 0)
    })
  }
  if (fillOrder === 'serpentine') {
    // 偶数行从左到右、奇数行从右到左，形成往返蛇形
    return indices.sort((a, b) => {
      const pa = layout.points[a]
      const pb = layout.points[b]
      const rowA = pa?.row ?? 0
      const rowB = pb?.row ?? 0
      if (rowA !== rowB) return rowA - rowB
      const dirA = rowA % 2 === 0 ? 1 : -1
      return dirA * ((pa?.col ?? 0) - (pb?.col ?? 0))
    })
  }
  return indices.sort((a, b) => {
    const pa = layout.points[a]
    const pb = layout.points[b]
    return (pa?.row ?? 0) - (pb?.row ?? 0) || (pa?.col ?? 0) - (pb?.col ?? 0)
  })
}

/**
 * 按当前视图的视觉位置排序（从左到右、从上到下）。
 * 旋转或镜像后，读数录入的「下一个点位」必须跟着视觉走，否则用户会跳格。
 */
export function orderPointsForDisplay(layout: PlateLayout, transform: ViewTransform): number[] {
  const displayed = transformPoints(layout, transform)
  const rows: Array<{ idx: number; y: number; x: number }> = displayed.map((point, idx) => ({
    idx,
    y: Number(point.y.toFixed(4)),
    x: Number(point.x.toFixed(4)),
  }))
  return rows.sort((a, b) => a.y - b.y || a.x - b.x).map((row) => row.idx)
}

/** 视觉列数：用于 ↑/↓ 整行跳转；非网格布局退化为 1。 */
export function countDisplayColumns(layout: PlateLayout, transform: ViewTransform): number {
  const displayed = transformPoints(layout, transform)
  const xs = new Set(displayed.map((p) => p.x.toFixed(4)))
  return Math.max(1, xs.size)
}

/**
 * 上下移动：按视觉行分带，取相邻行中 x 最近的索引。
 * 逐行点数不一致时（如 [6, 8, 4]）仍能按「往上一行/往下一行」移动。
 */
export function moveVerticalIndex(
  points: ReadonlyArray<{ x: number; y: number }>,
  fromIndex: number,
  delta: number
): number | null {
  if (fromIndex < 0 || fromIndex >= points.length) return null
  const bands = new Map<string, number[]>()
  points.forEach((point, index) => {
    const key = point.y.toFixed(3)
    const list = bands.get(key) ?? []
    list.push(index)
    bands.set(key, list)
  })
  const ordered = [...bands.entries()]
    .sort((a, b) => Number(a[0]) - Number(b[0]))
    .map(([, ids]) => ids)
  const currentBand = ordered.findIndex((ids) => ids.includes(fromIndex))
  if (currentBand < 0) return null
  const target = ordered[currentBand + delta]
  if (!target || target.length === 0) return null
  const from = points[fromIndex]
  const first = target[0]
  if (!from || first === undefined) return null
  const cx = from.x
  return target.reduce((best, idx) => {
    const candidate = points[idx]
    const current = points[best]
    if (!candidate || !current) return best
    return Math.abs(candidate.x - cx) < Math.abs(current.x - cx) ? idx : best
  }, first)
}

/** 预测板数（与后端 preview_plan 规则一致）。 */
export function estimatePlates(
  hostCount: number,
  phageCount: number,
  capacity: number,
  replicateCount = 1
): { blocks: number; totalPlates: number; totalWells: number; lastFill: number } {
  const hosts = Math.max(0, Math.round(hostCount))
  const phages = Math.max(0, Math.round(phageCount))
  const cap = Math.max(1, Math.round(capacity))
  const reps = Math.max(1, Math.round(replicateCount))
  if (hosts === 0 || phages === 0) {
    return { blocks: 0, totalPlates: 0, totalWells: 0, lastFill: 0 }
  }
  const blocks = Math.ceil(phages / cap)
  const totalPlates = hosts * blocks * reps
  return { blocks, totalPlates, totalWells: totalPlates * cap, lastFill: phages % cap || cap }
}
