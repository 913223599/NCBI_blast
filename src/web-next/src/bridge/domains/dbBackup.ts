/**
 * 桥接域模块：本地数据库导出备份、校验预览与恢复
 */
import { API_BASE, apiGet, apiPost, formatHttpErrorDetail, getClientId } from '../httpClient'

export type DbBackupGroup = 'business' | 'analysis' | 'reference'
export type DbBackupKind = 'sqlite' | 'reference'
export type DbBackupPackageMode = 'directory' | 'zip'

export interface DbBackupCatalogItem {
  db_id: string
  name: string
  description: string
  kind: DbBackupKind
  group: DbBackupGroup
  path: string
  rel_display: string
  exists: boolean
  size_bytes: number
  file_count: number
  last_modified: string
  has_companion_assets: boolean
  has_abs_paths: boolean
  local_folder?: string
  locked: boolean
  lock_reason: string
}

export interface DbBackupJobSnapshot {
  job_id: string
  kind: 'export' | 'restore'
  status: 'running' | 'success' | 'error' | 'cancelled'
  progress: number
  message: string
  current_db?: string
  db_ids?: string[]
  processed_bytes?: number
  total_bytes?: number
  output_path?: string
  package_mode?: DbBackupPackageMode | ''
  pre_restore_path?: string
  broadcast_modules?: string[]
  error?: string
  started_at?: string
  finished_at?: string
}

export interface DbBackupCatalogResponse {
  success: boolean
  default_backup_dir: string
  default_disk_free_bytes: number
  max_zip_export_bytes: number
  active_job: DbBackupJobSnapshot | null
  items: DbBackupCatalogItem[]
}

export interface DbBackupHistoryItem {
  backup_id: string
  name: string
  path: string
  package_mode: DbBackupPackageMode
  created_at: string
  size_bytes: number
  entry_count: number
  db_names: string[]
  is_pre_restore: boolean
  note: string
}

export interface DbBackupListResponse {
  success: boolean
  items: DbBackupHistoryItem[]
}

export interface DbBackupInspectEntry {
  db_id: string
  name: string
  kind: DbBackupKind
  group: DbBackupGroup
  size_bytes: number
  file_count: number
  table_counts: Record<string, number>
  integrity?: string
  valid: boolean
  issues: string[]
  current_exists: boolean
  current_size_bytes: number
  current_locked: boolean
  lock_reason: string
  has_companion_assets: boolean
  supports_path_rewrite: boolean
  is_known_db?: boolean
}

export interface DbBackupInspectResponse {
  success: boolean
  valid: boolean
  source_path: string
  package_mode: DbBackupPackageMode
  backup_id: string
  created_at: string
  app_version: string
  note?: string
  is_pre_restore?: boolean
  source_project_root: string
  source_data_root: string
  path_mismatch: boolean
  entries: DbBackupInspectEntry[]
}

export interface DbBackupStartJobResponse {
  success: boolean
  job_id: string
  job: DbBackupJobSnapshot
}

export interface DbBackupExportPayload {
  db_ids: string[]
  destination_dir?: string
  package_mode: DbBackupPackageMode
  include_companion_assets: boolean
  note?: string
}

export interface DbBackupRestorePayload {
  source_path: string
  db_ids: string[]
  include_companion_assets: boolean
  rewrite_abs_paths: boolean
}

export interface DbBackupActionResponse {
  success: boolean
  message?: string
  error?: string
  deleted_path?: string
}

export const dbBackupDomain = {
  async get_db_backup_catalog(refresh = false): Promise<DbBackupCatalogResponse> {
    const qs = refresh ? '?refresh=true' : ''
    return apiGet<DbBackupCatalogResponse>(`/api/db-backup/catalog${qs}`)
  },

  async list_local_db_backups(): Promise<DbBackupListResponse> {
    return apiGet<DbBackupListResponse>('/api/db-backup/backups')
  },

  async start_db_export(payload: DbBackupExportPayload): Promise<DbBackupStartJobResponse> {
    return apiPost<DbBackupStartJobResponse>('/api/db-backup/export', payload)
  },

  async inspect_db_backup(sourcePath: string): Promise<DbBackupInspectResponse> {
    return apiPost<DbBackupInspectResponse>('/api/db-backup/inspect', {
      source_path: sourcePath,
    })
  },

  async upload_db_backup_archive(file: File): Promise<DbBackupInspectResponse> {
    const formData = new FormData()
    formData.append('file', file)
    const response = await fetch(`${API_BASE}/api/db-backup/upload-archive`, {
      method: 'POST',
      headers: { 'X-Client-ID': getClientId() },
      body: formData,
    })
    if (!response.ok) {
      let detail = `上传失败 (HTTP ${response.status})`
      try {
        const body = (await response.json()) as Record<string, unknown>
        const parsed = formatHttpErrorDetail(body.detail ?? body.error ?? body.message)
        if (parsed) detail = parsed
      } catch {
        // 忽略非 JSON 错误体
      }
      throw new Error(detail)
    }
    return (await response.json()) as DbBackupInspectResponse
  },

  async start_db_restore(payload: DbBackupRestorePayload): Promise<DbBackupStartJobResponse> {
    return apiPost<DbBackupStartJobResponse>('/api/db-backup/restore', payload)
  },

  async get_db_backup_job(jobId: string): Promise<{ success: boolean; job: DbBackupJobSnapshot }> {
    return apiGet<{ success: boolean; job: DbBackupJobSnapshot }>(
      `/api/db-backup/jobs/${encodeURIComponent(jobId)}`
    )
  },

  async cancel_db_backup_job(jobId: string): Promise<DbBackupActionResponse> {
    return apiPost<DbBackupActionResponse>(
      `/api/db-backup/jobs/${encodeURIComponent(jobId)}/cancel`,
      {}
    )
  },

  get_db_backup_download_url(jobId: string): string {
    return `${API_BASE}/api/db-backup/jobs/${encodeURIComponent(jobId)}/download`
  },

  async open_db_backup_dir(targetPath: string): Promise<DbBackupActionResponse> {
    return apiPost<DbBackupActionResponse>('/api/db-backup/open-dir', {
      target_path: targetPath,
    })
  },

  async delete_local_db_backup(backupPath: string): Promise<DbBackupActionResponse> {
    return apiPost<DbBackupActionResponse>('/api/db-backup/backups/delete', {
      backup_path: backupPath,
    })
  },

  async select_backup_directory(title = '选择备份文件夹'): Promise<string | null> {
    const electron = window.electronAPI
    if (!electron?.openFileDialog) return null
    const paths = await electron.openFileDialog({
      title,
      properties: ['openDirectory', 'createDirectory'],
    })
    return paths && paths.length > 0 ? (paths[0] ?? null) : null
  },

  async select_backup_archive(title = '选择备份压缩包'): Promise<string | null> {
    const electron = window.electronAPI
    if (!electron?.openFileDialog) return null
    const paths = await electron.openFileDialog({
      title,
      filters: [{ name: 'Bio-Station 备份包', extensions: ['zip'] }],
      properties: ['openFile'],
    })
    return paths && paths.length > 0 ? (paths[0] ?? null) : null
  },
}
