<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import SearchableSampleSelect, { type SampleOption } from '../../../components/common/SearchableSampleSelect.vue'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { createLogger } from '../../../utils/logger'
import { studioApi } from '../api/studioApi'
import type { StudioAnnotationSourceItem, StudioPaletteType, StudioRenderResponse } from '../types/studio'
import StudioPreviewStage from './StudioPreviewStage.vue'

interface GenomeTrackEntry {
  id: string
  label: string
  kind: 'task' | 'gbk_content' | 'gbk_path'
  taskId?: string
  gbkContent?: string
  gbkPath?: string
}

const log = createLogger('GenomeMapTool')
const { t } = useI18n()
const appStore = useAppStore()
const workflowBus = useWorkflowBusStore()

const annoTasks = ref<StudioAnnotationSourceItem[]>([])
const selectedTaskId = ref<string>('')
const gbkContent = ref<string>('')
const prefilledGbkPath = ref<string>('')
const trackQueue = ref<GenomeTrackEntry[]>([])
const draggingTrackIdx = ref<number | null>(null)
const pendingTaskIdFromBus = ref<string>('')

const mode = ref<'circular' | 'linear_multitrack'>('circular')
const palette = ref<StudioPaletteType>('nature')
const showLabels = ref<boolean>(true)
const maxLabels = ref<number>(28)
const showGcContent = ref<boolean>(true)
const showGcSkew = ref<boolean>(true)
const dpi = ref<number>(300)
const title = ref<string>('')
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

const hasValidInput = computed(() =>
  Boolean(selectedTaskId.value || gbkContent.value.trim() || prefilledGbkPath.value.trim())
)

const annoSelectOptions = computed<SampleOption[]>(() =>
  annoTasks.value.map((task) => ({
    id: task.task_id,
    name: task.task_name,
    type: task.sample_type || 'ANNOTATION',
    cdsCount: task.feature_count,
    createdAt: task.created_at,
  }))
)

function syncPrimaryFromQueue(): void {
  const first = trackQueue.value[0]
  if (!first) {
    selectedTaskId.value = ''
    gbkContent.value = ''
    prefilledGbkPath.value = ''
    return
  }
  if (first.kind === 'task' && first.taskId) {
    selectedTaskId.value = first.taskId
    gbkContent.value = ''
    prefilledGbkPath.value = ''
  } else if (first.kind === 'gbk_content' && first.gbkContent) {
    selectedTaskId.value = ''
    gbkContent.value = first.gbkContent
    prefilledGbkPath.value = ''
  } else if (first.kind === 'gbk_path' && first.gbkPath) {
    selectedTaskId.value = ''
    gbkContent.value = ''
    prefilledGbkPath.value = first.gbkPath
  }
}

function upsertTrackEntry(entry: GenomeTrackEntry, prepend = false): void {
  const existingIdx = trackQueue.value.findIndex((tItem) => tItem.id === entry.id)
  if (existingIdx >= 0) {
    trackQueue.value.splice(existingIdx, 1)
  }
  if (prepend) {
    trackQueue.value.unshift(entry)
  } else {
    trackQueue.value.push(entry)
  }
  syncPrimaryFromQueue()
}

function moveTrack(idx: number, delta: -1 | 1): void {
  const targetIdx = idx + delta
  if (targetIdx < 0 || targetIdx >= trackQueue.value.length) return
  const next = [...trackQueue.value]
  const [moved] = next.splice(idx, 1)
  if (!moved) return
  next.splice(targetIdx, 0, moved)
  trackQueue.value = next
  syncPrimaryFromQueue()
}

function removeTrack(idx: number): void {
  trackQueue.value.splice(idx, 1)
  syncPrimaryFromQueue()
}

function onTrackDragStart(idx: number): void {
  draggingTrackIdx.value = idx
}

function onTrackDrop(targetIdx: number): void {
  const fromIdx = draggingTrackIdx.value
  draggingTrackIdx.value = null
  if (fromIdx === null || fromIdx === targetIdx) return
  const next = [...trackQueue.value]
  const [moved] = next.splice(fromIdx, 1)
  if (!moved) return
  next.splice(targetIdx, 0, moved)
  trackQueue.value = next
  syncPrimaryFromQueue()
}

function consumeWorkflowGenomePayload(): void {
  try {
    const artifact = workflowBus.consume('studio_genome_map')
    if (!artifact) return
    const path = artifact.gbkPath || artifact.filePath || ''
    const seq = artifact.sequenceText?.trim() || ''
    const taskId = artifact.sourceTaskId?.trim() || ''

    if (seq) {
      upsertTrackEntry(
        {
          id: `wf_content_${artifact.id}`,
          label: artifact.label || '上游传递序列',
          kind: 'gbk_content',
          gbkContent: seq,
        },
        true
      )
      appStore.showNotification(`已载入上游传递序列: ${artifact.label}`, 'info')
      return
    }
    if (path) {
      upsertTrackEntry(
        {
          id: `wf_path_${path}`,
          label: artifact.label || path.split(/[\\/]/).pop() || path,
          kind: 'gbk_path',
          gbkPath: path,
        },
        true
      )
      appStore.showNotification(`已预填上游路径: ${path}`, 'info')
      return
    }
    if (taskId) {
      pendingTaskIdFromBus.value = taskId
      const matched = annoTasks.value.find((tItem) => tItem.task_id === taskId)
      if (matched) {
        upsertTrackEntry(
          {
            id: `task_${matched.task_id}`,
            label: matched.task_name,
            kind: 'task',
            taskId: matched.task_id,
          },
          true
        )
        pendingTaskIdFromBus.value = ''
      }
      appStore.showNotification(`已关联上游注释任务: ${artifact.label}`, 'info')
    }
  } catch (err) {
    log.warn('读取工作流总线基因组图谱载荷失败:', err)
  }
}

watch(selectedTaskId, (newId) => {
  if (!newId) return
  const matched = annoTasks.value.find((tItem) => tItem.task_id === newId)
  if (!matched) return
  const exists = trackQueue.value.some((tItem) => tItem.id === `task_${newId}`)
  if (!exists) {
    trackQueue.value.unshift({
      id: `task_${matched.task_id}`,
      label: matched.task_name,
      kind: 'task',
      taskId: matched.task_id,
    })
  }
})

watch(
  () => workflowBus.pendingByTarget.studio_genome_map,
  (pending) => {
    if (pending) {
      consumeWorkflowGenomePayload()
    }
  }
)

async function loadSources(): Promise<void> {
  try {
    const res = await studioApi.getSources()
    annoTasks.value = res.annotation_tasks
    if (pendingTaskIdFromBus.value) {
      const matched = annoTasks.value.find((tItem) => tItem.task_id === pendingTaskIdFromBus.value)
      if (matched) {
        upsertTrackEntry(
          {
            id: `task_${matched.task_id}`,
            label: matched.task_name,
            kind: 'task',
            taskId: matched.task_id,
          },
          true
        )
        pendingTaskIdFromBus.value = ''
        return
      }
    }
    if (annoTasks.value.length > 0 && !selectedTaskId.value && !gbkContent.value && !prefilledGbkPath.value) {
      const first = annoTasks.value[0]!
      selectedTaskId.value = first.task_id
    }
  } catch (e) {
    appStore.showNotification(t('studio.common.load_anno_failed', { error: String(e) }), 'warning')
  }
}

function handleGbkUpload(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const files = input.files ? Array.from(input.files) : []
  if (!files.length) return
  for (const file of files) {
    const reader = new FileReader()
    reader.onload = () => {
      const content = String(reader.result || '')
      upsertTrackEntry(
        {
          id: `file_${file.name}_${file.size}`,
          label: file.name,
          kind: 'gbk_content',
          gbkContent: content,
        },
        true
      )
      appStore.showNotification(t('studio.genome.notify_gbk_loaded', { name: file.name }), 'info')
    }
    reader.readAsText(file, 'utf-8')
  }
}

async function handleRender(forceDemo = false): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) return
  loading.value = true
  try {
    renderResult.value = await studioApi.renderGenomeMap({
      mode: mode.value,
      annotation_task_id: !forceDemo && selectedTaskId.value ? selectedTaskId.value : null,
      gbk_path: !forceDemo && !selectedTaskId.value && prefilledGbkPath.value.trim() ? prefilledGbkPath.value.trim() : null,
      gbk_content: !forceDemo && !selectedTaskId.value && !prefilledGbkPath.value.trim() && gbkContent.value.trim() ? gbkContent.value.trim() : null,
      use_demo: forceDemo,
      gc_window: 0,
      show_labels: showLabels.value,
      max_labels: maxLabels.value,
      show_gc_content: showGcContent.value,
      show_gc_skew: showGcSkew.value,
      palette: palette.value,
      title: title.value.trim() || null,
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    appStore.showNotification(t('studio.genome.notify_success'), 'success')
  } catch (e) {
    appStore.showNotification(t('studio.common.render_failed', { error: String(e) }), 'error')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  consumeWorkflowGenomePayload()
  void loadSources()
})

onActivated(() => {
  consumeWorkflowGenomePayload()
})
</script>

<template>
  <div class="tool-layout">
    <aside class="tool-sidebar">
      <div class="sec-head">
        <h3>{{ t('studio.genome.title') }}</h3>
        <button type="button" class="btn-link" @click="handleRender(true)">{{ t('studio.common.load_demo') }}</button>
      </div>
      <p class="sec-desc">
        {{ t('studio.genome.desc') }}
      </p>

      <div class="field">
        <label>{{ t('studio.genome.source_label') }}</label>
        <SearchableSampleSelect
          v-model="selectedTaskId"
          :options="annoSelectOptions"
          placeholder="-- 请选择基因组注释任务（或上传 GBK 文件） --"
          :show-import-option="false"
          search-placeholder="搜索注释任务名称 / ID..."
          empty-text="未找到匹配的注释任务"
          count-unit="个注释任务"
        />
        <div v-if="!annoTasks.length && !gbkContent.trim() && !prefilledGbkPath.trim()" class="empty-mini">
          暂无注释任务数据，请上传局部 GenBank 文件或点击右上角“{{ t('studio.common.load_demo') }}”。
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.genome.upload_label') }}</label>
        <input type="file" accept=".gbk,.gb,.genbank" multiple class="neo-file" @change="handleGbkUpload" />
      </div>

      <div v-if="trackQueue.length > 0" class="field">
        <label>文件/轨道顺序（首项为主渲染，支持拖拽或按键重排）</label>
        <ul class="track-order-list" data-testid="genome-track-list">
          <li
            v-for="(trk, idx) in trackQueue"
            :key="trk.id"
            class="track-order-item"
            :class="{ primary: idx === 0 }"
            draggable="true"
            :data-testid="`genome-track-item-${idx}`"
            @dragstart="onTrackDragStart(idx)"
            @dragover.prevent
            @drop="onTrackDrop(idx)"
          >
            <span class="track-drag-handle" aria-hidden="true">::</span>
            <span class="track-item-name" :title="trk.label">{{ idx + 1 }}. {{ trk.label }}</span>
            <div class="track-item-btns">
              <button
                type="button"
                class="track-move-btn"
                :disabled="idx === 0"
                :aria-label="`上移 ${trk.label}`"
                :data-testid="`genome-track-up-${idx}`"
                @click="moveTrack(idx, -1)"
              >
                上移
              </button>
              <button
                type="button"
                class="track-move-btn"
                :disabled="idx === trackQueue.length - 1"
                :aria-label="`下移 ${trk.label}`"
                :data-testid="`genome-track-down-${idx}`"
                @click="moveTrack(idx, 1)"
              >
                下移
              </button>
              <button
                type="button"
                class="track-move-btn danger"
                :aria-label="`移除 ${trk.label}`"
                @click="removeTrack(idx)"
              >
                ×
              </button>
            </div>
          </li>
        </ul>
      </div>

      <div class="field">
        <label>{{ t('studio.common.journal_layout') }}</label>
        <select v-model="mode" class="neo-select">
          <option value="circular">{{ t('studio.genome.mode_circular') }}</option>
          <option value="linear_multitrack">{{ t('studio.genome.mode_linear') }}</option>
        </select>
      </div>

      <div class="field">
        <label>{{ t('studio.common.palette') }}</label>
        <select v-model="palette" class="neo-select" data-testid="genome-palette-select">
          <option value="nature">{{ t('studio.common.palette_nature') }}</option>
          <option value="lancet">{{ t('studio.common.palette_lancet') }}</option>
          <option value="okabe_ito">{{ t('studio.common.palette_okabe') }}</option>
          <option value="monochrome">{{ t('studio.common.palette_monochrome') }}</option>
        </select>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.genome.max_labels') }}</label>
          <input type="number" v-model.number="maxLabels" min="6" max="60" class="neo-input" />
        </div>
        <div class="field">
          <label>{{ t('studio.common.dpi') }}</label>
          <select v-model.number="dpi" class="neo-select">
            <option :value="300">300 DPI</option>
            <option :value="600">600 DPI</option>
          </select>
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.genome.custom_title_label') }}</label>
        <input v-model="title" class="neo-input" :placeholder="t('studio.genome.custom_title_placeholder')" />
      </div>

      <label class="chk">
        <input type="checkbox" v-model="showLabels" />
        <span>{{ t('studio.genome.chk_labels') }}</span>
      </label>
      <label class="chk">
        <input type="checkbox" v-model="showGcContent" />
        <span>{{ t('studio.genome.chk_gc_content') }}</span>
      </label>
      <label class="chk">
        <input type="checkbox" v-model="showGcSkew" />
        <span>{{ t('studio.genome.chk_gc_skew') }}</span>
      </label>

      <button type="button" class="btn-primary" :disabled="loading || !hasValidInput" @click="handleRender(false)">
        {{ loading ? t('studio.genome.btn_rendering') : t('studio.genome.btn_submit') }}
      </button>
    </aside>

    <StudioPreviewStage
      :result="renderResult"
      :loading="loading"
      :empty-title="t('studio.genome.empty_title')"
      :empty-desc="t('studio.genome.empty_desc')"
    />
  </div>
</template>

<style scoped>
.tool-layout { display: flex; flex: 1; min-height: 0; height: 100%; overflow: hidden; }
.tool-sidebar { width: 340px; min-width: 340px; background: #fff; border-right: 1px solid #e2e8f0; padding: 14px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.sec-head { display: flex; justify-content: space-between; align-items: center; }
.sec-head h3 { margin: 0; font-size: 14px; color: #0f172a; }
.btn-link { background: none; border: none; color: #2563eb; font-size: 11px; font-weight: 700; cursor: pointer; }
.sec-desc { margin: 0; font-size: 11px; color: #64748b; line-height: 1.5; }
.form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field label { font-size: 11px; font-weight: 600; color: #475569; }
.empty-mini { font-size: 11px; color: #64748b; background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; padding: 8px; line-height: 1.45; }
.neo-select, .neo-input { width: 100%; border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px 8px; font-size: 12px; background: #fff; box-sizing: border-box; }
.neo-file { font-size: 11px; color: #475569; }
.chk { display: flex; align-items: center; gap: 6px; font-size: 11px; color: #334155; cursor: pointer; }
.btn-primary { margin-top: 4px; width: 100%; padding: 9px; border: none; border-radius: 8px; background: #0f766e; color: #fff; font-size: 12px; font-weight: 700; cursor: pointer; }
.btn-primary:hover:not(:disabled) { background: #115e59; }
.btn-primary:disabled { opacity: 0.6; cursor: not-allowed; }
.track-order-list { list-style: none; margin: 0; padding: 4px; border: 1px solid #e2e8f0; border-radius: 6px; background: #f8fafc; display: flex; flex-direction: column; gap: 4px; max-height: 140px; overflow-y: auto; }
.track-order-item { display: flex; align-items: center; gap: 6px; padding: 4px 6px; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 5px; font-size: 11px; cursor: grab; }
.track-order-item.primary { border-color: #0f766e; background: #f0fdfa; }
.track-drag-handle { color: #94a3b8; font-weight: 700; user-select: none; }
.track-item-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #0f172a; font-weight: 600; }
.track-item-btns { display: inline-flex; gap: 3px; flex-shrink: 0; }
.track-move-btn { border: 1px solid #cbd5e1; background: #f8fafc; color: #334155; border-radius: 4px; font-size: 10px; padding: 1px 5px; cursor: pointer; }
.track-move-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.track-move-btn.danger:hover { color: #dc2626; border-color: #fecaca; }
</style>
