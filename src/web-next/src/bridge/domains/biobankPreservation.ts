/**
 * 桥接域模块：新规则菌毒种批量保藏、属码算号、批次审计与远端同步
 */
import { apiGet, apiPost } from '../httpClient'

/** 历史保藏批次最多保留最近 5 条，后端落盘与查询均按此上限覆盖裁剪 */
export const PRESERVATION_BATCH_HISTORY_LIMIT = 5

export interface GenusRuleItem {
  genus_code: string
  genus_cn: string
  genus_latin: string
  sheet_name: string
  is_builtin: boolean
  category?: 'B' | 'P' | string
  is_phage?: boolean
  notes: string
  in_stock_count: number
  box_count: number
  max_serial: number
  gap_serials: number[]
  gap_count: number
  next_serial: number
  next_sample_code: string
  next_position: string
  updated_at?: string | null
}

export interface SuggestedGenusRule {
  suggested_code: string
  genus_cn: string
  genus_latin: string
  conflict: boolean
  formula_note: string
  needs_manual_genus?: boolean
  dict_matched?: boolean
}

export interface PreservationDraftInput {
  source_module: 'blast' | 'sangon_16s' | 'manual' | string
  sample_type?: 'Bacteria' | 'Phage'
  original_code?: string
  phage_original_code?: string
  initial_host_code?: string
  optimal_host_code?: string
  max_titer?: string
  storage_titer?: string
  optimal_medium?: string
  lifestyle?: string
  has_depolymerase_halo?: string
  is_base_formula?: string
  species_cn?: string
  species_latin?: string
  species?: string
  genus_code?: string
  source_flag?: string
  storage_date?: string
  country?: string
  source?: string
  host?: string
  notes?: string
  virulence_genes?: string
  growth_temp?: string
  selective_plate1?: string
  selective_plate2?: string
  oxidase_test?: string
  catalase_test?: string
  is_verified?: string
  is_sequenced?: string
  is_amplification_host?: string
  can_be_lysed?: string
  lytic_phage_ids?: string
  commercial_product_lysis_test?: string
  accession?: string
  sequence?: string
  tube_count?: number
  passage?: string
}

export type PhysicalBindingMode = 'auto' | 'rack' | 'box' | 'logical_only'

export interface ManualPhysicalBindingSpec {
  mode: PhysicalBindingMode
  freezer_id?: string | null
  shelf_id?: string | null
  cabinet_id?: string | null
  drawer_id?: string | null
  physical_box_id?: string | null
  rename_cabinet_to_genus?: boolean
}

export interface PhysicalBoxBinding {
  logical_box_code: string
  genus_code: string
  item_count: number
  tube_count: number
  match_mode: string
  freezer_id: string | null
  freezer_name: string | null
  shelf_id: string | null
  shelf_name: string | null
  cabinet_id: string | null
  cabinet_name: string | null
  drawer_id: string | null
  drawer_name: string | null
  physical_box_id: string | null
  physical_box_name: string | null
  target_box_name: string
  will_rename_box: boolean
  will_rename_cabinet: boolean
  physical_conflict: boolean
  conflict_slots: string[]
  path_display: string
}

export interface FreezerBindingBoxOption {
  id: string
  name: string
  rows?: number
  cols?: number
  total_slots?: number
  occupied_slots?: number
  free_slots?: number
}

export interface FreezerBindingDrawerOption {
  id: string
  name: string
  boxes: FreezerBindingBoxOption[]
}

export interface FreezerBindingCabinetOption {
  id: string
  name: string
  drawers: FreezerBindingDrawerOption[]
}

export interface FreezerBindingShelfOption {
  id: string
  name: string
  cabinets: FreezerBindingCabinetOption[]
}

export interface FreezerBindingOption {
  id: string
  name: string
  model?: string
  location?: string
  shelves: FreezerBindingShelfOption[]
}

export interface PreservationTourStopItem {
  record_id: string
  sample_code: string
  species: string
  position: string
  tube_slots: string[]
}

export interface PreservationTourStop {
  freezer_id: string
  freezer_name: string
  shelf_id: string
  cabinet_id: string
  cabinet_name: string
  drawer_id: string
  drawer_name: string
  box_id: string
  box_name: string
  slots: string[]
  items: PreservationTourStopItem[]
}

export interface ClaimLegacyPreviewBoxMapping {
  logical_box_code: string
  record_count: number
  tube_count: number
  physical_box_id: string | null
  physical_box_name: string | null
  target_box_name: string | null
  will_rename_box: boolean
  drawer_id: string | null
  drawer_name: string | null
  physical_conflict: boolean
  conflict_slots: string[]
  conflict_reason?: string | null
  path_display?: string
}

export interface ClaimLegacyPreviewResponse {
  freezer_id: string
  freezer_name: string
  shelf_id: string
  shelf_name: string
  cabinet_id: string
  cabinet_name: string
  genus_code: string
  rename_cabinet: boolean
  will_rename_cabinet: boolean
  target_cabinet_name: string
  matched_record_count: number
  total_unbound_count?: number
  skipped_without_slots_count?: number
  skipped_sample_codes?: string[]
  matched_box_count: number
  can_commit: boolean
  box_mappings: ClaimLegacyPreviewBoxMapping[]
  warnings: string[]
  success?: boolean
  error?: string
}

export interface ClaimLegacyCommitResponse {
  ok: boolean
  claimed_count: number
  updated_box_count: number
  skipped_without_slots_count?: number
  physical_tour_stops: PreservationTourStop[]
  success?: boolean
  error?: string
}

export interface MissingRemoteSheetInfo {
  genus_code: string
  sheet_name: string
  genus_cn: string
  genus_latin: string
  item_count: number
}

export interface PreservationFormatValidation {
  ok: boolean
  errors: string[]
  warnings: string[]
}

export interface RemoteSheetCreateResult {
  ok: boolean
  already_exists?: boolean
  created?: boolean
  sheet_name?: string
  genus_code?: string
  header_count?: number
  summary_registered?: string
  error_code?: string
  message: string
}

export interface PreservationPlanItem extends PreservationDraftInput {
  index: number
  matched: boolean
  match_basis: 'latin' | 'chinese' | 'fallback_zj' | 'manual' | string
  suggested_rule?: SuggestedGenusRule | null
  genus_code: string
  sheet_name: string
  serial_number: number
  sample_code: string
  source_flag: string
  box_code: string
  box_id: string
  slot_range: string
  tube_slots: string[]
  tube_count?: number
  custom_tube_layout?: boolean
  position: string
  is_gap_fill: boolean
  target_excel_row: number | null
  storage_date: string
  is_verified: string
  is_sequenced: string
  physical_binding?: PhysicalBoxBinding | null
  missing_remote_sheet?: boolean
  format_errors?: string[]
  format_warnings?: string[]
}

export interface PreservationPlanResponse {
  connector_id: string | null
  connector_name: string | null
  remote_refreshed: boolean
  remote_warning?: string | null
  rules: GenusRuleItem[]
  items: PreservationPlanItem[]
  freezer_options?: FreezerBindingOption[]
  box_bindings?: PhysicalBoxBinding[]
  remote_sheet_names?: string[]
  missing_remote_sheets?: MissingRemoteSheetInfo[]
  format_validation?: PreservationFormatValidation
  success?: boolean
  error?: string
}

export interface LabelPrintJob {
  item_id?: string
  sample_code: string
  sample_type?: string
  source_flag: string
  species_cn: string
  species_latin: string
  box_id: string
  position: string
  tube_slots: string[]
  tube_count: number
  storage_date: string
  original_code: string
  passage?: string
  host?: string
  phage_original_code?: string
  initial_host_code?: string
  optimal_host_code?: string
  max_titer?: string
  storage_titer?: string
  lifestyle?: string
  storage_medium?: string
  optimal_medium?: string
  has_depolymerase_halo?: string
  is_base_formula?: string
}

export interface LabelPrintPayload {
  schema_version: string
  batch_id: string
  source_module: string
  created_at: string
  print_status: string
  jobs: LabelPrintJob[]
  success?: boolean
  error?: string
}

export interface PreservationBatchRecord {
  id: string
  connector_id: string | null
  source_module: string
  status: 'remote_synced' | 'remote_failed' | 'local_only' | 'pending_remote' | string
  total_items: number
  synced_items: number
  failed_items: number
  missing_passage_count?: number
  missing_info_count?: number
  missing_fields_summary?: string[]
  print_status: string
  remote_error?: string | null
  tsv_by_sheet: Record<string, string>
  created_at: string
  updated_at: string
}

export interface PreservationBatchItemRecord extends PreservationPlanItem {
  id: string
  batch_id: string
  record_id: string | null
  local_status: string
  remote_status: string
  print_status: string
  error_message?: string | null
  metadata?: Record<string, unknown>
}

export interface PreservationRemoteResult {
  ok: boolean
  verified: boolean
  synced_codes: string[]
  failed_codes: string[]
  message: string
  details?: {
    error_code?: string | null
    missing_sheets?: string[]
    conflict_codes?: string[]
    format_errors?: string[]
    format_warnings?: string[]
    idempotent_recovered?: boolean
    partial_synced?: boolean
    written_rows?: Array<Record<string, unknown>>
  }
}

export interface PreservationCommitResponse {
  ok?: boolean
  write_mode?: 'remote_first' | 'local_fallback' | string
  partial_committed?: boolean
  committed_codes?: string[]
  failed_codes?: string[]
  sequence_warnings?: string[]
  batch?: PreservationBatchRecord | null
  items?: PreservationBatchItemRecord[]
  label_print_payload?: LabelPrintPayload | null
  tsv_by_sheet?: Record<string, string>
  physical_tour_stops?: PreservationTourStop[]
  remote_result?: PreservationRemoteResult | null
  success?: boolean
  error?: string
}

export interface LabelInfoPatchFields {
  passage?: string
  species_cn?: string
  species_latin?: string
  storage_date?: string
  original_code?: string
  host?: string
  optimal_host_code?: string
  initial_host_code?: string
  max_titer?: string
  storage_titer?: string
}

export interface BatchPassageUpdateResponse {
  ok: boolean
  batch_id: string
  updated_items: number
  updated_records: number
  label_print_payload?: LabelPrintPayload
  success?: boolean
  error?: string
}

export interface RecordsPassageBackfillResponse {
  ok: boolean
  scope: 'selected' | 'all_batches' | 'all_missing' | string
  updated_records: number
  updated_items: number
  success?: boolean
  error?: string
}

export const biobankPreservationDomain = {
  async listGenusRules(): Promise<{ rules?: GenusRuleItem[]; success?: boolean; error?: string }> {
    return await apiGet('/api/biobank/preservation/genus-rules')
  },

  async upsertGenusRule(payload: {
    genus_code: string
    genus_cn: string
    genus_latin?: string
    sheet_name?: string
    notes?: string
    create_remote_sheet?: boolean
    connector_id?: string | null
  }): Promise<{
    rule?: GenusRuleItem & { remote_sheet_result?: RemoteSheetCreateResult }
    remote_sheet_result?: RemoteSheetCreateResult | null
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/preservation/genus-rules', payload, { timeoutMs: 90_000 })
  },

  async createRemoteGenusSheet(payload: {
    genus_code: string
    genus_cn?: string
    genus_latin?: string
    sheet_name?: string
    connector_id?: string | null
  }): Promise<RemoteSheetCreateResult & { success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/preservation/genus-rules/create-remote-sheet', payload, {
      timeoutMs: 90_000,
    })
  },

  async updateRemoteStrainFields(payload: {
    sample_code: string
    updates: Record<string, string>
    sheet_name?: string
    connector_id?: string | null
  }): Promise<{
    ok?: boolean
    sample_code?: string
    remote_result?: PreservationRemoteResult
    message?: string
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/preservation/remote-update-fields', payload, {
      timeoutMs: 90_000,
    })
  },

  async pushStrainRecordsToRemote(payload: {
    connector_id?: string | null
    sample_codes?: string[]
  }): Promise<{
    ok?: boolean
    verified?: boolean
    pushed_count?: number
    failed_count?: number
    failed_codes?: string[]
    skipped_codes?: string[]
    skipped_reasons?: Record<string, string>
    message?: string
    remote_result?: PreservationRemoteResult
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/preservation/push-strain-records', payload, {
      timeoutMs: 180_000,
    })
  },

  async suggestGenusCode(payload: {
    genus_cn?: string
    genus_latin?: string
    species_cn?: string
    species_latin?: string
    category?: 'B' | 'P'
  }): Promise<SuggestedGenusRule & { success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/preservation/genus-rules/suggest', payload)
  },

  async suggestGenusRuleCode(payload: {
    genus_cn?: string
    genus_latin?: string
    species_cn?: string
    species_latin?: string
    category?: 'B' | 'P'
  }): Promise<SuggestedGenusRule & { success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/preservation/genus-rules/suggest', payload)
  },

  async syncGenusRulesFromRemote(connectorId?: string | null): Promise<{
    ok?: boolean
    added_count?: number
    rules?: GenusRuleItem[]
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/preservation/genus-rules/sync', {
      connector_id: connectorId || null,
    })
  },

  async planBiobankPreservation(payload: {
    connector_id?: string | null
    refresh_remote?: boolean
    items: PreservationDraftInput[]
    physical_bindings?: Record<string, ManualPhysicalBindingSpec>
  }): Promise<PreservationPlanResponse> {
    return await apiPost<PreservationPlanResponse>('/api/biobank/preservation/plan', payload)
  },

  async commitBiobankPreservation(payload: {
    connector_id?: string | null
    source_module: string
    sync_to_remote: boolean
    write_mode?: 'remote_first' | 'local_fallback'
    items: PreservationPlanItem[]
    physical_bindings?: Record<string, ManualPhysicalBindingSpec>
  }): Promise<PreservationCommitResponse> {
    return await apiPost<PreservationCommitResponse>('/api/biobank/preservation/commit', payload, {
      timeoutMs: 90_000,
    })
  },

  async previewClaimLegacyToFreezer(payload: {
    freezer_id: string
    shelf_id: string
    cabinet_id: string
    genus_code?: string
    rename_cabinet?: boolean
  }): Promise<ClaimLegacyPreviewResponse> {
    return await apiPost<ClaimLegacyPreviewResponse>(
      '/api/biobank/preservation/claim-legacy/preview',
      payload,
    )
  },

  async commitClaimLegacyToFreezer(payload: {
    freezer_id: string
    shelf_id: string
    cabinet_id: string
    genus_code?: string
    rename_cabinet?: boolean
  }): Promise<ClaimLegacyCommitResponse> {
    return await apiPost<ClaimLegacyCommitResponse>(
      '/api/biobank/preservation/claim-legacy/commit',
      payload,
    )
  },

  async listPreservationBatches(limit = PRESERVATION_BATCH_HISTORY_LIMIT): Promise<{
    batches?: PreservationBatchRecord[]
    success?: boolean
    error?: string
  }> {
    return await apiGet(`/api/biobank/preservation/batches?limit=${encodeURIComponent(String(limit))}`)
  },

  async getPreservationBatch(batchId: string): Promise<{
    batch?: PreservationBatchRecord
    items?: PreservationBatchItemRecord[]
    success?: boolean
    error?: string
  }> {
    return await apiGet(`/api/biobank/preservation/batches/${encodeURIComponent(batchId)}`)
  },

  async retryPreservationRemoteSync(batchId: string): Promise<PreservationCommitResponse> {
    return await apiPost<PreservationCommitResponse>(
      `/api/biobank/preservation/batches/${encodeURIComponent(batchId)}/retry-remote`
    )
  },

  async getPreservationPrintPayload(batchId: string): Promise<LabelPrintPayload> {
    return await apiGet<LabelPrintPayload>(
      `/api/biobank/preservation/batches/${encodeURIComponent(batchId)}/print-payload`
    )
  },

  async updatePreservationBatchPassage(
    batchId: string,
    payload: {
      passage?: string
      only_missing?: boolean
      item_passages?: Record<string, string>
    }
  ): Promise<BatchPassageUpdateResponse> {
    return await apiPost<BatchPassageUpdateResponse>(
      `/api/biobank/preservation/batches/${encodeURIComponent(batchId)}/passage`,
      payload
    )
  },

  async backfillStrainPassage(payload: {
    passage?: string
    only_missing?: boolean
    scope?: 'selected' | 'all_batches' | 'all_missing'
    sample_codes?: string[]
    record_ids?: string[]
    item_passages?: Record<string, string>
  }): Promise<RecordsPassageBackfillResponse> {
    return await apiPost<RecordsPassageBackfillResponse>(
      '/api/biobank/preservation/records/backfill-passage',
      payload
    )
  },

  async updatePreservationBatchLabelInfo(
    batchId: string,
    payload: {
      fields?: LabelInfoPatchFields
      only_missing?: boolean
      item_updates?: Record<string, LabelInfoPatchFields>
      sync_to_remote?: boolean
      connector_id?: string | null
    }
  ): Promise<BatchPassageUpdateResponse> {
    return await apiPost<BatchPassageUpdateResponse>(
      `/api/biobank/preservation/batches/${encodeURIComponent(batchId)}/label-info`,
      payload
    )
  },

  async backfillStrainLabelInfo(payload: {
    fields?: LabelInfoPatchFields
    only_missing?: boolean
    scope?: 'selected' | 'all_batches' | 'all_missing'
    sample_codes?: string[]
    record_ids?: string[]
    item_updates?: Record<string, LabelInfoPatchFields>
    sync_to_remote?: boolean
    connector_id?: string | null
  }): Promise<RecordsPassageBackfillResponse> {
    return await apiPost<RecordsPassageBackfillResponse>(
      '/api/biobank/preservation/records/backfill-label-info',
      payload
    )
  },

  async extractSangonSequences(payload: {
    order_dir_name: string
    query_titles: string[]
    sangon_root?: string
  }): Promise<{
    status?: string
    order_dir_name?: string
    sequences?: Record<string, string>
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/other_tools/sangon_16s/extract-sequences', payload)
  },

  async previewMoveFreezerBoxes(payload: {
    moves: BoxMovePair[]
    mode?: BoxMoveMode
  }): Promise<BoxMovePreviewResponse> {
    return await apiPost<BoxMovePreviewResponse>(
      '/api/biobank/preservation/boxes/move/preview',
      payload,
    )
  },

  async commitMoveFreezerBoxes(payload: {
    moves: BoxMovePair[]
    mode?: BoxMoveMode
  }): Promise<BoxMoveCommitResponse> {
    return await apiPost<BoxMoveCommitResponse>(
      '/api/biobank/preservation/boxes/move/commit',
      payload,
    )
  },
}

export type BoxMoveMode = 'move' | 'swap'

export interface BoxLocationRef {
  freezer_id: string
  shelf_id: string
  cabinet_id: string
  drawer_id: string
  box_id: string
  logical_box_code?: string
}

export interface BoxMovePair {
  source: BoxLocationRef
  target: BoxLocationRef
}

export interface BoxMovePreviewItem {
  source: BoxLocationRef
  target: BoxLocationRef
  source_box_name: string
  target_box_name: string
  source_path: string
  target_path: string
  record_count: number
  tube_count: number
  target_occupied_count: number
  source_reset_name: string
  conflict: boolean
  conflict_reason: string | null
  is_unplaced_new?: boolean
}

export interface BoxMovePreviewResponse {
  mode: BoxMoveMode
  can_commit: boolean
  can_swap: boolean
  warnings: string[]
  total_moved_boxes: number
  total_affected_records: number
  total_affected_tubes: number
  items: BoxMovePreviewItem[]
  success?: boolean
  error?: string
}

export interface BoxMoveCommitResponse {
  ok: boolean
  mode: BoxMoveMode
  moved_box_count: number
  updated_record_count: number
  affected_freezer_ids: string[]
  moved_summary: Array<{
    box_name: string
    from_path: string
    to_path: string
    record_count: number
    swapped_with?: string
  }>
  physical_tour_stops: PreservationTourStop[]
  success?: boolean
  error?: string
}
