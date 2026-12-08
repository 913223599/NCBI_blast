/**
 * 桥接域模块：设置页云端数据库配置与只读连通性检测
 */
import { apiDelete, apiGet, apiPost } from '../httpClient'

export type CloudDbProfileId = 'viral' | 'bacterial'
export type CloudDbProvider = 'tidb_cloud' | 'mysql'
export type CloudDbSslMode = 'verify_identity' | 'verify_ca' | 'tls_no_verify' | 'disabled'

export interface CloudDbTestResult {
  success?: boolean
  ok: boolean
  profile_id: CloudDbProfileId | string
  connect_ms?: number
  query_ms?: number
  server_version?: string
  current_user?: string
  current_database?: string
  ssl_version?: string
  ssl_cipher?: string
  wait_timeout?: string
  resolved_ips?: string[]
  is_fake_ip?: boolean
  warning?: string
  error_code?: string
  error?: string
  tested_at?: string
}

export interface CloudDbProfile {
  profile_id: CloudDbProfileId
  display_name: string
  suggested_database: string
  enabled: boolean
  provider: CloudDbProvider
  host: string
  port: number
  database: string
  username: string
  has_password: boolean
  password_masked: string
  ssl_mode: CloudDbSslMode
  ssl_ca_path: string
  connect_timeout_sec: number
  read_timeout_sec: number
  write_timeout_sec: number
  pool_size: number
  max_overflow: number
  pool_recycle_sec: number
  pool_pre_ping: boolean
  retry_count: number
  note: string
  updated_at: string
  last_test: CloudDbTestResult | null
}

export interface CloudDbListResponse {
  success: boolean
  driver_available: boolean
  driver_name: string
  secret_store_rel: string
  profiles: CloudDbProfile[]
  error?: string
}

export interface CloudDbSavePayload {
  enabled?: boolean
  provider?: CloudDbProvider
  host?: string
  port?: number
  database?: string
  username?: string
  password?: string
  clear_password?: boolean
  ssl_mode?: CloudDbSslMode
  ssl_ca_path?: string
  connect_timeout_sec?: number
  read_timeout_sec?: number
  write_timeout_sec?: number
  pool_size?: number
  max_overflow?: number
  pool_recycle_sec?: number
  pool_pre_ping?: boolean
  retry_count?: number
  note?: string
}

export interface CloudDbProfileResponse {
  success: boolean
  profile?: CloudDbProfile
  error?: string
}

export interface CloudDbSchemaInspectResult {
  success: boolean
  ok: boolean
  profile_id: CloudDbProfileId | string
  database?: string
  engine_version?: string
  server_version?: string
  is_tidb?: boolean
  schema_exists?: boolean
  schema_ready?: boolean
  current_migration_applied?: boolean
  schema_version?: string
  schema_checksum?: string
  applied_versions?: string[]
  applied_migrations?: Array<Record<string, unknown>>
  expected_table_count?: number
  existing_table_count?: number
  existing_tables?: string[]
  missing_tables?: string[]
  missing_columns?: Array<Record<string, unknown>> | Record<string, string[]> | string[]
  missing_indexes?: Array<Record<string, unknown>> | Record<string, string[]> | string[]
  checked_at?: string
  error_code?: string
  error?: string
}

export interface CloudDbExplainCheck {
  name?: string
  query_id?: string
  label?: string
  table?: string
  column?: string
  expected_index?: string
  access_type?: string
  index_name?: string
  rows?: number | string
  extra?: string
  plan_rows?: Array<Record<string, unknown> | string>
  hit_point_get?: boolean
  index_hit?: boolean
  passed?: boolean
  ok?: boolean
  sql?: string
  error?: string
}

export interface CloudDbMigratePayload {
  dry_run?: boolean
  run_explain_checks?: boolean
}

export interface CloudDbMigrateResult {
  success: boolean
  ok: boolean
  profile_id: CloudDbProfileId | string
  database?: string
  dry_run: boolean
  schema_version?: string
  schema_checksum?: string
  applied_tables?: string[]
  planned_tables?: string[]
  planned_statements?: string[]
  explain_checks?: CloudDbExplainCheck[]
  checked_at?: string
  error_code?: string
  error?: string
}

export interface CloudDbAuditPayload {
  bacterial_db?: string
  viral_db?: string
}

export interface CloudDbAuditCheckItem {
  check_id?: string
  name?: string
  category?: string
  label?: string
  description?: string
  issue_count: number
  sample_rows?: Array<Record<string, unknown>>
  passed: boolean
}

export interface CloudDbAuditResult {
  success: boolean
  ok?: boolean
  passed?: boolean
  profile_id?: CloudDbProfileId | string
  bacterial_db?: string
  viral_db?: string
  total_issues?: number
  missing_tables?: string[]
  checks?: CloudDbAuditCheckItem[] | Record<string, CloudDbAuditCheckItem>
  checked_at?: string
  error_code?: string
  error?: string
}

export interface CloudDbSyncConflictItem {
  conflict_id: string
  db_target: string
  table_name: string
  entity_id: string
  conflict_type: string
  message: string
  local_sync_version?: number
  remote_sync_version?: number
  status: string
  created_at: string
}

export interface CloudDbOutboxCounts {
  pending: number
  pushed: number
  conflict: number
  failed: number
  total: number
}

export interface CloudDbPushTableBreakdownItem {
  table_name?: string
  planned_count?: number
  pushed_count?: number
  idempotent_count?: number
  conflict_count?: number
  blocked_count?: number
  planned?: number
  valid?: number
  pushed?: number
  idempotent?: number
  conflict?: number
  blocked?: number
  failed?: number
  degraded?: number
  degraded_sequences?: number
}

export interface CloudDbPushPreviewItem {
  table_name?: string
  entity_id?: string
  op?: string
  reason?: string
  blocked?: boolean
}

export interface CloudDbPushBlockedPreviewItem {
  table_name?: string
  entity_id?: string
  error_code?: string
  message?: string
}

export interface CloudDbPushPayload {
  dry_run?: boolean
  bootstrap_snapshot?: boolean
  batch_size?: number
}

export interface CloudDbPushResult {
  success: boolean
  ok: boolean
  profile_id: CloudDbProfileId | string
  dry_run: boolean
  status?: string
  requeued_failed_count?: number
  planned_count?: number
  valid_count?: number
  pushed_count?: number
  idempotent_count?: number
  conflict_count?: number
  failed_count?: number
  degraded_sequences?: number
  blocked_count?: number
  reconnect_count?: number
  table_breakdown?:
    | Record<string, CloudDbPushTableBreakdownItem | number>
    | CloudDbPushTableBreakdownItem[]
  previews?: CloudDbPushPreviewItem[]
  blocked_previews?: CloudDbPushBlockedPreviewItem[]
  conflicts?: CloudDbSyncConflictItem[]
  checked_at?: string
  error_code?: string
  error?: string
}

export interface CloudDbSyncStatusResult {
  success: boolean
  ok: boolean
  sync_enabled: boolean
  device_id: string
  outbox_counts: CloudDbOutboxCounts
  by_target?: Record<string, CloudDbOutboxCounts>
  open_conflict_count: number
  conflicts: CloudDbSyncConflictItem[]
  last_push_summaries?: Record<string, CloudDbPushResult>
  error?: string
}

export interface CloudDbSyncToggleResult {
  success: boolean
  ok: boolean
  sync_enabled: boolean
  device_id?: string
  error?: string
}

export interface CloudDbPushProgressEvent {
  profile_id: CloudDbProfileId | string
  dry_run: boolean
  stage: 'scanning' | 'pushing' | 'done' | 'error' | string
  current_table: string
  processed_rows: number
  total_rows: number
  percent: number
  pushed_count: number
  conflict_count: number
  failed_count: number
  elapsed_sec: number
}

export const cloudDbDomain = {
  async get_cloud_db_configs(): Promise<CloudDbListResponse> {
    return apiGet<CloudDbListResponse>('/api/settings/cloud_databases')
  },

  async save_cloud_db_config(
    profileId: CloudDbProfileId,
    payload: CloudDbSavePayload
  ): Promise<CloudDbProfileResponse> {
    return apiPost<CloudDbProfileResponse>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}`,
      payload
    )
  },

  async test_cloud_db_connection(
    profileId: CloudDbProfileId,
    payload?: CloudDbSavePayload
  ): Promise<CloudDbTestResult> {
    return apiPost<CloudDbTestResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/test`,
      payload ?? {},
      { timeoutMs: 25000 }
    )
  },

  async clear_cloud_db_secret(profileId: CloudDbProfileId): Promise<CloudDbProfileResponse> {
    return apiDelete<CloudDbProfileResponse>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/secret`
    )
  },

  async inspect_cloud_db_schema(
    profileId: CloudDbProfileId
  ): Promise<CloudDbSchemaInspectResult> {
    return apiGet<CloudDbSchemaInspectResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/schema`
    )
  },

  async migrate_cloud_db_schema(
    profileId: CloudDbProfileId,
    payload?: CloudDbMigratePayload
  ): Promise<CloudDbMigrateResult> {
    return apiPost<CloudDbMigrateResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/migrate`,
      payload ?? {},
      { timeoutMs: 60000 }
    )
  },

  async audit_cloud_db_consistency(
    profileId: CloudDbProfileId,
    payload?: CloudDbAuditPayload
  ): Promise<CloudDbAuditResult> {
    return apiPost<CloudDbAuditResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/audit`,
      payload ?? {},
      { timeoutMs: 45000 }
    )
  },

  async get_cloud_db_sync_status(): Promise<CloudDbSyncStatusResult> {
    return apiGet<CloudDbSyncStatusResult>('/api/settings/cloud_databases/sync/status')
  },

  async toggle_cloud_db_sync(enabled: boolean): Promise<CloudDbSyncToggleResult> {
    return apiPost<CloudDbSyncToggleResult>('/api/settings/cloud_databases/sync/toggle', {
      enabled,
    })
  },

  async push_cloud_db_outbox(
    profileId: CloudDbProfileId,
    payload?: CloudDbPushPayload
  ): Promise<CloudDbPushResult> {
    return apiPost<CloudDbPushResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/push`,
      payload ?? {},
      { timeoutMs: 180000 }
    )
  },
}
