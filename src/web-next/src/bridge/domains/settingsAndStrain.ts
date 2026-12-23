/**
 * 桥接域模块：系统配置、菌毒种库、帮助与分类学、文件上传与基因组拼接
 */
import { API_BASE, apiDelete, apiGet, apiPost, getClientId } from '../httpClient'
import { createLogger } from '../../utils/logger'
import type { LinkableGenomicTask } from './biobankMatching'
import type {
  HostAssayMatrixData,
  HostAssayRecord,
  SampleAnalysisLink,
  SampleBatchRecord,
  StrainRecord,
  StrainRecordDetail,
} from '../../stores/strain/types'

const log = createLogger('Bridge:SettingsStrain')

export interface UploadFileResponse {
  success?: boolean
  path?: string
  paths?: string[]
  file_path?: string
  error?: string
  [key: string]: unknown
}

export interface LanShareInfoResponse {
  enabled?: boolean
  [key: string]: unknown
}

export interface FrontendBuildStatus {
  success?: boolean
  build_available?: boolean
  npm_path?: string | null
  web_dir?: string
  dist_dir?: string | null
  index_mtime?: string | null
  asset_hash?: string
  building?: boolean
  last_build?: FrontendBuildResult | null
  [key: string]: unknown
}

export interface FrontendBuildResult {
  success?: boolean
  error?: string
  message?: string
  returncode?: number
  duration_seconds?: number
  log?: string
  asset_hash?: string | null
  index_mtime?: string | null
  dist_dir?: string | null
  [key: string]: unknown
}

export interface LocalStorageInfo {
  success?: boolean
  error?: string
  db_path?: string
  db_exists?: boolean
  db_size_bytes?: number
  panels?: number
  plates?: number
  assays_total?: number
  assays_with_plate?: number
  last_assay_updated_at?: string | null
  [key: string]: unknown
}

export interface DbStatusResponse {
  success?: boolean
  data?: unknown[]
  error?: string
  [key: string]: unknown
}

export interface DbUpdateState {
  db_id?: string
  status?: string
  progress?: number
  message?: string
  updated_at?: number
}

export interface DbUpdateResponse {
  success?: boolean
  already_running?: boolean
  state?: DbUpdateState
  message?: string
  error?: string
  [key: string]: unknown
}

export interface StrainListResponse<T> {
  items?: T[]
  total?: number
  success?: boolean
  error?: string
}

export interface StrainUpsertResponse<T> {
  success?: boolean
  item?: T
  error?: string
  detail?: string
}

export interface StrainDeleteResponse {
  success?: boolean
  id?: string
  error?: string
}

export interface StrainDeleteResult {
  success: boolean
  partial?: boolean
  deletedCount?: number
  deletedIds?: string[]
  remoteClearedCodes?: string[]
  failedRemote?: Array<{ sample_code?: string; sheet_name?: string; reason?: string }>
  message?: string
}

interface RawStrainDeletePayload {
  status?: string
  success?: boolean
  partial?: boolean
  deleted_count?: number
  deletedCount?: number
  deleted_ids?: unknown[]
  deletedIds?: unknown[]
  remote_cleared_codes?: unknown[]
  remoteClearedCodes?: unknown[]
  failed_remote?: Array<{ sample_code?: string; sheet_name?: string; reason?: string }>
  failedRemote?: Array<{ sample_code?: string; sheet_name?: string; reason?: string }>
  message?: string
  detail?: string
  error?: string
}

function extractDeleteErrorMessage(rawError: unknown): string {
  if (typeof rawError !== 'string') return ''
  const trimmed = rawError.trim()
  if (!trimmed) return ''
  const jsonStart = trimmed.indexOf('{')
  if (jsonStart >= 0) {
    try {
      const parsed = JSON.parse(trimmed.slice(jsonStart)) as Record<string, unknown>
      const detail = String(parsed.detail || parsed.message || parsed.error || '').trim()
      if (detail) return detail
    } catch {
      // 非 JSON 错误文本，保持原始错误字符串
    }
  }
  return trimmed
}

function normalizeStrainDeleteResult(raw: unknown, fallbackError?: string): StrainDeleteResult {
  if (!raw || typeof raw !== 'object') {
    return {
      success: false,
      message: fallbackError || '删除或同步清理远端失败',
    }
  }
  const payload = raw as RawStrainDeletePayload
  const isPartial = payload.partial === true || payload.status === 'partial'
  const success =
    typeof payload.success === 'boolean'
      ? payload.success
      : payload.status === 'ok' || payload.status === 'partial'

  const deletedCount =
    typeof payload.deleted_count === 'number'
      ? payload.deleted_count
      : typeof payload.deletedCount === 'number'
        ? payload.deletedCount
        : undefined

  const rawDeletedIds = Array.isArray(payload.deleted_ids)
    ? payload.deleted_ids
    : Array.isArray(payload.deletedIds)
      ? payload.deletedIds
      : undefined
  const deletedIds = rawDeletedIds ? rawDeletedIds.map((item) => String(item)) : undefined

  const rawClearedCodes = Array.isArray(payload.remote_cleared_codes)
    ? payload.remote_cleared_codes
    : Array.isArray(payload.remoteClearedCodes)
      ? payload.remoteClearedCodes
      : undefined
  const remoteClearedCodes = rawClearedCodes ? rawClearedCodes.map((item) => String(item)) : undefined

  const failedRemote = Array.isArray(payload.failed_remote)
    ? payload.failed_remote
    : Array.isArray(payload.failedRemote)
      ? payload.failedRemote
      : undefined

  const rawMsg =
    (typeof payload.message === 'string' && payload.message.trim()) ||
    (typeof payload.detail === 'string' && payload.detail.trim()) ||
    extractDeleteErrorMessage(payload.error) ||
    (fallbackError ? fallbackError.trim() : '')

  const result: StrainDeleteResult = {
    success,
  }
  if (isPartial) result.partial = true
  else if (typeof payload.partial === 'boolean') result.partial = payload.partial
  if (deletedCount !== undefined) result.deletedCount = deletedCount
  if (deletedIds !== undefined) result.deletedIds = deletedIds
  if (remoteClearedCodes !== undefined) result.remoteClearedCodes = remoteClearedCodes
  if (failedRemote !== undefined) result.failedRemote = failedRemote
  if (rawMsg) {
    result.message = rawMsg
  } else if (!success) {
    result.message = '删除或同步清理远端失败'
  }
  return result
}

async function deleteWithTimeout(endpoint: string, timeoutMs: number): Promise<RawStrainDeletePayload> {
  const controller = timeoutMs > 0 && typeof AbortController !== 'undefined' ? new AbortController() : null
  const timer =
    controller !== null
      ? setTimeout(() => {
          controller.abort()
        }, timeoutMs)
      : null

  try {
    const response = await fetch(`${API_BASE}${endpoint}`, {
      method: 'DELETE',
      headers: { 'X-Client-ID': getClientId() },
      signal: controller ? controller.signal : undefined,
    })
    const contentType = response.headers.get('content-type') || ''
    if (contentType.includes('application/json')) {
      const parsed = (await response.json()) as RawStrainDeletePayload
      if (!response.ok) {
        return {
          ...parsed,
          success: false,
          message: parsed.message || parsed.detail || parsed.error || `HTTP ${response.status}`,
        }
      }
      return parsed
    }
    const text = (await response.text().catch(() => '')).trim()
    if (!response.ok) {
      return {
        success: false,
        message: text ? `HTTP ${response.status}: ${text}` : `HTTP ${response.status}`,
      }
    }
    return { success: true, message: text || undefined }
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') {
      const timeoutSec = Math.round(timeoutMs / 1000)
      return {
        success: false,
        message: `请求超时（超过 ${timeoutSec} 秒），远端文档可能正在处理同步清理，请稍后刷新核对。`,
      }
    }
    throw err
  } finally {
    if (timer !== null) {
      clearTimeout(timer)
    }
  }
}

export interface ListHostAssaysParams {
  phage_sample_id?: string
  host_name?: string
}

export interface SaveHostAssayPayload {
  id?: string
  phage_sample_id: string
  host_strain_id?: string | null
  host_name: string
  host_species?: string | null
  assay_type?: string
  lysis_score?: number
  eop?: number | null
  spot_grade?: string | null
  plaque_diameter_mm?: number | null
  halo_diameter_mm?: number | null
  moi?: number | null
  assay_date?: string | null
  operator?: string | null
  notes?: string | null
}

export interface GetHostAssayMatrixParams {
  metric?: 'lysis_score' | 'eop'
  phage_ids?: string[]
}

export interface HostAssayMatrixResponse extends HostAssayMatrixData {
  success?: boolean
  error?: string
}

export interface ListAnalysisLinksParams {
  sample_id?: string
  module?: string
  task_id?: string
}

export interface SaveAnalysisLinkPayload {
  id?: string
  sample_id: string
  module: string
  task_id: string
  task_name?: string | null
  status?: string
  summary_json?: string | null
  summary?: Record<string, unknown> | unknown[] | string | null
  result_path?: string | null
}

export interface SaveSampleBatchPayload {
  id?: string
  sample_id: string
  batch_code: string
  passage_number?: number
  initial_titer?: number | null
  current_titer?: number | null
  titer_unit?: string
  volume_ul?: number | null
  storage_temp?: string | null
  measured_at?: string | null
  expires_at?: string | null
  notes?: string | null
}

export interface ImportStrainTextPayload {
  text: string
  name?: string
  sampleType?: string
  sequenceType?: string
  species?: string
  strain?: string
  host?: string
  source?: string
  accession?: string
  country?: string
  collectionDate?: string
  freezerId?: string
  position?: string
  metadata?: Record<string, unknown>
}

export interface ImportStrainNcbiPayload {
  accession: string
  db?: string
  name?: string
  sampleType?: string
  seqType?: string
  host?: string
  source?: string
  freezerId?: string
  position?: string
  metadata?: Record<string, unknown>
}

export interface ImportStrainApiResponse {
  success?: boolean
  count?: number
  accession?: string
  record?: StrainRecord
  records?: StrainRecord[]
  error?: string
  detail?: string
}

export const settingsAndStrainDomain = {
  async get_ui_translations(callback?: (res: string) => void, lang?: string) {
    const query = lang ? `?lang=${encodeURIComponent(lang)}` : ''
    const result = await apiGet<Record<string, unknown>>(`/api/settings/ui_translations${query}`)
    callback?.(JSON.stringify(result))
  },

  async get_ui_language(callback?: (res: string) => void) {
    const result = await apiGet<{ language?: string }>('/api/settings/ui_language')
    callback?.(result.language || 'zh_CN')
  },

  async save_ui_language(langCode: string) {
    await apiPost('/api/settings/ui_language', { lang_code: langCode })
  },

  async get_api_key(service: string, callback?: (res: string) => void) {
    const result = await apiGet<{ key?: string }>(`/api/settings/api_key/${service}`)
    callback?.(result.key || '')
  },

  async save_api_key(service: string, key: string) {
    await apiPost(`/api/settings/api_key/${service}`, { key })
  },

  async get_lan_share_info() {
    return await apiGet<LanShareInfoResponse>('/api/settings/lan_info')
  },

  async save_lan_share_settings(enabled: boolean) {
    return await apiPost<Record<string, unknown>>('/api/settings/lan_share', { enabled })
  },

  async get_frontend_build_status() {
    return await apiGet<FrontendBuildStatus>('/api/settings/frontend-build')
  },

  async rebuild_frontend() {
    return await apiPost<FrontendBuildResult>('/api/settings/frontend-build', {})
  },

  async get_storage_info() {
    return await apiGet<LocalStorageInfo>('/api/settings/storage-info')
  },

  async save_selected_model(modelKey: string, callback?: (res: boolean) => void) {
    const result = await apiPost<{ success: boolean }>('/api/settings/ai_model', { model_key: modelKey })
    callback?.(result.success)
  },

  async get_selected_model(callback?: (res: string) => void) {
    const result = await apiGet<{ model?: string }>('/api/settings/ai_model')
    callback?.(result.model || '')
  },

  async get_ai_models(callback?: (res: string) => void) {
    const result = await apiGet<unknown>('/api/settings/ai_models')
    callback?.(JSON.stringify(result))
  },

  async add_ai_model(key: string, name: string, callback?: (success: boolean) => void) {
    const result = await apiPost<{ success: boolean }>('/api/settings/ai_models', { key, name })
    callback?.(result.success)
  },

  async delete_ai_model(key: string, callback?: (success: boolean) => void) {
    const result = await apiDelete<{ success: boolean }>(`/api/settings/ai_models/${encodeURIComponent(key)}`)
    callback?.(result.success)
  },

  async db_save_freezer(freezer: unknown, callback?: (res: boolean) => void) {
    const result = await apiPost<{ success: boolean }>('/api/strain/freezer', { data: freezer })
    callback?.(result.success)
  },

  async db_delete_freezer(freezerId: string, callback?: (res: boolean) => void) {
    const result = await apiDelete<{ success: boolean }>(`/api/strain/freezer/${freezerId}`)
    callback?.(result.success)
  },

  async db_save_record(record: unknown, callback?: (res: boolean) => void) {
    const result = await apiPost<{ success: boolean }>('/api/strain/record', { data: record })
    callback?.(result.success)
    return result
  },

  async db_save_records_batch(records: unknown[], callback?: (res: boolean) => void) {
    const result = await apiPost<{ success: boolean }>('/api/strain/records/batch', { data: records })
    callback?.(result.success)
    return result
  },

  async db_delete_record(
    id: string,
    callback?: (ok: boolean, result?: StrainDeleteResult) => void,
  ): Promise<StrainDeleteResult> {
    try {
      const raw = await deleteWithTimeout(`/api/strain/record/${encodeURIComponent(id)}`, 90_000)
      const res = normalizeStrainDeleteResult(raw)
      if (!res.success) {
        log.warn('删除样本记录未成功:', res.message || res)
      }
      callback?.(res.success, res)
      return res
    } catch (err) {
      log.error('删除样本记录异常:', err)
      const res: StrainDeleteResult = {
        success: false,
        message: err instanceof Error ? err.message : String(err),
      }
      callback?.(false, res)
      return res
    }
  },

  async db_delete_records_batch(
    ids: string[],
    callback?: (ok: boolean, result?: StrainDeleteResult) => void,
  ): Promise<StrainDeleteResult> {
    try {
      const raw = await apiPost<RawStrainDeletePayload>(
        '/api/strain/records/delete_batch',
        { ids },
        { timeoutMs: 90_000 },
      )
      const res = normalizeStrainDeleteResult(raw)
      if (!res.success) {
        log.warn('批量删除样本记录未成功:', res.message || res)
      }
      callback?.(res.success, res)
      return res
    } catch (err) {
      log.error('批量删除样本记录异常:', err)
      const res: StrainDeleteResult = {
        success: false,
        message: err instanceof Error ? err.message : String(err),
      }
      callback?.(false, res)
      return res
    }
  },

  async db_load_all<T = Record<string, unknown>>(callback?: (res: T) => void, force = false) {
    const query = force ? '?force=true' : ''
    const result = await apiGet<T>(`/api/strain/load${query}`)
    callback?.(result)
  },

  async db_clear_all(callback?: (res: boolean) => void) {
    const result = await apiPost<{ success: boolean }>('/api/strain/clear')
    callback?.(result.success)
  },

  async taxonomy_audit_batch<T = Record<string, unknown>>(texts: string[], callback?: (res: T) => void) {
    const result = await apiPost<T>('/api/taxonomy/audit', { texts })
    callback?.(result)
  },

  async db_save_sequence(seqJson: string, callback?: (res: boolean) => void) {
    const data: unknown = JSON.parse(seqJson)
    const result = await apiPost<{ success: boolean }>('/api/strain/sequence', data)
    callback?.(result.success)
  },

  async db_load_sequences_by_sample(sampleId: string, callback?: (res: string) => void) {
    const result = await apiGet<unknown>(`/api/strain/sequences/${encodeURIComponent(sampleId)}`)
    callback?.(JSON.stringify(result))
  },

  async db_search_sequences(keyword: string, callback?: (res: string) => void) {
    const result = await apiGet<unknown>(`/api/strain/sequences/search?keyword=${encodeURIComponent(keyword)}`)
    callback?.(JSON.stringify(result))
  },

  async db_delete_sequence(seqId: string, callback?: (res: boolean) => void) {
    const result = await apiDelete<{ success: boolean }>(`/api/strain/sequence/${encodeURIComponent(seqId)}`)
    callback?.(result.success)
  },

  async get_help_structure(lang?: string) {
    const query = lang ? `?lang=${encodeURIComponent(lang)}` : ''
    const result = await apiGet<Record<string, unknown>>(`/api/help/structure${query}`)
    if (window.handleBridgeEvent) {
      window.handleBridgeEvent('help_structure', result)
    }
    return result
  },

  async get_help_content(topicId: string, lang?: string) {
    const query = lang ? `?lang=${encodeURIComponent(lang)}` : ''
    const result = await apiGet<Record<string, unknown>>(
      `/api/help/content/${encodeURIComponent(topicId)}${query}`
    )
    if (window.handleBridgeEvent) {
      window.handleBridgeEvent('help_content', result)
    }
    return result
  },

  async taxonomy_status<T = Record<string, unknown>>(callback?: (res: T) => void) {
    const result = await apiGet<T>('/api/taxonomy/status')
    callback?.(result)
    return result
  },

  async taxonomy_update<T = Record<string, unknown>>(callback?: (res: T) => void) {
    const result = await apiPost<T>('/api/taxonomy/update', {})
    callback?.(result)
    return result
  },

  async taxonomy_cancel<T = DbUpdateResponse>(callback?: (res: T) => void) {
    const result = await apiPost<T>('/api/taxonomy/cancel', {})
    callback?.(result)
    return result
  },

  async taxonomy_check<T = Record<string, unknown>>(callback?: (res: T) => void) {
    const result = await apiGet<T>('/api/taxonomy/check')
    callback?.(result)
    return result
  },

  on_page_ready() {
    log.debug('Page ready')
  },

  log_message(message: string) {
    log.debug(message)
  },

  on_js_error(message: string) {
    log.error(message)
  },

  async get_annotations_by_hashes(hashesJson: string) {
    const hashes: unknown = JSON.parse(hashesJson)
    const result = await apiPost<unknown>('/api/translate/hashes', { hashes })
    return JSON.stringify(result)
  },

  async import_sequences_to_strains(paths: string[], sampleType?: string) {
    return await apiPost<Record<string, unknown>>('/api/strains/import_paths', {
      paths,
      ...(sampleType ? { sampleType } : {}),
    })
  },

  async get_taxonomy_lineage(query: string) {
    return await apiGet<Record<string, unknown>>(`/api/taxonomy/lineage?query=${encodeURIComponent(query)}`)
  },

  async search_strains_by_category(category: string) {
    return await apiGet<Record<string, unknown>>(`/api/strain/search/category?category=${category}`)
  },

  get_path_for_file(file: File): string {
    return window.electronAPI?.getPathForFile(file) || ''
  },

  async upload_file(file: File): Promise<UploadFileResponse> {
    try {
      const formData = new FormData()
      formData.append('file', file)
      const response = await fetch(`${API_BASE}/api/common/upload`, {
        method: 'POST',
        body: formData,
      })
      return (await response.json()) as UploadFileResponse
    } catch (err) {
      log.error('文件上传失败:', err)
      return { success: false, error: String(err) }
    }
  },

  async run_assembly_job<T = Record<string, unknown>>(params: Record<string, unknown>): Promise<T> {
    return await apiPost<T>('/api/assembly/run', {
      ...params,
      client_id: getClientId(),
    })
  },

  async start_assembly_pipeline<T = Record<string, unknown>>(params: Record<string, unknown>): Promise<T> {
    return await this.run_assembly_job<T>(params)
  },

  async get_all_db_status<T = DbStatusResponse>(callback?: (res: T) => void) {
    const result = await apiGet<T>('/api/database/status')
    callback?.(result)
    return result
  },

  async trigger_db_update<T = DbUpdateResponse>(dbId: string, callback?: (res: T) => void) {
    const result = await apiPost<T>(`/api/database/update/${dbId}`)
    callback?.(result)
    return result
  },

  async cancel_db_update<T = DbUpdateResponse>(dbId: string, callback?: (res: T) => void) {
    const result = await apiPost<T>(`/api/database/cancel/${dbId}`)
    callback?.(result)
    return result
  },

  async get_blast_databases() {
    return await apiGet<Record<string, unknown>>('/api/blast/databases')
  },

  async setup_assembly_env() {
    return await apiPost<Record<string, unknown>>('/api/assembly/setup_conda')
  },

  async get_assembly_history<T = Record<string, unknown>>() {
    return await apiGet<T>('/api/assembly/history')
  },

  async fetchAssemblyHistory<T = Record<string, unknown>>() {
    return await apiGet<T>('/api/assembly/history')
  },

  async delete_assembly_task(taskId: string) {
    return await apiDelete<Record<string, unknown>>(`/api/assembly/tasks/${taskId}`)
  },

  async get_assembly_report(taskId: string) {
    return await apiGet<Record<string, unknown>>(`/api/assembly/report/${taskId}`)
  },

  async export_assembly_report(taskId: string) {
    return await apiGet<Record<string, unknown>>(`/api/assembly/report/${taskId}/export`)
  },

  async stop_assembly_task(taskId: string) {
    return await apiPost<Record<string, unknown>>(`/api/assembly/stop/${encodeURIComponent(taskId)}`)
  },

  async get_assembly_queue() {
    return await apiGet<Record<string, unknown>>('/api/assembly/queue')
  },

  async reorder_assembly_queue(taskIds: string[]) {
    return await apiPost<Record<string, unknown>>('/api/assembly/queue/reorder', { task_ids: taskIds })
  },

  async submit_assembly_batch<T = Record<string, unknown>>(params: Record<string, unknown>): Promise<T> {
    return await apiPost<T>('/api/assembly/batch', params)
  },

  async getStrainRecord(id: string): Promise<StrainRecordDetail> {
    return await apiGet<StrainRecordDetail>(`/api/strain/record/${encodeURIComponent(id)}`)
  },

  async listHostAssays(params?: ListHostAssaysParams): Promise<StrainListResponse<HostAssayRecord>> {
    const search = new URLSearchParams()
    if (params?.phage_sample_id) search.set('phage_sample_id', params.phage_sample_id)
    if (params?.host_name) search.set('host_name', params.host_name)
    const query = search.toString()
    return await apiGet<StrainListResponse<HostAssayRecord>>(`/api/strain/assays${query ? `?${query}` : ''}`)
  },

  async saveHostAssay(payload: SaveHostAssayPayload): Promise<StrainUpsertResponse<HostAssayRecord>> {
    return await apiPost<StrainUpsertResponse<HostAssayRecord>>('/api/strain/assays', payload)
  },

  async deleteHostAssay(id: string): Promise<StrainDeleteResponse> {
    return await apiDelete<StrainDeleteResponse>(`/api/strain/assays/${encodeURIComponent(id)}`)
  },

  async getHostAssayMatrix(params?: GetHostAssayMatrixParams): Promise<HostAssayMatrixResponse> {
    const search = new URLSearchParams()
    if (params?.metric) search.set('metric', params.metric)
    if (params?.phage_ids && params.phage_ids.length > 0) {
      for (const pid of params.phage_ids) {
        if (pid.trim()) search.append('phage_ids', pid.trim())
      }
    }
    const query = search.toString()
    return await apiGet<HostAssayMatrixResponse>(`/api/strain/assays/matrix${query ? `?${query}` : ''}`)
  },

  async listLinkableAnalysisTasks(params?: {
    module?: string
    sample_id?: string
    query?: string
    limit?: number
  }): Promise<StrainListResponse<LinkableGenomicTask>> {
    const search = new URLSearchParams()
    if (params?.module) search.set('module', params.module)
    if (params?.sample_id) search.set('sample_id', params.sample_id)
    if (params?.query) search.set('query', params.query)
    if (params?.limit) search.set('limit', String(params.limit))
    const query = search.toString()
    return await apiGet<StrainListResponse<LinkableGenomicTask>>(
      `/api/strain/linkable-tasks${query ? `?${query}` : ''}`
    )
  },

  async listAnalysisLinks(params?: ListAnalysisLinksParams): Promise<StrainListResponse<SampleAnalysisLink>> {
    const search = new URLSearchParams()
    if (params?.sample_id) search.set('sample_id', params.sample_id)
    if (params?.module) search.set('module', params.module)
    if (params?.task_id) search.set('task_id', params.task_id)
    const query = search.toString()
    return await apiGet<StrainListResponse<SampleAnalysisLink>>(`/api/strain/links${query ? `?${query}` : ''}`)
  },

  async saveAnalysisLink(payload: SaveAnalysisLinkPayload): Promise<StrainUpsertResponse<SampleAnalysisLink>> {
    return await apiPost<StrainUpsertResponse<SampleAnalysisLink>>('/api/strain/links', payload)
  },

  async deleteAnalysisLink(id: string): Promise<StrainDeleteResponse> {
    return await apiDelete<StrainDeleteResponse>(`/api/strain/links/${encodeURIComponent(id)}`)
  },

  async listSampleBatches(sampleId: string): Promise<StrainListResponse<SampleBatchRecord>> {
    return await apiGet<StrainListResponse<SampleBatchRecord>>(
      `/api/strain/batches/${encodeURIComponent(sampleId)}`
    )
  },

  async saveSampleBatch(payload: SaveSampleBatchPayload): Promise<StrainUpsertResponse<SampleBatchRecord>> {
    return await apiPost<StrainUpsertResponse<SampleBatchRecord>>('/api/strain/batches', payload)
  },

  async deleteSampleBatch(batchId: string): Promise<StrainDeleteResponse> {
    return await apiDelete<StrainDeleteResponse>(`/api/strain/batches/${encodeURIComponent(batchId)}`)
  },

  async importStrainText(payload: ImportStrainTextPayload): Promise<ImportStrainApiResponse> {
    return await apiPost<ImportStrainApiResponse>('/api/strain/import_text', payload)
  },

  async importStrainNcbi(payload: ImportStrainNcbiPayload): Promise<ImportStrainApiResponse> {
    return await apiPost<ImportStrainApiResponse>('/api/strain/import_ncbi', payload)
  },
}
