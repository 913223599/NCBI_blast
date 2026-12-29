/**
 * 基因组组装 (Assembly) TypeScript 类型定义
 */

export type AssemblyEngineId = 'ngcs' | 'spades';

export type SpadesAssemblyMode =
  | 'isolate'
  | 'careful'
  | 'meta'
  | 'plasmid'
  | 'metaplasmid'
  | 'metaviral'
  | 'rnaviral'
  | 'default';

export type SpadesLongReadType = 'auto' | 'nanopore' | 'pacbio';

export interface AssemblyEngineOption {
  id: AssemblyEngineId;
  name: string;
  label: string;
  ready: boolean;
  installed: boolean;
  version: string;
  recommended_version?: string;
  source?: string;
  exec_mode?: string;
  supports_frugal?: boolean;
  wsl_available?: boolean;
  hint?: string;
  supported_techs: string[];
  description: string;
}

export interface AssemblyStats {
  total_length: number;
  contigs: number;
  circular_contigs?: number;
  n50: number;
  gc_percent: number;
  avg_depth: number;
  max_contig_length?: number;
  is_circular: boolean;
  engine?: string;
  engine_version?: string;
}

export interface AssemblyTaskItem {
  id: string;
  name: string;
  sample_id?: string;
  sample_type?: string;
  tech?: 'ILLUMINA' | 'NANOPORE' | 'PACBIO_HIFI' | 'MGI' | 'HYBRID' | string;
  status: 'pending' | 'queued' | 'running' | 'completed' | 'failed' | 'aborted' | string;
  last_step?: string;
  progress: number;
  config?: {
    params?: {
      mode?: string;
      [key: string]: unknown;
    };
    [key: string]: unknown;
  };
  results?: AssemblyStats | null;
  created_at: number;
  updated_at: number;
  duration_seconds?: number | null;
  queue_position?: number;
}

export interface AssemblyRunParams {
  name: string;
  engine?: AssemblyEngineId;
  sample_type: 'BACTERIA' | 'PHAGE' | 'VIRUS' | 'METAGENOME';
  tech: 'ILLUMINA' | 'NANOPORE' | 'PACBIO_HIFI' | 'HYBRID';
  mode: 'isolate' | 'metagenome' | 'metagenome_deep' | 'unconstrained' | 'hybrid';
  spades_mode?: SpadesAssemblyMode;
  spades_frugal?: boolean;
  spades_k_list?: string;
  spades_memory_gb?: number | null;
  spades_cov_cutoff?: string;
  spades_only_assembler?: boolean;
  spades_use_scaffolds?: boolean;
  spades_long_read_type?: SpadesLongReadType;
  r1_path: string;
  r2_path?: string;
  r1_name?: string;
  r2_name?: string;
  long_reads_path?: string;
  long_reads_name?: string;
  threads?: number;
  min_read_length?: number;
  min_contig_length?: number;
  min_containment_identity?: number | null;
  max_reads?: number | null;
  enable_qc?: boolean;
  scaffold_gaps?: boolean;
  enable_polypolish?: boolean;
  meta_consensus?: boolean;
  enable_host_filter?: boolean;
  host_fasta?: string;
  host_fasta_name?: string;
  enable_depth_downsample?: boolean;
  target_depth?: number;
  estimated_genome_bp?: number;
  enable_phage_postprocess?: boolean;
}

export interface ContigDetailItem {
  name: string;
  header?: string;
  length: number;
  gc_percent: number;
  depth: number;
  is_circular: boolean;
  length_ratio: number;
  sequence?: string;
}

export interface AssemblyCheckVSummary {
  contig_id?: string;
  contig_length?: number;
  provirus?: string;
  gene_count?: number;
  viral_genes?: number;
  host_genes?: number;
  checkv_quality?: string;
  quality?: string;
  miuvig_quality?: string;
  completeness?: number | null;
  completeness_method?: string;
  contamination?: number;
  kmer_freq?: number | null;
  warnings?: string;
  status?: string;
  available?: boolean;
  reason?: string;
  evaluated_count?: number;
  contigs?: Record<string, AssemblyCheckVSummary>;
}

export interface PhageAssemblyPreprocessReport {
  host_filter?: {
    enabled: boolean;
    method?: string;
    host_fasta?: string;
    input_reads?: number;
    host_removed_reads?: number;
    retained_reads?: number;
    host_ratio_pct?: number;
    skipped_reason?: string;
  };
  downsample?: {
    enabled: boolean;
    triggered?: boolean;
    target_depth?: number;
    estimated_genome_bp?: number;
    estimated_depth_before?: number;
    estimated_depth_after?: number;
    keep_ratio?: number;
    input_reads?: number;
    output_reads?: number;
  };
}

export interface PhageAssemblyPostprocessReport {
  enabled: boolean;
  skipped?: boolean;
  primary_contig?: string;
  primary_length_bp?: number;
  dtr_itr?: {
    has_dtr: boolean;
    dtr_len: number;
    has_itr: boolean;
    itr_len: number;
  };
  circularity?: {
    verified_circular: boolean;
    spanning_reads: number;
    spanning_pairs: number;
    dtr_trimmed_bp: number;
    core_length_bp: number;
    method: string;
    evidence_summary: string;
  };
  packaging?: {
    strategy: 'cos' | 'pac' | 'DTR' | 'headful' | 'unknown' | string;
    confidence: string;
    tau_fwd?: number;
    tau_rev?: number;
    peak_distance?: number | null;
    dtr_len?: number;
    itr_len?: number;
    mapped_reads?: number;
    rationale?: string;
  };
  reorientation?: {
    rotated_contigs: number;
    method: string;
    details?: Array<{
      contig: string;
      rotated?: boolean;
      method?: string;
      strand?: string;
      offset_bp?: number;
      dtr_trimmed_bp?: number;
      reason?: string;
    }>;
  };
  standardized_fasta?: string | null;
}

export interface PhageAssemblyRefinementReport {
  preprocess?: PhageAssemblyPreprocessReport | null;
  postprocess?: PhageAssemblyPostprocessReport | null;
}

export interface AssemblyResultData {
  task_id: string;
  name: string;
  status: string;
  stats: AssemblyStats;
  checkv?: AssemblyCheckVSummary | null;
  phage_refinement?: PhageAssemblyRefinementReport | null;
  standardized_fasta_exists?: boolean;
  standardized_fasta_path?: string | null;
  contigs?: ContigDetailItem[];
  fasta_exists: boolean;
  fasta_path?: string | null;
  fasta_size_bytes?: number;
  created_at?: number;
  updated_at?: number;
  duration_seconds?: number | null;
}

export interface AssemblyQueueStatus {
  running_task: AssemblyTaskItem | null;
  waiting_count: number;
  waiting_tasks: AssemblyTaskItem[];
  is_busy: boolean;
  paused?: boolean;
  is_paused?: boolean;
}
