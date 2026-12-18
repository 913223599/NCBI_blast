/**
 * 前噬菌体与噬菌体智能发现工作台 TypeScript 类型定义 (Student V4.2)
 */

export interface PhageDecoderDefaults {
  seed_threshold: number
  extend_threshold: number
  sub_threshold: number
  merge_gap_bp: number
  min_region_bp: number
}

export interface PhageModelInfo {
  model_id: string
  label: string
  version: string
  priority: number
  path: string
  weights_file: string
  params: number
  feature_profile?: string
  func_dim?: number
  has_context_refiner: boolean
  has_subbin_refiner: boolean
  has_unified_judge?: boolean
  unified_judge_dir?: string
  unified_models_root?: string
  decoder_defaults: PhageDecoderDefaults
  recommended: boolean
}

export interface PhageComputeEnv {
  cpu_cores: number
  safe_workers: number
  cuda_available: boolean
  gpu_name: string
  gpu_vram_gb: number
  default_device: 'cuda' | 'cpu'
}

export interface PhageProteinGateStatus {
  ready: boolean
  blastp_bin: string
  blast_db: string
}

export interface PhageCapabilities {
  models: PhageModelInfo[]
  compute: PhageComputeEnv
  protein_gate: PhageProteinGateStatus
  has_model: boolean
}

export interface PhageContigInspectItem {
  id: string
  length: number
  gc_percent: number
  description?: string
}

export interface PhageProfileBin {
  start_bp: number
  end_bp: number
  prob: number
  in_region: boolean
}

export interface PhageRegionCheckV {
  contig_id?: string
  contig_length?: number
  provirus?: string
  gene_count?: number
  viral_genes?: number
  host_genes?: number
  checkv_quality?: string
  miuvig_quality?: string
  completeness?: number | null
  completeness_method?: string
  contamination?: number
  kmer_freq?: number | null
  warnings?: string
}

export interface PhageAttSiteInfo {
  found?: boolean
  motif?: string
  attL?: string
  attR?: string
  attL_start_1based?: number
  attR_end_1based?: number
  mismatches?: number
}

export interface PhageSummaryCheckV {
  status?: string
  available?: boolean
  reason?: string
  summary_tsv?: string
  evaluated_count?: number
  matched_count?: number
  high_quality_count?: number
  primary?: PhageRegionCheckV | null
}

export interface PhageRegionItem {
  index: number
  region_id: string
  contig_id: string
  start_bp: number
  end_bp: number
  start_1based: number
  end_1based: number
  length_bp: number
  peak_score: number
  mean_score: number
  window_count: number
  gc_percent: number
  orf_count: number
  completeness_key: string
  completeness_label: string
  gate_decision: string
  gate_tier: string
  hallmark_hits: number
  non_amg_hits: number
  transposase_hits: number
  amg_hits: number
  matched_titles: string[]
  profile: PhageProfileBin[]
  gbk_file: string
  checkv?: PhageRegionCheckV | null
  att_site?: PhageAttSiteInfo | null
  functional_modules?: {
    active_modules?: string[]
    has_structural_core?: boolean
    has_lysis_module?: boolean
    structural_completeness_hint?: string
    unified_mean_phage_prob?: number
    unified_core_sum?: number
    unified_core_active_count?: number
    unified_max_p9?: number
    att_site?: PhageAttSiteInfo | null
    [key: string]: unknown
  }
}

export interface PhageRejectedCandidate {
  contig_id: string
  start_bp: number
  end_bp: number
  length_bp: number
  peak_score: number
  hallmark_hits: number
  transposase_hits: number
  matched_titles: string[]
}

export interface PhageBaseTrackBin {
  start_bp: number
  end_bp: number
  gc_pct: number
  gc_skew: number
  gene_count: number
}

export interface PhageScoreTrackBin {
  start_bp: number
  end_bp: number
  max_prob: number
  mean_prob: number
}

export interface PhageBaseFeature {
  index: number
  type: string
  start_bp: number
  end_bp: number
  strand: number
  locus_tag: string
  gene: string
  product: string
  note: string
  source: string
  overlay_region_id: string | null
  in_prophage: boolean
}

export interface PhageContigOverlayData {
  contig_id: string
  length_bp: number
  gc_percent: number
  source_format: string
  base_tracks: PhageBaseTrackBin[]
  score_tracks: PhageScoreTrackBin[]
  base_features: PhageBaseFeature[]
  regions: PhageRegionItem[]
  rejected_candidates: PhageRejectedCandidate[]
  contigs?: PhageContigSummary[]
}

export interface PhageScanSummary {
  contig_count: number
  total_bp: number
  total_windows: number
  raw_region_count: number
  region_count: number
  rejected_count: number
  total_prophage_bp: number
  prophage_fraction_pct: number
  source_format?: string
  model_id: string
  model_version: string
  model_label: string
  device_used: string
  apply_protein_gate: boolean
  timings_sec: Record<string, number>
  routing_stats?: {
    protein_skip_ratio?: number
    unified_judge_mode?: boolean
    [key: string]: unknown
  }
  checkv?: PhageSummaryCheckV | null
}

export interface PhageContigSummary {
  id: string
  length: number
  gc_percent: number
  hit_count: number
  source_format?: string
  base_feature_count?: number
  overlay_file?: string
}

export interface PhageScanResultPayload {
  task_id: string
  task_name: string
  summary: PhageScanSummary
  contigs: PhageContigSummary[]
  regions: PhageRegionItem[]
  rejected_candidates: PhageRejectedCandidate[]
  files: Record<string, string>
}

export interface PhageTaskRecord {
  task_id: string
  task_name: string
  model_id: string
  model_version: string
  device: string
  apply_protein_gate: boolean
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
  progress: number
  current_step: string
  error_msg?: string
  created_at: string
  updated_at: string
  summary: Partial<PhageScanSummary>
  files: Record<string, string>
  result_path: string
  queue_position?: number
}

export interface PhageQueueTaskItem {
  task_id: string
  task_name: string
  model_version?: string
  device?: string
  apply_protein_gate?: boolean
  status?: string
  progress?: number
  current_step?: string
  created_at?: string
  position?: number
}

export interface PhageQueueSnapshot {
  max_workers: number
  is_busy?: boolean
  paused?: boolean
  is_paused?: boolean
  running: string[]
  queued: string[]
  running_count: number
  queued_count: number
  running_tasks?: PhageQueueTaskItem[]
  waiting_tasks?: PhageQueueTaskItem[]
}

export interface PhageLogItem {
  time: string
  line: string
  level: string
}

export interface PhageDirectoryFileItem {
  path: string
  relative_path: string
  name: string
  parent_dir: string
  size_bytes: number
  format: 'fasta' | 'genbank'
  suggested_task_name: string
}

export interface PhageDirectoryScanResponse {
  directory_path: string
  recursive: boolean
  total_files: number
  truncated: boolean
  max_files?: number
  files: PhageDirectoryFileItem[]
}

export interface PhageBatchSubmitFile {
  fasta_path: string
  task_name: string
}

export interface PhageBatchSubmitPayload {
  files: PhageBatchSubmitFile[]
  task_name_prefix?: string
  form: PhageScanForm
}

export interface PhageScanForm {
  task_name: string
  model_id?: string
  fasta_path: string
  fasta_content: string
  selected_contigs: string[]
  custom_model_dir: string
  device: 'auto' | 'cuda' | 'cpu'
  workers: number
  apply_protein_gate: boolean
  blast_db: string
  enable_checkv?: boolean
  seed_threshold: number
  extend_threshold: number
  sub_threshold: number
  merge_gap_bp: number
  min_region_bp: number
}

