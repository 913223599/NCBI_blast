<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, type CSSProperties } from 'vue'
import { BioEmptyState } from '../../../components/ui'
import { useI18n } from '../../../locales'
import { formatFileSize, isImagePreviewFormat, isPdfPreviewFormat } from '../../phylo/core/FigurePreviewHelper'
import { studioApi } from '../api/studioApi'
import type { StudioFigureFile, StudioRenderResponse } from '../types/studio'

const { t } = useI18n()
const MIN_SCALE = 0.08
const MAX_SCALE = 8.0

const props = defineProps<{
  result: StudioRenderResponse | null
  loading?: boolean
  emptyTitle?: string
  emptyDesc?: string
}>()

interface SnapshotEntry {
  id: string
  renderId: string
  title: string
  toolId: string
  createdAt: number
  isDemo: boolean
  thumbUrl: string
  result: StudioRenderResponse
}

const MAX_SNAPSHOTS = 6

const stageRef = ref<HTMLElement | null>(null)
const selectedFilename = ref<string | null>(null)
const version = ref<number>(Date.now())
const scale = ref<number>(1)
const tx = ref<number>(0)
const ty = ref<number>(0)
const naturalW = ref<number>(0)
const naturalH = ref<number>(0)
const isFitMode = ref<boolean>(true)
const imgLoading = ref<boolean>(false)
const loadError = ref<string>('')
const isDragging = ref<boolean>(false)

const snapshotHistory = ref<SnapshotEntry[]>([])
const replayedSnapshotId = ref<string | null>(null)
const compareSnapshotId = ref<string | null>(null)

let dragStartX = 0
let dragStartY = 0
let originTx = 0
let originTy = 0
let activePointerId: number | null = null
let resizeObserver: ResizeObserver | null = null

const displayedResult = computed<StudioRenderResponse | null>(() => {
  if (replayedSnapshotId.value) {
    const snap = snapshotHistory.value.find((item) => item.id === replayedSnapshotId.value)
    if (snap) return snap.result
  }
  return props.result
})

const compareSnapshot = computed<SnapshotEntry | null>(() => {
  if (!compareSnapshotId.value) return null
  return snapshotHistory.value.find((item) => item.id === compareSnapshotId.value) ?? null
})

const figures = computed<StudioFigureFile[]>(() => displayedResult.value?.figures ?? [])
const pngFile = computed(() => figures.value.find((f) => f.format.toLowerCase() === 'png') ?? null)
const svgFile = computed(() => figures.value.find((f) => f.format.toLowerCase() === 'svg') ?? null)

const activeFile = computed<StudioFigureFile | null>(() => {
  if (!figures.value.length) return null
  if (selectedFilename.value) {
    const found = figures.value.find((f) => f.filename === selectedFilename.value)
    if (found) return found
  }
  return pngFile.value ?? svgFile.value ?? figures.value[0] ?? null
})

const isImage = computed(() => (activeFile.value ? isImagePreviewFormat(activeFile.value.format) : false))
const isPdf = computed(() => (activeFile.value ? isPdfPreviewFormat(activeFile.value.format) : false))
const isDemoResult = computed(() => Boolean(displayedResult.value?.metadata?.is_demo))

const PREVIEW_MAX_DIM = 2400
const COMPARE_MAX_DIM = 1600
const THUMB_MAX_DIM = 160

const previewUrl = computed(() => {
  if (!displayedResult.value || !activeFile.value) return ''
  const isPng = activeFile.value.format.toLowerCase() === 'png'
  return studioApi.getFileUrl(displayedResult.value.render_id, activeFile.value.filename, {
    inline: true,
    cacheBust: version.value,
    maxDim: isPng ? PREVIEW_MAX_DIM : undefined,
  })
})

const compareCurrentUrl = computed(() => {
  if (!displayedResult.value || !activeFile.value) return ''
  const isPng = activeFile.value.format.toLowerCase() === 'png'
  return studioApi.getFileUrl(displayedResult.value.render_id, activeFile.value.filename, {
    inline: true,
    cacheBust: version.value,
    maxDim: isPng ? COMPARE_MAX_DIM : undefined,
  })
})

const displayResolution = computed(() => {
  const fw = activeFile.value?.width
  const fh = activeFile.value?.height
  if (typeof fw === 'number' && fw > 0 && typeof fh === 'number' && fh > 0) {
    return `${fw} x ${fh} px`
  }
  if (naturalW.value > 0 && naturalH.value > 0) {
    return `${naturalW.value} x ${naturalH.value} px`
  }
  return ''
})

const imgStyle = computed<CSSProperties>(() => {
  const base: CSSProperties = {
    transform: `translate(${tx.value}px, ${ty.value}px) scale(${scale.value})`,
    transformOrigin: '0 0',
  }
  if (naturalW.value > 0 && naturalH.value > 0) {
    base.width = `${naturalW.value}px`
    base.height = `${naturalH.value}px`
  }
  return base
})

const zoomPercent = computed(() => Math.round(scale.value * 100))

function clampScale(val: number): number {
  return Math.max(MIN_SCALE, Math.min(MAX_SCALE, val))
}

function fitToStage(): void {
  const stageEl = stageRef.value
  if (!stageEl || naturalW.value <= 0 || naturalH.value <= 0) return
  const sw = stageEl.clientWidth
  const sh = stageEl.clientHeight
  if (!sw || !sh) return
  const pad = 28
  const availW = Math.max(80, sw - pad * 2)
  const availH = Math.max(80, sh - pad * 2)
  const fit = Math.min(availW / naturalW.value, availH / naturalH.value, 2.0)
  scale.value = clampScale(fit)
  tx.value = (sw - naturalW.value * scale.value) / 2
  ty.value = (sh - naturalH.value * scale.value) / 2
  isFitMode.value = true
}

function zoomToActual(): void {
  const stageEl = stageRef.value
  if (!stageEl || naturalW.value <= 0 || naturalH.value <= 0) return
  scale.value = 1
  tx.value = (stageEl.clientWidth - naturalW.value) / 2
  ty.value = (stageEl.clientHeight - naturalH.value) / 2
  isFitMode.value = false
}

function toggleFitOrActual(): void {
  if (!isImage.value || naturalW.value <= 0) return
  if (isFitMode.value) zoomToActual()
  else fitToStage()
}

function zoomAtClientPoint(factor: number, clientX: number, clientY: number): void {
  const stageEl = stageRef.value
  if (!stageEl || !isImage.value) return
  const rect = stageEl.getBoundingClientRect()
  const px = clientX - rect.left
  const py = clientY - rect.top
  const next = clampScale(scale.value * factor)
  const ratio = next / scale.value
  tx.value = px - (px - tx.value) * ratio
  ty.value = py - (py - ty.value) * ratio
  scale.value = next
  isFitMode.value = false
}

function zoomByCenter(factor: number): void {
  const stageEl = stageRef.value
  if (!stageEl) return
  const rect = stageEl.getBoundingClientRect()
  zoomAtClientPoint(factor, rect.left + rect.width / 2, rect.top + rect.height / 2)
}

function onWheel(e: WheelEvent): void {
  if (!isImage.value || imgLoading.value || loadError.value) return
  zoomAtClientPoint(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX, e.clientY)
}

function onPointerDown(e: PointerEvent): void {
  if (!isImage.value || e.button !== 0 || imgLoading.value || loadError.value) return
  const stageEl = stageRef.value
  if (!stageEl) return
  activePointerId = e.pointerId
  dragStartX = e.clientX
  dragStartY = e.clientY
  originTx = tx.value
  originTy = ty.value
  isDragging.value = true
  stageEl.setPointerCapture(e.pointerId)
}

function onPointerMove(e: PointerEvent): void {
  if (!isDragging.value || activePointerId !== e.pointerId) return
  tx.value = originTx + (e.clientX - dragStartX)
  ty.value = originTy + (e.clientY - dragStartY)
  isFitMode.value = false
}

function onPointerUp(e: PointerEvent): void {
  if (activePointerId !== e.pointerId) return
  const stageEl = stageRef.value
  if (stageEl && stageEl.hasPointerCapture(e.pointerId)) {
    stageEl.releasePointerCapture(e.pointerId)
  }
  activePointerId = null
  isDragging.value = false
}

function onImageLoad(e: Event): void {
  const img = e.target as HTMLImageElement | null
  if (!img) return
  naturalW.value = img.naturalWidth || img.clientWidth || 1200
  naturalH.value = img.naturalHeight || img.clientHeight || 800
  imgLoading.value = false
  loadError.value = ''
  fitToStage()
}

function onImageError(): void {
  imgLoading.value = false
  loadError.value = t('studio.stage.img_error')
}

function downloadFile(fname: string): void {
  if (!displayedResult.value) return
  window.open(studioApi.getFileUrl(displayedResult.value.render_id, fname), '_blank', 'noopener,noreferrer')
}

function recordSnapshot(res: StudioRenderResponse): void {
  if (!res.render_id || !res.figures.length) return
  const preview =
    res.figures.find((f) => f.format.toLowerCase() === 'png') ??
    res.figures.find((f) => f.format.toLowerCase() === 'svg') ??
    res.figures[0]
  if (!preview) return
  const entry: SnapshotEntry = {
    id: `${res.render_id}_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
    renderId: res.render_id,
    title: res.title || res.tool_id || res.render_id,
    toolId: res.tool_id,
    createdAt: res.created_at || Date.now(),
    isDemo: Boolean(res.metadata?.is_demo),
    thumbUrl: studioApi.getFileUrl(res.render_id, preview.filename, {
      inline: true,
      maxDim: preview.format.toLowerCase() === 'png' ? THUMB_MAX_DIM : undefined,
    }),
    result: res,
  }
  const deduped = snapshotHistory.value.filter((item) => item.renderId !== res.render_id)
  snapshotHistory.value = [entry, ...deduped].slice(0, MAX_SNAPSHOTS)
}

function selectSnapshot(snap: SnapshotEntry): void {
  replayedSnapshotId.value = snap.id
  selectedFilename.value = null
  version.value = Date.now()
}

function toggleCompareSnapshot(snapId: string): void {
  compareSnapshotId.value = compareSnapshotId.value === snapId ? null : snapId
}

function clearSnapshots(): void {
  snapshotHistory.value = []
  replayedSnapshotId.value = null
  compareSnapshotId.value = null
}

watch(
  () => props.result,
  (nextRes) => {
    replayedSnapshotId.value = null
    selectedFilename.value = pngFile.value?.filename ?? svgFile.value?.filename ?? null
    version.value = Date.now()
    if (nextRes) {
      recordSnapshot(nextRes)
    }
  },
  { immediate: true }
)

watch(
  previewUrl,
  (url) => {
    naturalW.value = 0
    naturalH.value = 0
    loadError.value = ''
    isFitMode.value = true
    imgLoading.value = Boolean(url && isImage.value)
  },
  { immediate: true }
)

onMounted(() => {
  if (stageRef.value && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      if (isFitMode.value && naturalW.value > 0 && naturalH.value > 0) {
        fitToStage()
      }
    })
    resizeObserver.observe(stageRef.value)
  }
})

onUnmounted(() => {
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
})
</script>

<template>
  <div class="studio-stage-wrap">
    <div class="stage-toolbar">
      <div class="tb-left">
        <div v-if="pngFile || svgFile" class="fmt-switch">
          <button
            v-if="pngFile"
            type="button"
            class="fmt-btn"
            :class="{ active: activeFile?.filename === pngFile.filename }"
            @click="selectedFilename = pngFile.filename"
          >
            {{ t('studio.stage.png_btn') }}
          </button>
          <button
            v-if="svgFile"
            type="button"
            class="fmt-btn"
            :class="{ active: activeFile?.filename === svgFile.filename }"
            @click="selectedFilename = svgFile.filename"
          >
            {{ t('studio.stage.svg_btn') }}
          </button>
        </div>
        <span v-else class="tb-title-muted">{{ t('studio.stage.title_muted') }}</span>
      </div>

      <div class="tb-right">
        <template v-if="activeFile && isImage">
          <button type="button" class="tb-btn" :disabled="imgLoading" @click="zoomByCenter(0.83)">{{ t('studio.stage.zoom_out') }}</button>
          <span class="zoom-readout">{{ zoomPercent }}%</span>
          <button type="button" class="tb-btn" :disabled="imgLoading" @click="zoomByCenter(1.2)">{{ t('studio.stage.zoom_in') }}</button>
          <button type="button" class="tb-btn" :disabled="imgLoading" @click="fitToStage">{{ t('studio.stage.fit_window') }}</button>
          <button type="button" class="tb-btn" :disabled="imgLoading" @click="zoomToActual">100%</button>
          <span class="tb-sep"></span>
        </template>

        <button
          v-for="f in figures"
          :key="f.filename"
          type="button"
          class="tb-btn dl-btn"
          :title="t('studio.stage.download_title', { filename: f.filename, size: formatFileSize(f.size_bytes) })"
          @click="downloadFile(f.filename)"
        >
          {{ t('studio.stage.download_fmt', { format: f.format.toUpperCase() }) }}
        </button>
      </div>
    </div>

    <div
      ref="stageRef"
      class="preview-stage"
      :class="{ dragging: isDragging, 'is-image': isImage && Boolean(activeFile) }"
      @wheel.prevent="onWheel"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="onPointerUp"
      @dblclick="toggleFitOrActual"
    >
      <div v-if="isDemoResult" class="demo-watermark" data-testid="studio-demo-watermark">
        演示数据 (DEMO) — 仅供排版体验，切勿用于科研论文
      </div>
      <div v-if="loading" class="stage-overlay">
        <div class="overlay-card">{{ t('studio.stage.rendering_overlay') }}</div>
      </div>

      <div v-else-if="compareSnapshot && activeFile && isImage" class="compare-grid" data-testid="studio-compare-view">
        <div class="compare-pane">
          <div class="compare-pane-head">
            <span>当前视图 · {{ displayedResult?.title || displayedResult?.render_id }}</span>
            <span class="compare-badge">{{ activeFile.format.toUpperCase() }}</span>
          </div>
          <div class="compare-img-box">
            <img :src="compareCurrentUrl" :alt="activeFile.filename" class="compare-img" />
          </div>
        </div>
        <div class="compare-pane">
          <div class="compare-pane-head">
            <span>对比快照 · {{ compareSnapshot.title }}</span>
            <button type="button" class="compare-close-btn" @click="compareSnapshotId = null">退出对比</button>
          </div>
          <div class="compare-img-box">
            <img :src="compareSnapshot.thumbUrl" :alt="compareSnapshot.title" class="compare-img" />
          </div>
        </div>
      </div>

      <template v-else-if="activeFile && isImage">
        <img
          v-show="!loadError"
          :key="previewUrl"
          :src="previewUrl"
          :alt="activeFile.filename"
          draggable="false"
          class="preview-img"
          :style="imgStyle"
          @load="onImageLoad"
          @error="onImageError"
        />
        <div v-if="imgLoading" class="stage-overlay">
          <div class="overlay-card">{{ t('studio.stage.img_loading') }}</div>
        </div>
        <div v-if="loadError" class="stage-overlay">
          <div class="overlay-card">
            <div class="err-title">{{ loadError }}</div>
            <button type="button" class="tb-btn" @click="version = Date.now()">{{ t('studio.stage.retry') }}</button>
          </div>
        </div>
      </template>

      <iframe
        v-else-if="activeFile && isPdf"
        :key="previewUrl"
        :src="previewUrl"
        class="pdf-frame"
        :title="t('studio.stage.pdf_title')"
      />

      <div v-else class="stage-overlay">
        <div class="overlay-card empty-card">
          <BioEmptyState
            :title="emptyTitle || t('studio.stage.empty_title')"
            :description="emptyDesc || t('studio.stage.empty_desc')"
            :compact="true"
            icon="search"
          />
        </div>
      </div>
    </div>

    <!-- 出图快照对比历史条 (最多保留最近 6 次渲染) -->
    <div v-if="snapshotHistory.length > 0" class="snapshot-history-bar" data-testid="studio-snapshot-bar">
      <div class="snap-bar-left">
        <span class="snap-bar-title">快照历史 ({{ snapshotHistory.length }}/6)</span>
        <div class="snap-list">
          <div
            v-for="snap in snapshotHistory"
            :key="snap.id"
            class="snap-chip"
            :class="{
              active: (replayedSnapshotId && replayedSnapshotId === snap.id) || (!replayedSnapshotId && props.result?.render_id === snap.renderId),
              compared: compareSnapshotId === snap.id,
            }"
            :data-testid="`snapshot-item-${snap.renderId}`"
          >
            <button
              type="button"
              class="snap-main-btn"
              :title="`回放 ${snap.title}`"
              @click="selectSnapshot(snap)"
            >
              <img :src="snap.thumbUrl" :alt="snap.title" class="snap-thumb" />
              <span class="snap-meta">
                <span class="snap-name">{{ snap.title }}</span>
                <span v-if="snap.isDemo" class="snap-demo-tag">DEMO</span>
              </span>
            </button>
            <button
              type="button"
              class="snap-cmp-btn"
              :class="{ active: compareSnapshotId === snap.id }"
              :data-testid="`snapshot-compare-${snap.renderId}`"
              @click="toggleCompareSnapshot(snap.id)"
            >
              {{ compareSnapshotId === snap.id ? '取消对比' : '对比' }}
            </button>
          </div>
        </div>
      </div>
      <button type="button" class="snap-clear-btn" data-testid="snapshot-clear-btn" @click="clearSnapshots">
        清空
      </button>
    </div>

    <div v-if="activeFile" class="stage-statusbar">
      <div class="meta-left">
        <span class="meta-name">{{ activeFile.filename }}</span>
        <span class="meta-sep">|</span>
        <span>{{ activeFile.format.toUpperCase() }}</span>
        <span class="meta-sep">|</span>
        <span>{{ formatFileSize(activeFile.size_bytes) }}</span>
        <template v-if="displayResolution">
          <span class="meta-sep">|</span>
          <span>{{ displayResolution }}</span>
        </template>
      </div>
      <div class="meta-hint">{{ t('studio.stage.hint') }}</div>
    </div>
  </div>
</template>

<style scoped>
.studio-stage-wrap { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; background: #e2e8f0; isolation: isolate; contain: layout paint; }
.stage-toolbar { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 8px 14px; background: #fff; border-bottom: 1px solid #cbd5e1; flex-wrap: wrap; }
.tb-left, .tb-right { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.tb-title-muted { font-size: 12px; font-weight: 700; color: #475569; }
.fmt-switch { display: inline-flex; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden; background: #f8fafc; }
.fmt-btn { border: none; background: transparent; padding: 4px 10px; font-size: 11px; font-weight: 600; color: #475569; cursor: pointer; }
.fmt-btn.active { background: #0f172a; color: #ffffff; }
.tb-btn { padding: 4px 9px; border: 1px solid #cbd5e1; border-radius: 6px; background: #ffffff; color: #334155; font-size: 11px; font-weight: 600; cursor: pointer; }
.tb-btn:hover:not(:disabled) { border-color: #2563eb; color: #2563eb; background: #eff6ff; }
.tb-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.tb-btn.dl-btn { border-color: #99f6e4; background: #f0fdfa; color: #0f766e; }
.tb-btn.dl-btn:hover { border-color: #0f766e; background: #ccfbf1; color: #115e59; }
.tb-sep { width: 1px; height: 16px; background: #cbd5e1; margin: 0 2px; }
.zoom-readout { min-width: 44px; text-align: center; font-size: 11px; font-weight: 700; color: #334155; font-variant-numeric: tabular-nums; }
.preview-stage { position: relative; flex: 1; min-height: 0; overflow: hidden; isolation: isolate; contain: layout paint; background-color: #e2e8f0; background-image: radial-gradient(#cbd5e1 1px, transparent 1px); background-size: 16px 16px; user-select: none; }
.preview-stage.is-image { cursor: grab; }
.preview-stage.is-image.dragging { cursor: grabbing; }
.demo-watermark { position: absolute; top: 12px; left: 50%; transform: translateX(-50%); z-index: 20; background: rgba(217, 119, 6, 0.94); color: #ffffff; padding: 6px 14px; border-radius: 6px; font-size: 12px; font-weight: 700; box-shadow: 0 4px 12px rgba(15, 23, 42, 0.18); pointer-events: none; white-space: nowrap; }
.preview-img { position: absolute; top: 0; left: 0; display: block; max-width: none; max-height: none; background: #fff; box-shadow: 0 10px 30px rgba(15, 23, 42, 0.16); border-radius: 2px; }
.pdf-frame { width: 100%; height: 100%; border: none; background: #fff; }
.stage-overlay { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; pointer-events: auto; }
.overlay-card { background: rgba(255, 255, 255, 0.96); border: 1px solid #cbd5e1; border-radius: 10px; padding: 20px 26px; box-shadow: 0 8px 24px rgba(15, 23, 42, 0.1); display: flex; flex-direction: column; align-items: center; gap: 10px; font-size: 13px; color: #334155; }
.empty-card { max-width: 460px; text-align: center; }
.empty-title { font-size: 15px; font-weight: 700; color: #0f172a; }
.empty-desc { font-size: 12px; color: #64748b; line-height: 1.6; }
.err-title { font-weight: 700; color: #0f172a; }
.stage-statusbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 5px 14px; background: #f8fafc; border-top: 1px solid #cbd5e1; font-size: 11px; color: #475569; flex-wrap: wrap; }
.meta-left { display: flex; align-items: center; gap: 6px; }
.meta-name { font-family: monospace; font-weight: 600; color: #0f172a; }
.meta-sep { color: #cbd5e1; }
.meta-hint { color: #64748b; }
.compare-grid { position: absolute; inset: 0; display: grid; grid-template-columns: 1fr 1fr; gap: 10px; padding: 12px; background: #cbd5e1; }
.compare-pane { display: flex; flex-direction: column; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; overflow: hidden; min-height: 0; }
.compare-pane-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 6px 10px; background: #f8fafc; border-bottom: 1px solid #e2e8f0; font-size: 11px; font-weight: 700; color: #0f172a; }
.compare-badge { font-size: 10px; padding: 1px 6px; border-radius: 4px; background: #dbeafe; color: #1d4ed8; }
.compare-close-btn { border: 1px solid #cbd5e1; background: #ffffff; color: #334155; border-radius: 4px; font-size: 10.5px; padding: 2px 7px; cursor: pointer; }
.compare-img-box { flex: 1; display: flex; align-items: center; justify-content: center; padding: 10px; overflow: auto; background: #f8fafc; }
.compare-img { max-width: 100%; max-height: 100%; object-fit: contain; background: #ffffff; box-shadow: 0 4px 12px rgba(15, 23, 42, 0.1); }
.snapshot-history-bar { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 6px 12px; background: #ffffff; border-top: 1px solid #cbd5e1; overflow-x: auto; }
.snap-bar-left { display: flex; align-items: center; gap: 8px; min-width: 0; }
.snap-bar-title { font-size: 11px; font-weight: 700; color: #475569; white-space: nowrap; }
.snap-list { display: flex; align-items: center; gap: 6px; overflow-x: auto; }
.snap-chip { display: inline-flex; align-items: center; gap: 4px; padding: 3px 5px; border: 1px solid #cbd5e1; border-radius: 6px; background: #f8fafc; flex-shrink: 0; }
.snap-chip.active { border-color: #2563eb; background: #eff6ff; }
.snap-chip.compared { border-color: #0f766e; background: #f0fdfa; }
.snap-main-btn { display: inline-flex; align-items: center; gap: 5px; border: none; background: transparent; padding: 0; cursor: pointer; text-align: left; }
.snap-thumb { width: 28px; height: 22px; object-fit: cover; border-radius: 3px; border: 1px solid #e2e8f0; background: #ffffff; }
.snap-meta { display: inline-flex; align-items: center; gap: 4px; }
.snap-name { max-width: 110px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 10.5px; font-weight: 600; color: #1e293b; }
.snap-demo-tag { font-size: 9px; font-weight: 700; padding: 1px 4px; border-radius: 3px; background: #fef3c7; color: #b45309; }
.snap-cmp-btn { border: 1px solid #cbd5e1; background: #ffffff; color: #475569; border-radius: 4px; font-size: 10px; font-weight: 600; padding: 2px 5px; cursor: pointer; }
.snap-cmp-btn.active { background: #0f766e; border-color: #0f766e; color: #ffffff; }
.snap-clear-btn { border: 1px solid #cbd5e1; background: #f8fafc; color: #475569; border-radius: 5px; font-size: 10.5px; font-weight: 600; padding: 3px 8px; cursor: pointer; flex-shrink: 0; }
.snap-clear-btn:hover { background: #fef2f2; color: #dc2626; border-color: #fecaca; }
</style>
