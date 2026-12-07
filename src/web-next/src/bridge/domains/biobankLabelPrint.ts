/**
 * 桥接域模块：斑马标签打印引擎、模板管理与保藏入库标签数据转换
 */
import { API_BASE, apiDelete, apiGet, apiPost, getClientId } from '../httpClient'

export interface PrinterInfo {
  name: string
  description: string
  is_default: boolean
  is_zebra: boolean
  is_virtual?: boolean
}

export interface LabelRuntimeCapabilities {
  platform: string
  winspool_available: boolean
  pil_available: boolean
  datamatrix_available: boolean
  datamatrix_error?: string | null
  qrcode_available: boolean
  barcode_available: boolean
}

export interface LabelSpecConfig {
  id?: string
  name?: string
  dpi?: number
  dpmm?: number
  columns: number
  single_width_mm: number
  single_height_mm: number
  col_gap_mm: number
  row_gap_mm: number
  offset_x_dots: number
  offset_y_dots: number
  darkness: number
  speed: number
  is_combo?: boolean
  body_width_mm?: number
  cap_diameter_mm?: number
}

export type LabelElementType =
  | 'text'
  | 'barcode'
  | 'qr'
  | 'datamatrix'
  | 'circle'
  | 'line'
  | 'rect'

export interface LabelElement {
  type: LabelElementType | string
  x: number
  y: number
  w?: number
  h?: number
  x2?: number
  y2?: number
  cx?: number
  cy?: number
  r?: number
  size?: number
  mag?: number
  thickness?: number
  width?: number
  corner_radius?: number
  radius?: number
  rounding?: number
  font_family?: string
  font_size?: number
  bold?: boolean
  align?: 'left' | 'center' | 'right' | string
  invert?: boolean
  dashed?: boolean
  filled?: boolean
  rotation?: number
  hidden?: boolean
  locked?: boolean
  barcode_type?: 'code128' | 'code39' | string
  show_text?: boolean
  content?: string
}

export interface LabelTemplateField {
  key: string
  label: string
  default: string
}

export interface LabelTemplate {
  id: string
  name: string
  description?: string
  is_custom: boolean
  media_spec_id?: string
  fields: LabelTemplateField[]
  elements: LabelElement[]
  updated_at?: number
}

export interface LabelPrintRecord {
  name: string
  latin_name?: string
  vial_id: string
  code?: string
  sn?: string
  date?: string
  location?: string
  passage?: string
  tube_order?: string
  tube_index?: number
  tube_total?: number
  tube_slot?: string
  original_code?: string
  source_flag?: string
  title?: string
  user?: string
  sample_code?: string
  box_code?: string
  sample_type?: string
  code_genus?: string
  host?: string
  initial_host?: string
  optimal_host?: string
  titer?: string
  storage_medium?: string
  lifestyle?: string
  phage_original_code?: string
  subtitle?: string
  [key: string]: string | number | undefined
}

export type LabelPrintLayoutMode =
  | 'dual_sequential'
  | 'dual_duplicate'
  | 'left_only'
  | 'right_only'

export type LabelRepeatMode = 'item_first' | 'set_first'

export interface LabelPrintResultDetail {
  success: boolean
  simulated?: boolean
  message: string
  job_id?: number
  bytes_sent?: number
}

export interface LabelPrintResponse {
  status: string
  task_id?: string
  result?: LabelPrintResultDetail
  total_pairs?: number
  total_items?: number
  total_labels?: number
  total_chunks?: number
  preservation_batch_marked?: boolean
  success?: boolean
  error?: string
  detail?: string
}

export interface LabelPreviewResponse {
  status: string
  left_image?: string | null
  right_image?: string | null
  single_width: number
  single_height: number
  col_gap: number
  success?: boolean
  error?: string
}

export interface ImportPreviewResponse {
  status: string
  filename: string
  total_count: number
  columns: string[]
  preview_rows: LabelPrintRecord[]
  success?: boolean
  error?: string
}

export const biobankLabelPrintDomain = {
  async listLabelPrinters(): Promise<{
    status?: string
    printers?: PrinterInfo[]
    capabilities?: LabelRuntimeCapabilities
    default_printer?: string
    default_spec?: LabelSpecConfig
    success?: boolean
    error?: string
  }> {
    return await apiGet('/api/biobank/label-print/printers')
  },

  async calibrateLabelPrinter(printerName: string): Promise<LabelPrintResponse> {
    return await apiPost<LabelPrintResponse>('/api/biobank/label-print/printers/calibrate', {
      printer_name: printerName,
    })
  },

  async printLabelTestPage(
    printerName: string,
    spec?: LabelSpecConfig
  ): Promise<LabelPrintResponse> {
    return await apiPost<LabelPrintResponse>('/api/biobank/label-print/print/test', {
      printer_name: printerName,
      spec,
    })
  },

  async listLabelTemplates(): Promise<{
    status?: string
    data?: LabelTemplate[]
    success?: boolean
    error?: string
  }> {
    return await apiGet('/api/biobank/label-print/templates')
  },

  async saveLabelTemplate(payload: {
    id?: string
    name: string
    description?: string
    media_spec_id?: string
    fields: LabelTemplateField[]
    elements: LabelElement[]
  }): Promise<{
    status?: string
    message?: string
    data?: LabelTemplate
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/label-print/templates', payload)
  },

  async deleteLabelTemplate(templateId: string): Promise<{
    status?: string
    message?: string
    success?: boolean
    error?: string
  }> {
    return await apiDelete(`/api/biobank/label-print/templates/${encodeURIComponent(templateId)}`)
  },

  getLabelSampleFileUrl(templateId: string): string {
    return `${API_BASE}/api/biobank/label-print/templates/${encodeURIComponent(templateId)}/sample-file`
  },

  async parseLabelImportFile(file: File): Promise<ImportPreviewResponse> {
    const formData = new FormData()
    formData.append('file', file)
    try {
      const response = await fetch(`${API_BASE}/api/biobank/label-print/import/parse-preview`, {
        method: 'POST',
        headers: { 'X-Client-ID': getClientId() },
        body: formData,
      })
      if (!response.ok) {
        const errText = await response.text().catch(() => '解析失败')
        return {
          status: 'error',
          filename: file.name,
          total_count: 0,
          columns: [],
          preview_rows: [],
          success: false,
          error: `HTTP ${response.status}: ${errText}`,
        }
      }
      return (await response.json()) as ImportPreviewResponse
    } catch (err) {
      return {
        status: 'error',
        filename: file.name,
        total_count: 0,
        columns: [],
        preview_rows: [],
        success: false,
        error: String(err),
      }
    }
  },

  async renderLabelPreview(payload: {
    template_id: string
    left_data?: LabelPrintRecord | null
    right_data?: LabelPrintRecord | null
    custom_elements?: LabelElement[] | null
    spec?: LabelSpecConfig
  }): Promise<LabelPreviewResponse> {
    return await apiPost<LabelPreviewResponse>('/api/biobank/label-print/preview/render', payload)
  },

  async printLabelDirect(payload: {
    printer_name: string
    template_id: string
    mode: LabelPrintLayoutMode
    items: LabelPrintRecord[]
    elements?: LabelElement[]
    spec?: LabelSpecConfig
    preservation_batch_id?: string | null
  }): Promise<LabelPrintResponse> {
    return await apiPost<LabelPrintResponse>('/api/biobank/label-print/print/direct', payload, {
      timeoutMs: 90_000,
    })
  },

  async printLabelBatchRecords(payload: {
    printer_name: string
    template_id: string
    records: LabelPrintRecord[]
    copies: number
    repeat_mode: LabelRepeatMode
    mode: LabelPrintLayoutMode
    elements?: LabelElement[]
    spec?: LabelSpecConfig
    preservation_batch_id?: string | null
  }): Promise<LabelPrintResponse> {
    return await apiPost<LabelPrintResponse>(
      '/api/biobank/label-print/print/batch-records',
      payload,
      { timeoutMs: 90_000 }
    )
  },

  async printLabelBatchSequence(payload: {
    printer_name: string
    template_id: string
    prefix: string
    start_num: number
    count: number
    step: number
    digits: number
    suffix: string
    extra_fields?: Record<string, string>
    mode: LabelPrintLayoutMode
    elements?: LabelElement[]
    spec?: LabelSpecConfig
  }): Promise<LabelPrintResponse> {
    return await apiPost<LabelPrintResponse>(
      '/api/biobank/label-print/print/batch-sequence',
      payload,
      { timeoutMs: 90_000 }
    )
  },

  async buildLabelRecordsFromPreservationBatch(
    batchId: string,
    expandTubes = true
  ): Promise<{
    batch_id?: string
    print_status?: string
    source_module?: string
    job_count?: number
    label_count?: number
    records?: LabelPrintRecord[]
    success?: boolean
    error?: string
  }> {
    return await apiGet(
      `/api/biobank/label-print/from-preservation-batch/${encodeURIComponent(batchId)}?expand_tubes=${expandTubes ? 'true' : 'false'}`
    )
  },

  async buildLabelRecordsFromStrains(
    recordIds: string[],
    expandTubes = true
  ): Promise<{
    record_count?: number
    label_count?: number
    records?: LabelPrintRecord[]
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/label-print/from-strains', {
      record_ids: recordIds,
      expand_tubes: expandTubes,
    })
  },

  async resolveLabelLatinNames(names: string[]): Promise<{
    status?: string
    mapping?: Record<string, string>
    success?: boolean
    error?: string
  }> {
    return await apiPost('/api/biobank/label-print/resolve-latin-names', {
      names,
    })
  },
}
