<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import SearchableSampleSelect, {
  type SampleOption,
  type SampleOptionTag,
} from '../../../components/common/SearchableSampleSelect.vue'
import { BioTabs, type BioTabItem } from '../../../components/ui'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { formatLength } from '../../../utils/genomeTrackKernel'
import { createLogger } from '../../../utils/logger'
import { studioApi } from '../api/studioApi'
import type {
  StudioAnnotationSourceItem,
  StudioAssemblySourceItem,
  StudioPaletteType,
  StudioRenderResponse,
  StudioSyntenySourceItem,
} from '../types/studio'
import StudioPreviewStage from './StudioPreviewStage.vue'

interface SyntenyTrackDisplay {
  key: string
  kind: 'task' | 'assembly' | 'gbk_path' | 'fasta_path'
  idOrPath: string
  label: string
  badge?: string
}

const log = createLogger('SyntenyRibbonTool')
const { t } = useI18n()
const appStore = useAppStore()
const workflowBus = useWorkflowBusStore()

type SourceMode = 'synteny_task' | 'assembly' | 'annotation'
const sourceMode = ref<SourceMode>('annotation')

const sourceModeTabs = computed<BioTabItem[]>(() => [
  { value: 'synteny_task', label: '共线性', count: syntenyTasks.value.length },
  { value: 'assembly', label: '拼接', count: assemblyTasks.value.length },
  { value: 'annotation', label: '注释', count: annoTasks.value.length },
])

function onSelectSourceMode(val: string): void {
  if (val === 'synteny_task' || val === 'assembly' || val === 'annotation') {
    sourceMode.value = val
  }
}

const syntenyTasks = ref<StudioSyntenySourceItem[]>([])
const selectedSyntenyTaskId = ref<string>('')
const assemblyTasks = ref<StudioAssemblySourceItem[]>([])
const selectedAssemblyIds = ref<string[]>([])
const annoTasks = ref<StudioAnnotationSourceItem[]>([])
const selectedTaskIds = ref<string[]>([])
const prefilledGbkPaths = ref<string[]>([])
const prefilledFastaPaths = ref<string[]>([])
const pendingBusIds = ref<string[]>([])
const draggingTrackIdx = ref<number | null>(null)

const mode = ref<'lovis4u' | 'clinker' | 'nucleotide_ribbon'>('lovis4u')
const ribbonStyle = ref<'bezier' | 'trapezoid'>('bezier')
const ribbonStyleTabs = computed<BioTabItem[]>(() => [
  { value: 'bezier', label: t('studio.synteny.ribbon_bezier'), testId: 'synteny-ribbon-bezier' },
  { value: 'trapezoid', label: t('studio.synteny.ribbon_trapezoid'), testId: 'synteny-ribbon-trapezoid' },
])
function onSelectRibbonStyle(val: string): void {
  if (val === 'bezier' || val === 'trapezoid') {
    ribbonStyle.value = val
  }
}
const trackOrder = ref<'original' | 'similarity'>('original')
const trackOrderTabs = computed<BioTabItem[]>(() => [
  { value: 'original', label: t('studio.synteny.track_order_original'), testId: 'synteny-order-original' },
  { value: 'similarity', label: t('studio.synteny.track_order_similarity'), testId: 'synteny-order-similarity' },
])
function onSelectTrackOrder(val: string): void {
  if (val === 'original' || val === 'similarity') {
    trackOrder.value = val
  }
}
const palette = ref<StudioPaletteType>('nature')
const minIdentity = ref<number>(35)
const autoOrientAndOrder = ref<boolean>(true)
const showIdentityLabels = ref<boolean>(false)
const showLabels = ref<boolean>(true)
const dpi = ref<number>(300)
const title = ref<string>('Comparative Genome Synteny')
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

watch(sourceMode, (next) => {
  if (next === 'synteny_task' || next === 'assembly') {
    mode.value = 'nucleotide_ribbon'
    if (minIdentity.value < 50) minIdentity.value = 70
  } else if (mode.value === 'nucleotide_ribbon') {
    mode.value = 'lovis4u'
    if (minIdentity.value >= 65) minIdentity.value = 35
  }
})

const hasValidInput = computed(() => {
  if (sourceMode.value === 'synteny_task') {
    return Boolean(selectedSyntenyTaskId.value)
  }
  if (sourceMode.value === 'assembly') {
    return selectedAssemblyIds.value.length + prefilledFastaPaths.value.length >= 2
  }
  return selectedTaskIds.value.length + prefilledGbkPaths.value.length >= 2
})

const bioCategories = [
  { value: 'ALL', label: '全部' },
  { value: 'BACTERIA', label: '细菌' },
  { value: 'PHAGE', label: '噬菌体' },
]

function normalizeBioCategory(raw?: string): string {
  const up = (raw || '').toUpperCase()
  return up.includes('PHAGE') || up.includes('VIRUS') ? 'PHAGE' : 'BACTERIA'
}

const syntenyCardItems = computed<SampleOption[]>(() =>
  syntenyTasks.value.map((st) => {
    const tags: SampleOptionTag[] = [
      { label: `${st.genome_count} 株`, tone: 'blue' },
      { label: st.align_mode, tone: 'slate' },
    ]
    if (st.inversion_blocks > 0) {
      tags.push({ label: `倒位 ${st.inversion_blocks}`, tone: 'red' })
    }
    return {
      id: st.task_id,
      name: st.task_name,
      timestamp: st.created_at,
      tags,
      stats: [{ label: '区块', value: String(st.total_blocks) }],
    }
  })
)

const assemblyCardItems = computed<SampleOption[]>(() =>
  assemblyTasks.value.map((asm) => {
    const engRaw = asm.engine || 'NGCS'
    const isSpades = engRaw.toLowerCase().includes('spades')
    const tags: SampleOptionTag[] = [
      { label: isSpades ? 'SPAdes' : engRaw.toUpperCase(), tone: isSpades ? 'purple' : 'slate' },
      { label: asm.sample_type || 'BACTERIA', tone: 'blue' },
    ]
    if (asm.is_circular) tags.push({ label: '环状', tone: 'green' })
    if (asm.standardized) tags.push({ label: '标准化', tone: 'teal' })
    const stats = [
      { label: 'Contigs', value: String(asm.contigs) },
      { label: 'N50', value: formatLength(asm.n50) },
      { label: '总长', value: formatLength(asm.total_length) },
    ]
    if (typeof asm.gc_percent === 'number' && asm.gc_percent > 0) {
      stats.push({ label: 'GC', value: `${asm.gc_percent}%` })
    }
    return {
      id: asm.task_id,
      name: asm.name,
      type: normalizeBioCategory(asm.sample_type),
      timestamp: asm.created_at,
      tags,
      stats,
      searchText: `${asm.sample_id || ''} ${engRaw} ${asm.sample_type}`,
    }
  })
)

const annotationCardItems = computed<SampleOption[]>(() =>
  annoTasks.value.map((task) => ({
    id: task.task_id,
    name: task.task_name,
    type: normalizeBioCategory(task.sample_type),
    timestamp: task.created_at,
    tags: [
      { label: task.sample_type || 'PHAGE', tone: 'blue' },
      { label: `${task.feature_count} CDS`, tone: 'green' },
    ],
    stats: [{ label: '总长', value: formatLength(task.genome_length) }],
  }))
)

const orderedTracks = computed<SyntenyTrackDisplay[]>(() => {
  if (sourceMode.value === 'assembly') {
    const asmTracks: SyntenyTrackDisplay[] = selectedAssemblyIds.value.map((aid) => {
      const found = assemblyTasks.value.find((a) => a.task_id === aid)
      const eng = found?.engine ? (found.engine.toLowerCase().includes('spades') ? 'SPAdes' : found.engine.toUpperCase()) : ''
      const badge = found ? [eng, found.sample_type].filter(Boolean).join('·') : ''
      return {
        key: `asm:${aid}`,
        kind: 'assembly',
        idOrPath: aid,
        label: found ? found.name : aid,
        badge,
      }
    })
    const faTracks: SyntenyTrackDisplay[] = prefilledFastaPaths.value.map((p) => ({
      key: `fa:${p}`,
      kind: 'fasta_path',
      idOrPath: p,
      label: p.split(/[\\/]/).pop() || p,
      badge: 'FASTA',
    }))
    return [...asmTracks, ...faTracks]
  }
  const taskTracks: SyntenyTrackDisplay[] = selectedTaskIds.value.map((tid) => {
    const found = annoTasks.value.find((a) => a.task_id === tid)
    return {
      key: `task:${tid}`,
      kind: 'task',
      idOrPath: tid,
      label: found ? found.task_name : tid,
      badge: found ? `${found.feature_count} CDS` : '',
    }
  })
  const pathTracks: SyntenyTrackDisplay[] = prefilledGbkPaths.value.map((p) => ({
    key: `path:${p}`,
    kind: 'gbk_path',
    idOrPath: p,
    label: p.split(/[\\/]/).pop() || p,
    badge: 'GBK',
  }))
  return [...taskTracks, ...pathTracks]
})

function applyTrackOrder(nextList: SyntenyTrackDisplay[]): void {
  if (sourceMode.value === 'assembly') {
    selectedAssemblyIds.value = nextList.filter((item) => item.kind === 'assembly').map((item) => item.idOrPath)
    prefilledFastaPaths.value = nextList.filter((item) => item.kind === 'fasta_path').map((item) => item.idOrPath)
    return
  }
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
    const meta = artifact.metadata || {}

    const synTaskId =
      typeof meta.syntenyTaskId === 'string'
        ? meta.syntenyTaskId
        : artifact.sourceModule === 'synteny' && artifact.sourceTaskId
          ? artifact.sourceTaskId
          : ''
    if (synTaskId) {
      sourceMode.value = 'synteny_task'
      selectedSyntenyTaskId.value = synTaskId
      mode.value = 'nucleotide_ribbon'
      if (typeof meta.title === 'string' && meta.title.trim()) {
        title.value = meta.title.trim()
      }
      appStore.showNotification(`已导入共线性分析任务: ${artifact.label || synTaskId}`, 'info')
      return
    }

    if (artifact.sourceModule === 'assembly' || artifact.kind === 'fasta') {
      sourceMode.value = 'assembly'
      mode.value = 'nucleotide_ribbon'
      if (artifact.sourceTaskId && !selectedAssemblyIds.value.includes(artifact.sourceTaskId)) {
        selectedAssemblyIds.value = [...selectedAssemblyIds.value, artifact.sourceTaskId]
        appStore.showNotification(`已加入拼接基因组轨道: ${artifact.label}`, 'info')
        return
      }
      const faPath = artifact.fastaPath || artifact.filePath || ''
      if (faPath && !prefilledFastaPaths.value.includes(faPath)) {
        prefilledFastaPaths.value = [...prefilledFastaPaths.value, faPath]
        appStore.showNotification(`已加入 FASTA 共线性轨道: ${faPath}`, 'info')
        return
      }
    }

    const path = artifact.gbkPath || artifact.filePath || ''
    if (path && !prefilledGbkPaths.value.includes(path)) {
      sourceMode.value = 'annotation'
      prefilledGbkPaths.value = [...prefilledGbkPaths.value, path]
      appStore.showNotification(`已预填共线性轨道路径: ${path}`, 'info')
    }
    if (artifact.sampleIds && artifact.sampleIds.length > 0) {
      sourceMode.value = 'annotation'
      pendingBusIds.value = [...artifact.sampleIds]
      applyPendingBusIds()
      appStore.showNotification(`已接收共线性样本集 (${artifact.sampleIds.length} 株)`, 'info')
    } else if (artifact.sourceTaskId) {
      sourceMode.value = 'annotation'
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
    syntenyTasks.value = res.synteny_tasks || []
    assemblyTasks.value = res.assembly_tasks || []

    if (selectedSyntenyTaskId.value) {
      sourceMode.value = 'synteny_task'
    } else if (pendingBusIds.value.length > 0) {
      applyPendingBusIds()
    } else if (
      selectedTaskIds.value.length === 0 &&
      selectedAssemblyIds.value.length === 0
    ) {
      if (syntenyTasks.value.length > 0) {
        selectedSyntenyTaskId.value = syntenyTasks.value[0]?.task_id || ''
      }
      if (annoTasks.value.length >= 2) {
        selectedTaskIds.value = annoTasks.value.slice(0, 3).map((item) => item.task_id)
      } else if (assemblyTasks.value.length >= 2) {
        sourceMode.value = 'assembly'
        selectedAssemblyIds.value = assemblyTasks.value.slice(0, 3).map((item) => item.task_id)
      }
    }
  } catch (e) {
    appStore.showNotification(t('studio.common.load_anno_failed', { error: String(e) }), 'warning')
  }
}

function toggleTaskCard(card: SampleOption): void {
  const idx = selectedTaskIds.value.indexOf(card.id)
  if (idx >= 0) {
    selectedTaskIds.value.splice(idx, 1)
  } else if (selectedTaskIds.value.length < 8) {
    selectedTaskIds.value.push(card.id)
  }
}

function toggleAssemblyCard(card: SampleOption): void {
  const idx = selectedAssemblyIds.value.indexOf(card.id)
  if (idx >= 0) {
    selectedAssemblyIds.value.splice(idx, 1)
  } else if (selectedAssemblyIds.value.length < 8) {
    selectedAssemblyIds.value.push(card.id)
  }
}

function selectSyntenyCard(card: SampleOption): void {
  selectedSyntenyTaskId.value = card.id
}

async function handleRender(forceDemo = false): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) {
    appStore.showNotification(t('studio.synteny.notify_need_two'), 'warning')
    return
  }
  loading.value = true
  try {
    const useSynTask = !forceDemo && sourceMode.value === 'synteny_task' && selectedSyntenyTaskId.value
    const useAsm = !forceDemo && sourceMode.value === 'assembly'
    renderResult.value = await studioApi.renderSynteny({
      mode: forceDemo ? (mode.value === 'nucleotide_ribbon' ? 'lovis4u' : mode.value) : mode.value,
      ribbon_style: ribbonStyle.value,
      track_order: trackOrder.value,
      synteny_task_id: useSynTask ? selectedSyntenyTaskId.value : undefined,
      assembly_task_ids: useAsm ? selectedAssemblyIds.value : [],
      fasta_paths: useAsm && prefilledFastaPaths.value.length > 0 ? prefilledFastaPaths.value : undefined,
      annotation_task_ids: !forceDemo && sourceMode.value === 'annotation' ? selectedTaskIds.value : [],
      gbk_paths: !forceDemo && sourceMode.value === 'annotation' && prefilledGbkPaths.value.length > 0 ? prefilledGbkPaths.value : undefined,
      use_demo: forceDemo,
      min_identity: minIdentity.value,
      auto_orient_and_order: autoOrientAndOrder.value,
      show_identity_labels: showIdentityLabels.value,
      show_labels: showLabels.value,
      palette: palette.value,
      title: title.value,
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    const orderWarning = renderResult.value?.metadata?.track_order_warning
    if (typeof orderWarning === 'string' && orderWarning.trim()) {
      appStore.showNotification(orderWarning, 'warning')
    } else {
      appStore.showNotification(t('studio.synteny.notify_success'), 'success')
    }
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
    <aside class="tool-sidebar synteny-sidebar">
      <div class="sec-head">
        <h3>{{ t('studio.synteny.title') }}</h3>
        <button type="button" class="btn-link" @click="handleRender(true)">{{ t('studio.common.load_demo') }}</button>
      </div>
      <p class="sec-desc">
        {{ t('studio.synteny.desc') }}
      </p>

      <div class="field">
        <label>数据来源</label>
        <BioTabs
          :model-value="sourceMode"
          :items="sourceModeTabs"
          variant="pill"
          aria-label="数据来源"
          @update:model-value="onSelectSourceMode"
        />
      </div>

      <!-- 来源 1：复用公共组件 SearchableSampleSelect 选择共线性任务 -->
      <div v-if="sourceMode === 'synteny_task'" class="field">
        <label>选择已完成的共线性分析记录</label>
        <SearchableSampleSelect
          display-mode="inline"
          :multiple="false"
          :model-value="selectedSyntenyTaskId"
          :options="syntenyCardItems"
          :compact="true"
          :show-sort="true"
          max-height="210px"
          search-placeholder="搜索共线性分析历史..."
          empty-text="暂无已完成共线性分析记录，请先在「组装分析 · 基因组共线性比较」运行或切换上方拼接/注释来源。"
          item-test-id="studio-synteny-task-card"
          @toggle="selectSyntenyCard"
        />
      </div>

      <!-- 来源 2：复用公共组件 SearchableSampleSelect 多选拼接历史记录 -->
      <div v-else-if="sourceMode === 'assembly'" class="field">
        <label>勾选 2–8 个拼接历史记录（已选 {{ selectedAssemblyIds.length + prefilledFastaPaths.length }} 个）</label>
        <SearchableSampleSelect
          display-mode="inline"
          :multiple="true"
          :options="assemblyCardItems"
          :selected-ids="selectedAssemblyIds"
          :compact="true"
          :show-sort="true"
          max-height="220px"
          :categories="bioCategories"
          :max-select="8"
          search-placeholder="搜索拼接任务名 / 引擎 / 类型..."
          empty-text="暂无已完成的基因组拼接记录。"
          item-test-id="studio-assembly-task-card"
          @toggle="toggleAssemblyCard"
        />
      </div>

      <!-- 来源 3：复用公共组件 SearchableSampleSelect 多选注释历史记录 -->
      <div v-else class="field">
        <label>{{ t('studio.synteny.select_label', { count: selectedTaskIds.length + prefilledGbkPaths.length }) }}</label>
        <SearchableSampleSelect
          display-mode="inline"
          :multiple="true"
          :options="annotationCardItems"
          :selected-ids="selectedTaskIds"
          :compact="true"
          :show-sort="true"
          max-height="220px"
          :categories="bioCategories"
          :max-select="8"
          search-placeholder="搜索注释任务名称..."
          :empty-text="t('studio.synteny.empty_tasks')"
          item-test-id="studio-annotation-task-card"
          @toggle="toggleTaskCard"
        />
      </div>

      <div v-if="sourceMode !== 'synteny_task' && orderedTracks.length > 0" class="field">
        <label>轨道顺序（拖拽或按键调整）</label>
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
            <span class="track-item-name" :title="`${trk.label}${trk.badge ? ' · ' + trk.badge : ''}`">
              {{ idx + 1 }}. {{ trk.label }}
              <small v-if="trk.badge" class="track-item-badge">{{ trk.badge }}</small>
            </span>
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
          <option value="nucleotide_ribbon">{{ t('studio.synteny.mode_nucleotide') }}</option>
          <option value="lovis4u" :disabled="sourceMode !== 'annotation'">{{ t('studio.synteny.mode_lovis4u') }}</option>
          <option value="clinker" :disabled="sourceMode !== 'annotation'">{{ t('studio.synteny.mode_clinker') }}</option>
        </select>
      </div>

      <div class="field">
        <label>{{ t('studio.synteny.ribbon_style_label') }}</label>
        <BioTabs
          :model-value="ribbonStyle"
          :items="ribbonStyleTabs"
          variant="pill"
          size="sm"
          :aria-label="t('studio.synteny.ribbon_style_label')"
          @update:model-value="onSelectRibbonStyle"
        />
      </div>

      <div class="field">
        <label>{{ t('studio.synteny.track_order_label') }}</label>
        <BioTabs
          :model-value="trackOrder"
          :items="trackOrderTabs"
          variant="pill"
          size="sm"
          :aria-label="t('studio.synteny.track_order_label')"
          @update:model-value="onSelectTrackOrder"
        />
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.common.palette') }}</label>
          <select v-model="palette" class="neo-select" data-testid="synteny-palette-select">
            <option value="nature">{{ t('studio.common.palette_nature') }}</option>
            <option value="lancet">{{ t('studio.common.palette_lancet') }}</option>
            <option value="okabe_ito">{{ t('studio.common.palette_okabe') }}</option>
            <option value="monochrome">{{ t('studio.common.palette_monochrome') }}</option>
          </select>
        </div>
        <div class="field">
          <label>{{ t('studio.common.dpi') }}</label>
          <select v-model.number="dpi" class="neo-select">
            <option :value="300">300 DPI</option>
            <option :value="600">600 DPI</option>
          </select>
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ mode === 'nucleotide_ribbon' ? '最低一致度 (%)' : t('studio.synteny.min_identity') }}</label>
          <input type="number" v-model.number="minIdentity" min="15" max="99" class="neo-input" />
        </div>
        <div class="field">
          <label>{{ t('studio.common.figure_title') }}</label>
          <input v-model="title" class="neo-input" />
        </div>
      </div>

      <label v-if="sourceMode === 'assembly'" class="chk">
        <input type="checkbox" v-model="autoOrientAndOrder" />
        <span>按首条参考基因组自动重排与翻转 Contigs</span>
      </label>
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
@import '../styles/studioToolCommon.css';
.synteny-sidebar {
  width: 364px;
  min-width: 332px;
  box-sizing: border-box;
  overflow-x: hidden;
}
.synteny-sidebar .field,
.synteny-sidebar .form-row {
  min-width: 0;
}
.synteny-sidebar .form-row {
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
}
.synteny-sidebar .neo-select,
.synteny-sidebar .neo-input {
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.track-item-badge {
  margin-left: 4px;
  font-size: 9.5px;
  font-weight: 500;
  color: var(--text-muted);
}
</style>
