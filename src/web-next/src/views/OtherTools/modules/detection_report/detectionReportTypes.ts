/**
 * 检测报告工作台强类型定义（与后端 /api/other_tools/detection_report/* 严格对齐）
 */

export type ReportStepKey = 'import' | 'review' | 'photos' | 'ai' | 'export' | 'library'
export type AiChannelKey = 'llm_api' | 'electron_window' | 'browser_extension' | 'manual'

export interface ReportMeta {
  title: string
  report_number: string
  report_date: string
  collection_date: string
  received_date: string
  species: string
  animal_category: string
  pond: string
  client: string
  logistics: string
  received: string
  method: string
  database: string
  reviewer: string
}

export interface ReportRow {
  id: string
  original_code?: string
  source_sample_id?: string
  group: string
  source_group?: string
  species: string
  latin: string
  distribution: string
  identity: number | null
  evalue: string
  accession: string
  title: string
  query: string
  tag: string
  tag_source?: string
  note: string
  reviewed: boolean
  included: boolean
  exclude_reason: string
  flags: string[]
  annotation_label?: string
  tag_advice?: {
    version: string
    association: string
    summary: string
    level: string
    sources: Array<{ id: string; title: string; url: string; year?: string; doi?: string; study_type?: string }>
    host_context: string
    limits: string
    category: string
    context_meta: Record<string, string>
  }
  tag_memory?: {
    id: string
    host: string
    tag: string
    updated: string
    project_count?: number
  }
}

export interface ReportGroup {
  id: string
  name: string
  category: string
  pond: string
  phase: string
  phase_source?: string
  label: string
  scope: 'include' | 'exclude' | 'control'
  confirmed: boolean
  reason: string
  culture_result?: 'growth' | 'no_growth'
  manual_group?: boolean
  note?: string
  total?: number
  count?: number
  species?: number
}

export interface HostDefinition {
  name: string
  group: string
  categories: string[]
  aliases: string[]
}

export interface PhotoCropRect {
  x: number
  y: number
  w: number
  h: number
}

export interface ReportPhoto {
  id: string
  filename: string
  mime: string
  size_bytes?: number
  width: number
  height: number
  sha256: string
  group_ids?: string[]
  record_ids: string[]
  kind: 'receipt' | 'plate' | 'other'
  caption: string
  included: boolean
  crop?: PhotoCropRect
  width_cm?: number
  height_cm?: number
}

export interface KnowledgeReference {
  title: string
  url: string
}

export interface KnowledgeReviewItem {
  source: boolean
  supports: boolean
}

export interface ReportKnowledge {
  interpretation: string
  limitations: string
  recommendations: string
  references: KnowledgeReference[]
  reference_mode: 'cited' | 'none'
  approved: boolean
  basis: string
  origin?: string
  source_mode?: string
  source_review?: {
    basis: string
    items: KnowledgeReviewItem[]
  }
}

export interface ReportProject {
  schema: number
  project_id: string
  created: string
  modified: string
  source_name: string
  source_sha256: string
  source_sangon_order?: string
  meta: ReportMeta
  rows: ReportRow[]
  groups: Record<string, ReportGroup>
  taxon_names: Record<string, string>
  genus_names: Record<string, string>
  photos: ReportPhoto[]
  report_edits: Record<string, { original: string; text: string }>
  summary_manual: {
    headline?: string
    interpretation?: string
    action?: string
    impacts?: Record<string, string>
  }
  qc_review: string
  qc_ack: boolean
  knowledge: ReportKnowledge
  audit: Array<{ time: string; action: string; detail?: string }>
}

export interface TaxonNameEntry {
  latin: string
  name: string
  display: string
  source: string
  pending: boolean
  default_name: string
  default_source: string
}

export interface PathogenAdvice {
  association: string
  kind: string
  suggested_tag: string
  priority: string
  host_context: string
  hosts: string[]
  summary: string
  impact: string
  level: string
  sources: Array<{ id: string; title: string; url: string; year?: string; doi?: string; study_type?: string; local?: boolean }>
  limits: string
  match_level: string
  library_version?: string
  local_record?: string
  adopted_current?: boolean
  evidence_notes?: string[]
  boundary?: string
  memory?: {
    id: string
    host: string
    tag: string
    updated: string
    project_count: number
  } | null
  other_contexts?: Array<{
    category: string
    hosts: string[]
    level: string
    sources: Array<{ id: string; title: string; url: string }>
  }>
}

export interface ReportStats {
  total: number
  included: number
  hits: number
  excluded: number
  controls: number
  control_hits: number
  sample_groups: number
  no_growth_groups?: number
  species: Array<[string, number]>
  name_catalog: TaxonNameEntry[]
  genus_names: Record<string, string>
  genus: Array<[string, number]>
  species_count: number
  groups: ReportGroup[]
  reviewed: number
  review_flags: number
  pending_review: number
  uncertain: number
  identity_min: number | null
  identity_max: number | null
  warnings: string[]
  knowledge_current: boolean
  pathogen: {
    version: string
    entry_count?: number
    evidence_count?: number
    context_meta?: Record<string, string>
    categories: string[]
    category: {
      value: string
      label: string
      source: string
      host: string
      host_group: string
      conflict: boolean
      message: string
    }
    rows: Record<string, PathogenAdvice>
  }
  result_summary: {
    headline: string
    focus: Array<{ latin: string; name: string; samples: string; impact: string; relevance: string }>
    impacts: string[]
    action: string
    interpretation: string
    basis_note: string
  }
}

export interface DetectionReportSnapshot {
  project: ReportProject | null
  stats: ReportStats | null
  release_errors: string[]
}

export interface ReportProjectListItem {
  id: string
  title: string
  species: string
  source_name: string
  source_sangon_order?: string
  rows: number
  created: string
  modified: string
  current: boolean
}

export interface DetectionReportConfig {
  org_header: string
  footer_copyright: string
  default_method: string
  default_database: string
  ai_channel: AiChannelKey
  llm_model: string
  llm_base_url: string
  custom_ai_platforms: Array<{ name: string; url: string }>
}

export interface AiProviderItem {
  id: string
  name: string
  url: string
}

export interface AiInboxItem {
  id: string
  time: string
  provider: string
  provider_id: string
  url: string
  task_id: string
  state: string
  current: boolean
  superseded: boolean
  text: string
  recognition: {
    format: string
    complete: boolean
    review_ready: boolean
    warnings: string[]
    content: {
      interpretation: string
      limitations: string
      recommendations: string
      references: KnowledgeReference[]
    }
  }
}

export interface AiProbeState {
  status: string
  available: boolean
  message: string
  checked_at: string
  task_id?: string
}

export interface AnimalKbRecord {
  id: string
  latin: string
  host: string
  chinese_name?: string
  category: string
  kind: string
  evidence_type?: string
  impact?: string
  note?: string
  source_title?: string
  source_url?: string
  active: boolean
  updated?: string
}

export interface LiteratureSourceItem {
  id: string
  title: string
  url: string
  authors?: string
  journal?: string
  year?: string | number
  doi?: string
  pmid?: string
  pmcid?: string
  locator?: string
  retrieved?: string
  study_type?: string
  study_group?: string
  access_label?: string
  local_doc_available?: boolean
  taxa?: string[]
  hosts?: string[]
  categories?: string[]
  metrics?: {
    identification?: string
    challenge?: string
    sample_size?: string
    strain?: string
    outcome?: string
    limitations?: string
    locator?: string
  }
}

export interface LiteratureState {
  version: string
  updated: string
  entry_count: number
  context_count: number
  categories: string[]
  study_types: string[]
  sources: LiteratureSourceItem[]
}

export interface AnimalKbMemory {
  id: string
  latin: string
  host: string
  tag: string
  active: boolean
  updated?: string
  observations?: Record<string, unknown>
}

export interface AnimalKbState {
  records: AnimalKbRecord[]
  memories: AnimalKbMemory[]
  categories: string[]
  hosts: string[]
  tags: string[]
}

export interface SheetOption {
  name: string
  header_row: number
}

export interface GatewayProviderItem {
  id: string
  kind: 'http' | 'web' | 'local' | 'worker' | string
  default_model?: string | null
  base_url?: string | null
  host?: string | null
  url?: string | null
}

export interface GatewayWorkerState {
  provider: string
  label: string
  url: string
  running: boolean
  windowOpen: boolean
  activeTaskId: string
  needsAttention: boolean
  message: string
  updatedAt: string
}

export interface GatewayRunStep {
  id: string
  agent_id: string
  provider?: string
  status: string
  depends_on?: string[]
  task_id?: string | null
  error?: string | null
  attempts?: Array<{ task_id?: string; status?: string; error?: string }>
}

export interface GatewayCollabRun {
  run_id: string
  status: string
  run: {
    id: string
    status: string
    objective: string
    error?: string | null
    output?: unknown
    steps: GatewayRunStep[]
    recovery?: {
      requires_acknowledgement?: string[]
      completed_steps_preserved?: string[]
    } | null
  }
  parsed?: AiInboxItem['recognition'] | null
}

export interface LlmStatusInfo {
  configured: boolean
  model: string
  base_url: string
  key_source: string
  model_source: string
}

export interface OverviewResponse extends DetectionReportSnapshot {
  projects: ReportProjectListItem[]
  config: DetectionReportConfig
  tags: string[]
  photo_kinds: Record<string, string>
  categories: string[]
  hosts?: HostDefinition[]
  providers: AiProviderItem[]
  llm_status?: LlmStatusInfo
  bridge: { last_seen: string; paired: boolean; pairing_ready: boolean; inbox_count: number }
  storage_root: string
}
