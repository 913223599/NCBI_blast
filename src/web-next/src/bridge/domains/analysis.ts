/**
 * 桥接域模块：组装后分析（比对对比、功能注释、前噬菌体发现、噬菌体结构预测、泛基因组、Sanger 峰图）
 */
import { API_BASE, apiDelete, apiGet, apiPost } from '../httpClient'
import { createLogger } from '../../utils/logger'
import type {
  PhageCapabilities,
  PhageContigOverlayData,
  PhageDirectoryScanResponse,
  PhageScanResultPayload,
  PhageTaskRecord,
} from '../../views/Analysis/modules/phage_discovery/types'
import type {
  PhageStructureResult,
  StructureCapabilities,
  StructureInspectResponse,
  StructureLinkedSources,
  StructureQueueSnapshot,
  StructureSourceMode,
} from '../../views/Analysis/modules/phage_structure/types'
import type {
  PanGenomicsAnalysisResult,
  PanGenomicsHistoryItem,
} from '../../views/Analysis/modules/pan_genomics/types'
import type {
  SyntenyHistoryItem,
  SyntenyQueueSnapshot,
  SyntenyResult,
  SyntenyRunPayload,
  SyntenySourcesResponse,
} from '../../views/Analysis/modules/synteny/types'
import type { BatchAnalysisResponse } from '../../views/Analysis/modules/sanger_trace/types'

const log = createLogger('Bridge:Analysis')

export type AnalysisRequestPayload = object

export interface UploadedBatchFileItem {
  path?: string
  filename?: string
  name?: string
  size?: number
  [key: string]: unknown
}

export const analysisDomain = {
  async inspect_annotation_fasta(payload: { fasta_path?: string; fasta_content?: string }) {
    return await apiPost('/api/analysis/annotation/inspect', payload)
  },

  async run_annotation_task(payload: AnalysisRequestPayload) {
    return await apiPost('/api/analysis/annotation/run', payload)
  },

  async get_annotation_history(limit: number = 50) {
    return await apiGet(`/api/analysis/annotation/history?limit=${limit}`)
  },

  async get_annotation_result(taskId: string) {
    return await apiGet(`/api/analysis/annotation/${taskId}/result`)
  },

  async get_annotation_queue_status() {
    return await apiGet('/api/analysis/annotation/queue/status')
  },

  async pause_annotation_queue() {
    return await apiPost('/api/analysis/annotation/queue/pause')
  },

  async resume_annotation_queue() {
    return await apiPost('/api/analysis/annotation/queue/resume')
  },

  async reorder_annotation_queue(taskIds: string[]) {
    return await apiPost('/api/analysis/annotation/queue/reorder', { task_ids: taskIds })
  },

  async delete_annotation_task(taskId: string) {
    return await apiDelete(`/api/analysis/annotation/${taskId}`)
  },

  async cancel_annotation_task(taskId: string) {
    return await apiPost(`/api/analysis/annotation/${taskId}/cancel`, {})
  },

  async request_directory_select(title: string = '选择目录'): Promise<string | null> {
    const electron = window.electronAPI
    if (!electron?.openFileDialog) return null
    const paths = await electron.openFileDialog({
      title,
      properties: ['openDirectory'],
    })
    return paths && paths.length > 0 ? (paths[0] ?? null) : null
  },

  async get_phage_discovery_models(): Promise<PhageCapabilities> {
    return await apiGet<PhageCapabilities>('/api/analysis/phage_discovery/models')
  },

  async save_phage_discovery_config(payload: {
    models_root?: string
    default_model_dir?: string
    blast_db?: string
  }) {
    return await apiPost<{ capabilities?: PhageCapabilities }>(
      '/api/analysis/phage_discovery/config',
      payload
    )
  },

  async inspect_phage_discovery_fasta(payload: {
    fasta_path?: string
    fasta_content?: string
  }) {
    return await apiPost('/api/analysis/phage_discovery/inspect', payload)
  },

  async scan_phage_discovery_directory(payload: {
    directory_path: string
    recursive?: boolean
    max_files?: number
  }): Promise<PhageDirectoryScanResponse> {
    return await apiPost<PhageDirectoryScanResponse>(
      '/api/analysis/phage_discovery/scan-directory',
      payload
    )
  },

  async run_phage_discovery_task(payload: AnalysisRequestPayload) {
    return await apiPost<{
      task_id?: string
      queue_position?: number
      is_busy?: boolean
      model?: { model_id?: string; version?: string }
      device?: string
    }>('/api/analysis/phage_discovery/run', payload)
  },

  async run_phage_discovery_batch(payload: AnalysisRequestPayload) {
    return await apiPost<{
      submitted_count: number
      failed_count: number
      tasks: Array<{
        task_id: string
        task_name: string
        fasta_path: string
        queue_position?: number
        is_busy?: boolean
        model?: { model_id?: string; version?: string }
        device?: string
      }>
      errors: Array<{ fasta_path: string; error: string }>
      message?: string
    }>('/api/analysis/phage_discovery/run-batch', payload)
  },

  async get_phage_discovery_queue_status() {
    return await apiGet('/api/analysis/phage_discovery/queue/status')
  },

  async pause_phage_discovery_queue() {
    return await apiPost('/api/analysis/phage_discovery/queue/pause')
  },

  async resume_phage_discovery_queue() {
    return await apiPost('/api/analysis/phage_discovery/queue/resume')
  },

  async get_phage_discovery_history(limit: number = 100) {
    return await apiGet(`/api/analysis/phage_discovery/history?limit=${limit}`)
  },

  async get_phage_discovery_result(taskId: string) {
    return await apiGet<{
      task?: PhageTaskRecord
      result?: PhageScanResultPayload | null
    }>(`/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/result`)
  },

  async get_phage_discovery_region_gbk(taskId: string, regionIndex: number) {
    return await apiGet<{
      gbk_text?: string
      region?: {
        region_id?: string
        contig_id?: string
        start_1based?: number
        end_1based?: number
      }
    }>(`/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/region/${regionIndex}/gbk`)
  },

  async get_phage_discovery_overlay(taskId: string, contigId?: string) {
    const query = contigId ? `?contig_id=${encodeURIComponent(contigId)}` : ''
    return await apiGet<PhageContigOverlayData>(
      `/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/overlay${query}`
    )
  },

  async get_phage_discovery_overlay_gbk(taskId: string, contigId?: string) {
    const query = contigId ? `?contig_id=${encodeURIComponent(contigId)}` : ''
    return await apiGet(
      `/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/overlay-gbk${query}`
    )
  },

  async get_phage_discovery_fasta_text(taskId: string, regionIndex?: number) {
    const query = regionIndex !== undefined ? `?region_index=${regionIndex}` : ''
    return await apiGet(
      `/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/fasta-text${query}`
    )
  },

  async cancel_phage_discovery_task(taskId: string) {
    return await apiPost(`/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/cancel`)
  },

  async delete_phage_discovery_task(taskId: string) {
    return await apiDelete(`/api/analysis/phage_discovery/${encodeURIComponent(taskId)}`)
  },

  async open_phage_discovery_folder(taskId: string) {
    return await apiPost(`/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/open-folder`)
  },

  get_phage_discovery_download_url(taskId: string, fileType: 'fasta' | 'tsv' | 'gff3' | 'gbk'): string {
    return `${API_BASE}/api/analysis/phage_discovery/${encodeURIComponent(taskId)}/download/${fileType}`
  },

  async get_phage_structure_capabilities(): Promise<StructureCapabilities> {
    return await apiGet<StructureCapabilities>('/api/analysis/phage_structure/capabilities')
  },

  async get_phage_structure_sources(): Promise<StructureLinkedSources> {
    return await apiGet<StructureLinkedSources>('/api/analysis/phage_structure/sources')
  },

  async inspect_phage_structure_input(payload: {
    source_mode: 'file' | 'paste' | 'annotation' | 'phage_discovery'
    fasta_path?: string
    fasta_content?: string
    source_task_id?: string
    region_index?: number
  }): Promise<StructureInspectResponse> {
    return await apiPost<StructureInspectResponse>('/api/analysis/phage_structure/inspect', payload)
  },

  async run_phage_structure_task(payload: AnalysisRequestPayload) {
    return await apiPost<{
      task_id: string
      task_name?: string
      is_busy?: boolean
      queue_position?: number
    }>('/api/analysis/phage_structure/run', payload)
  },

  async run_phage_structure_batch(payload: AnalysisRequestPayload) {
    return await apiPost<{
      success?: boolean
      error?: string
      detail?: string
      batch_count?: number
      queue?: StructureQueueSnapshot
      tasks?: Array<{
        task_id: string
        task_name: string
        source_mode?: StructureSourceMode
        is_busy?: boolean
        queue_position?: number
      }>
    }>('/api/analysis/phage_structure/batch', payload)
  },

  async upload_files_batch(files: File[]): Promise<UploadedBatchFileItem[]> {
    try {
      const formData = new FormData()
      for (const file of files) {
        formData.append('files', file)
      }
      const response = await fetch(`${API_BASE}/api/common/upload_batch`, {
        method: 'POST',
        body: formData,
      })
      const data: unknown = await response.json()
      return Array.isArray(data) ? (data as UploadedBatchFileItem[]) : []
    } catch (err) {
      log.error('批量上传失败:', err)
      return []
    }
  },

  async get_phage_structure_queue_status() {
    return await apiGet('/api/analysis/phage_structure/queue/status')
  },

  async pause_phage_structure_queue() {
    return await apiPost('/api/analysis/phage_structure/queue/pause')
  },

  async resume_phage_structure_queue() {
    return await apiPost('/api/analysis/phage_structure/queue/resume')
  },

  async get_phage_structure_history(limit: number = 100) {
    return await apiGet(`/api/analysis/phage_structure/history?limit=${limit}`)
  },

  async get_phage_structure_result(taskId: string) {
    return await apiGet<PhageStructureResult>(
      `/api/analysis/phage_structure/${encodeURIComponent(taskId)}/result`
    )
  },

  async get_phage_structure_gbk(taskId: string) {
    return await apiGet<{ gbkText: string; taskName: string }>(
      `/api/analysis/phage_structure/${encodeURIComponent(taskId)}/gbk`
    )
  },

  async cancel_phage_structure_task(taskId: string) {
    return await apiPost(`/api/analysis/phage_structure/${encodeURIComponent(taskId)}/cancel`)
  },

  async delete_phage_structure_task(taskId: string) {
    return await apiDelete(`/api/analysis/phage_structure/${encodeURIComponent(taskId)}`)
  },

  async open_phage_structure_folder(taskId: string) {
    return await apiPost(`/api/analysis/phage_structure/${encodeURIComponent(taskId)}/open-folder`)
  },

  get_phage_structure_download_url(
    taskId: string,
    fileType: 'json' | 'summary_tsv' | 'features_tsv' | 'tmp_tsv' | 'gbk'
  ): string {
    return `${API_BASE}/api/analysis/phage_structure/${encodeURIComponent(taskId)}/download/${fileType}`
  },

  async get_pan_genomics_samples() {
    return await apiGet('/api/analysis/pan_genomics/samples')
  },

  async run_pan_genomics(params: AnalysisRequestPayload) {
    return await apiPost<{
      success?: boolean
      data?: PanGenomicsAnalysisResult
      message?: string
    }>('/api/analysis/pan_genomics/run', params)
  },

  async get_pan_genomics_history(limit: number = 200) {
    return await apiGet<{
      success?: boolean
      data?: PanGenomicsHistoryItem[]
      error?: string
    }>(`/api/analysis/pan_genomics/history?limit=${limit}`)
  },

  async get_pan_genomics_status(taskId: string) {
    return await apiGet<{
      success?: boolean
      data?: PanGenomicsHistoryItem
      error?: string
    }>(`/api/analysis/pan_genomics/${encodeURIComponent(taskId)}/status`)
  },

  async get_pan_genomics_result(taskId: string) {
    return await apiGet<{
      success?: boolean
      data?: PanGenomicsAnalysisResult
      error?: string
      message?: string
    }>(`/api/analysis/pan_genomics/${encodeURIComponent(taskId)}/result`)
  },

  async cancel_pan_genomics_task(taskId: string) {
    return await apiPost<{
      success?: boolean
      status?: string
      message?: string
      error?: string
    }>(`/api/analysis/pan_genomics/${encodeURIComponent(taskId)}/cancel`, {})
  },

  async delete_pan_genomics_task(taskId: string) {
    return await apiDelete<{
      success?: boolean
      task_id?: string
      error?: string
    }>(`/api/analysis/pan_genomics/${encodeURIComponent(taskId)}`)
  },

  async rename_pan_genomics_task(taskId: string, taskName: string) {
    return await apiPost<{
      success?: boolean
      data?: PanGenomicsHistoryItem
      error?: string
    }>(`/api/analysis/pan_genomics/${encodeURIComponent(taskId)}/rename`, {
      task_name: taskName,
    })
  },

  async pause_pan_genomics_queue() {
    return await apiPost('/api/analysis/pan_genomics/queue/pause')
  },

  async resume_pan_genomics_queue() {
    return await apiPost('/api/analysis/pan_genomics/queue/resume')
  },

  async get_synteny_sources() {
    return await apiGet<{
      success?: boolean
      data?: SyntenySourcesResponse
      error?: string
    }>('/api/analysis/synteny/sources')
  },

  async get_synteny_history(limit: number = 200) {
    return await apiGet<{
      success?: boolean
      data?: SyntenyHistoryItem[]
      error?: string
    }>(`/api/analysis/synteny/history?limit=${limit}`)
  },

  async get_synteny_queue_status() {
    return await apiGet<{
      success?: boolean
      data?: SyntenyQueueSnapshot
      error?: string
    }>('/api/analysis/synteny/queue/status')
  },

  async pause_synteny_queue() {
    return await apiPost<{ success?: boolean; data?: SyntenyQueueSnapshot }>(
      '/api/analysis/synteny/queue/pause'
    )
  },

  async resume_synteny_queue() {
    return await apiPost<{ success?: boolean; data?: SyntenyQueueSnapshot }>(
      '/api/analysis/synteny/queue/resume'
    )
  },

  async submit_synteny_task(payload: SyntenyRunPayload) {
    return await apiPost<{
      success?: boolean
      task_id?: string
      task_name?: string
      status?: string
      queue_position?: number
      is_busy?: boolean
      is_paused?: boolean
      message?: string
      error?: string
    }>('/api/analysis/synteny/submit', payload)
  },

  async get_synteny_status(taskId: string) {
    return await apiGet<{
      success?: boolean
      data?: SyntenyHistoryItem
      error?: string
    }>(`/api/analysis/synteny/${encodeURIComponent(taskId)}/status`)
  },

  async get_synteny_result(taskId: string) {
    return await apiGet<{
      success?: boolean
      data?: SyntenyResult
      error?: string
    }>(`/api/analysis/synteny/${encodeURIComponent(taskId)}/result`)
  },

  async cancel_synteny_task(taskId: string) {
    return await apiPost<{
      success?: boolean
      status?: string
      message?: string
      error?: string
    }>(`/api/analysis/synteny/${encodeURIComponent(taskId)}/cancel`, {})
  },

  async rename_synteny_task(taskId: string, taskName: string) {
    return await apiPost<{
      success?: boolean
      data?: SyntenyHistoryItem
      error?: string
    }>(`/api/analysis/synteny/${encodeURIComponent(taskId)}/rename`, {
      task_name: taskName,
    })
  },

  async delete_synteny_task(taskId: string) {
    return await apiDelete<{
      success?: boolean
      task_id?: string
      error?: string
    }>(`/api/analysis/synteny/${encodeURIComponent(taskId)}`)
  },

  async extract_synteny_region(
    taskId: string,
    payload: {
      genome_id: string
      contig_id?: string
      start: number
      end: number
      use_reordered?: boolean
    }
  ) {
    return await apiPost<{
      success?: boolean
      data?: { fasta: string }
      error?: string
    }>(`/api/analysis/synteny/${encodeURIComponent(taskId)}/extract-region`, payload)
  },

  async analyze_sanger_traces(filePaths: string[], trimThreshold: number = 20) {
    return await apiPost<BatchAnalysisResponse>('/api/sanger/trace/analyze_path', {
      file_paths: filePaths,
      trim_threshold: trimThreshold,
    })
  },

  async export_sanger_fasta(samples: readonly AnalysisRequestPayload[], mode: string = 'alleles') {
    return await apiPost<{
      success?: boolean
      fasta_text?: string
      count?: number
      error?: string
    }>('/api/sanger/trace/export_fasta', {
      samples,
      mode,
    })
  },

  async create_blast_from_traces(payload: {
    task_name: string
    sequences: { id: string; sequence: string }[]
    program?: string
    database?: string
    evalue?: number
    max_hits?: number
    threads?: number
    filter_low_complexity?: boolean
    matrix?: string
    gap_open?: number
    gap_extend?: number
  }) {
    return await apiPost<{
      status?: string
      task_id?: string
      sequence_count?: number
      error?: string
    }>('/api/sanger/trace/send_to_blast', payload)
  },
}
