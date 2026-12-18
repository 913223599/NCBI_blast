/**
 * ledgerColumns - 菌株 / 噬菌体 / 全部样本分离式台账的列可见性与列定义配置
 */
import type { StrainRecord } from '../../../stores/strain'
import { formatTiterScientific } from '../../../utils/titerFormat'

export type LedgerMode = 'bacteria' | 'phage' | 'all'

export interface LedgerColumnVisibility {
  sampleCode: boolean
  species: boolean
  strain: boolean
  sampleType: boolean
  country: boolean
  source: boolean
  host: boolean
  initialHostCode: boolean
  maxTiter: boolean
  storageTiter: boolean
  lifestyle: boolean
  phageFeatures: boolean
  collectionDate: boolean
  location: boolean
  lysisLink: boolean
  accession: boolean
  name: boolean
  sequenceType: boolean
  addedAt: boolean
}

export interface LedgerColumnOption {
  key: keyof LedgerColumnVisibility
  label: string
}

export function createColumnVisibilityForMode(mode: LedgerMode): LedgerColumnVisibility {
  if (mode === 'phage') {
    return {
      sampleCode: true,
      species: true,
      strain: true,
      sampleType: false,
      country: true,
      source: true,
      host: true,
      initialHostCode: true,
      maxTiter: true,
      storageTiter: true,
      lifestyle: true,
      phageFeatures: true,
      collectionDate: true,
      location: true,
      lysisLink: true,
      accession: false,
      name: false,
      sequenceType: false,
      addedAt: false,
    }
  }
  if (mode === 'bacteria') {
    return {
      sampleCode: true,
      species: true,
      strain: true,
      sampleType: false,
      country: true,
      source: true,
      host: true,
      initialHostCode: false,
      maxTiter: false,
      storageTiter: false,
      lifestyle: false,
      phageFeatures: false,
      collectionDate: true,
      location: true,
      lysisLink: true,
      accession: false,
      name: false,
      sequenceType: false,
      addedAt: false,
    }
  }
  return {
    sampleCode: true,
    species: true,
    strain: true,
    sampleType: true,
    country: true,
    source: true,
    host: true,
    initialHostCode: false,
    maxTiter: false,
    storageTiter: false,
    lifestyle: false,
    phageFeatures: false,
    collectionDate: true,
    location: true,
    lysisLink: true,
    accession: false,
    name: false,
    sequenceType: false,
    addedAt: false,
  }
}

export function getColumnOptionsForMode(mode: LedgerMode): LedgerColumnOption[] {
  if (mode === 'phage') {
    return [
      { key: 'sampleCode', label: '噬菌体编号' },
      { key: 'species', label: '物种 / 宿主物种' },
      { key: 'strain', label: '噬菌体原编号' },
      { key: 'host', label: '最适宿主菌' },
      { key: 'initialHostCode', label: '初始宿主菌' },
      { key: 'maxTiter', label: '最高效价' },
      { key: 'storageTiter', label: '入库效价' },
      { key: 'lifestyle', label: '生活史' },
      { key: 'phageFeatures', label: '解聚环 / 基础方' },
      { key: 'source', label: '毒株来源' },
      { key: 'country', label: '地区' },
      { key: 'collectionDate', label: '入库时间' },
      { key: 'location', label: '保存位置' },
      { key: 'lysisLink', label: '裂解关联' },
      { key: 'accession', label: 'NCBI 登录号' },
      { key: 'name', label: '名称' },
      { key: 'sequenceType', label: '序列类型' },
      { key: 'addedAt', label: '录入时间' },
    ]
  }
  return [
    { key: 'sampleCode', label: mode === 'bacteria' ? '菌株编号' : '样本编号' },
    { key: 'species', label: '物种' },
    { key: 'strain', label: mode === 'bacteria' ? '菌株(原编号)' : '原始编号' },
    ...(mode === 'all' ? [{ key: 'sampleType' as const, label: '类型' }] : []),
    { key: 'country', label: '地区' },
    { key: 'source', label: '来源' },
    { key: 'host', label: '宿主' },
    { key: 'collectionDate', label: '入库时间' },
    { key: 'location', label: '保存位置' },
    { key: 'lysisLink', label: '裂解关联' },
    { key: 'accession', label: 'NCBI 登录号' },
    { key: 'name', label: '名称' },
    { key: 'sequenceType', label: '序列类型' },
    { key: 'addedAt', label: '录入时间' },
  ]
}

export function getMetaText(record: StrainRecord, ...keys: string[]): string {
  const meta = (record.metadata || {}) as Record<string, unknown>
  for (const key of keys) {
    const val = meta[key]
    if (val !== undefined && val !== null && String(val).trim() !== '') {
      return String(val).trim()
    }
  }
  return ''
}

export function getPhageOriginalCode(record: StrainRecord): string {
  return getMetaText(record, 'phageOriginalCode', 'originalCode') || record.strain || ''
}

export function getPhageOptimalHost(record: StrainRecord): string {
  const optimal = getMetaText(record, 'optimalHostCode')
  if (optimal) return optimal
  const initial = getMetaText(record, 'initialHostCode')
  const fallback = getMetaText(record, 'hostStrain') || String(record.host || '').trim()
  // 仅有初始宿主菌编号且通用宿主字段与其一致时，不在「最适宿主菌」列重复显示
  if (initial && fallback === initial) return ''
  return fallback
}

export function getPhageInitialHost(record: StrainRecord): string {
  return getMetaText(record, 'initialHostCode')
}

export function getPhageMaxTiter(record: StrainRecord): string {
  return formatTiterScientific(getMetaText(record, 'maxTiter'))
}

export function getPhageStorageTiter(record: StrainRecord): string {
  return formatTiterScientific(getMetaText(record, 'storageTiter', 'titer', 'potency'))
}

export function getPhageLifestyle(record: StrainRecord): string {
  return getMetaText(record, 'lifestyle')
}

export function getPhageFeatureTags(record: StrainRecord): string[] {
  const tags: string[] = []
  const halo = getMetaText(record, 'hasDepolymeraseHalo')
  const baseFormula = getMetaText(record, 'isBaseFormula')
  if (halo === '是' || halo.toLowerCase() === 'true' || halo.toLowerCase() === 'yes') {
    tags.push('解聚环')
  }
  if (baseFormula === '是' || baseFormula.toLowerCase() === 'true' || baseFormula.toLowerCase() === 'yes') {
    tags.push('基础方')
  }
  return tags
}
