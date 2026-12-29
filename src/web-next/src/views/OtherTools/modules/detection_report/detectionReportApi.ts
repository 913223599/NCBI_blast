/**
 * 检测报告工作台 API 客户端封装
 */
import { resolveApiUrl } from '../../../../utils/fileDownloader'
import type {
  AiInboxItem,
  AiProbeState,
  AiProviderItem,
  AnimalKbState,
  DetectionReportConfig,
  DetectionReportSnapshot,
  GatewayCollabRun,
  GatewayProviderItem,
  LiteratureState,
  OverviewResponse,
  PhotoCropRect,
  ReportProject,
  ReportProjectListItem,
  SheetOption,
} from './detectionReportTypes'

const BASE = '/api/other_tools/detection_report'
const GATEWAY_BASE = '/api/ai-gateway'

export class SheetSelectionRequiredError extends Error {
  sheets: SheetOption[]
  constructor(message: string, sheets: SheetOption[]) {
    super(message)
    this.name = 'SheetSelectionRequiredError'
    this.sheets = sheets
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(resolveApiUrl(`${BASE}${path}`), init)
  const data = (await resp.json().catch(() => ({}))) as Record<string, unknown>
  if (resp.status === 409 && data.code === 'sheet_selection_required') {
    throw new SheetSelectionRequiredError(
      String(data.detail || '请选择工作表'),
      (data.sheets as SheetOption[]) || []
    )
  }
  if (!resp.ok) {
    throw new Error(String(data.detail || `HTTP ${resp.status}`))
  }
  return data as T
}

export function fetchOverview(projectId?: string): Promise<OverviewResponse> {
  const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
  return requestJson<OverviewResponse>(`/overview${q}`)
}

export function saveConfig(patch: Partial<DetectionReportConfig>): Promise<{ ok: boolean; config: DetectionReportConfig }> {
  return requestJson('/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  })
}

export function loadDemo(): Promise<DetectionReportSnapshot & { projects: ReportProjectListItem[] }> {
  return requestJson('/demo', { method: 'POST' })
}

export function loadProject(projectId: string): Promise<DetectionReportSnapshot & { projects: ReportProjectListItem[] }> {
  return requestJson('/projects/load', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId }),
  })
}

export function saveProject(project: ReportProject): Promise<DetectionReportSnapshot & { projects: ReportProjectListItem[] }> {
  return requestJson('/projects/save', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project, apply_host_memory: true }),
  })
}

export function deleteProject(
  projectId: string,
  confirmSuffix: string
): Promise<DetectionReportSnapshot & { projects: ReportProjectListItem[] }> {
  return requestJson('/projects/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, confirm_suffix: confirmSuffix }),
  })
}

export function uploadTable(file: File, sheet?: string): Promise<DetectionReportSnapshot & { projects: ReportProjectListItem[] }> {
  const form = new FormData()
  form.append('file', file)
  if (sheet) form.append('sheet', sheet)
  return requestJson('/import/table', { method: 'POST', body: form })
}

export function uploadAnnotations(file: File, projectId: string): Promise<DetectionReportSnapshot> {
  const form = new FormData()
  form.append('file', file)
  form.append('project_id', projectId)
  return requestJson('/import/annotations', { method: 'POST', body: form })
}

export function importFromSangon(payload: {
  order_name?: string
  order_dir?: string
  sangon_root?: string
  species?: string
}): Promise<DetectionReportSnapshot & { projects: ReportProjectListItem[] }> {
  return requestJson('/import/from-sangon', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function applyGroups(
  projectId: string,
  assignments: Record<string, string>,
  scopes: Record<string, string>
): Promise<DetectionReportSnapshot> {
  return requestJson('/groups/apply', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, assignments, scopes }),
  })
}

export function addNoGrowthGroups(payload: {
  project_id: string
  group_ids: string[]
  category?: string
  pond?: string
  phase?: string
  scope?: 'include' | 'exclude' | 'control'
  note?: string
}): Promise<DetectionReportSnapshot & { added: string[] }> {
  return requestJson('/groups/add-no-growth', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function removeManualGroup(projectId: string, groupId: string): Promise<DetectionReportSnapshot> {
  return requestJson('/groups/remove', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, group_id: groupId }),
  })
}

export function uploadPhoto(
  file: File,
  projectId: string,
  kind: string,
  caption: string,
  sampleIds: string[]
): Promise<DetectionReportSnapshot> {
  const form = new FormData()
  form.append('file', file)
  form.append('project_id', projectId)
  form.append('kind', kind)
  form.append('caption', caption)
  form.append('sample_ids', sampleIds.join(','))
  return requestJson('/photos/upload', { method: 'POST', body: form })
}

export function updatePhotoMeta(payload: {
  project_id: string
  photo_id: string
  caption?: string
  kind?: string
  included?: boolean
  sample_ids?: string[]
  crop?: PhotoCropRect
  width_cm?: number
  height_cm?: number
}): Promise<DetectionReportSnapshot> {
  return requestJson('/photos/update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function rotatePhoto(
  projectId: string,
  photoId: string,
  angle: 90 | -90 | 180 | 270
): Promise<DetectionReportSnapshot> {
  return requestJson('/photos/rotate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, photo_id: photoId, angle }),
  })
}

export function deletePhoto(projectId: string, photoId: string): Promise<DetectionReportSnapshot> {
  return requestJson(`/photos/${encodeURIComponent(projectId)}/${encodeURIComponent(photoId)}`, {
    method: 'DELETE',
  })
}

export function photoUrl(
  projectId: string,
  photoId: string,
  options?: { raw?: boolean; rev?: string }
): string {
  const params = new URLSearchParams()
  if (options?.raw) params.set('raw', 'true')
  if (options?.rev) params.set('rev', options.rev)
  const qs = params.toString()
  return resolveApiUrl(
    `${BASE}/photos/${encodeURIComponent(projectId)}/${encodeURIComponent(photoId)}${qs ? `?${qs}` : ''}`
  )
}

export function fetchAnimalKb(): Promise<AnimalKbState> {
  return requestJson('/animal-knowledge')
}

export function fetchLiterature(): Promise<LiteratureState> {
  return requestJson('/literature')
}

export function saveAnimalKbRecord(record: Record<string, unknown>): Promise<{ ok: boolean }> {
  return requestJson('/animal-knowledge/save', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ record }),
  })
}

export function archiveAnimalKbRecord(recordId: string): Promise<{ ok: boolean }> {
  return requestJson('/animal-knowledge/archive', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ record_id: recordId }),
  })
}

export function updateAnimalKbMemory(memoryId: string, tag: string, active: boolean): Promise<{ ok: boolean }> {
  return requestJson('/animal-knowledge/memory', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ memory_id: memoryId, tag, active }),
  })
}

export function seedAnimalKbMemories(): Promise<{ ok: boolean; added: number }> {
  return requestJson('/animal-knowledge/seed', { method: 'POST' })
}

export function animalKbExportUrl(): string {
  return resolveApiUrl(`${BASE}/animal-knowledge/export`)
}

export function fetchAiPrompt(projectId: string): Promise<{ prompt: string; format_errors: string[]; quality_warnings: string[] }> {
  return requestJson(`/ai/prompt?project_id=${encodeURIComponent(projectId)}`)
}

export function createAiTask(projectId: string, providerId: string): Promise<{ task_id: string; prompt: string }> {
  return requestJson('/ai/task', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, provider_id: providerId }),
  })
}

export function generateViaLlm(
  projectId: string,
  model?: string,
  baseUrl?: string
): Promise<{
  task_id: string
  model: string
  raw: string
  recognition: AiInboxItem['recognition']
}> {
  return requestJson('/ai/llm-generate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, model, base_url: baseUrl }),
  })
}

export function parseAiReply(rawText: string, taskId?: string): Promise<AiInboxItem['recognition']> {
  return requestJson('/ai/parse', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ raw_text: rawText, task_id: taskId }),
  })
}

export function approveKnowledge(
  projectId: string,
  knowledge: Record<string, unknown>,
  approve: boolean
): Promise<DetectionReportSnapshot> {
  return requestJson('/ai/approve-knowledge', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, knowledge, approve }),
  })
}

export function pairBridge(): Promise<{ pairing_code: string; paired: boolean }> {
  return requestJson('/ai/bridge/pair', { method: 'POST' })
}

export function fetchInbox(projectId: string): Promise<{ items: AiInboxItem[]; last_seen: string }> {
  return requestJson(`/ai/inbox?project_id=${encodeURIComponent(projectId)}`)
}

export function useInboxReply(projectId: string, itemId: string, allowUnlinked = false): Promise<DetectionReportSnapshot> {
  return requestJson('/ai/use-reply', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, item_id: itemId, allow_unlinked: allowUnlinked }),
  })
}

export function startProbe(providerId: string): Promise<{ task_id: string; prompt: string }> {
  return requestJson('/ai/probe', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider_id: providerId }),
  })
}

export function fetchProbeState(providerId: string): Promise<AiProbeState> {
  return requestJson(`/ai/probe/${encodeURIComponent(providerId)}`)
}

export function addCustomProvider(name: string, url: string): Promise<{ ok: boolean; providers: AiProviderItem[] }> {
  return requestJson('/ai/providers/add', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, url }),
  })
}

export function saveReportEdits(
  projectId: string,
  edits: Record<string, { original: string; text: string }>,
  summaryManual: Record<string, unknown>
): Promise<DetectionReportSnapshot> {
  return requestJson('/report-edits', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, edits, summary_manual: summaryManual }),
  })
}

export function previewHtmlUrl(projectId: string, final = false, edit = false): string {
  return resolveApiUrl(`${BASE}/preview/html?project_id=${encodeURIComponent(projectId)}&final=${final}&edit=${edit}`)
}

export async function fetchPreviewHtml(projectId: string, final = false, edit = false): Promise<string> {
  const resp = await fetch(previewHtmlUrl(projectId, final, edit), { cache: 'no-store' })
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`
    try {
      const data = (await resp.json()) as Record<string, unknown>
      if (data.detail) detail = String(data.detail)
    } catch {
      const text = await resp.text().catch(() => '')
      if (text) detail = text.slice(0, 200)
    }
    throw new Error(detail)
  }
  return resp.text()
}

export function exportDownloadUrl(projectId: string, fmt: 'docx' | 'html' | 'csv' | 'json', final = false): string {
  return resolveApiUrl(`${BASE}/export/${fmt}?project_id=${encodeURIComponent(projectId)}&final=${final}`)
}

export function extensionZipUrl(): string {
  return resolveApiUrl(`${BASE}/ai/extension.zip`)
}

export function gatewayExtensionZipUrl(): string {
  return resolveApiUrl(`${GATEWAY_BASE}/extension.zip`)
}

export async function fetchGatewayProviders(): Promise<GatewayProviderItem[]> {
  const resp = await fetch(resolveApiUrl(`${GATEWAY_BASE}/providers`))
  if (!resp.ok) {
    throw new Error(`获取 AI 网关通道失败: HTTP ${resp.status}`)
  }
  return (await resp.json()) as GatewayProviderItem[]
}

export function gatewayGenerate(payload: {
  project_id: string
  provider: string
  model?: string
  timeout_seconds?: number
}): Promise<{ ok: boolean; task: { id: string; status: string; result?: string; error?: string }; parsed: AiInboxItem['recognition'] | null }> {
  return requestJson('/ai/gateway-generate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function fetchGatewayTask(
  taskId: string
): Promise<{ ok: boolean; task: { id: string; status: string; result?: string; error?: string }; parsed: AiInboxItem['recognition'] | null }> {
  return requestJson(`/ai/gateway-task/${encodeURIComponent(taskId)}`)
}

export function startCollabReview(payload: {
  project_id: string
  draft_provider: string
  review_provider: string
  draft_model?: string
  review_model?: string
  timeout_seconds?: number
}): Promise<GatewayCollabRun> {
  return requestJson('/ai/collaborative-review', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function fetchCollabRun(runId: string): Promise<GatewayCollabRun> {
  return requestJson(`/ai/collaborative-review/${encodeURIComponent(runId)}`)
}

export function resumeCollabRun(runId: string, acknowledgeUncertain: boolean): Promise<GatewayCollabRun> {
  return requestJson(`/ai/collaborative-review/${encodeURIComponent(runId)}/resume`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ acknowledge_uncertain: acknowledgeUncertain }),
  })
}

export function cancelCollabRun(runId: string): Promise<GatewayCollabRun> {
  return requestJson(`/ai/collaborative-review/${encodeURIComponent(runId)}/cancel`, {
    method: 'POST',
  })
}
