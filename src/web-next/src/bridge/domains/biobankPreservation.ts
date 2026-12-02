/**
 * 桥接域模块：新规则菌毒种批量保藏、属码算号、批次审计与远端同步
 */
import { apiGet, apiPost } from '../httpClient'

export interface GenusRuleItem {
  genus_code: string
  genus_cn: string
  genus_latin: string
  sheet_name: string
  is_builtin: boolean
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
  original_code?: string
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
  position: string
  is_gap_fill: boolean
  target_excel_row: number | null
  storage_date: string
  is_verified: string
  is_sequenced: string
}

export interface PreservationPlanResponse {
  connector_id: string | null
  connector_name: string | null
  remote_refreshed: boolean
  remote_warning?: string | null
  rules: GenusRuleItem[]
  items: PreservationPlanItem[]
  success?: boolean
  error?: string
}

export interface LabelPrintJob {
  item_id?: string
  sample_code: string
  source_flag: string
  species_cn: string
  species_latin: string
  box_id: string
  position: string
  tube_slots: string[]
  tube_count: number
  storage_date: string
  original_code: string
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
}

export interface PreservationCommitResponse {
  batch?: PreservationBatchRecord
  items?: PreservationBatchItemRecord[]
  label_print_payload?: LabelPrintPayload
  tsv_by_sheet?: Record<string, string>
  remote_result?: {
    ok: boolean
    verified: boolean
    synced_codes: string[]
    failed_codes: string[]
    message: string
  } | null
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
  }): Promise<{ rule?: GenusRuleItem; success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/preservation/genus-rules', payload)
  },

  async suggestGenusCode(payload: {
    genus_cn?: string
    genus_latin?: string
    species_cn?: string
    species_latin?: string
  }): Promise<SuggestedGenusRule & { success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/preservation/genus-rules/suggest', payload)
  },

  async suggestGenusRuleCode(payload: {
    genus_cn?: string
    genus_latin?: string
    species_cn?: string
    species_latin?: string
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
  }): Promise<PreservationPlanResponse> {
    return await apiPost<PreservationPlanResponse>('/api/biobank/preservation/plan', payload)
  },

  async commitBiobankPreservation(payload: {
    connector_id?: string | null
    source_module: string
    sync_to_remote: boolean
    items: PreservationPlanItem[]
  }): Promise<PreservationCommitResponse> {
    return await apiPost<PreservationCommitResponse>('/api/biobank/preservation/commit', payload)
  },

  async listPreservationBatches(limit = 30): Promise<{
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
}
