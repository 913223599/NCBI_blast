/**
 * 桥接域模块：菌毒种库配型谱、干湿基因组桥接与本地实验资料附件归档
 */
import type { PlateLayout } from '../../utils/plateLayout'
import { API_BASE, apiDelete, apiGet, apiPost, getClientId } from '../httpClient'

export type MatchingMetric =
  | 'lysis_score'
  | 'eop'
  | 'growth_inhibition_pct'
  | 'auc_ratio'
  | 'plaque_diameter_mm'
  | 'halo_diameter_mm'

export type MatchingAggregation = 'mean' | 'max' | 'median' | 'latest'

export interface MatchingPanel {
  id: string
  name: string
  description: string
  assay_method: string
  default_metric: MatchingMetric | string
  default_conditions: Record<string, unknown>
  connector_id: string | null
  last_synced_at: string | null
  is_local_archived: boolean
  created_at: string | null
  updated_at: string | null
  assay_count?: number
  /** 实验短码，例如 E1209-01 */
  experiment_code?: string | null
  dish_shape?: 'square' | 'round'
  plate_capacity?: number
  layout?: PlateLayout | null
  fill_order?: 'row' | 'col' | 'serpentine'
  axis?: 'host_per_plate' | 'phage_per_plate'
  replicate_count?: number
  status?: 'draft' | 'designed' | 'reading' | 'done'
  operator?: string | null
  assay_date?: string | null
}

export interface MatchingPanelPayload {
  id?: string
  name: string
  description?: string
  assay_method?: string
  default_metric?: string
  default_conditions?: Record<string, unknown>
  connector_id?: string | null
  is_local_archived?: boolean
  experiment_code?: string
  dish_shape?: 'square' | 'round'
  plate_capacity?: number
  layout?: PlateLayout
  fill_order?: 'row' | 'col' | 'serpentine'
  replicate_count?: number
  status?: string
  operator?: string | null
  assay_date?: string | null
}

export interface ExperimentScopeEntry {
  sample_id?: string
  name: string
  species?: string
}

export interface ExperimentDesignPayload {
  hosts: ExperimentScopeEntry[]
  phages: ExperimentScopeEntry[]
  layout: PlateLayout
  fill_order?: 'row' | 'col' | 'serpentine'
  replicate_count?: number
  experiment_code?: string
  operator?: string
  assay_date?: string
}

export interface ExperimentPreview {
  success?: boolean
  axis?: string
  capacity: number
  host_count: number
  phage_count: number
  blocks: number
  plates_per_unit: number
  total_plates: number
  total_wells: number
  last_block_fill: number
  empty_wells_per_plate?: number
  warnings: string[]
}

export interface MatchingPlateWell {
  id?: string
  plate_id?: string
  well_label: string
  well_index: number
  row: number | null
  col: number | null
  pos_x: number
  pos_y: number
  phage_sample_id: string | null
  phage_name: string | null
  /** normal | void（异常/双斑/污染点位不参与读数统计） */
  well_status?: 'normal' | 'void' | string
  notes?: string | null
}

export type MatchingPlateStatus = 'designed' | 'spotted' | 'read' | 'void'

export interface MatchingPlateSummary {
  id: string
  panel_id: string
  plate_no: string
  host_strain_id: string | null
  host_name: string
  host_species: string | null
  block_index: number
  replicate_index: number
  capacity: number
  status: MatchingPlateStatus
  layout?: PlateLayout | null
  orientation?: Record<string, unknown> | null
  well_count: number
  assigned_count: number
  read_count: number
  notes?: string | null
}

export interface MatchingPlateDetail extends MatchingPlateSummary {
  wells: MatchingPlateWell[]
  assays: MatchingAssayItem[]
}

export interface PlateReadingInput {
  well_label: string
  spot_grade?: string | null
  lysis_score?: number | null
  eop?: number | null
  has_halo?: boolean
  is_turbid?: boolean
  read_timepoint?: string | null
  condition?: Record<string, unknown>
  notes?: string | null
  assay_date?: string | null
  operator?: string | null
}

export interface OdCurvePoint {
  t?: number
  od?: number
  time_h?: number
  treated_od?: number
  control_od?: number
}

export interface MatchingAssayItem {
  id: string
  panel_id: string | null
  phage_sample_id: string
  phage_name: string | null
  host_strain_id: string | null
  host_name: string
  host_species: string | null
  assay_type: string
  lysis_score: number
  eop: number | null
  spot_grade: string | null
  plaque_diameter_mm: number | null
  halo_diameter_mm: number | null
  moi: number | null
  replicate_index: number
  growth_inhibition_pct: number | null
  auc_ratio: number | null
  od_curve: OdCurvePoint[] | null
  condition: Record<string, unknown>
  assay_date: string | null
  operator: string | null
  notes: string | null
  source_type: string
  source_connector_id: string | null
  external_row_key: string | null
  synced_at: string | null
  is_verified: boolean
  plate_id?: string | null
  well_label?: string | null
  created_at: string | null
  updated_at: string | null
}

export interface MatchingMatrixCellMeta {
  assay_ids: string[]
  count: number
  spot_grade: string | null
  eop: number | null
  lysis_score: number | null
  plaque_diameter_mm: number | null
  halo_diameter_mm: number | null
  has_halo?: boolean
  is_turbid?: boolean
  has_conflict?: boolean
  latest_assay_date?: string | null
  growth_inhibition_pct: number | null
  auc_ratio: number | null
  has_od_curve: boolean
  source_type?: string
}

export interface MatchingMatrixResponse {
  success?: boolean
  error?: string
  panel_id: string | null
  metric: MatchingMetric | string
  aggregation: MatchingAggregation | string
  row_labels: string[]
  row_ids: string[]
  col_labels: string[]
  col_ids: string[]
  col_groups: string[]
  values: Array<Array<number | null>>
  cell_meta: Array<Array<MatchingMatrixCellMeta | null>>
  matrix_csv: string
  row_newick: string | null
  col_newick: string | null
  assay_count: number
  available_species?: string[]
  species_genera?: Record<string, string>
  species_host_counts?: Record<string, number>
}

export interface BatchAssayInput {
  id?: string
  panel_id?: string | null
  phage_sample_id?: string
  phage_name?: string | null
  host_strain_id?: string | null
  host_name: string
  host_species?: string | null
  assay_type?: string
  lysis_score?: number | null
  spot_grade?: string | null
  eop?: number | null
  plaque_diameter_mm?: number | null
  halo_diameter_mm?: number | null
  moi?: number | null
  replicate_index?: number
  assay_date?: string | null
  operator?: string | null
  notes?: string | null
  condition?: Record<string, unknown>
  source_type?: string
}

export interface UnresolvedEntity {
  role: 'phage' | 'host'
  raw_name: string
  assay_ids: string[]
  suggested_species?: string | null
}

export interface ResolveEntitiesResponse {
  success?: boolean
  error?: string
  auto_linked_count: number
  unresolved_phages: UnresolvedEntity[]
  unresolved_hosts: UnresolvedEntity[]
}

export interface AutoCreateEntityInput {
  role: 'phage' | 'host'
  raw_name: string
  species?: string
  sample_type?: string
  host?: string
  source?: string
}

export interface AutoCreateEntitiesResponse {
  success?: boolean
  error?: string
  created_count: number
  linked_assay_count: number
  created_records: Array<{ id: string; name: string; role: string }>
}

/** 噬菌体 ⇄ 菌株裂解关联条目（同一测定行的双向投影） */
export interface LysisLinkItem {
  assay_id: string
  direction: 'as_phage' | 'as_host'
  partner_id: string | null
  partner_name: string
  partner_species: string | null
  partner_sample_code: string | null
  partner_strain: string | null
  partner_type: 'phage' | 'bacteria'
  phage_sample_id: string
  phage_name: string | null
  host_strain_id: string | null
  host_name: string
  assay_type: string
  lysis_score: number
  spot_grade: string | null
  eop: number | null
  assay_date: string | null
  operator: string | null
  notes: string | null
  panel_id: string | null
  source_type: string
  updated_at: string | null
  is_lytic?: boolean
  assay_count?: number
  assay_ids?: string[]
}

export interface LysisLinkBundle {
  success?: boolean
  error?: string
  record_id: string
  as_phage: LysisLinkItem[]
  as_host: LysisLinkItem[]
  count: number
  positive_as_phage_count?: number
  positive_as_host_count?: number
  non_lytic_as_phage_count?: number
  non_lytic_as_host_count?: number
}

export interface LysisLinkSummary {
  success?: boolean
  error?: string
  as_phage: Record<string, number>
  as_host: Record<string, number>
  total_links: number
}

export interface LysisLinkTargetInput {
  record_id: string
  assay_id?: string | null
  lysis_score?: number | null
  spot_grade?: string | null
  eop?: number | null
  notes?: string | null
  assay_date?: string | null
  operator?: string | null
  panel_id?: string | null
}

export interface SaveLysisLinksPayload {
  anchor_type: 'phage' | 'strain'
  anchor_record_id: string
  targets: LysisLinkTargetInput[]
}

export interface SaveLysisLinksResult {
  success?: boolean
  error?: string
  anchor_type?: string
  anchor_record_id?: string
  created_count?: number
  updated_count?: number
  skipped_count?: number
  skipped?: Array<{ index: number; record_id?: string; reason: string }>
  items?: MatchingAssayItem[]
}

/** 发起裂解关联登记时自动带入的当前对象 */
export interface LysisLinkContext {
  recordId: string
  recordName?: string
  recordType?: string
}

export interface PhageCoverageStat {
  phage_id?: string
  phage_sample_id?: string
  phage_name: string
  covered_hosts_count: number
  tested_hosts_count: number
  total_hosts?: number
  coverage_rate: number
  coverage_pct?: number
  mean_lysis_score: number | null
  mean_eop: number | null
  covered_hosts?: string[]
}

export interface HostCoverageStat {
  host_key?: string
  host_strain_id?: string | null
  host_name: string
  host_species: string | null
  covering_phages_count: number
  tested_phages_count: number
  is_refractory: boolean
}

export interface SetCoverAlternative {
  phage_sample_id: string
  phage_name: string
  overlap_pct: number
}

export interface SetCoverSimilarityHint {
  step: number
  phage_name: string
  jaccard_pct: number
}

export interface SetCoverStep {
  step: number
  phage_id?: string
  phage_sample_id?: string
  phage_name: string
  newly_covered_hosts: string[]
  newly_covered_count?: number
  gain_mean_lysis_score?: number | null
  alternatives?: SetCoverAlternative[]
  similar_to_steps?: SetCoverSimilarityHint[]
  cumulative_covered: number
  cumulative_coverage_pct: number
}

export interface SpeciesCoverageStat {
  species: string
  genus_code?: string
  total_phages: number
  total_hosts: number
  covered_hosts_count: number
  coverage_pct: number
  total_assays: number
  positive_assays: number
  positive_rate_pct: number
}

export interface BestEffectHostScore {
  host_name: string
  best_score: number
  spot_grade: string
}

export interface BestEffectStep extends SetCoverStep {
  newly_covered_host_scores?: BestEffectHostScore[]
  score_breakdown?: Record<string, number>
}

export interface BestEffectSetReport {
  min_score_floor: number
  metric: string
  steps: BestEffectStep[]
  phage_ids: string[]
  total_covered: number
  total_hosts: number
  coverage_pct: number
  refractory_hosts_count: number
  mean_best_lysis_score: number | null
  score_tier_counts: Record<string, number>
}

export interface CoverageReportResponse {
  success?: boolean
  error?: string
  panel_id: string | null
  host_species?: string | null
  available_species?: string[]
  species_genera?: Record<string, string>
  species_breakdown?: SpeciesCoverageStat[]
  cross_genus_warning?: boolean
  total_phages: number
  total_hosts: number
  total_assays?: number
  positive_assays?: number
  covered_hosts_count?: number
  phage_stats: PhageCoverageStat[]
  host_stats: HostCoverageStat[]
  refractory_hosts: HostCoverageStat[]
  recommended_set:
  | SetCoverStep[]
  | {
    steps: SetCoverStep[]
    phage_ids?: string[]
    total_covered?: number
    total_hosts?: number
    coverage_pct?: number
  }
  best_effect_set?: BestEffectSetReport
  best_effect_sets?: Record<string, BestEffectSetReport>
  total_covered?: number
  coverage_pct: number
}

export type PhenotypeSimilarityEntityType = 'phage' | 'host'

export interface PhenotypeSimilarityMember {
  id: string
  name: string
  species: string
  positive_count: number
}

export interface PhenotypeSimilarityCluster {
  cluster_id: string
  member_count: number
  members: PhenotypeSimilarityMember[]
  avg_similarity_pct: number
  avg_jaccard_pct: number
  avg_cosine_pct: number
  core_shared_targets: string[]
  core_shared_count: number
  cross_species: boolean
  hint: string
}

export interface PhenotypeSimilarityPair {
  entity_a_id: string
  entity_a_name: string
  entity_a_species: string
  entity_b_id: string
  entity_b_name: string
  entity_b_species: string
  similarity_pct: number
  jaccard_pct: number
  cosine_pct: number
  shared_positives: number
  only_a_positives: number
  only_b_positives: number
  shared_tested: number
  shared_targets_preview: string[]
  cross_species: boolean
  hint: string
  rbp_homology_pct?: number | null
  rbp_c_term_matched?: boolean | null
  rbp_n_term_only?: boolean | null
}

export interface PhenotypeSimilarityResponse {
  success?: boolean
  error?: string
  panel_id: string | null
  entity_type: PhenotypeSimilarityEntityType
  host_species?: string | null
  min_lysis_score: number
  min_eop: number
  min_similarity: number
  min_shared_positives: number
  total_entities: number
  evaluated_entities: number
  excluded_low_positive_count: number
  clusters: PhenotypeSimilarityCluster[]
  pairs: PhenotypeSimilarityPair[]
  total_pairs: number
}

export type SentinelDesignMode = 'hybrid' | 'coverage_bait' | 'discriminating_typing'
export type SentinelProbeRoleTag =
  | 'enrichment_bait'
  | 'diagnostic_indicator'
  | 'orthogonal_confirmation'
  | 'backup_redundancy'
  | 'locked_seed'

export interface SentinelProbeAlternative {
  entity_id: string
  name: string
  species: string
  similarity_pct: number
  is_sequenced: boolean
}

export interface SentinelProbeEntry {
  step: number
  entity_id: string
  name: string
  species: string
  role: SentinelProbeRoleTag | string
  is_locked: boolean
  is_sequenced: boolean
  anchor_coverage_pct: number
  total_captured_count: number
  newly_captured_count: number
  newly_captured_names: string[]
  cumulative_covered_count: number
  cumulative_capture_pct: number
  cumulative_group_count: number
  backup_alternatives: SentinelProbeAlternative[]
  meta?: Record<string, unknown>
}

export interface SentinelClusterBarcode {
  cluster_id: string
  label: string
  member_count: number
  member_names_preview: string[]
  barcode: string
  cells: string[]
  hint: string
}

export interface SentinelBlindSpotEntry {
  entity_id: string
  name: string
  species: string
  tested_count: number
}

export interface SentinelLooValidation {
  evaluated_targets: number
  evaluated_cells: number
  tp?: number
  fp?: number
  fn?: number
  tn?: number
  accuracy_pct: number
  precision_pct: number
  recall_pct: number
  f1_pct: number
}

export interface SentinelSizeCurvePoint {
  panel_size: number
  capture_pct: number
  accuracy_pct: number
  precision_pct: number
  recall_pct: number
}

export interface SentinelPanelResponse {
  success?: boolean
  error?: string
  panel_id: string | null
  target_role: PhenotypeSimilarityEntityType
  mode: SentinelDesignMode
  host_species?: string | null
  anchor_only_applied: boolean
  warnings: string[]
  summary: {
    selected_count: number
    recommended_panel_size?: number
    auto_sized?: boolean
    auto_size_reason?: string
    capturable_targets_total: number
    covered_targets_count: number
    capture_rate_pct: number
    distinct_fingerprint_groups: number
    blind_spot_count: number
    unresponsive_probes_count?: number
    anchor_probes_available: number
  }
  panel_probes: SentinelProbeEntry[]
  cluster_barcodes: SentinelClusterBarcode[]
  blind_spot_targets: SentinelBlindSpotEntry[]
  unresponsive_probes: SentinelBlindSpotEntry[]
  loo_validation: SentinelLooValidation
  size_curve: SentinelSizeCurvePoint[]
}

export interface ColdStartSampleEntry {
  entity_id: string
  sample_code: string
  name: string
  species: string
  source: string
  country: string
  selective_plate: string
  commercial_lysis: string
  is_sequenced: boolean
  selection_reason: string
}

export interface ColdStartPanelResponse {
  success?: boolean
  error?: string
  genus_filter: string | null
  total_candidates: number
  recommended_panel_size?: number
  auto_sized?: boolean
  auto_size_reason?: string
  selected_samples: ColdStartSampleEntry[]
  coverage_summary: {
    species_covered: number
    total_species: number
    plate_morphs_covered: number
    regions_covered: number
    known_host_anchors_used: number
  }
}

export interface SentinelInferNeighbor {
  target_id: string
  target_name: string
  cluster_id: string
  cluster_label: string
  similarity_pct: number
  agree_count: number
  shared_tested_count: number
  known_positive_count: number
}

export interface SentinelInferClusterMatch {
  cluster_id: string
  label: string
  match_score_pct: number
  supporting_members: number
  hint: string
}

export interface SentinelPredictedTarget {
  target_id: string
  target_name: string
  species: string
  predicted_positive: boolean
  predicted_probability: number
  estimated_lysis_score: number
  supporting_positive_neighbors: number
  supporting_tested_neighbors: number
  confidence: 'high' | 'medium' | 'low' | string
}

export interface SentinelInferResponse {
  success?: boolean
  error?: string
  target_role: PhenotypeSimilarityEntityType
  host_species?: string | null
  valid_probes_count: number
  matched_neighbors: SentinelInferNeighbor[]
  matched_clusters: SentinelInferClusterMatch[]
  predicted_targets: SentinelInferTargetRow[]
}

export type SentinelInferTargetRow = SentinelPredictedTarget

export interface GenomicEvidenceBundle {
  evidence_mode: 'phenotype_only' | 'phenotype_with_defense' | 'phenotype_and_rbp' | 'rbp_only' | 'none' | string
  base_probability?: number
  rbp_similarity_pct: number | null
  rbp_c_term_matched: boolean | null
  rbp_n_term_only: boolean
  rbp_reference_phages: string[]
  host_defense_scanned: boolean
  countered_defenses: string[]
  uncountered_defenses: string[]
  is_temperate: boolean
  defense_modifier: number
}

export interface GapPredictCandidate {
  phage_sample_id: string
  phage_name: string
  host_strain_id: string | null
  host_name: string
  host_species: string
  host_is_refractory: boolean
  predicted_positive: boolean
  predicted_probability: number
  estimated_lysis_score: number
  supporting_positives: number
  supporting_tested: number
  top_supporting_phages: string[]
  evidence: string[]
  genomic_evidence?: GenomicEvidenceBundle
}

export interface GapPredictResponse {
  success?: boolean
  error?: string
  panel_id: string | null
  host_species?: string | null
  total_untested_pairs: number
  eligible_compatible_gaps: number
  predicted_positive_count: number
  genomic_fusion_active?: boolean
  phages_with_rbp?: number
  hosts_with_defense?: number
  candidates: GapPredictCandidate[]
}

export interface LinkedSampleBrief {
  sample_id: string
  sample_code: string
  name: string
  sample_type: string
  species: string
  original_code?: string
}

export interface LinkableGenomicTask {
  module: 'annotation' | 'phage_structure' | 'phage_discovery' | 'assembly' | string
  task_id: string
  task_name: string
  sample_type: string
  updated_at: string | null
  linked_sample_ids: string[]
  linked_samples?: LinkedSampleBrief[]
  match_score?: number
  recommended?: boolean
  summary: Record<string, unknown>
}

export interface GenomicFeatureStatusResponse {
  success?: boolean
  error?: string
  engine: string
  total_cached_samples: number
  phages_with_rbp: number
  hosts_with_defense: number
  homology_pairs_cached: number
  available_tasks: LinkableGenomicTask[]
}

export interface CustomCoverageRequest {
  phage_ids: string[]
  host_names?: string[] | null
  panel_id?: string | null
  host_species?: string | null
  min_lysis_score?: number
  min_eop?: number
}

export interface CustomCoveragePhageContribution {
  phage_sample_id: string
  phage_name: string
  covered_hosts_count: number
  tested_hosts_count: number
  coverage_pct: number
  unique_hosts_count: number
  unique_hosts: string[]
  mean_positive_score: number | null
}

export interface CustomCoverageHostHit {
  phage_sample_id: string
  phage_name: string
  spot_grade: string
  lysis_score: number | null
  eop: number | null
}

export interface CustomCoverageHostDetail {
  host_name: string
  host_strain_id: string | null
  host_species: string
  status: 'covered_multi' | 'covered_single' | 'refractory_tested' | 'untested' | string
  covering_phages_count: number
  tested_phages_count: number
  untested_phages_count: number
  best_lysis_score: number | null
  covering_phages: CustomCoverageHostHit[]
}

export interface CustomCoverageUntestedPair {
  phage_sample_id: string
  phage_name: string
  host_strain_id: string | null
  host_name: string
  host_species: string
}

export interface CustomCoverageResponse {
  success?: boolean
  error?: string
  panel_id: string | null
  host_species?: string | null
  min_lysis_score: number
  min_eop: number
  summary: {
    selected_phages_count: number
    target_hosts_count: number
    tested_hosts_count: number
    covered_hosts_count: number
    coverage_pct: number
    tested_coverage_pct: number
    multi_hit_hosts_count: number
    multi_hit_pct: number
    single_hit_hosts_count: number
    refractory_hosts_count: number
    untested_hosts_count: number
    mean_best_lysis_score: number | null
  }
  phage_contributions: CustomCoveragePhageContribution[]
  host_details: CustomCoverageHostDetail[]
  untested_pairs: CustomCoverageUntestedPair[]
}

export interface GenomicFeatureSyncResponse {
  success?: boolean
  error?: string
  extracted_count: number
  reused_cached: number
  total_cached_samples?: number
  phages_with_rbp: number
  hosts_with_defense: number
  engine: string
  computed_pairs: number
  homology_pairs_cached: number
}

export interface NewPhageReferenceHit {
  phage_sample_id: string
  phage_name: string
  rbp_similarity_pct: number
  best_pident: number
  c_term_matched: boolean
  n_term_only: boolean
  known_positive_hosts: number
}

export interface NewPhagePredictedHost {
  host_strain_id: string | null
  host_name: string
  host_species: string
  host_is_refractory: boolean
  predicted_positive: boolean
  predicted_probability: number
  estimated_lysis_score: number
  supporting_positives: number
  supporting_tested: number
  top_supporting_phages: string[]
  evidence: string[]
  genomic_evidence: GenomicEvidenceBundle
}

export interface PredictNewPhageResponse {
  success?: boolean
  error?: string
  query_name: string
  phage_sample_id: string | null
  task_id: string | null
  task_module: string | null
  host_species: string | null
  engine: string
  rbp_count: number
  rbp_proteins: Array<{
    locus_tag: string
    product: string
    role: string
    length_aa: number
    source: string
  }>
  phage_lifestyle: string
  phage_anti_defenses: string[]
  matched_reference_phages: NewPhageReferenceHit[]
  predicted_hosts: NewPhagePredictedHost[]
  warnings: string[]
}

export interface GenomicLinkCandidate {
  sample_id: string
  sample_code: string
  sample_name: string
  sample_type: string
  module: 'annotation' | 'phage_structure' | string
  task_id: string
  task_name: string
  matched_token: string
  summary: Record<string, unknown>
}

export interface GenomicLinkCandidatesResponse {
  success?: boolean
  error?: string
  candidates: GenomicLinkCandidate[]
  total_candidates: number
  existing_links: number
}

export interface SampleGenomicReadiness {
  sample_id: string
  name: string
  sample_type: string
  species: string
  sequence_count: number
  has_wgs: boolean
  seq_len: number
  gc_content: number | null
  readiness_level: 'full' | 'sequence_only' | 'unsequenced'
  analysis_links: Record<
    string,
    {
      task_id: string
      task_name: string | null
      status: string
      result_path: string | null
      summary: Record<string, unknown>
    }
  >
  phage_morphotype?: string | null
  phage_lifestyle?: string | null
  checkv_completeness?: number | null
  defense_count?: number
  prophage_count?: number
}

export interface PanelGenomicBridgeResponse {
  success?: boolean
  error?: string
  panel_id: string | null
  phages: SampleGenomicReadiness[]
  hosts: SampleGenomicReadiness[]
  summary: {
    total_phages: number
    sequenced_phages: number
    total_hosts: number
    sequenced_hosts: number
    both_sequenced_pairs: number
    total_assays: number
  }
}

export interface BiobankAttachmentItem {
  id: string
  entity_type: string
  entity_id: string
  file_name: string
  file_ext: string | null
  mime_type: string | null
  size_bytes: number
  sha256: string | null
  relative_path: string
  notes: string | null
  created_at: string | null
}

function buildQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && String(v).trim() !== '') {
      sp.set(k, String(v))
    }
  }
  const str = sp.toString()
  return str ? `?${str}` : ''
}

export const biobankMatchingDomain = {
  async listMatchingPanels(): Promise<{ items?: MatchingPanel[]; total?: number; success?: boolean; error?: string }> {
    return await apiGet('/api/biobank/panels')
  },

  async createMatchingPanel(
    payload: MatchingPanelPayload
  ): Promise<{ success?: boolean; item?: MatchingPanel; error?: string }> {
    return await apiPost('/api/biobank/panels', payload)
  },

  async updateMatchingPanel(
    panelId: string,
    payload: Partial<MatchingPanelPayload>
  ): Promise<{ success?: boolean; item?: MatchingPanel; error?: string }> {
    try {
      const res = await fetch(`${API_BASE}/api/biobank/panels/${encodeURIComponent(panelId)}`, {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
          'X-Client-ID': getClientId(),
        },
        body: JSON.stringify(payload),
      })
      if (!res.ok) {
        return { success: false, error: `HTTP ${res.status}: ${await res.text().catch(() => '')}` }
      }
      return (await res.json()) as { success?: boolean; item?: MatchingPanel }
    } catch (err) {
      return { success: false, error: String(err) }
    }
  },

  async deleteMatchingPanel(
    panelId: string,
    cascadeAssays = false
  ): Promise<{ success?: boolean; id?: string; error?: string }> {
    return await apiDelete(
      `/api/biobank/panels/${encodeURIComponent(panelId)}${buildQuery({ cascade_assays: cascadeAssays })}`
    )
  },

  async getMatchingMatrix(params?: {
    panel_id?: string | null
    metric?: MatchingMetric
    aggregation?: MatchingAggregation
    phage_ids?: string[]
    host_species?: string | null
    cluster_rows?: boolean
    cluster_cols?: boolean
  }): Promise<MatchingMatrixResponse> {
    const sp = new URLSearchParams()
    if (params?.panel_id) sp.set('panel_id', params.panel_id)
    if (params?.metric) sp.set('metric', params.metric)
    if (params?.aggregation) sp.set('aggregation', params.aggregation)
    if (params?.host_species) sp.set('host_species', params.host_species)
    if (params?.cluster_rows) sp.set('cluster_rows', 'true')
    if (params?.cluster_cols) sp.set('cluster_cols', 'true')
    for (const pid of params?.phage_ids || []) {
      if (pid.trim()) sp.append('phage_ids', pid.trim())
    }
    const q = sp.toString()
    return await apiGet<MatchingMatrixResponse>(`/api/biobank/matching/matrix${q ? `?${q}` : ''}`)
  },

  async batchUpsertMatchingAssays(payload: {
    default_panel_id?: string | null
    items: BatchAssayInput[]
  }): Promise<{ success?: boolean; saved_count?: number; items?: MatchingAssayItem[]; error?: string }> {
    return await apiPost('/api/biobank/matching/assays/batch', payload)
  },

  async previewMatchingExperiment(payload: {
    host_count: number
    phage_count: number
    capacity: number
    replicate_count?: number
    axis?: string
  }): Promise<ExperimentPreview> {
    return await apiPost<ExperimentPreview>('/api/biobank/matching/experiments/preview', payload)
  },

  async generateMatchingPlates(
    panelId: string,
    payload: ExperimentDesignPayload
  ): Promise<{
    success?: boolean
    experiment_code?: string
    generated_plates?: number
    saved_plates?: number
    warning?: string
    plates?: MatchingPlateSummary[]
    error?: string
  }> {
    return await apiPost(
      `/api/biobank/panels/${encodeURIComponent(panelId)}/plates/generate`,
      payload
    )
  },

  async listMatchingPlates(
    panelId: string
  ): Promise<{ items?: MatchingPlateSummary[]; total?: number; error?: string }> {
    return await apiGet(`/api/biobank/panels/${encodeURIComponent(panelId)}/plates`)
  },

  async getMatchingPlate(
    plateId: string
  ): Promise<{ success?: boolean; item?: MatchingPlateDetail; error?: string }> {
    return await apiGet(`/api/biobank/plates/${encodeURIComponent(plateId)}`)
  },

  async updateMatchingPlateWells(
    plateId: string,
    wells: MatchingPlateWell[]
  ): Promise<{ success?: boolean; plate?: MatchingPlateDetail; error?: string }> {
    try {
      const res = await fetch(`${API_BASE}/api/biobank/plates/${encodeURIComponent(plateId)}/wells`, {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
          'X-Client-ID': getClientId(),
        },
        body: JSON.stringify({ wells }),
      })
      if (!res.ok) {
        return { success: false, error: `HTTP ${res.status}: ${await res.text().catch(() => '')}` }
      }
      return (await res.json()) as { success?: boolean; plate?: MatchingPlateDetail }
    } catch (err) {
      return { success: false, error: String(err) }
    }
  },

  async submitMatchingPlateReadings(
    plateId: string,
    readings: PlateReadingInput[]
  ): Promise<{
    success?: boolean
    inserted_count?: number
    updated_count?: number
    skipped?: Array<{ well_label?: string; reason?: string }>
    plate?: MatchingPlateDetail
    error?: string
  }> {
    return await apiPost(`/api/biobank/plates/${encodeURIComponent(plateId)}/readings`, { readings })
  },

  async voidMatchingPlate(
    plateId: string,
    notes?: string
  ): Promise<{ success?: boolean; plate?: MatchingPlateDetail; error?: string }> {
    return await apiPost(`/api/biobank/plates/${encodeURIComponent(plateId)}/void`, {
      notes: notes ?? null,
    })
  },

  async saveAssayOdCurve(payload: {
    assay_id: string
    points: OdCurvePoint[]
    control_points?: OdCurvePoint[] | null
  }): Promise<{ success?: boolean; item?: MatchingAssayItem; error?: string }> {
    return await apiPost('/api/biobank/matching/assays/od-curve', payload)
  },

  async listLysisLinks(recordId: string): Promise<LysisLinkBundle> {
    return await apiGet<LysisLinkBundle>(
      `/api/biobank/matching/links${buildQuery({ record_id: recordId })}`
    )
  },

  async getLysisLinkSummary(): Promise<LysisLinkSummary> {
    return await apiGet<LysisLinkSummary>('/api/biobank/matching/links/summary')
  },

  async saveLysisLinks(payload: SaveLysisLinksPayload): Promise<SaveLysisLinksResult> {
    return await apiPost<SaveLysisLinksResult>('/api/biobank/matching/links/batch', payload)
  },

  async deleteLysisLink(assayId: string): Promise<{ success?: boolean; id?: string; error?: string }> {
    return await apiDelete(`/api/biobank/matching/links/${encodeURIComponent(assayId)}`)
  },

  async resolveMatchingEntities(panelId?: string | null): Promise<ResolveEntitiesResponse> {
    return await apiPost<ResolveEntitiesResponse>('/api/biobank/matching/entities/resolve', {
      panel_id: panelId || null,
    })
  },

  async autoCreateMissingEntities(entities: AutoCreateEntityInput[]): Promise<AutoCreateEntitiesResponse> {
    return await apiPost<AutoCreateEntitiesResponse>('/api/biobank/matching/entities/auto-create', {
      entities,
    })
  },

  async getMatchingCoverage(params?: {
    panel_id?: string | null
    host_species?: string | null
    min_lysis_score?: number
    min_eop?: number
  }): Promise<CoverageReportResponse> {
    const q = buildQuery({
      panel_id: params?.panel_id,
      host_species: params?.host_species,
      min_lysis_score: params?.min_lysis_score,
      min_eop: params?.min_eop,
    })
    return await apiGet<CoverageReportResponse>(`/api/biobank/matching/coverage${q}`)
  },

  async getMatchingSimilarity(params?: {
    entity_type?: PhenotypeSimilarityEntityType
    panel_id?: string | null
    host_species?: string | null
    min_lysis_score?: number
    min_eop?: number
    min_similarity?: number
    min_shared_positives?: number
  }): Promise<PhenotypeSimilarityResponse> {
    const q = buildQuery({
      entity_type: params?.entity_type ?? 'phage',
      panel_id: params?.panel_id,
      host_species: params?.host_species,
      min_lysis_score: params?.min_lysis_score,
      min_eop: params?.min_eop,
      min_similarity: params?.min_similarity,
      min_shared_positives: params?.min_shared_positives,
    })
    return await apiGet<PhenotypeSimilarityResponse>(`/api/biobank/matching/similarity${q}`)
  },

  async getMatchingGenomicBridge(
    panelId?: string | null,
    hostSpecies?: string | null
  ): Promise<PanelGenomicBridgeResponse> {
    const q = buildQuery({ panel_id: panelId, host_species: hostSpecies })
    return await apiGet<PanelGenomicBridgeResponse>(`/api/biobank/matching/genomic-bridge${q}`)
  },

  async createSentinelPanel(payload: {
    target_role?: PhenotypeSimilarityEntityType
    mode?: SentinelDesignMode
    panel_id?: string | null
    host_species?: string | null
    max_panel_size?: number | null
    min_lysis_score?: number
    min_eop?: number
    min_similarity?: number
    min_shared_positives?: number
    anchor_only?: boolean
    redundancy?: number
    prefer_sequenced?: boolean
    locked_probe_ids?: string[]
    compute_loo?: boolean
  }): Promise<SentinelPanelResponse> {
    return await apiPost<SentinelPanelResponse>('/api/biobank/matching/sentinel-panel', payload)
  },

  async createColdStartPanel(payload: {
    genus_filter?: string | null
    species_filter?: string[]
    max_panel_size?: number | null
    prefer_sequenced?: boolean
  }): Promise<ColdStartPanelResponse> {
    return await apiPost<ColdStartPanelResponse>('/api/biobank/matching/sentinel-cold-start', payload)
  },

  async inferFromSentinelReadings(payload: {
    probe_readings: Record<string, string | number>
    target_role?: PhenotypeSimilarityEntityType
    panel_id?: string | null
    host_species?: string | null
    min_lysis_score?: number
    min_eop?: number
    min_similarity?: number
    top_neighbors_k?: number
  }): Promise<SentinelInferResponse> {
    return await apiPost<SentinelInferResponse>('/api/biobank/matching/sentinel-infer', payload)
  },

  async predictMatchingGaps(payload: {
    panel_id?: string | null
    host_species?: string | null
    min_lysis_score?: number
    min_eop?: number
    min_similarity?: number
    min_support_neighbors?: number
    min_shared_tested?: number
    limit?: number
    include_genomic_prior?: boolean
    use_genomic_fusion?: boolean
    min_rbp_similarity?: number
  }): Promise<GapPredictResponse> {
    return await apiPost<GapPredictResponse>('/api/biobank/matching/predict-gaps', payload)
  },

  async predictNewPhageHostRange(payload: {
    phage_sample_id?: string | null
    task_id?: string | null
    task_module?: 'annotation' | 'phage_structure'
    panel_id?: string | null
    host_species?: string | null
    min_lysis_score?: number
    min_eop?: number
    min_rbp_similarity?: number
    limit?: number
    prefer_blast?: boolean
  }): Promise<PredictNewPhageResponse> {
    return await apiPost<PredictNewPhageResponse>('/api/biobank/matching/predict-new-phage', payload)
  },

  async getGenomicLinkCandidates(): Promise<GenomicLinkCandidatesResponse> {
    return await apiGet<GenomicLinkCandidatesResponse>('/api/biobank/matching/bridge-candidates')
  },

  async applyGenomicLinkCandidates(
    links: GenomicLinkCandidate[]
  ): Promise<{ success?: boolean; linked_count?: number; skipped_count?: number; error?: string }> {
    return await apiPost('/api/biobank/matching/bridge-links', { links })
  },

  async bindManualGenomicLink(payload: {
    sample_id: string
    module: 'annotation' | 'phage_structure'
    task_id: string
  }): Promise<{
    success?: boolean
    linked?: boolean
    sample_id?: string
    sample_code?: string
    module?: string
    task_id?: string
    task_name?: string
    error?: string
  }> {
    return await apiPost('/api/biobank/matching/bridge-links/manual', payload)
  },

  async getGenomicFeaturesStatus(): Promise<GenomicFeatureStatusResponse> {
    return await apiGet<GenomicFeatureStatusResponse>('/api/biobank/matching/genomic-features/status')
  },

  async evaluateCustomCoverage(payload: CustomCoverageRequest): Promise<CustomCoverageResponse> {
    return await apiPost<CustomCoverageResponse>('/api/biobank/matching/custom-coverage', payload)
  },

  async syncGenomicFeatures(payload?: {
    force_refresh?: boolean
    prefer_blast?: boolean
  }): Promise<GenomicFeatureSyncResponse> {
    return await apiPost<GenomicFeatureSyncResponse>('/api/biobank/matching/genomic-features/sync', payload || {})
  },

  async exportWetDryDataset(params?: {
    panel_id?: string | null
    fmt?: 'json' | 'tsv' | 'csv'
  }): Promise<{
    success?: boolean
    format?: string
    rows?: Array<Record<string, unknown>>
    text?: string
    error?: string
  }> {
    const q = buildQuery({ panel_id: params?.panel_id, fmt: params?.fmt || 'json' })
    return await apiGet(`/api/biobank/matching/export/wet-dry${q}`)
  },

  async listBiobankAttachments(params?: {
    entity_type?: 'sample' | 'panel' | 'assay'
    entity_id?: string
  }): Promise<{ items?: BiobankAttachmentItem[]; total?: number; success?: boolean; error?: string }> {
    const q = buildQuery({ entity_type: params?.entity_type, entity_id: params?.entity_id })
    return await apiGet(`/api/biobank/attachments${q}`)
  },

  async uploadBiobankAttachment(payload: {
    entity_type: 'sample' | 'panel' | 'assay'
    entity_id: string
    file: File
    notes?: string
  }): Promise<{ success?: boolean; item?: BiobankAttachmentItem; error?: string }> {
    try {
      const formData = new FormData()
      formData.append('entity_type', payload.entity_type)
      formData.append('entity_id', payload.entity_id)
      if (payload.notes) formData.append('notes', payload.notes)
      formData.append('file', payload.file)

      const res = await fetch(`${API_BASE}/api/biobank/attachments/upload`, {
        method: 'POST',
        headers: { 'X-Client-ID': getClientId() },
        body: formData,
      })
      if (!res.ok) {
        return { success: false, error: `HTTP ${res.status}: ${await res.text().catch(() => '')}` }
      }
      return (await res.json()) as { success?: boolean; item?: BiobankAttachmentItem }
    } catch (err) {
      return { success: false, error: String(err) }
    }
  },

  getBiobankAttachmentUrl(attachmentId: string): string {
    return `${API_BASE}/api/biobank/attachments/${encodeURIComponent(attachmentId)}/file`
  },

  async deleteBiobankAttachment(
    attachmentId: string
  ): Promise<{ success?: boolean; id?: string; error?: string }> {
    return await apiDelete(`/api/biobank/attachments/${encodeURIComponent(attachmentId)}`)
  },
}
