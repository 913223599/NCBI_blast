/**
 * Strain Store 类型定义
 */
import type { LabelPrintPayload, PreservationTourStop } from '../../bridge/domains/biobankPreservation'
import type { LabelPrintRecord } from '../../bridge/domains/biobankLabelPrint'
import type {
  LysisLinkBundle,
  LysisLinkContext,
  LysisLinkItem,
  LysisLinkSummary,
  LysisLinkTargetInput,
  SaveLysisLinksPayload,
  SaveLysisLinksResult,
} from '../../bridge/domains/biobankMatching'

export type {
  LysisLinkBundle,
  LysisLinkContext,
  LysisLinkItem,
  LysisLinkSummary,
  LysisLinkTargetInput,
  SaveLysisLinksPayload,
  SaveLysisLinksResult,
}

export interface LabelPrintSourceContext {
  title: string
  preservationBatchId?: string | null
  preservationPayload?: LabelPrintPayload | null
  rawStrainRecords?: StrainRecord[]
  records: LabelPrintRecord[]
  suggestedTemplateId?: string
  expandTubes?: boolean
}

export interface Freezer3DLocateTarget {
  freezerId: string
  shelfId?: string
  cabinetId?: string
  drawerId?: string
  boxId: string
  position?: string
  positions?: string[]
  sampleCode?: string
  species?: string
}

export type Freezer3DLocateRequest =
  | { mode: 'single'; target: Freezer3DLocateTarget }
  | { mode: 'batch_tour'; stops: PreservationTourStop[]; title?: string }

/** 样本分类枚举 */
export type SampleCategory = 
  | 'Bacteria' | 'Phage' | 'Virus' | 'Fungi' | 'Archaea' 
  | 'Plasmid' | 'GenomicDNA' | 'RNA' | 'Oligo' | 'Library'
  | 'Protein' | 'Enzyme' | 'Antibody' | 'Peptide' | 'Antigen'
  | 'CompetentCell' | 'CellLine' | 'Tissue' | 'Fluid' | 'Environmental'
  | 'Exosome' | 'Vesicle' | 'Organelle' | 'Sample' | 'Other'

/** 通用基础元数据 */
export interface BaseMetadata {
  description?: string
  storageMedium?: string
  passageNumber?: string
  biosafetyLevel?: 'BSL-1' | 'BSL-2' | 'BSL-3' | 'BSL-4'
  containerType?: string
  batchNumber?: string
  concentration?: string
  titer?: string
  potency?: string
  storageDate?: string
}

export interface FreezerBox {
  id: string
  name: string
  rows: number
  cols: number
  positions: Array<{
    row: number
    col: number
    label: string
    occupied: boolean
    sampleId?: string
  }>
}

export interface FreezerDrawer {
  id: string
  name: string
  boxes: FreezerBox[]
}

export interface FreezerCabinet {
  id: string
  name: string
  drawers: FreezerDrawer[]
}

export interface FreezerShelf {
  id: string
  name: string
  cabinets: FreezerCabinet[]
}

export interface Freezer {
  id: string
  name: string
  model: string
  location: string
  shelves: FreezerShelf[]
  createdAt: string
  updatedAt: string
}

export interface PendingBlastDraft {
  species?: string
  sequence?: string
  accession?: string
  strain?: string
  metadata?: Record<string, unknown>
  [key: string]: unknown
}

export interface PreservationDraftItem {
  source_module: 'blast' | 'sangon_16s' | 'manual' | string
  sample_type?: 'Bacteria' | 'Phage'
  original_code?: string
  phage_original_code?: string
  species_cn?: string
  species_latin?: string
  species?: string
  genus_code?: string
  source_flag?: string
  storage_date?: string
  country?: string
  source?: string
  host?: string
  initial_host_code?: string
  optimal_host_code?: string
  growth_temp?: string
  max_titer?: string
  storage_titer?: string
  optimal_medium?: string
  lifestyle?: string
  has_depolymerase_halo?: string
  is_base_formula?: string
  is_verified?: string
  is_sequenced?: string
  accession?: string
  sequence?: string
  identity?: number | string
  evalue?: string
  tube_count?: number
  passage?: string
}

export interface StrainRecord {
  id: string
  name: string
  accession: string
  species: string
  strain: string
  sampleType: SampleCategory
  sequenceType: 'DNA' | 'RNA' | 'Protein'
  sequence?: string
  source: string
  host: string
  country: string
  collectionDate: string
  metadata: Record<string, unknown>
  freezerId?: string
  shelfId?: string
  cabinetId?: string
  drawerId?: string
  boxId?: string
  position?: string
  sampleCode?: string
  codeSource?: string
  codeCategory?: string
  codeGenus?: string
  codeSpecies?: string
  codePassage?: number
  codeSerial?: number
  addedAt: string
}

export interface SearchFilters {
  keyword: string
  species: string
  sampleType: string
  sequenceType: string
  country: string
  dateFrom: string
  dateTo: string
  minLength?: number | null
  maxLength?: number | null
  integrityOnly?: boolean
  sortKey?: string
  sortOrder?: 'asc' | 'desc' | null
}

export interface ImportTask {
  taskId: string
  fileName: string
  status: 'queued' | 'running' | 'done' | 'error' | 'cancelled'
  progress: number
  recordCount: number
  startTime: string
}

/** 噬菌体宿主谱测定记录 (phage_host_assays) */
export interface HostAssayRecord {
  id: string
  phage_sample_id: string
  host_strain_id?: string | null
  host_name: string
  host_species?: string | null
  assay_type: 'spot' | 'eop' | 'liquid' | string
  lysis_score: number
  eop?: number | null
  spot_grade?: string | null
  plaque_diameter_mm?: number | null
  halo_diameter_mm?: number | null
  moi?: number | null
  assay_date?: string | null
  operator?: string | null
  notes?: string | null
  created_at?: string | null
  updated_at?: string | null
}

/** 聚合宿主谱热图矩阵响应 */
export interface HostAssayMatrixData {
  row_labels: string[]
  col_labels: string[]
  values: number[][]
  col_groups: string[]
  matrix_csv: string
  assay_count: number
}

/** 样本与分析任务联动记录 (sample_analysis_links) */
export interface SampleAnalysisLink {
  id: string
  sample_id: string
  module: string
  task_id: string
  task_name?: string | null
  status: string
  summary_json?: string | null
  summary?: Record<string, unknown> | unknown[] | string | null
  result_path?: string | null
  created_at?: string | null
  updated_at?: string | null
  sample_code?: string | null
  sample_name?: string | null
  sample_type?: string | null
  species?: string | null
  original_code?: string | null
}

/** 样本传代与效价批次记录 (sample_batches) */
export interface SampleBatchRecord {
  id: string
  sample_id: string
  batch_code: string
  passage_number: number
  initial_titer?: number | null
  current_titer?: number | null
  titer_unit: string
  volume_ul?: number | null
  storage_temp?: string | null
  measured_at?: string | null
  expires_at?: string | null
  notes?: string | null
  created_at?: string | null
  updated_at?: string | null
}

/** 样本详情关联序列条目 */
export interface StrainLinkedSequence {
  id: string
  sampleId?: string
  sampleCode?: string
  seqType?: string
  title?: string
  sequence?: string
  seqLen?: number
  gcContent?: number | null
  metadata?: Record<string, unknown>
  addedAt?: string
}

/** 单条样本完整详情响应 */
export interface StrainRecordDetail extends StrainRecord {
  sequences?: StrainLinkedSequence[]
  sequence_count?: number
  assay_count?: number
  batch_count?: number
  link_count?: number
  success?: boolean
  error?: string
}
