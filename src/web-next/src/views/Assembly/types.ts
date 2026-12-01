/**
 * 基因组组装 (Assembly) TypeScript 类型定义
 */

export interface AssemblyStats {
  total_length: number;
  contigs: number;
  n50: number;
  gc_percent: number;
  avg_depth: number;
  max_contig_length?: number;
  is_circular: boolean;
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
  duration_seconds?: number;
  queue_position?: number;
}

export interface AssemblyRunParams {
  name: string;
  sample_type: 'BACTERIA' | 'PHAGE' | 'VIRUS' | 'METAGENOME';
  tech: 'ILLUMINA' | 'NANOPORE' | 'PACBIO_HIFI' | 'HYBRID';
  mode: 'isolate' | 'metagenome' | 'metagenome_deep' | 'unconstrained' | 'hybrid';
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
}

export interface AssemblyResultData {
  task_id: string;
  name: string;
  status: string;
  stats: AssemblyStats;
  checkv?: AssemblyCheckVSummary | null;
  contigs?: ContigDetailItem[];
  fasta_exists: boolean;
  fasta_path?: string | null;
  fasta_size_bytes?: number;
  created_at?: number;
  updated_at?: number;
  duration_seconds?: number;
}

export interface AssemblyQueueStatus {
  running_task: AssemblyTaskItem | null;
  waiting_count: number;
  waiting_tasks: AssemblyTaskItem[];
  is_busy: boolean;
  paused?: boolean;
  is_paused?: boolean;
}
