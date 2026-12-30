/**
 * 基因类别丰度表格前端轻量解析、预览摘要与预设示例模板工具。
 */

export interface GeneAbundanceCsvSummary {
  hasGroupCol: boolean
  groupCount: number
  rowCount: number
  colNames: string[]
  previewTerms: string[]
}

const SUMMARY_ROW_TOKENS = new Set(['total', 'sum', 'all', '合计', '总计', '总和'])

function parseNumericCell(raw: string): number | null {
  const cleaned = raw.trim().replace(/,/g, '').replace(/%/g, '')
  if (!cleaned) return null
  const num = Number(cleaned)
  return Number.isFinite(num) ? num : null
}

function splitDelimitedLine(line: string, delim: string): string[] {
  const out: string[] = []
  let cur = ''
  let inQuotes = false
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i]
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        cur += '"'
        i += 1
      } else {
        inQuotes = !inQuotes
      }
      continue
    }
    if (ch === delim && !inQuotes) {
      out.push(cur.trim())
      cur = ''
      continue
    }
    cur += ch
  }
  out.push(cur.trim())
  return out
}

export function summarizeGeneAbundanceCsv(csvText: string): GeneAbundanceCsvSummary | null {
  const cleaned = csvText.replace(/^\uFEFF/, '').trim()
  if (!cleaned) return null
  const lines = cleaned
    .split(/\r?\n/)
    .map((ln) => ln.trim())
    .filter(Boolean)
  if (lines.length < 2) return null

  const firstLine = lines[0] ?? ''
  const delim = firstLine.includes('\t') && !firstLine.includes(',') ? '\t' : ','
  const header = splitDelimitedLine(firstLine, delim)
  if (header.length < 2) return null

  const dataRows = lines
    .slice(1)
    .map((ln) => splitDelimitedLine(ln, delim))
    .filter((cells) => cells.some((c) => c.length > 0))
  if (!dataRows.length) return null

  let hasGroupCol = false
  if (header.length >= 3) {
    const col1Num = dataRows.filter((r) => parseNumericCell(r[1] ?? '') !== null).length
    const col2Num = dataRows.filter((r) => parseNumericCell(r[2] ?? '') !== null).length
    if (col1Num === 0 && col2Num > 0) {
      hasGroupCol = true
    }
  }

  const valStart = hasGroupCol ? 2 : 1
  const colNames = header.slice(valStart).map((c, idx) => c || `Series_${idx + 1}`)
  if (!colNames.length) return null

  const groups = new Set<string>()
  const terms: string[] = []
  for (const row of dataRows) {
    const term = (hasGroupCol ? row[1] : row[0])?.trim() ?? ''
    if (!term || SUMMARY_ROW_TOKENS.has(term.toLowerCase())) continue
    if (hasGroupCol) {
      const grp = (row[0] ?? '').trim()
      if (grp) groups.add(grp)
    }
    terms.push(term)
  }

  if (!terms.length) return null
  return {
    hasGroupCol,
    groupCount: groups.size,
    rowCount: terms.length,
    colNames,
    previewTerms: terms.slice(0, 4),
  }
}

export function parseHighlightTerms(raw: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const part of raw.split(/[\n,，;；]+/)) {
    const trimmed = part.trim()
    if (!trimmed) continue
    const key = trimmed.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    out.push(trimmed)
  }
  return out
}

export const DEMO_GO_DISTRIBUTION_CSV = [
  'Ontology,Term,GO Number,Gene Number',
  'biological process,metabolic process,217,722',
  'biological process,cellular process,135,452',
  'biological process,localization,48,301',
  'biological process,biological regulation,20,205',
  'biological process,cellular component organization,17,27',
  'biological process,response to stimulus,13,48',
  'biological process,multi-organism process,2,2',
  'biological process,developmental process,1,4',
  'biological process,biological adhesion,1,7',
  'biological process,carbon utilization,1,1',
  'biological process,detoxification,1,1',
  'molecular function,catalytic activity,457,1043',
  'molecular function,binding,65,746',
  'molecular function,transporter activity,45,210',
  'molecular function,antioxidant activity,12,140',
  'molecular function,translation regulator activity,4,9',
  'molecular function,transcription regulator activity,3,104',
  'molecular function,structural molecule activity,1,50',
  'molecular function,molecular function regulator,1,1',
  'molecular function,small molecule sensor activity,1,10',
  'molecular function,molecular carrier activity,1,2',
  'molecular function,molecular transducer activity,1,2',
  'cellular component,cell part,27,182',
  'cellular component,protein-containing complex,24,111',
  'cellular component,organelle,3,54',
  'cellular component,membrane part,3,232',
  'cellular component,organelle part,2,3',
  'cellular component,membrane,2,204',
  'cellular component,extracellular region,1,1',
  'cellular component,extracellular region part,1,4',
].join('\n')

export const DEMO_PHAGE_FUNCTIONS_CSV = [
  'Module,Functional Category,z4-27,k13-2,3-12',
  'Structural & Morphogenesis,Tail & Host Interaction,20,12,31',
  'Structural & Morphogenesis,Head & Packaging,9,10,24',
  'Replication & Regulation,Replication & Repair,8,9,33',
  'Replication & Regulation,Transcription & Regulation,2,3,23',
  'Lysis & Host Interaction,Lysis,6,3,11',
  'Lysis & Host Interaction,Defense & Host Interaction,1,3,11',
  'Metabolism & Other,Metabolism & AMG,2,3,28',
  'Metabolism & Other,Other Functional,5,2,8',
  'Metabolism & Other,Hypothetical,82,43,121',
].join('\n')
