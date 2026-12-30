/**
 * 桥接域模块：在线文档连接器、插件管理与同步流水线
 */
import { API_BASE, apiDelete, apiGet, apiPost, getClientId } from '../httpClient'

export interface ConfigFieldSchema {
  key: string
  label: string
  field_type: 'text' | 'password' | 'url' | 'path' | 'select' | 'boolean' | 'textarea'
  required?: boolean
  advanced?: boolean
  placeholder?: string
  help_text?: string
  options?: Array<{ label: string; value: string }>
  default?: unknown
}

export interface ParsedOnlineDocUrlResult {
  provider: 'tencent_docs' | 'feishu' | 'unknown' | string
  recommended_plugin_id: string
  is_enterprise: boolean
  doc_type: string
  file_id: string
  sheet_id: string
  table_id: string
  normalized_url: string
  suggested_config: Record<string, unknown>
  notes: string
}

export interface RemoteBrowserLoginSession {
  session_id?: string
  status?: string
  message?: string
  qr_data_url?: string
  page_shot?: string
  page_size?: { width: number; height: number } | null
  scanned?: boolean
  remaining_sec?: number
  expires_at?: string
  profile_name?: string
  shared_session?: boolean
  error?: string
}

export interface BrowserLoginStatusResult {  ok?: boolean
  logged_in: boolean
  expired?: boolean
  profile_name?: string
  profile_dir?: string
  last_login_at?: string | null
  expires_at?: string | null
  remaining_sec?: number
  ttl_sec?: number
  last_url?: string
  message?: string
  error?: string
  success?: boolean
}

export interface ConnectorManifest {
  plugin_id: string
  name: string
  version: string
  description: string
  category?: string
  auth_type: 'none' | 'oauth2' | 'app_secret' | 'local'
  capabilities: string[]
  config_schema: ConfigFieldSchema[]
  secret_fields?: string[]
  optional_dependencies: string[]
  source_kind: 'builtin' | 'local_zip' | 'remote_url'
}

export interface BiobankPluginItem {
  plugin_id: string
  manifest: ConnectorManifest
  enabled: boolean
  installed: boolean
  missing_dependencies: string[]
  source_kind: 'builtin' | 'local_zip' | 'remote_url'
}

export interface RemoteCatalogPluginEntry {
  plugin_id: string
  name: string
  version: string
  description: string
  download_url: string
  sha256: string
  dependencies?: string[]
}

export interface BiobankConnectorRecord {
  id: string
  plugin_id: string
  name: string
  enabled: boolean
  target_type: 'matching_assays' | 'strain_records' | string
  config: Record<string, unknown>
  masked_secrets: Record<string, string>
  mapping_profile: Record<string, unknown>
  last_sync_status: string | null
  last_sync_at: string | null
  last_error: string | null
  auto_sync_enabled?: boolean
  sync_interval_minutes?: number
  auto_sync_sheet_id?: string | null
  last_checked_at?: string | null
  last_fingerprint?: string | null
  last_change_status?: string | null
  last_changed_at?: string | null
  created_at: string | null
  updated_at: string | null
}

export interface BiobankScheduledConnectorSummary {
  id: string
  name: string
  target_type: string
  auto_sync_enabled: boolean
  sync_interval_minutes: number
  auto_sync_sheet_id?: string | null
  last_checked_at?: string | null
  last_change_status?: string | null
  last_changed_at?: string | null
}

export interface BiobankSyncSchedulerStatus {
  running: boolean
  paused: boolean
  active_connector_id: string | null
  tick_interval_sec: number
  scheduled_connectors: BiobankScheduledConnectorSummary[]
  success?: boolean
  error?: string
}

export interface SyncCleanedStats {
  skipped_example_rows?: number
  skipped_placeholder_rows?: number
  warnings?: string[]
  warning_count?: number
  sheet_counts?: Record<string, number>
}

export interface StrainPushConflictItem {
  sample_code: string
  sheet_name?: string
  excel_row?: number
  field: string
  baseline?: string
  local?: string
  remote?: string
  reason?: 'both_modified' | 'no_baseline_mismatch' | 'remote_newer' | string
}

export interface MatchingConflictSample {
  kind: 'value_diff' | 'remote_only' | 'local_only' | string
  phage_name: string
  host_name: string
  remote_grade?: string
  remote_score?: string
  local_grade?: string
  local_score?: string
}

export interface SyncConflictDetailItem {
  sample_code?: string
  sheet_name?: string
  excel_row?: number
  field?: string
  baseline?: string
  local?: string
  remote?: string
  phage_name?: string
  host_name?: string
  local_grade?: string
  remote_grade?: string
  local_score?: string | number | null
  remote_score?: string | number | null
  reason?: string
}

export interface ConnectorCheckNowResult {
  ok?: boolean
  connector_id: string
  sheet_id?: string | null
  changed: boolean
  status: 'unchanged' | 'synced' | 'conflict' | 'error' | string
  fingerprint?: string
  total_rows?: number
  cleaned_stats?: SyncCleanedStats
  checked_at?: string | null
  conflict_count?: number
  conflict_details?: SyncConflictDetailItem[]
  preserved_local_count?: number
  run?: BiobankSyncRun | null
  success?: boolean
  error?: string
}

export interface SheetMetaItem {
  sheet_id: string
  title: string
  row_count?: number
  col_count?: number
}

export interface SyncDiffItem {
  action: 'insert' | 'update' | 'conflict' | 'skip' | 'delete' | 'missing_protected'
  external_row_key: string
  summary: string
  data: Record<string, unknown>
}

export interface SyncPreviewResponse {
  success?: boolean
  error?: string
  connector_id: string
  target_type: 'matching_assays' | 'strain_records' | string
  layout_mode: 'long_table' | 'wide_matrix' | string
  detected_headers: string[]
  total_rows: number
  counts: {
    insert: number
    update: number
    conflict: number
    skip: number
    deleted?: number
    missing_protected?: number
    deletion_guard_triggered?: number
    /** 与本地值不同、拉取时会被覆盖的行数 */
    field_changed?: number
    unchanged?: number
    ambiguous_duplicate?: number
  }
  preview_items: SyncDiffItem[]
  unresolved_count?: number
}

export interface BiobankSyncRun {
  id: string
  connector_id: string
  target_type: string
  panel_id: string | null
  status: string
  total_rows: number
  inserted_count: number
  updated_count: number
  conflict_count: number
  skipped_count: number
  deleted_count?: number
  missing_marked_count?: number
  pruned_empty_count?: number
  preserved_local_count?: number
  conflict_details?: SyncConflictDetailItem[]
  protected_missing_codes?: string[]
  deletion_guard_triggered?: boolean
  snapshot_rel_path: string | null
  diff_summary: Record<string, unknown>
  error_message: string | null
  started_at: string | null
  finished_at: string | null
}

export interface SyncRunCleanupResult {
  run_id?: string
  deleted_runs: number
  deleted_files: number
  kept_runs?: number
  keep_latest?: number
  success?: boolean
  error?: string
}

export interface ConnectorSavePayload {
  id?: string
  plugin_id: string
  name: string
  enabled?: boolean
  target_type?: 'matching_assays' | 'strain_records' | string
  config: Record<string, unknown>
  secrets?: Record<string, unknown>
  mapping_profile?: Record<string, unknown>
}

export interface PushMatchingSheetGroup {
  group_code: string
  group_label: string
  detail_sheet_name: string
  summary_sheet_name?: string
  matrix_sheet_name: string | null
  assay_count: number
  summary_count?: number
}

export interface PushMatchingResult {
  ok?: boolean
  verified?: boolean
  conflict?: boolean
  conflict_scope?: string
  error_code?: string
  connector_id?: string
  run_id?: string
  export_mode?: 'compact_matrix' | 'archive_full' | string
  split_by_species?: boolean
  detail_sheet_name?: string
  matrix_sheet_name?: string | null
  detail_sheet_names?: string[]
  summary_sheet_names?: string[]
  matrix_sheet_names?: string[]
  sheet_groups?: PushMatchingSheetGroup[]
  removed_legacy_sheets?: string[]
  pushed_assay_count?: number
  summary_count?: number
  matrix_phages?: number
  matrix_hosts?: number
  remote_row_count?: number
  local_row_count?: number
  remote_only_count?: number
  local_only_count?: number
  value_diff_count?: number
  conflict_samples?: MatchingConflictSample[]
  updated_cells?: number
  detail_updated_cells?: number
  matrix_updated_cells?: number
  skipped_unchanged_cells?: number
  force_overwritten?: boolean
  fingerprint?: string
  message?: string
  success?: boolean
  error?: string
}

export interface PushStrainRecordsResult {
  ok?: boolean
  verified?: boolean
  conflict?: boolean
  error_code?: string
  conflicts?: StrainPushConflictItem[]
  conflict_count?: number
  remote_newer_skipped?: StrainPushConflictItem[]
  remote_newer_skipped_count?: number
  safe_push_count?: number
  pushed_count?: number
  changed_count?: number
  unchanged_count?: number
  checked_count?: number
  failed_count?: number
  failed_codes?: string[]
  message?: string
  remote_result?: Record<string, unknown>
  success?: boolean
  error?: string
}

export const biobankConnectorsDomain = {
  async listBiobankPlugins(): Promise<{ plugins?: BiobankPluginItem[]; success?: boolean; error?: string }> {
    return await apiGet('/api/biobank/plugins')
  },

  async toggleBiobankPlugin(
    pluginId: string,
    enabled: boolean
  ): Promise<{ plugin?: BiobankPluginItem; success?: boolean; error?: string }> {
    return await apiPost(`/api/biobank/plugins/${encodeURIComponent(pluginId)}/toggle`, { enabled })
  },

  async installBiobankPluginZip(
    fileOrPath: File | string
  ): Promise<{ plugin?: BiobankPluginItem; success?: boolean; error?: string }> {
    try {
      if (typeof fileOrPath === 'string') {
        return await apiPost('/api/biobank/plugins/install-zip', { zip_path: fileOrPath })
      }
      const formData = new FormData()
      formData.append('file', fileOrPath)
      const res = await fetch(`${API_BASE}/api/biobank/plugins/install-zip`, {
        method: 'POST',
        headers: { 'X-Client-ID': getClientId() },
        body: formData,
      })
      if (!res.ok) {
        return { success: false, error: `HTTP ${res.status}: ${await res.text().catch(() => '')}` }
      }
      return (await res.json()) as { plugin?: BiobankPluginItem }
    } catch (err) {
      return { success: false, error: String(err) }
    }
  },

  async fetchRemotePluginCatalog(catalogUrl: string): Promise<{
    catalog?: { plugins: RemoteCatalogPluginEntry[] }
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/plugins/remote-catalog', { catalog_url: catalogUrl })
  },

  async installRemoteBiobankPlugin(
    catalogUrl: string,
    pluginId: string
  ): Promise<{ plugin?: BiobankPluginItem; success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/plugins/install-remote', {
      catalog_url: catalogUrl,
      plugin_id: pluginId,
    })
  },

  async uninstallBiobankPlugin(
    pluginId: string
  ): Promise<{ ok?: boolean; plugin_id?: string; success?: boolean; error?: string }> {
    return await apiDelete(`/api/biobank/plugins/${encodeURIComponent(pluginId)}`)
  },

  async installBiobankPluginDeps(
    pluginId: string
  ): Promise<{ ok?: boolean; installed?: string[]; message?: string; success?: boolean; error?: string }> {
    return await apiPost(`/api/biobank/plugins/${encodeURIComponent(pluginId)}/install-deps`)
  },

  async listBiobankConnectors(): Promise<{
    connectors?: BiobankConnectorRecord[]
    success?: boolean
    error?: string
  }> {
    return await apiGet('/api/biobank/connectors')
  },

  async createBiobankConnector(
    payload: ConnectorSavePayload
  ): Promise<{ connector?: BiobankConnectorRecord; success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/connectors', payload)
  },

  async updateBiobankConnector(
    connectorId: string,
    payload: Partial<ConnectorSavePayload>
  ): Promise<{ connector?: BiobankConnectorRecord; success?: boolean; error?: string }> {
    try {
      const res = await fetch(`${API_BASE}/api/biobank/connectors/${encodeURIComponent(connectorId)}`, {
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
      return (await res.json()) as { connector?: BiobankConnectorRecord }
    } catch (err) {
      return { success: false, error: String(err) }
    }
  },

  async deleteBiobankConnector(
    connectorId: string
  ): Promise<{ ok?: boolean; connector_id?: string; success?: boolean; error?: string }> {
    return await apiDelete(`/api/biobank/connectors/${encodeURIComponent(connectorId)}`)
  },

  async testBiobankConnector(connectorId: string): Promise<{
    ok?: boolean
    message?: string
    details?: Record<string, unknown>
    success?: boolean
    error?: string
  }> {
    return await apiPost(`/api/biobank/connectors/${encodeURIComponent(connectorId)}/test`)
  },

  async buildConnectorOAuthUrl(
    connectorId: string,
    state?: string
  ): Promise<{ authorize_url?: string; success?: boolean; error?: string }> {
    return await apiPost(`/api/biobank/connectors/${encodeURIComponent(connectorId)}/oauth/url`, {
      state: state || null,
    })
  },

  async exchangeConnectorOAuthCode(
    connectorId: string,
    code: string
  ): Promise<{ ok?: boolean; message?: string; success?: boolean; error?: string }> {
    return await apiPost(`/api/biobank/connectors/${encodeURIComponent(connectorId)}/oauth/exchange`, {
      code,
    })
  },

  async listConnectorSheets(
    connectorId: string,
    forceRefresh = false
  ): Promise<{ sheets?: SheetMetaItem[]; success?: boolean; error?: string }> {
    const query = forceRefresh ? '?force_refresh=true' : ''
    return await apiPost(`/api/biobank/connectors/${encodeURIComponent(connectorId)}/sheets${query}`)
  },

  async updateConnectorAutoSync(
    connectorId: string,
    payload: {
      auto_sync_enabled: boolean
      sync_interval_minutes: number
      auto_sync_sheet_id?: string | null
    }
  ): Promise<{ connector?: BiobankConnectorRecord; success?: boolean; error?: string }> {
    return await apiPost(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/auto-sync`,
      payload
    )
  },

  async checkConnectorNow(
    connectorId: string,
    payload?: {
      sheet_id?: string | null
      force_refresh?: boolean
      force_sync?: boolean
      conflict_strategy?: 'safe_merge' | 'keep_local' | 'overwrite_remote' | 'append_only'
    }
  ): Promise<ConnectorCheckNowResult> {
    return await apiPost<ConnectorCheckNowResult>(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/check-now`,
      payload ?? { force_refresh: true }
    )
  },

  async getBiobankSyncSchedulerStatus(): Promise<BiobankSyncSchedulerStatus> {
    return await apiGet<BiobankSyncSchedulerStatus>('/api/biobank/sync/scheduler/status')
  },

  async pauseBiobankSyncScheduler(): Promise<BiobankSyncSchedulerStatus> {
    return await apiPost<BiobankSyncSchedulerStatus>('/api/biobank/sync/scheduler/pause')
  },

  async resumeBiobankSyncScheduler(): Promise<BiobankSyncSchedulerStatus> {
    return await apiPost<BiobankSyncSchedulerStatus>('/api/biobank/sync/scheduler/resume')
  },

  async parseOnlineDocUrl(url: string): Promise<{
    ok?: boolean
    parsed?: ParsedOnlineDocUrlResult
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/connectors/parse-url', { url })
  },

  async getBrowserLoginStatus(connectorId: string): Promise<{
    ok?: boolean
    status?: BrowserLoginStatusResult
    success?: boolean
    error?: string
  }> {
    return await apiGet(`/api/biobank/connectors/${encodeURIComponent(connectorId)}/browser-status`)
  },

  async openBrowserLogin(
    connectorId: string,
    payload?: { doc_url?: string; timeout_sec?: number }
  ): Promise<BrowserLoginStatusResult> {
    return await apiPost(`/api/biobank/connectors/${encodeURIComponent(connectorId)}/browser-login`, payload ?? {})
  },

  async createBrowserLoginSession(
    connectorId: string,
    payload?: { doc_url?: string; wait_timeout_sec?: number }
  ): Promise<{ ok?: boolean; session?: RemoteBrowserLoginSession; error?: string }> {
    return await apiPost(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/login-session`,
      payload ?? {}
    )
  },

  async getBrowserLoginSession(
    connectorId: string,
    sessionId: string
  ): Promise<{ ok?: boolean; session?: RemoteBrowserLoginSession; error?: string }> {
    return await apiGet(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/login-session/${encodeURIComponent(sessionId)}`
    )
  },

  async cancelBrowserLoginSession(
    connectorId: string,
    sessionId: string
  ): Promise<{ ok?: boolean; session?: RemoteBrowserLoginSession; error?: string }> {
    return await apiDelete(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/login-session/${encodeURIComponent(sessionId)}`
    )
  },

  async clickBrowserLoginSession(
    connectorId: string,
    sessionId: string,
    payload: { x_ratio: number; y_ratio: number }
  ): Promise<{ ok?: boolean; session?: RemoteBrowserLoginSession; error?: string }> {
    return await apiPost(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/login-session/${encodeURIComponent(sessionId)}/click`,
      payload
    )
  },

  async previewBiobankSync(payload: {
    connector_id: string
    sheet_id?: string | null
    target_type?: 'matching_assays' | 'strain_records'
    layout_mode?: 'long_table' | 'wide_matrix'
    mapping?: Record<string, unknown>
    conflict_strategy?: 'safe_merge' | 'keep_local' | 'overwrite_remote' | 'append_only'
    panel_id?: string | null
    raw_text?: string | null
    limit?: number
    force_refresh?: boolean
  }): Promise<SyncPreviewResponse> {
    return await apiPost<SyncPreviewResponse>('/api/biobank/sync/preview', payload)
  },

  async commitBiobankSync(payload: {
    connector_id: string
    sheet_id?: string | null
    target_type?: 'matching_assays' | 'strain_records'
    layout_mode?: 'long_table' | 'wide_matrix'
    mapping?: Record<string, unknown>
    conflict_strategy?: 'safe_merge' | 'keep_local' | 'overwrite_remote' | 'append_only'
    panel_id?: string | null
    raw_text?: string | null
    force_refresh?: boolean
    delete_missing_mode?: 'prune_unreferenced' | 'mark_only' | 'force_delete'
  }): Promise<{ run?: BiobankSyncRun; success?: boolean; error?: string }> {
    return await apiPost('/api/biobank/sync/commit', payload)
  },

  async listBiobankSyncRuns(
    connectorId?: string | null,
    limit = 50
  ): Promise<{ runs?: BiobankSyncRun[]; success?: boolean; error?: string }> {
    const sp = new URLSearchParams()
    if (connectorId) sp.set('connector_id', connectorId)
    sp.set('limit', String(limit))
    return await apiGet(`/api/biobank/sync/runs?${sp.toString()}`)
  },

  async getBiobankSyncSnapshot(runId: string): Promise<{
    snapshot?: Record<string, unknown>
    success?: boolean
    error?: string
  }> {
    return await apiGet(`/api/biobank/sync/runs/${encodeURIComponent(runId)}/snapshot`)
  },

  async deleteBiobankSyncRun(runId: string): Promise<SyncRunCleanupResult> {
    return await apiDelete<SyncRunCleanupResult>(`/api/biobank/sync/runs/${encodeURIComponent(runId)}`)
  },

  async cleanupBiobankSyncRuns(payload: {
    keep_latest: number
    connector_id?: string | null
  }): Promise<SyncRunCleanupResult> {
    return await apiPost<SyncRunCleanupResult>('/api/biobank/sync/runs/cleanup', payload)
  },

  async pushMatchingToConnector(
    connectorId: string,
    payload?: {
      panel_id?: string | null
      detail_sheet_name?: string
      matrix_sheet_name?: string
      sync_matrix_sheet?: boolean
      verify_after_write?: boolean
      force_overwrite?: boolean
      split_by_species?: boolean
      export_mode?: 'compact_matrix' | 'archive_full'
      include_negatives?: boolean
    }
  ): Promise<PushMatchingResult> {
    return await apiPost<PushMatchingResult>(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/push-matching`,
      payload ?? {}
    )
  },

  async pushStrainRecordsToConnector(
    connectorId: string,
    payload?: {
      sample_codes?: string[]
      force_overwrite?: boolean
      skip_conflicts?: boolean
    }
  ): Promise<PushStrainRecordsResult> {
    return await apiPost<PushStrainRecordsResult>(
      `/api/biobank/connectors/${encodeURIComponent(connectorId)}/push-strain-records`,
      payload ?? {},
      { timeoutMs: 180_000 }
    )
  },

  getMatchingOnlineTemplateUrl(
    panelId?: string | null,
    includeData = true,
    exportMode: 'compact_matrix' | 'archive_full' = 'compact_matrix'
  ): string {
    const sp = new URLSearchParams()
    if (panelId) sp.set('panel_id', panelId)
    sp.set('include_data', String(includeData))
    sp.set('export_mode', exportMode)
    return `${API_BASE}/api/biobank/matching/online-template/download?${sp.toString()}`
  },
}
