/**
 * 功能注释 TypeScript 类型定义
 */

export interface ContigMetaItem {
  id: string;
  description: string;
  length_bp: number;
  gc_content: number;
  selected: boolean;
}

export interface FastaInspectResult {
  success: boolean;
  error?: string;
  num_contigs: number;
  total_length: number;
  gc_content: number;
  contigs: ContigMetaItem[];
}

export interface AnnotationRunParams {
  task_name: string;
  sample_type: 'BACTERIA' | 'PHAGE' | 'VIRUS' | 'GENERAL';
  engine: 'auto' | 'phold' | 'prokka' | 'pharokka' | 'prodigal' | 'builtin';
  fasta_path?: string;
  fasta_content?: string;
  prefix: string;
  genetic_code: number;
  min_contig_len: number;
  threads?: number;
  selected_contigs?: string[];
  enable_waterfall?: boolean;
  enable_homology?: boolean;
  enable_phold?: boolean;
  enable_safety_audit?: boolean;
  enable_checkv?: boolean;
  enable_defense_scan?: boolean;
  auto_select_genetic_code?: boolean;
  enable_dnaapler?: boolean;
}

export interface FeatureRbpInfo {
  target_id?: string;
  asset_id?: string;
  identity?: number;
  evalue?: string;
  plddt_mean?: number;
  source?: string;
  method?: string;
}

export interface FeatureItem {
  id: string;
  locus_tag: string;
  contig_id?: string | null;
  feature_type: string; // CDS, tRNA, rRNA, tmRNA, CRISPR, misc_feature
  start: number;
  end: number;
  strand: '+' | '-';
  length_bp: number;
  gene_name?: string | null;
  product: string;
  protein_id?: string | null;
  protein_length_aa?: number | null;
  molecular_weight_kda?: number | null;
  translation?: string | null;
  nucleotide_seq?: string | null;
  ec_number?: string | null;
  cog?: string | null;
  category?: string | null;
  phrog?: string | null;
  function?: string | null;
  score?: string | null;
  inference?: string | null;
  transl_table?: string | null;
  extra_qualifiers?: Record<string, string[]>;
  source_engine?: string | null;
  evidence_sources?: string[];
  is_rbp?: boolean;
  rbp_info?: FeatureRbpInfo | null;
  notes?: string | null;
}

export interface ClosestPhageHit {
  phage_id: string;
  shared_cds: number;
  total_cds: number;
  shared_pct: number;
  ref_annotated_cds?: number;
  ref_shared_pct?: number;
  match_tier?: 'close' | 'distant';
  mean_identity: number;
  phage_source?: string;
  length?: number;
  taxonomy?: string;
  ictv_id?: string;
  realm?: string;
  family?: string;
  subfamily?: string;
  genus?: string;
  species?: string;
  host?: string;
  lifestyle?: string;
  completeness?: string;
  votu_id?: string;
  votu_size?: number;
  is_representative?: boolean;
}

export interface AnnotationSummary {
  total_length: number;
  num_contigs: number;
  gc_content: number;
  cds_count: number;
  trna_count: number;
  rrna_count: number;
  tmrna_count: number;
  crispr_count: number;
  other_count: number;
  total_features: number;
  annotated_count?: number;
  hypothetical_count?: number;
  rbp_count?: number;
  coding_density_pct: number;
  avg_gene_length: number;
  engine_contributions?: Record<string, number>;
  category_distribution?: Record<string, number>;
  actual_primary_engine?: string;
  genetic_code_used?: number;
  genetic_code_auto_selected?: boolean;
  lifestyle?: string | null;
  lifestyle_confidence?: number | null;
  is_safe_for_therapy?: boolean | null;
  safety_status?: string | null;
  checkv_quality?: string | null;
  checkv_completeness?: number | null;
  checkv_contamination?: number | null;
  degraded?: boolean;
  degradation_reasons?: string[];
  pipeline_diagnostics?: Array<{ stage: string; status: string; detail: string }>;
  closest_phages?: ClosestPhageHit[];
}

export interface SafetyHitItem {
  cds_id: string;
  target_id: string;
  identity: number;
  evalue: string;
  bitscore: number;
  align_len?: number;
  query_coverage?: number;
  subject_coverage?: number;
  confidence_tier?: string;
  description?: string;
  source?: string;
}

export interface DefenseHitItem {
  cds_id: string;
  hmm_name: string;
  library?: string;
  evalue?: string;
  bitscore?: number;
  category?: string;
  description?: string;
}

export interface SafetyAuditResult {
  safety_passed: boolean;
  anti_crispr_status: string;
  risk_warnings: string[];
  amr_genes: SafetyHitItem[];
  virulent_factors: SafetyHitItem[];
  anti_crispr_genes: SafetyHitItem[];
  anti_defense_systems?: DefenseHitItem[];
  host_defense_hits?: DefenseHitItem[];
  borderline_hits?: SafetyHitItem[];
  lifestyle_assessment?: Record<string, unknown> | null;
  defense_scan_status?: string | null;
}

export interface QueuedTaskItem {
  task_id: string;
  task_name: string;
  sample_type: string;
  engine: string;
  status: 'queued' | 'running';
  position: number;
  created_at: string;
}

export interface AnnotationQueueStatus {
  is_busy: boolean;
  is_paused: boolean;
  current_task: {
    task_id: string;
    task_name: string;
    status: string;
    progress: number;
    current_step: string;
  } | null;
  waiting_count: number;
  waiting_tasks: QueuedTaskItem[];
}

export interface AnnotationTaskItem {
  task_id: string;
  task_name: string;
  sample_type: string;
  engine: string;
  status: 'pending' | 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  progress: number;
  current_step: string;
  position?: number;
  error_msg?: string | null;
  created_at: string;
  updated_at: string;
  summary?: AnnotationSummary;
  files?: Record<string, string>;
  features?: FeatureItem[];
  feature_count?: number;
  gbk_content?: string;
  safety_audit?: SafetyAuditResult;
  checkv_quality?: string | null;
}

export interface ProgressEventPayload {
  task_id: string;
  progress: number;
  current_step: string;
  log?: string;
}

