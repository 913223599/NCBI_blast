/**
 * originalCodePaste.ts - 结果表格「原始编号」列共享解析、CSV-BOM 生成与键盘焦点工具
 */

export const ORIGINAL_CODE_HEADER = '原始编号'

/** 规范化用户填写的原编号（去空白，将占位符 `-` 视为未填写） */
export function normalizeOriginalCodeValue(raw: unknown): string {
  const cleaned = String(raw ?? '').trim()
  if (!cleaned || cleaned === '-') return ''
  return cleaned
}

/**
 * 解析剪贴板中的原编号序列（支持 Excel 单列或多列复制；多列仅取第一列）
 */
export function parseOriginalCodesFromClipboard(rawText: string): string[] {
  const normalized = String(rawText || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  const lines = normalized.split('\n')
  while (lines.length > 0 && lines[lines.length - 1]?.trim() === '') {
    lines.pop()
  }
  return lines.map((line) => {
    const firstCol = line.includes('\t') ? (line.split('\t')[0] ?? '') : line
    return firstCol.trim()
  })
}

/**
 * 组装带 UTF-8 BOM 的 RFC 4180 CSV 字符串（兼容 Excel 直接打开中文不乱码）
 */
export function buildCsvWithBom(headers: string[], rows: Array<Record<string, string>>): string {
  const escapeCell = (val: unknown): string => {
    const str = String(val ?? '').replace(/"/g, '""')
    return `"${str}"`
  }
  const headerLine = headers.map((h) => escapeCell(h)).join(',')
  const bodyLines = rows.map((row) => headers.map((h) => escapeCell(row[h] ?? '')).join(','))
  return '\uFEFF' + [headerLine, ...bodyLines].join('\n')
}

/**
 * 在原编号列中按下回车时将焦点移动到下一行输入框
 */
export function focusNextOriginalCodeInput(
  container: ParentNode | null,
  testIdPrefix: string,
  nextIdx: number,
): void {
  if (!container) return
  const nextEl = container.querySelector<HTMLInputElement>(`[data-testid="${testIdPrefix}${nextIdx}"]`)
  if (nextEl) {
    nextEl.focus()
    nextEl.select()
  }
}
