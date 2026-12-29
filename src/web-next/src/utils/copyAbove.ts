/**
 * copyAbove - 通用表格/表单「同上」向上取值与撤销工具
 */

export interface CopyAboveOptions<T> {
  /** 判断目标单元格是否视为空（例如 '' 或 '待分类'） */
  isEmpty?: (value: unknown) => boolean
  /** 跳过不参与沿用/填充的行（例如质控行、测序失败行） */
  skipRow?: (row: T, index: number) => boolean
}

export interface CopyAboveChange<T> {
  row: T
  index: number
  previousValue: unknown
  nextValue: unknown
}

export interface CopyAbovePlan<T> {
  sourceIndex: number
  targetIndex: number
  value: unknown
  changes: Array<CopyAboveChange<T>>
}

function defaultIsEmpty(value: unknown): boolean {
  return value === null || value === undefined || String(value).trim() === ''
}

/**
 * 计算从 targetIndex 向上寻找最近非空值并填充到 (sourceIndex, targetIndex] 区间的变更计划。
 * 若中间存在空行，一并沿用；若紧邻上一行即非空，仅填充 targetIndex。
 */
export function planCopyAbove<T, K extends keyof T>(
  rows: T[],
  targetIndex: number,
  key: K,
  options: CopyAboveOptions<T> = {}
): CopyAbovePlan<T> | null {
  if (targetIndex <= 0 || targetIndex >= rows.length) return null
  const isEmpty = options.isEmpty ?? defaultIsEmpty
  const skipRow = options.skipRow

  let sourceIndex = targetIndex - 1
  while (sourceIndex >= 0) {
    const candidate = rows[sourceIndex]
    if (!candidate || (skipRow && skipRow(candidate, sourceIndex)) || isEmpty(candidate[key])) {
      sourceIndex -= 1
      continue
    }
    break
  }
  if (sourceIndex < 0) return null

  const sourceRow = rows[sourceIndex]
  if (!sourceRow) return null
  const value = sourceRow[key]
  const changes: Array<CopyAboveChange<T>> = []
  for (let i = sourceIndex + 1; i <= targetIndex; i += 1) {
    const row = rows[i]
    if (!row || (skipRow && skipRow(row, i))) continue
    changes.push({
      row,
      index: i,
      previousValue: row[key],
      nextValue: value,
    })
  }
  if (changes.length === 0) return null
  return { sourceIndex, targetIndex, value, changes }
}

/** 应用计划并返回可供撤销的快照列表 */
export function applyCopyAbove<T, K extends keyof T>(
  plan: CopyAbovePlan<T>,
  key: K
): Array<CopyAboveChange<T>> {
  for (const ch of plan.changes) {
    ch.row[key] = ch.nextValue as T[K]
  }
  return plan.changes
}

/** 撤销最近一次「同上」操作 */
export function undoCopyAbove<T, K extends keyof T>(
  changes: Array<CopyAboveChange<T>>,
  key: K
): void {
  for (const ch of changes) {
    ch.row[key] = ch.previousValue as T[K]
  }
}
