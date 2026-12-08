/**
 * tableKeyboardNav.ts - 数据表可编辑单元格方向键与回车焦点切换工具
 * 支持在 <tbody> 内的 <input> / <select> / <textarea> 矩阵间上下左右移动焦点。
 */

export const EDITABLE_CELL_SELECTOR =
  'input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]):not([disabled]):not([readonly]), select:not([disabled]), textarea:not([disabled]):not([readonly])'

const TEXT_SELECTABLE_TYPES = new Set(['text', 'search', 'url', 'tel', 'password', ''])

export function isTextSelectableInput(el: HTMLElement): el is HTMLInputElement {
  if (!(el instanceof HTMLInputElement)) return false
  return TEXT_SELECTABLE_TYPES.has((el.type || '').toLowerCase())
}

function isHorizontalBoundary(
  valueLength: number,
  selStart: number | null,
  selEnd: number | null,
  direction: 'left' | 'right',
): boolean {
  if (valueLength === 0) return true
  if (selStart === null || selEnd === null) return true
  if (selStart === 0 && selEnd === valueLength) return true
  if (direction === 'left') return selStart === 0 && selEnd === 0
  return selStart === valueLength && selEnd === valueLength
}

export function canMoveHorizontallyFromInput(
  input: HTMLInputElement,
  direction: 'left' | 'right',
): boolean {
  if (!isTextSelectableInput(input)) return true
  return isHorizontalBoundary(input.value.length, input.selectionStart, input.selectionEnd, direction)
}

function canMoveHorizontallyFromControl(
  target: HTMLElement,
  direction: 'left' | 'right',
): boolean {
  if (target instanceof HTMLInputElement) {
    return canMoveHorizontallyFromInput(target, direction)
  }
  if (target instanceof HTMLTextAreaElement) {
    return isHorizontalBoundary(
      target.value.length,
      target.selectionStart,
      target.selectionEnd,
      direction,
    )
  }
  return true
}

export function focusEditableCell(el: HTMLElement): void {
  el.focus()
  if (isTextSelectableInput(el)) {
    el.select()
  }
  if (typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
}

function collectEditableRows(tbody: HTMLElement): Array<Array<HTMLElement>> {
  const rows: Array<Array<HTMLElement>> = []
  const trList = Array.from(tbody.children).filter(
    (el): el is HTMLTableRowElement => el.tagName === 'TR',
  )
  for (const tr of trList) {
    const controls = Array.from(tr.querySelectorAll<HTMLElement>(EDITABLE_CELL_SELECTOR))
    if (controls.length > 0) {
      rows.push(controls)
    }
  }
  return rows
}

function findControlCoords(
  rowsControls: Array<Array<HTMLElement>>,
  target: HTMLElement,
): { rowIdx: number; colIdx: number } | null {
  for (let rowIdx = 0; rowIdx < rowsControls.length; rowIdx += 1) {
    const colIdx = rowsControls[rowIdx]?.indexOf(target) ?? -1
    if (colIdx !== -1) return { rowIdx, colIdx }
  }
  return null
}

export interface TableKeyboardNavOptions {
  enableEnterDown?: boolean
}

/**
 * 处理表格 <tbody> 内方向键与可选回车导航。
 * 返回 true 表示已拦截并切换焦点；返回 false 表示交由浏览器原生处理。
 */
export function handleTableCellArrowNavigation(
  event: KeyboardEvent,
  tbody: HTMLElement | null,
  options?: TableKeyboardNavOptions,
): boolean {
  if (!tbody || event.isComposing) return false
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return false

  const key = event.key
  const isVertical = key === 'ArrowUp' || key === 'ArrowDown' || (Boolean(options?.enableEnterDown) && key === 'Enter')
  const isHorizontal = key === 'ArrowLeft' || key === 'ArrowRight'
  if (!isVertical && !isHorizontal) return false

  const target = event.target instanceof HTMLElement ? event.target : null
  if (!target || !tbody.contains(target) || !target.matches(EDITABLE_CELL_SELECTOR)) {
    return false
  }

  const rowsControls = collectEditableRows(tbody)
  const coords = findControlCoords(rowsControls, target)
  if (!coords) return false

  if (isVertical) {
    if (target instanceof HTMLSelectElement) return false
    const delta = key === 'ArrowUp' ? -1 : 1
    const nextRowIdx = coords.rowIdx + delta
    if (nextRowIdx < 0 || nextRowIdx >= rowsControls.length) return false
    const nextRow = rowsControls[nextRowIdx]
    if (!nextRow || nextRow.length === 0) return false
    const nextEl = nextRow[Math.min(coords.colIdx, nextRow.length - 1)]
    if (!nextEl) return false
    event.preventDefault()
    focusEditableCell(nextEl)
    return true
  }

  const direction = key === 'ArrowLeft' ? 'left' : 'right'
  if (!canMoveHorizontallyFromControl(target, direction)) return false

  const currentRow = rowsControls[coords.rowIdx]
  if (!currentRow) return false
  const nextColIdx = coords.colIdx + (direction === 'left' ? -1 : 1)
  if (nextColIdx < 0 || nextColIdx >= currentRow.length) return false
  const nextEl = currentRow[nextColIdx]
  if (!nextEl) return false
  event.preventDefault()
  focusEditableCell(nextEl)
  return true
}
