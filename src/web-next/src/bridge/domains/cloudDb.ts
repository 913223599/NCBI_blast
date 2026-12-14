/**
 * 桥接域模块：设置页云端数据库配置、表结构迁移、同步调度、冲突处置与认证服务
 */
import { apiDelete, apiGet, apiPost } from '../httpClient'

export type CloudDbProfileId = 'viral' | 'bacterial' | 'auth'
export type CloudDbProvider = 'tidb_cloud' | 'mysql'
export type CloudDbSslMode = 'verify_identity' | 'verify_ca' | 'tls_no_verify' | 'disabled'
export type CloudDbTargetMode = 'shadow' | 'production'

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

// ─── Phase 2B: 云->本地拉取游标与影子对比 ──────────────────────────

export interface CloudDbPullCursorItem {
  device_id?: string
  db_target: string
  table_name: string
  last_cursor_ts?: string
  last_cursor_pk?: string
  in_flight_upper_bound_ts?: string
  in_flight_page_ts?: string
  in_flight_page_pk?: string
  in_flight_active?: boolean
  last_pulled_rows?: number
  updated_at?: string
}

export interface CloudDbShadowTableDiff {
  matched: boolean
  shadow_count: number
  prod_count: number
  compare_method?: string
  buckets_scanned?: number
  diff_buckets?: number
  fetched_rows?: number
  only_in_shadow?: string[]
  only_in_prod?: string[]
  mismatched_ids?: string[]
  cloud_only_ids?: string[]
  local_only_ids?: string[]
  version_drift_ids?: string[]
  unpropagated_delete_ids?: string[]
}

export interface CloudDbHashCompareStats {
  hash_matched_tables?: string[]
  diff_tables?: string[]
  buckets_scanned?: number
  diff_buckets?: number
  fetched_rows?: number
  skipped_rows?: number
}

export interface CloudDbShadowComparison {
  success?: boolean
  ok?: boolean
  profile_id?: CloudDbProfileId | string
  compare_mode?: string
  matched: boolean
  tables?: Record<string, CloudDbShadowTableDiff>
}

export interface CloudDbPullPayload {
  target_mode?: CloudDbTargetMode
  page_size?: number
  reset_cursors?: boolean
  compare_with_local?: boolean
  compare_mode?: 'auto' | 'hash_chunked' | 'full_shadow'
}

export interface CloudDbPullTableBreakdownItem {
  pulled?: number
  deleted?: number
  pages?: number
  skipped?: boolean
  compare_method?: string
  cursor_ts?: string
  cursor_pk?: string
}

export interface CloudDbPullResult {
  success: boolean
  ok: boolean
  profile_id: CloudDbProfileId | string
  target_mode?: CloudDbTargetMode | string
  compare_mode?: string
  upper_bound_ts?: string
  pulled_count?: number
  deleted_count?: number
  reconnect_count?: number
  elapsed_sec?: number
  hash_stats?: CloudDbHashCompareStats
  table_breakdown?: Record<string, CloudDbPullTableBreakdownItem>
  shadow_comparison?: CloudDbShadowComparison
  checked_at?: string
  error_code?: string
  error?: string
}

export interface CloudDbPullStatusResult {
  success: boolean
  ok: boolean
  device_id?: string
  cursors: CloudDbPullCursorItem[]
  last_pull_summaries?: Record<string, CloudDbPullResult | null>
  error?: string
}

export interface CloudDbPullProgressEvent {
  profile_id: CloudDbProfileId | string
  target_mode: CloudDbTargetMode | string
  stage: 'scanning' | 'pulling' | 'done' | 'error' | string
  current_table: string
  completed_tables: number
  total_tables: number
  pulled_count: number
  deleted_count: number
  percent: number
  elapsed_sec: number
}

// ─── Phase 2C: 自动同步策略、调度器、哈希对账、冲突处置与合库预检 ───

export interface CloudDbAutoSyncPolicy {
  auto_sync_enabled: boolean
  push_debounce_sec: number
  pull_min_interval_sec: number
  pull_max_interval_sec: number
  target_mode: CloudDbTargetMode
  daily_reconcile_enabled: boolean
}

export interface CloudDbSchedulerStatus {
  success?: boolean
  ok?: boolean
  running: boolean
  paused: boolean
  policy?: CloudDbAutoSyncPolicy
  sync_enabled?: boolean
  read_only_mode?: boolean
  current_pull_interval_sec: number
  last_push_at?: string | null
  last_pull_at?: string | null
  last_reconcile_at?: string | null
  pending_debounce_targets?: string[]
  last_error?: string | null
  error?: string
}

export interface CloudDbSyncPolicyPayload {
  operator_name?: string
  read_only_mode?: boolean
  policy?: Partial<CloudDbAutoSyncPolicy>
}

export interface CloudDbReconcileTableDigest {
  cloud_active_rows?: number
  local_active_rows?: number
  drift_count?: number
  healed_count?: number
  missing_local_ids?: string[]
  stale_version_ids?: string[]
  unpropagated_delete_ids?: string[]
}

export interface CloudDbReconcilePayload {
  target_mode?: CloudDbTargetMode
  auto_heal?: boolean
}

export interface CloudDbReconcileResult {
  success: boolean
  ok: boolean
  profile_id: CloudDbProfileId | string
  target_mode?: CloudDbTargetMode | string
  auto_heal?: boolean
  total_cloud_rows?: number
  total_local_rows?: number
  drift_count?: number
  healed_count?: number
  reconnect_count?: number
  table_digests?: Record<string, CloudDbReconcileTableDigest>
  checked_at?: string
  error_code?: string
  error?: string
}

export interface CloudDbSyncPolicyResult {
  success: boolean
  ok: boolean
  read_only_mode: boolean
  operator_name: string
  policy: CloudDbAutoSyncPolicy
  last_reconcile_summaries?: Record<string, CloudDbReconcileResult | null>
  scheduler?: CloudDbSchedulerStatus
  error?: string
}

export type CloudDbSchedulerControlAction = 'pause' | 'resume' | 'trigger_now'

export interface CloudDbSchedulerControlPayload {
  action: CloudDbSchedulerControlAction
  direction?: 'push' | 'pull' | 'both'
  profiles?: string[]
}

export interface CloudDbSchedulerControlResult {
  success: boolean
  ok: boolean
  action?: string
  direction?: string
  profiles?: string[]
  sync_enabled?: boolean
  read_only_mode?: boolean
  push_skipped_reason?: string
  pull_skipped_reason?: string
  total_pushed?: number
  total_pulled?: number
  total_deleted?: number
  current_pull_interval_sec?: number
  last_error?: string | null
  scheduler?: CloudDbSchedulerStatus
  error_code?: string
  error?: string
}

export type CloudDbConflictResolution = 'adopt_cloud' | 'force_local' | 'dismiss'

export interface CloudDbResolveConflictPayload {
  resolution: CloudDbConflictResolution
  resolution_note?: string
  target_mode?: CloudDbTargetMode
}

export interface CloudDbResolveConflictResult {
  success: boolean
  ok: boolean
  conflict_id: string
  db_target?: string
  table_name?: string
  entity_id?: string
  resolution?: CloudDbConflictResolution
  status?: string
  adopted_remote_row?: boolean
  cleaned_local_draft?: boolean
  requeued_outbox_count?: number
  cleared_outbox_count?: number
  error_code?: string
  error?: string
}

export interface CloudDbPreflightConflictItem {
  sample_code: string
  local_id: string
  cloud_id: string
  cloud_sync_version?: number
}

export interface CloudDbPreflightMergeResult {
  success: boolean
  ok: boolean
  profile_id: CloudDbProfileId | string
  samples_table?: string
  local_sample_count?: number
  local_freezer_count?: number
  cloud_active_sample_count?: number
  cloud_deleted_sample_count?: number
  only_local_count?: number
  only_cloud_count?: number
  both_count?: number
  same_code_diff_id_conflicts?: CloudDbPreflightConflictItem[]
  recommended_action?: string
  recommendation_reason?: string
  checked_at?: string
  error_code?: string
  error?: string
}

// ─── Auth 域（默认待机） ──────────────────────────────────────────

export type CloudDbAuthRole = 'admin' | 'member' | 'viewer' | string

export interface CloudDbAuthUser {
  id?: string
  user_id?: string
  username: string
  display_name?: string
  role: CloudDbAuthRole
  is_active: boolean
  last_login_at?: string | null
  created_at?: string
}

export interface CloudDbAuthStatusResult {
  success: boolean
  ok?: boolean
  auth_enabled: boolean
  initialized?: boolean
  admin_initialized?: boolean
  admin_exists?: boolean
  has_admin?: boolean
  profile_configured?: boolean
  cluster_configured?: boolean
  schema_ready?: boolean
  user_count?: number
  probe_error?: string
  error_code?: string
  error?: string
}

export interface CloudDbAuthToggleResult {
  success: boolean
  ok?: boolean
  auth_enabled: boolean
  error_code?: string
  error?: string
}

export interface CloudDbAuthBootstrapAdminPayload {
  username: string
  password: string
  display_name?: string
}

export interface CloudDbAuthLoginPayload {
  username: string
  password: string
}

export interface CloudDbAuthSessionResult {
  success: boolean
  ok?: boolean
  token?: string
  access_token?: string
  expires_at?: string
  user?: CloudDbAuthUser
  error_code?: string
  error?: string
}

export interface CloudDbAuthRegisterPayload {
  username: string
  password: string
  display_name?: string
  invite_code?: string
  remember_days?: number
  sync_operator?: boolean
}

export interface CloudDbAuthRegisterResult extends CloudDbAuthSessionResult {
  verified?: boolean
  pending_approval?: boolean
  operator_synced?: boolean
  message?: string
}

export interface CloudDbAuthInvite {
  id: string
  code_prefix: string
  role: CloudDbAuthRole
  max_uses: number
  used_count: number
  note: string
  created_by: string
  expires_at: string | null
  revoked_at: string | null
  created_at: string
  status: 'active' | 'revoked' | 'expired' | 'exhausted' | string
}

export interface CloudDbAuthCreateInvitePayload {
  role?: CloudDbAuthRole
  max_uses?: number
  expires_days?: number
  note?: string
  created_by?: string
}

export interface CloudDbAuthCreateInviteResult {
  success: boolean
  ok?: boolean
  invite_code?: string
  invite?: CloudDbAuthInvite
  error_code?: string
  error?: string
}

export interface CloudDbAuthInvitesListResult {
  success: boolean
  ok?: boolean
  invites?: CloudDbAuthInvite[]
  error_code?: string
  error?: string
}

export interface CloudDbAuthRevokeInviteResult {
  success: boolean
  ok?: boolean
  invite_id?: string
  revoked?: boolean
  error_code?: string
  error?: string
}

export interface CloudDbAuthAuditLog {
  id: string
  username: string
  user_id: string
  action: string
  device_id: string
  detail: string
  created_at: string
}

export interface CloudDbAuthAuditLogsResult {
  success: boolean
  ok?: boolean
  logs?: CloudDbAuthAuditLog[]
  error_code?: string
  error?: string
}

export interface CloudDbAuthMeResult {
  success: boolean
  ok?: boolean
  authenticated?: boolean
  user?: CloudDbAuthUser
  error_code?: string
  error?: string
}

export interface CloudDbAuthChangePasswordPayload {
  username: string
  old_password: string
  new_password: string
  token?: string
}

export interface CloudDbAuthUsersListResult {
  success: boolean
  ok?: boolean
  users: CloudDbAuthUser[]
  error_code?: string
  error?: string
}

export interface CloudDbAuthCreateUserPayload {
  username: string
  password: string
  display_name?: string
  role: CloudDbAuthRole
}

export interface CloudDbAuthUserMutationResult {
  success: boolean
  ok?: boolean
  user?: CloudDbAuthUser
  error_code?: string
  error?: string
}

function buildBearerHeaders(token?: string): Record<string, string> | undefined {
  const cleaned = token?.trim()
  return cleaned ? { Authorization: `Bearer ${cleaned}` } : undefined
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

  // ─── Phase 2B ────────────────────────────────────────────────

  async get_cloud_db_pull_status(): Promise<CloudDbPullStatusResult> {
    return apiGet<CloudDbPullStatusResult>('/api/settings/cloud_databases/pull/status')
  },

  async pull_cloud_db_to_local(
    profileId: CloudDbProfileId,
    payload?: CloudDbPullPayload
  ): Promise<CloudDbPullResult> {
    return apiPost<CloudDbPullResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/pull`,
      payload ?? {},
      { timeoutMs: 180000 }
    )
  },

  // ─── Phase 2C ────────────────────────────────────────────────

  async get_cloud_db_sync_policy(): Promise<CloudDbSyncPolicyResult> {
    return apiGet<CloudDbSyncPolicyResult>('/api/settings/cloud_databases/sync/policy')
  },

  async update_cloud_db_sync_policy(
    payload: CloudDbSyncPolicyPayload
  ): Promise<CloudDbSyncPolicyResult> {
    return apiPost<CloudDbSyncPolicyResult>(
      '/api/settings/cloud_databases/sync/policy',
      payload
    )
  },

  async get_cloud_db_scheduler_status(): Promise<CloudDbSchedulerStatus> {
    return apiGet<CloudDbSchedulerStatus>(
      '/api/settings/cloud_databases/sync/scheduler/status'
    )
  },

  async control_cloud_db_scheduler(
    payload: CloudDbSchedulerControlPayload
  ): Promise<CloudDbSchedulerControlResult> {
    return apiPost<CloudDbSchedulerControlResult>(
      '/api/settings/cloud_databases/sync/scheduler/control',
      payload
    )
  },

  async reconcile_cloud_db_hashes(
    profileId: CloudDbProfileId,
    payload?: CloudDbReconcilePayload
  ): Promise<CloudDbReconcileResult> {
    return apiPost<CloudDbReconcileResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/reconcile`,
      payload ?? {},
      { timeoutMs: 180000 }
    )
  },

  async resolve_cloud_db_conflict(
    conflictId: string,
    payload: CloudDbResolveConflictPayload
  ): Promise<CloudDbResolveConflictResult> {
    return apiPost<CloudDbResolveConflictResult>(
      `/api/settings/cloud_databases/conflicts/${encodeURIComponent(conflictId)}/resolve`,
      payload
    )
  },

  async preflight_cloud_db_merge(
    profileId: CloudDbProfileId
  ): Promise<CloudDbPreflightMergeResult> {
    return apiGet<CloudDbPreflightMergeResult>(
      `/api/settings/cloud_databases/${encodeURIComponent(profileId)}/preflight_merge`,
      { timeoutMs: 120000 }
    )
  },

  // ─── Auth 域（默认待机） ─────────────────────────────────────

  async get_auth_status(): Promise<CloudDbAuthStatusResult> {
    return apiGet<CloudDbAuthStatusResult>('/api/auth/status')
  },

  async toggle_auth_enabled(enabled: boolean): Promise<CloudDbAuthToggleResult> {
    return apiPost<CloudDbAuthToggleResult>('/api/auth/toggle', { enabled })
  },

  async bootstrap_auth_admin(
    payload: CloudDbAuthBootstrapAdminPayload
  ): Promise<CloudDbAuthSessionResult> {
    return apiPost<CloudDbAuthSessionResult>('/api/auth/bootstrap_admin', payload)
  },

  async auth_login(payload: CloudDbAuthLoginPayload): Promise<CloudDbAuthSessionResult> {
    return apiPost<CloudDbAuthSessionResult>('/api/auth/login', payload)
  },

  async auth_logout(token?: string): Promise<{ success: boolean; ok?: boolean; error?: string }> {
    return apiPost<{ success: boolean; ok?: boolean; error?: string }>(
      '/api/auth/logout',
      token ? { token } : {},
      { headers: buildBearerHeaders(token) }
    )
  },

  async get_auth_me(token: string): Promise<CloudDbAuthMeResult> {
    return apiGet<CloudDbAuthMeResult>(
      `/api/auth/me?token=${encodeURIComponent(token)}`,
      { headers: buildBearerHeaders(token) }
    )
  },

  async change_auth_password(
    payload: CloudDbAuthChangePasswordPayload,
    token?: string
  ): Promise<{ success: boolean; ok?: boolean; error?: string }> {
    const authToken = token || payload.token
    return apiPost<{ success: boolean; ok?: boolean; error?: string }>(
      '/api/auth/change_password',
      payload,
      { headers: buildBearerHeaders(authToken) }
    )
  },

  async list_auth_users(token?: string): Promise<CloudDbAuthUsersListResult> {
    return apiGet<CloudDbAuthUsersListResult>('/api/auth/users', {
      headers: buildBearerHeaders(token),
    })
  },

  async create_auth_user(
    payload: CloudDbAuthCreateUserPayload,
    token?: string
  ): Promise<CloudDbAuthUserMutationResult> {
    return apiPost<CloudDbAuthUserMutationResult>('/api/auth/users', payload, {
      headers: buildBearerHeaders(token),
    })
  },

  async set_auth_user_active(
    userId: string,
    isActive: boolean,
    token?: string
  ): Promise<CloudDbAuthUserMutationResult> {
    return apiPost<CloudDbAuthUserMutationResult>(
      `/api/auth/users/${encodeURIComponent(userId)}/active`,
      { is_active: isActive },
      { headers: buildBearerHeaders(token) }
    )
  },

  async auth_register(
    payload: CloudDbAuthRegisterPayload
  ): Promise<CloudDbAuthRegisterResult> {
    return apiPost<CloudDbAuthRegisterResult>('/api/auth/register', payload)
  },

  async list_auth_invites(token?: string): Promise<CloudDbAuthInvitesListResult> {
    return apiGet<CloudDbAuthInvitesListResult>('/api/auth/invites', {
      headers: buildBearerHeaders(token),
    })
  },

  async create_auth_invite(
    payload: CloudDbAuthCreateInvitePayload,
    token?: string
  ): Promise<CloudDbAuthCreateInviteResult> {
    return apiPost<CloudDbAuthCreateInviteResult>('/api/auth/invites', payload, {
      headers: buildBearerHeaders(token),
    })
  },

  async revoke_auth_invite(
    inviteId: string,
    token?: string
  ): Promise<CloudDbAuthRevokeInviteResult> {
    return apiPost<CloudDbAuthRevokeInviteResult>(
      `/api/auth/invites/${encodeURIComponent(inviteId)}/revoke`,
      {},
      { headers: buildBearerHeaders(token) }
    )
  },

  async list_auth_audit_logs(
    limit = 50,
    token?: string
  ): Promise<CloudDbAuthAuditLogsResult> {
    return apiGet<CloudDbAuthAuditLogsResult>(
      `/api/auth/audit_logs?limit=${encodeURIComponent(String(limit))}`,
      { headers: buildBearerHeaders(token) }
    )
  },
}
