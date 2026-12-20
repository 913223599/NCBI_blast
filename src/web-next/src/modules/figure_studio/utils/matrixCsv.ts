/**
 * matrixCsv - 宿主谱 CSV / TSV 矩阵方向识别与无损转置纯工具
 * 与后端 data_bridge.parse_matrix_csv 的分隔符嗅探规则保持一致。
 */

export type MatrixDelimiter = ',' | '\t'
export type MatrixOrientation = 'phage_rows' | 'host_rows' | 'generic'

export interface MatrixOrientationSummary {
  orientation: MatrixOrientation
  rowCount: number
  colCount: number
}

export interface TransposeResult {
  csv: string
  rowCount: number
  colCount: number
}

export function detectMatrixDelimiter(headerLine: string): MatrixDelimiter {
  return headerLine.includes('\t') && !headerLine.includes(',') ? '\t' : ','
}

function parseDelimitedLine(line: string, delimiter: MatrixDelimiter): string[] {
  const cells: string[] = []
  let current = ''
  let inQuotes = false
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i]!
    if (inQuotes) {
      if (ch === '"') {
        if (line[i + 1] === '"') {
          current += '"'
          i += 1
        } else {
          inQuotes = false
        }
      } else {
        current += ch
      }
    } else if (ch === '"') {
      inQuotes = true
    } else if (ch === delimiter) {
      cells.push(current.trim())
      current = ''
    } else {
      current += ch
    }
  }
  cells.push(current.trim())
  return cells
}

function formatDelimitedCell(cell: string, delimiter: MatrixDelimiter): string {
  const needsQuote = cell.includes(delimiter) || cell.includes('"') || cell.includes('\n') || cell.includes('\r')
  if (!needsQuote) return cell
  return `"${cell.replaceAll('"', '""')}"`
}

export function parseMatrixCsv(csvText: string): { rows: string[][]; delimiter: MatrixDelimiter } {
  const lines = csvText
    .replaceAll('\r\n', '\n')
    .replaceAll('\r', '\n')
    .split('\n')
    .filter((ln) => ln.trim().length > 0)
  if (lines.length === 0) {
    return { rows: [], delimiter: ',' }
  }
  const delimiter = detectMatrixDelimiter(lines[0]!)
  const rows = lines.map((ln) => parseDelimitedLine(ln, delimiter))
  return { rows, delimiter }
}

export function serializeMatrixCsv(rows: string[][], delimiter: MatrixDelimiter = ','): string {
  return rows
    .map((row) => row.map((cell) => formatDelimitedCell(cell, delimiter)).join(delimiter))
    .join('\n')
}

function looksLikePhageLabel(label: string): boolean {
  return /^[A-Z]{2}P[A-Z]\d+/i.test(label) || /phage|噬菌体/i.test(label)
}

function looksLikeHostLabel(label: string): boolean {
  return /^[A-Z]{2}B[A-Z]\d+/i.test(label) || /vibrio|ecoli|e\.\s*coli|salmonella|host|strain|菌|弧菌|沙门/i.test(label)
}

function countMatches(labels: string[], predicate: (lbl: string) => boolean): number {
  let hit = 0
  for (const lbl of labels) {
    if (predicate(lbl)) hit += 1
  }
  return hit
}

export function summarizeMatrixOrientation(csvText: string): MatrixOrientationSummary | null {
  const { rows } = parseMatrixCsv(csvText)
  if (rows.length < 2) return null
  const header = rows[0] ?? []
  const colLabels = header.slice(1).filter((c) => c.length > 0)
  const dataRows = rows.slice(1).filter((r) => (r[0] ?? '').length > 0)
  if (colLabels.length === 0 || dataRows.length === 0) return null
  const rowLabels = dataRows.map((r) => r[0]!)

  const rPhage = countMatches(rowLabels, looksLikePhageLabel)
  const cPhage = countMatches(colLabels, looksLikePhageLabel)
  const rHost = countMatches(rowLabels, looksLikeHostLabel)
  const cHost = countMatches(colLabels, looksLikeHostLabel)

  const phageRowsScore = rPhage / rowLabels.length + cHost / colLabels.length
  const hostRowsScore = rHost / rowLabels.length + cPhage / colLabels.length

  let orientation: MatrixOrientation = 'generic'
  if (phageRowsScore > hostRowsScore && phageRowsScore >= 0.4) {
    orientation = 'phage_rows'
  } else if (hostRowsScore > phageRowsScore && hostRowsScore >= 0.4) {
    orientation = 'host_rows'
  } else {
    const corner = (header[0] ?? '').toLowerCase()
    if (corner.includes('phage') || corner.includes('噬菌体')) {
      orientation = 'phage_rows'
    } else if (corner.includes('host') || corner.includes('strain') || corner.includes('宿主') || corner.includes('菌株')) {
      orientation = 'host_rows'
    }
  }

  return {
    orientation,
    rowCount: rowLabels.length,
    colCount: colLabels.length,
  }
}

export function transposeMatrixCsv(csvText: string): TransposeResult | null {
  const { rows, delimiter } = parseMatrixCsv(csvText)
  if (rows.length < 2) return null
  const maxCols = rows.reduce((m, r) => Math.max(m, r.length), 0)
  if (maxCols < 2) return null

  const transposed: string[][] = []
  for (let c = 0; c < maxCols; c += 1) {
    const newRow: string[] = []
    for (let r = 0; r < rows.length; r += 1) {
      newRow.push(rows[r]?.[c] ?? '')
    }
    transposed.push(newRow)
  }
  return {
    csv: serializeMatrixCsv(transposed, delimiter),
    rowCount: maxCols - 1,
    colCount: rows.length - 1,
  }
}
