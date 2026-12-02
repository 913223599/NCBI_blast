/**
 * sampleTypeUtils - 菌毒种库样本类型归一化、标签映射与模板推荐工具
 */
import type { LabelPrintRecord } from '../../bridge/domains/biobankLabelPrint'
import type { SampleCategory } from './types'

export const SAMPLE_TYPE_LABELS: Record<string, string> = {
  Bacteria: '细菌',
  Phage: '噬菌体',
  Virus: '病毒',
  Fungi: '真菌',
  Archaea: '古菌',
  Plasmid: '质粒',
  GenomicDNA: '基因组DNA',
  RNA: 'RNA',
  Oligo: '寡核苷酸',
  Library: '文库',
  Protein: '蛋白',
  Enzyme: '酶',
  Antibody: '抗体',
  Peptide: '多肽',
  Antigen: '抗原',
  CompetentCell: '感受态',
  CellLine: '细胞系',
  Tissue: '组织',
  Fluid: '体液',
  Environmental: '环境样本',
  Exosome: '外泌体',
  Vesicle: '囊泡',
  Organelle: '细胞器',
  Sample: '样本',
  Other: '其他',
}

const SAMPLE_TYPE_ALIAS_MAP: Record<string, SampleCategory> = {
  bacteria: 'Bacteria',
  bacterium: 'Bacteria',
  细菌: 'Bacteria',
  菌株: 'Bacteria',
  phage: 'Phage',
  bacteriophage: 'Phage',
  噬菌体: 'Phage',
  virus: 'Virus',
  病毒: 'Virus',
  fungi: 'Fungi',
  fungus: 'Fungi',
  真菌: 'Fungi',
  archaea: 'Archaea',
  古菌: 'Archaea',
  plasmid: 'Plasmid',
  质粒: 'Plasmid',
  genomicdna: 'GenomicDNA',
  gdna: 'GenomicDNA',
  rna: 'RNA',
  oligo: 'Oligo',
  library: 'Library',
  protein: 'Protein',
  enzyme: 'Enzyme',
  antibody: 'Antibody',
  peptide: 'Peptide',
  antigen: 'Antigen',
  competentcell: 'CompetentCell',
  cellline: 'CellLine',
  tissue: 'Tissue',
  fluid: 'Fluid',
  environmental: 'Environmental',
  exosome: 'Exosome',
  vesicle: 'Vesicle',
  organelle: 'Organelle',
  sample: 'Sample',
  样本: 'Sample',
  other: 'Other',
  其他: 'Other',
}

const CANONICAL_SAMPLE_CATEGORIES = new Set<string>(Object.keys(SAMPLE_TYPE_LABELS))

export function normalizeSampleType(raw?: string | null): SampleCategory {
  const clean = String(raw || '').trim()
  if (!clean) return 'Other'
  if (CANONICAL_SAMPLE_CATEGORIES.has(clean)) {
    return clean as SampleCategory
  }
  const compact = clean.toLowerCase().replace(/[\s_-]+/g, '')
  if (Object.prototype.hasOwnProperty.call(SAMPLE_TYPE_ALIAS_MAP, compact)) {
    return SAMPLE_TYPE_ALIAS_MAP[compact]!
  }
  const lower = clean.toLowerCase()
  if (Object.prototype.hasOwnProperty.call(SAMPLE_TYPE_ALIAS_MAP, lower)) {
    return SAMPLE_TYPE_ALIAS_MAP[lower]!
  }
  return 'Other'
}

export function isPhageType(raw?: string | null): boolean {
  return normalizeSampleType(raw) === 'Phage'
}

export function isBacteriaType(raw?: string | null): boolean {
  return normalizeSampleType(raw) === 'Bacteria'
}

export function getSampleTypeLabel(raw?: string | null): string {
  const normalized = normalizeSampleType(raw)
  return SAMPLE_TYPE_LABELS[normalized] || normalized
}

export function pickDefaultLabelTemplateId(
  records: Array<Pick<LabelPrintRecord, 'sample_type' | 'sample_code' | 'code_genus'>> | null | undefined,
): 'cryovial_2ml_dm' | 'phage_cryovial_2ml_dm' {
  if (!records || records.length === 0) return 'cryovial_2ml_dm'
  let phageCount = 0
  let bacCount = 0
  for (const rec of records) {
    const rawType = String(rec.sample_type || '').trim()
    const code = String(rec.sample_code || '').trim().toUpperCase()
    const genus = String(rec.code_genus || '').trim().toUpperCase()
    if (
      isPhageType(rawType) ||
      (/^[A-Z]{2}P[A-Z]$/.test(genus)) ||
      (/^[A-Z]{2}P[A-Z]/.test(code))
    ) {
      phageCount += 1
    } else {
      bacCount += 1
    }
  }
  return phageCount > 0 && phageCount >= bacCount ? 'phage_cryovial_2ml_dm' : 'cryovial_2ml_dm'
}
