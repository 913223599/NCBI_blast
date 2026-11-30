<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { createLogger } from '../../../utils/logger'
import { studioApi } from '../api/studioApi'
import type { StudioAnnotationSourceItem, StudioPaletteType, StudioRenderResponse } from '../types/studio'
import StudioPreviewStage from './StudioPreviewStage.vue'

interface SyntenyTrackDisplay {
  key: string
  kind: 'task' | 'gbk_path'
  idOrPath: string
  label: string
}

const log = createLogger('SyntenyRibbonTool')
const { t } = useI18n()
const appStore = useAppStore()
const workflowBus = useWorkflowBusStore()

const annoTasks = ref<StudioAnnotationSourceItem[]>([])
const selectedTaskIds = ref<string[]>([])
const prefilledGbkPaths = ref<string[]>([])
const pendingBusIds = ref<string[]>([])
const draggingTrackIdx = ref<number | null>(null)

const mode = ref<'lovis4u' | 'clinker'>('lovis4u')
const palette = ref<StudioPaletteType>('nature')
const minIdentity = ref<number>(35)
const showIdentityLabels = ref<boolean>(false)
const showLabels = ref<boolean>(true)
const dpi = ref<number>(300)
const title = ref<string>('Comparative Phage Genome Synteny')
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

const hasValidInput = computed(
  () => selectedTaskIds.value.length + prefilledGbkPaths.value.length >= 2
)

const orderedTracks = computed<SyntenyTrackDisplay[]>(() => {
  const taskTracks: SyntenyTrackDisplay[] = selectedTaskIds.value.map((tid) => {
    const found = annoTasks.value.find((a) => a.task_id === tid)
    return {
      key: `task:${tid}`,
      kind: 'task',
      idOrPath: tid,
      label: found ? found.task_name : tid,
    }
  })
  const pathTracks: SyntenyTrackDisplay[] = prefilledGbkPaths.value.map((p) => ({
    key: `path:${p}`,
    kind: 'gbk_path',
    idOrPath: p,
    label: p.split(/[\\/]/).pop() || p,
  }))
  return [...taskTracks, ...pathTracks]
})

function applyTrackOrder(nextList: SyntenyTrackDisplay[]): void {
  selectedTaskIds.value = nextList.filter((item) => item.kind === 'task').map((item) => item.idOrPath)
  prefilledGbkPaths.value = nextList.filter((item) => item.kind === 'gbk_path').map((item) => item.idOrPath)
}

function moveTrack(idx: number, delta: -1 | 1): void {
  const list = [...orderedTracks.value]
  const targetIdx = idx + delta
  if (targetIdx < 0 || targetIdx >= list.length) return
  const [moved] = list.splice(idx, 1)
  if (!moved) return
  list.splice(targetIdx, 0, moved)
  applyTrackOrder(list)
}

function onTrackDragStart(idx: number): void {
  draggingTrackIdx.value = idx
}

function onTrackDrop(targetIdx: number): void {
  const fromIdx = draggingTrackIdx.value
  draggingTrackIdx.value = null
  if (fromIdx === null || fromIdx === targetIdx) return
  const list = [...orderedTracks.value]
  const [moved] = list.splice(fromIdx, 1)
  if (!moved) return
  list.splice(targetIdx, 0, moved)
  applyTrackOrder(list)
}

function applyPendingBusIds(): void {
  if (!pendingBusIds.value.length || !annoTasks.value.length) return
  const validSet = new Set(annoTasks.value.map((a) => a.task_id))
  const matched = pendingBusIds.value.filter((id) => validSet.has(id))
  if (matched.length > 0) {
    selectedTaskIds.value = Array.from(new Set([...matched, ...selectedTaskIds.value]))
    pendingBusIds.value = []
  }
}

function consumeWorkflowSyntenyPayload(): void {
  try {
    const artifact = workflowBus.consume('studio_synteny')
    if (!artifact) return
    const path = artifact.gbkPath || artifact.filePath || ''
    if (path && !prefilledGbkPaths.value.includes(path)) {
      prefilledGbkPaths.value = [...prefilledGbkPaths.value, path]
      appStore.showNotification(`已预填共线性轨道路径: ${path}`, 'info')
    }
    if (artifact.sampleIds && artifact.sampleIds.length > 0) {
      pendingBusIds.value = [...artifact.sampleIds]
      applyPendingBusIds()
      appStore.showNotification(`已接收共线性样本集 (${artifact.sampleIds.length} 株)`, 'info')
    } else if (artifact.sourceTaskId) {
      pendingBusIds.value = [artifact.sourceTaskId]
      applyPendingBusIds()
    }
  } catch (err) {
    log.warn('读取工作流总线共线性载荷失败:', err)
  }
}

watch(
  () => workflowBus.pendingByTarget.studio_synteny,
  (pending) => {
    if (pending) {
      consumeWorkflowSyntenyPayload()
    }
  }
)

async function loadSources(): Promise<void> {
  try {
    const res = await studioApi.getSources()
    annoTasks.value = res.annotation_tasks.filter((item) => item.sample_type === 'PHAGE' || item.feature_count > 0)
    if (pendingBusIds.value.length > 0) {
      applyPendingBusIds()
    } else if (annoTasks.value.length >= 2 && selectedTaskIds.value.length === 0) {
      selectedTaskIds.value = annoTasks.value.slice(0, 3).map((item) => item.task_id)
    }
  } catch (e) {
    appStore.showNotification(t('studio.common.load_anno_failed', { error: String(e) }), 'warning')
  }
}

function toggleTask(taskId: string): void {
  const idx = selectedTaskIds.value.indexOf(taskId)
  if (idx >= 0) {
    selectedTaskIds.value.splice(idx, 1)
  } else {
    selectedTaskIds.value.push(taskId)
  }
}

async function handleRender(forceDemo = false): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) {
    appStore.showNotification(t('studio.synteny.notify_need_two'), 'warning')
    return
  }
  loading.value = true
  try {
    renderResult.value = await studioApi.renderSynteny({
      mode: mode.value,
      annotation_task_ids: forceDemo ? [] : selectedTaskIds.value,
      gbk_paths: !forceDemo && prefilledGbkPaths.value.length > 0 ? prefilledGbkPaths.value : undefined,
      use_demo: forceDemo,
      min_identity: minIdentity.value,
      show_identity_labels: showIdentityLabels.value,
      show_labels: showLabels.value,
      palette: palette.value,
      title: title.value,
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    appStore.showNotification(t('studio.synteny.notify_success'), 'success')
  } catch (e) {
    appStore.showNotification(t('studio.common.render_failed', { error: String(e) }), 'error')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  consumeWorkflowSyntenyPayload()
  void loadSources()
})

onActivated(() => {
  consumeWorkflowSyntenyPayload()
})
</script>

<template>
  <div class="tool-layout">
    <aside class="tool-sidebar">
      <div class="sec-head">
        <h3>{{ t('studio.synteny.title') }}</h3>
        <button type="button" class="btn-link" @click="handleRender(true)">{{ t('studio.common.load_demo') }}</button>
      </div>
      <p class="sec-desc">
        {{ t('studio.synteny.desc') }}
      </p>

      <div class="field">
        <label>{{ t('studio.synteny.select_label', { count: selectedTaskIds.length + prefilledGbkPaths.length }) }}</label>
        <div v-if="annoTasks.length" class="check-list">
          <label v-for="task in annoTasks" :key="task.task_id" class="check-item">
            <input
              type="checkbox"
              :checked="selectedTaskIds.includes(task.task_id)"
              @change="toggleTask(task.task_id)"
            />
            <span class="check-name" :title="task.task_name">{{ task.task_name }}</span>
            <span class="check-meta">{{ task.feature_count }} CDS</span>
          </label>
        </div>
        <div v-else-if="!prefilledGbkPaths.length" class="empty-mini">{{ t('studio.synteny.empty_tasks') }}</div>
      </div>

      <div v-if="orderedTracks.length > 0" class="field">
        <label>共线性轨道顺序（拖拽或按键调整上下排列）</label>
        <ul class="track-order-list" data-testid="synteny-track-list">
          <li
            v-for="(trk, idx) in orderedTracks"
            :key="trk.key"
            class="track-order-item"
            draggable="true"
            :data-testid="`synteny-track-item-${idx}`"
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
                :data-testid="`synteny-track-up-${idx}`"
                @click="moveTrack(idx, -1)"
              >
                上移
              </button>
              <button
                type="button"
                class="track-move-btn"
                :disabled="idx === orderedTracks.length - 1"
                :aria-label="`下移 ${trk.label}`"
                :data-testid="`synteny-track-down-${idx}`"
                @click="moveTrack(idx, 1)"
              >
                下移
              </button>
            </div>
          </li>
        </ul>
      </div>

      <div class="field">
        <label>{{ t('studio.synteny.style_label') }}</label>
        <select v-model="mode" class="neo-select">
          <option value="lovis4u">{{ t('studio.synteny.mode_lovis4u') }}</option>
          <option value="clinker">{{ t('studio.synteny.mode_clinker') }}</option>
        </select>
      </div>

      <div class="field">
        <label>{{ t('studio.common.palette') }}</label>
        <select v-model="palette" class="neo-select" data-testid="synteny-palette-select">
          <option value="nature">{{ t('studio.common.palette_nature') }}</option>
          <option value="lancet">{{ t('studio.common.palette_lancet') }}</option>
          <option value="okabe_ito">{{ t('studio.common.palette_okabe') }}</option>
          <option value="monochrome">{{ t('studio.common.palette_monochrome') }}</option>
        </select>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.synteny.min_identity') }}</label>
          <input type="number" v-model.number="minIdentity" min="15" max="95" class="neo-input" />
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
        <label>{{ t('studio.common.figure_title') }}</label>
        <input v-model="title" class="neo-input" />
      </div>

      <label class="chk">
        <input type="checkbox" v-model="showLabels" />
        <span>{{ t('studio.synteny.chk_labels') }}</span>
      </label>
      <label class="chk">
        <input type="checkbox" v-model="showIdentityLabels" />
        <span>{{ t('studio.synteny.chk_identity') }}</span>
      </label>

      <button type="button" class="btn-primary" :disabled="loading || !hasValidInput" @click="handleRender(false)">
        {{ loading ? t('studio.synteny.btn_rendering') : t('studio.synteny.btn_submit') }}
      </button>
    </aside>

    <StudioPreviewStage
      :result="renderResult"
      :loading="loading"
      :empty-title="t('studio.synteny.empty_title')"
      :empty-desc="t('studio.synteny.empty_desc')"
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
.check-list { max-height: 190px; overflow-y: auto; border: 1px solid #e2e8f0; border-radius: 6px; padding: 6px; display: flex; flex-direction: column; gap: 5px; background: #f8fafc; }
.check-item { display: flex; align-items: center; gap: 6px; font-size: 11px; color: #0f172a; cursor: pointer; }
.check-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.check-meta { font-size: 10px; color: #64748b; flex-shrink: 0; }
.empty-mini { font-size: 11px; color: #64748b; background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; padding: 8px; }
.neo-select, .neo-input { width: 100%; border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px 8px; font-size: 12px; background: #fff; box-sizing: border-box; }
.chk { display: flex; align-items: center; gap: 6px; font-size: 11px; color: #334155; cursor: pointer; }
.btn-primary { margin-top: 4px; width: 100%; padding: 9px; border: none; border-radius: 8px; background: #0f766e; color: #fff; font-size: 12px; font-weight: 700; cursor: pointer; }
.btn-primary:hover:not(:disabled) { background: #115e59; }
.btn-primary:disabled { opacity: 0.6; cursor: not-allowed; }
.track-order-list { list-style: none; margin: 0; padding: 4px; border: 1px solid #e2e8f0; border-radius: 6px; background: #f8fafc; display: flex; flex-direction: column; gap: 4px; max-height: 140px; overflow-y: auto; }
.track-order-item { display: flex; align-items: center; gap: 6px; padding: 4px 6px; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 5px; font-size: 11px; cursor: grab; }
.track-drag-handle { color: #94a3b8; font-weight: 700; user-select: none; }
.track-item-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #0f172a; font-weight: 600; }
.track-item-btns { display: inline-flex; gap: 3px; flex-shrink: 0; }
.track-move-btn { border: 1px solid #cbd5e1; background: #f8fafc; color: #334155; border-radius: 4px; font-size: 10px; padding: 1px 5px; cursor: pointer; }
.track-move-btn:disabled { opacity: 0.4; cursor: not-allowed; }
</style>
