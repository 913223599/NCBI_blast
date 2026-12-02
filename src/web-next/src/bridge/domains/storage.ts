/**
 * 桥接域模块：存储空间分析与安全清理维护
 */
import { apiGet, apiPost } from '../httpClient'

export interface StorageGroupSummary {
  id: string
  name: string
  color: string
  sort_order: number
  size_bytes: number
  file_count: number
  item_count: number
}

export interface StorageCategorySummary {
  id: string
  group_id: string
  name: string
  description: string
  rel_roots: string[]
  size_bytes: number
  item_count: number
  file_count: number
  last_modified: number
  cleanable: boolean
  cleanable_safe: boolean
  is_reference_db: boolean
}

export interface StorageOverviewResponse {
  success: boolean
  project_root_name: string
  scanned_at: number
  scan_duration_ms: number
  disk_total_bytes: number
  disk_used_bytes: number
  disk_free_bytes: number
  workspace_used_bytes: number
  reference_db_bytes: number
  runtime_bytes?: number
  total_used_bytes: number
  total_file_count?: number
  cleanable_cache_bytes: number
  cleanable_workspace_bytes?: number
  cleanable_total_bytes: number
  protected_bytes: number
  groups: StorageGroupSummary[]
  categories: StorageCategorySummary[]
}

export interface StorageCategoryMeta {
  id: string
  group_id: string
  group_name: string
  group_color: string
  name: string
  description: string
  rel_roots: string[]
  cleanable: boolean
  cleanable_safe: boolean
}

export interface StorageItemEntry {
  name: string
  rel_path: string
  is_dir: boolean
  size_bytes: number
  file_count: number
  mtime: number
  locked: boolean
  lock_reason: string
}

export interface StorageCategoryItemsResponse {
  success: boolean
  category: StorageCategoryMeta
  total_bytes: number
  total_count: number
  items: StorageItemEntry[]
}

export interface StorageDbSyncSummary {
  db_records_cleaned: number
  links_cleaned: number
  synced_modules: string[]
  warnings: string[]
}

export interface StorageCleanResult {
  success: boolean
  deleted_count: number
  freed_bytes: number
  deleted_items: Array<{ rel_path: string; freed_bytes: number }>
  skipped_items: Array<{ rel_path: string; reason: string }>
  failed_items: Array<{ rel_path: string; reason: string }>
  cleaned_categories?: string[]
  db_sync?: StorageDbSyncSummary
}

export interface StorageCategoryItemsQuery {
  sort_by?: 'size' | 'mtime' | 'name'
  order?: 'asc' | 'desc'
  min_age_days?: number
  min_size_mb?: number
  query?: string
}

export const storageDomain = {
  async get_storage_overview(): Promise<StorageOverviewResponse> {
    return apiGet<StorageOverviewResponse>('/api/settings/storage/overview')
  },

  async get_storage_category_items(
    categoryId: string,
    params: StorageCategoryItemsQuery = {}
  ): Promise<StorageCategoryItemsResponse> {
    const qs = new URLSearchParams()
    if (params.sort_by) qs.set('sort_by', params.sort_by)
    if (params.order) qs.set('order', params.order)
    if (params.min_age_days && params.min_age_days > 0) {
      qs.set('min_age_days', String(params.min_age_days))
    }
    if (params.min_size_mb && params.min_size_mb > 0) {
      qs.set('min_size_mb', String(params.min_size_mb))
    }
    if (params.query && params.query.trim()) {
      qs.set('query', params.query.trim())
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return apiGet<StorageCategoryItemsResponse>(
      `/api/settings/storage/category/${encodeURIComponent(categoryId)}/items${suffix}`
    )
  },

  async delete_storage_items(paths: string[]): Promise<StorageCleanResult> {
    return apiPost<StorageCleanResult>('/api/settings/storage/delete', { paths })
  },

  async clean_storage_cache(): Promise<StorageCleanResult> {
    return apiPost<StorageCleanResult>('/api/settings/storage/clean_cache', {})
  },

  async open_storage_dir(relPath: string): Promise<{ success: boolean; opened_path: string }> {
    return apiPost<{ success: boolean; opened_path: string }>('/api/settings/storage/open_dir', {
      rel_path: relPath,
    })
  },
}
