/**
 * 基因组共线性分析模块强类型定义（与后端 src/analysis/synteny/types.py 1:1 对称）
 */

export type SyntenySourceKind = 'assembly' | 'annotation' | 'biobank' | 'file'
export type SyntenyAlignMode = 'auto' | 'blastn' | 'tblastx' | 'protein' | 'hybrid'
export type SyntenyComparisonScope = 'adjacent' | 'reference' | 'all_vs_all'
export type SyntenyBlockEvent = 'collinear' | 'inversion' | 'translocation'
export type SyntenyStrand = '+' | '-'

export interface SyntenyGenomeSource {
  source_kind: SyntenySourceKind
  source_id: string
  label: string
  file_path?: string
  prefer_standardized?: boolean
  sample_id?: string
  sample_type?: string
}

export interface SyntenyRunPayload {
  task_name?: string
  genomes: SyntenyGenomeSource[]
  reference_index: number
  align_mode: SyntenyAlignMode
  comparison_scope: SyntenyComparisonScope
  auto_orient_and_order: boolean
  auto_circular_shift: boolean
  primary_only: boolean
  predict_orf_if_missing: boolean
  include_ani_matrix: boolean
  min_identity: number
  min_alignment_length: number
  min_block_length: number
  evalue: number
  max_gap_bp: number
  min_island_length: number
  async_mode?: boolean
}

export interface SyntenyAssemblySourceItem {
  task_id: string
  name: string
  sample_id: string
  sample_type: string
  tech: string
  engine: string
  total_length: number
  contigs: number
  n50: number
  gc_percent: number
  is_circular: boolean
  standardized: boolean
  fasta_path: string
  created_at: number
}

export interface SyntenyAnnotationSourceItem {
  task_id: string
  task_name: string
  sample_type: string
  feature_count: number
  genome_length: number
  created_at: string
}

export interface SyntenyBiobankSourceItem {
  sample_id: string
  name: string
  species: string
  sample_type: string
  linked_module: string
  seq_length: number
}

export interface SyntenyCapabilities {
  blastn: string | null
  tblastx: string | null
  blastp: string | null
  makeblastdb: string | null
  pyrodigal: boolean
  edlib: boolean
}

export interface SyntenySourcesResponse {
  assemblies: SyntenyAssemblySourceItem[]
  annotations: SyntenyAnnotationSourceItem[]
  biobank_samples: SyntenyBiobankSourceItem[]
  capabilities: SyntenyCapabilities
}

export interface ContigSegment {
  contig_id: string
  original_index: number
  display_order: number
  length: number
  gc_percent: number
  depth: number
  is_circular: boolean
  offset_start: number
  offset_end: number
  orientation: SyntenyStrand
  flipped: boolean
  unplaced: boolean
  circular_shift_bp: number
  ref_anchor_start?: number | null
  ref_anchor_end?: number | null
}

export interface SyntenyFeature {
  locus_tag: string
  contig_id: string
  start: number
  end: number
  contig_start: number
  contig_end: number
  strand: SyntenyStrand
  feature_type: string
  product: string
  category: string
  predicted: boolean
}

export interface SyntenyGenomeTrack {
  genome_id: string
  label: string
  source_kind: SyntenySourceKind
  source_id: string
  sample_id?: string | null
  sample_type?: string | null
  source_path: string
  total_length: number
  contig_count: number
  n50: number
  gc_percent: number
  has_annotation: boolean
  orf_predicted: boolean
  is_reference: boolean
  contigs: ContigSegment[]
  features: SyntenyFeature[]
}

export interface SyntenyAlignmentHit {
  hit_id: string
  query_genome_id: string
  target_genome_id: string
  query_contig: string
  target_contig: string
  q_start: number
  q_end: number
  t_start: number
  t_end: number
  q_contig_start: number
  q_contig_end: number
  t_contig_start: number
  t_contig_end: number
  strand: SyntenyStrand
  identity: number
  align_length: number
  evalue: number
  bitscore: number
  align_type: 'nucleotide' | 'translated' | 'protein'
}

export interface SyntenyBlock {
  block_id: string
  query_genome_id: string
  target_genome_id: string
  query_contig: string
  target_contig: string
  q_start: number
  q_end: number
  t_start: number
  t_end: number
  strand: SyntenyStrand
  event_type: SyntenyBlockEvent
  identity: number
  length_bp: number
  hit_count: number
  is_adjacent_pair: boolean
}

export interface SyntenyUnalignedIsland {
  island_id: string
  genome_id: string
  partner_genome_id: string
  contig_id: string
  start: number
  end: number
  length_bp: number
  island_kind: 'unique_insertion' | 'missing_in_query'
  gc_percent: number
  feature_count: number
  feature_products: string[]
}

export interface SyntenyPairMetrics {
  genome_a: string
  genome_b: string
  is_adjacent: boolean
  block_count: number
  collinear_count: number
  inversion_count: number
  translocation_count: number
  aligned_bp_a: number
  aligned_bp_b: number
  coverage_a_pct: number
  coverage_b_pct: number
  inversion_bp: number
  inversion_pct: number
  mean_identity: number
  ani?: number | null
  af?: number | null
  taxonomy_call: string
}

export interface SyntenySummary {
  genome_count: number
  pair_count: number
  align_mode_used: string
  engine_used: string
  total_blocks: number
  collinear_blocks: number
  inversion_blocks: number
  translocation_blocks: number
  island_count: number
  mean_coverage_pct: number
  mean_identity: number
  reordered_contigs_count: number
  flipped_contigs_count: number
  circular_shifted_contigs_count?: number
  primary_only?: boolean
  filtered_repeat_blocks_count?: number
  duration_seconds: number
}

export interface SyntenyResult {
  task_id: string
  task_name: string
  created_at: string
  reference_genome_id: string
  align_mode: SyntenyAlignMode
  comparison_scope: SyntenyComparisonScope
  summary: SyntenySummary
  genomes: SyntenyGenomeTrack[]
  pair_metrics: SyntenyPairMetrics[]
  blocks: SyntenyBlock[]
  hits: SyntenyAlignmentHit[]
  islands: SyntenyUnalignedIsland[]
  ani_matrix: Record<string, Record<string, number | null>>
  af_matrix: Record<string, Record<string, number>>
  suggested_order: string[]
  warnings: string[]
  metadata: Record<string, unknown>
}

export interface SyntenyHistoryItem {
  task_id: string
  task_name: string
  genome_count: number
  status: 'queued' | 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  progress: number
  current_step?: string
  error_msg?: string | null
  created_at: string
  updated_at?: string
  queue_position?: number
  params?: Partial<SyntenyRunPayload>
  summary?: Partial<SyntenySummary>
  result_path?: string
}

export interface SyntenyQueueSnapshot {
  is_busy: boolean
  is_paused: boolean
  paused?: boolean
  current_task_id: string | null
  running_count: number
  queued_count: number
  waiting_count: number
  running_tasks: Array<{ task_id: string; task_name?: string; progress?: number; current_step?: string }>
  waiting_tasks: Array<{ task_id: string; task_name?: string; position?: number }>
}
