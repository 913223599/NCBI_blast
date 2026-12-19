<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { phyloApi } from '../api/phyloApi'
import { useStagePanZoom } from '../composables/useStagePanZoom'
import {
  formatFileSize,
  groupPublicationFiguresByLayout,
  isImagePreviewFormat,
  isPdfPreviewFormat,
  type PublicationLayoutGroup,
} from '../core/FigurePreviewHelper'
import { usePhyloStore } from '../stores/usePhyloStore'
import type { ItolPullResponse, PublicationFigureItem } from '../types/phylo'

const store = usePhyloStore()

const stageRef = ref<HTMLElement | null>(null)
const isLoading = ref(false)
const loadError = ref('')

const layoutGroups = computed<PublicationLayoutGroup[]>(() =>
  groupPublicationFiguresByLayout(store.availablePublicationFigures)
)
const itolExports = computed<ItolPullResponse[]>(() => store.availableItolExports)

interface ResolvedTarget {
  kind: 'publication' | 'itol'
  filename: string
  format: string
  sizeBytes: number
  label: string
  group: PublicationLayoutGroup | null
}

const activeTarget = computed<ResolvedTarget | null>(() => {
  const fname = store.previewFigureFilename
  if (fname) {
    for (const grp of layoutGroups.value) {
      const hit = grp.formats.find((f) => f.filename === fname)
      if (hit) {
        return {
          kind: 'publication',
          filename: hit.filename,
          format: hit.format,
          sizeBytes: hit.size_bytes,
          label: grp.label,
          group: grp,
        }
      }
    }
    const itolHit = itolExports.value.find((it) => it.filename === fname)
    if (itolHit) {
      return {
        kind: 'itol',
        filename: itolHit.filename,
        format: itolHit.format,
        sizeBytes: itolHit.size_bytes,
        label: `iTOL: ${itolHit.filename}`,
        group: null,
      }
    }
  }

  const fallbackGrp = layoutGroups.value[0]
  if (fallbackGrp?.preferredPreview) {
    const item = fallbackGrp.preferredPreview
    return {
      kind: 'publication',
      filename: item.filename,
      format: item.format,
      sizeBytes: item.size_bytes,
      label: fallbackGrp.label,
      group: fallbackGrp,
    }
  }
  const fallbackItol = itolExports.value[0]
  if (fallbackItol) {
    return {
      kind: 'itol',
      filename: fallbackItol.filename,
      format: fallbackItol.format,
      sizeBytes: fallbackItol.size_bytes,
      label: `iTOL: ${fallbackItol.filename}`,
      group: null,
    }
  }
  return null
})

const activeFormat = computed(() => activeTarget.value?.format.toLowerCase() ?? '')
const isImageTarget = computed(() => isImagePreviewFormat(activeFormat.value))
const isPdfTarget = computed(() => isPdfPreviewFormat(activeFormat.value))

const previewUrl = computed(() => {
  if (!store.currentJob || !activeTarget.value) return ''
  return phyloApi.getFigureUrl(store.currentJob.job_id, activeTarget.value.filename, {
    inline: true,
    cacheBust: store.figurePreviewVersion,
  })
})

const panZoom = useStagePanZoom(stageRef, isImageTarget, isLoading, loadError)

function onImageLoad(e: Event): void {
  const img = e.target as HTMLImageElement | null
  if (!img) return
  isLoading.value = false
  loadError.value = ''
  panZoom.setNaturalSize(img.naturalWidth || img.clientWidth || 1200, img.naturalHeight || img.clientHeight || 800)
}

function onImageError(): void {
  isLoading.value = false
  loadError.value = '图件加载失败，请检查服务状态或重试。'
}

function switchGroup(group: PublicationLayoutGroup): void {
  const currentFmt = activeTarget.value?.format.toLowerCase()
  const matched = currentFmt
    ? group.formats.find((f) => f.format.toLowerCase() === currentFmt && isImagePreviewFormat(f.format))
    : undefined
  const target = matched ?? group.preferredPreview
  if (target) {
    store.openFigurePreview(target.filename)
  }
}

function switchSourceFormat(item: PublicationFigureItem | null): void {
  if (item) {
    store.openFigurePreview(item.filename)
  }
}

function isGroupSelected(group: PublicationLayoutGroup): boolean {
  return activeTarget.value?.kind === 'publication' && activeTarget.value.group?.layout === group.layout
}

function downloadFile(filename: string): void {
  if (!store.currentJob) return
  window.open(phyloApi.getFigureUrl(store.currentJob.job_id, filename), '_blank', 'noopener,noreferrer')
}

async function handleRerender(): Promise<void> {
  await store.renderPublicationWithCurrentStyle(true)
}

watch(
  previewUrl,
  (url) => {
    panZoom.resetStage()
    loadError.value = ''
    isLoading.value = Boolean(url && isImageTarget.value)
  },
  { immediate: true }
)
</script>

<template>
  <div class="pub-preview-wrap">
    <div class="pub-subbar">
      <div class="subbar-left">
        <button
          v-for="grp in layoutGroups"
          :key="grp.layout"
          type="button"
          class="pill-btn"
          :class="{ active: isGroupSelected(grp) }"
          @click="switchGroup(grp)"
        >
          {{ grp.label }}
        </button>
        <button
          v-for="item in itolExports"
          :key="item.filename"
          type="button"
          class="pill-btn itol-pill"
          :class="{ active: activeTarget?.filename === item.filename }"
          :title="item.filename"
          @click="store.openFigurePreview(item.filename)"
        >
          iTOL · {{ item.format.toUpperCase() }}
        </button>

        <template v-if="activeTarget?.group && (activeTarget.group.previewPng || activeTarget.group.previewSvg)">
          <span class="sub-sep"></span>
          <div class="fmt-switch" title="切换预览渲染源">
            <button
              v-if="activeTarget.group.previewPng"
              type="button"
              class="fmt-btn"
              :class="{ active: activeTarget.filename === activeTarget.group.previewPng.filename }"
              @click="switchSourceFormat(activeTarget.group.previewPng)"
            >
              PNG
            </button>
            <button
              v-if="activeTarget.group.previewSvg"
              type="button"
              class="fmt-btn"
              :class="{ active: activeTarget.filename === activeTarget.group.previewSvg.filename }"
              @click="switchSourceFormat(activeTarget.group.previewSvg)"
            >
              SVG 矢量
            </button>
          </div>
        </template>
      </div>

      <div class="subbar-right">
        <template v-if="isImageTarget">
          <button type="button" class="tb-btn" :disabled="isLoading" @click="panZoom.zoomByCenter(0.83)">
            缩小
          </button>
          <span class="zoom-readout">{{ panZoom.zoomPercent.value }}%</span>
          <button type="button" class="tb-btn" :disabled="isLoading" @click="panZoom.zoomByCenter(1.2)">
            放大
          </button>
          <button type="button" class="tb-btn" :disabled="isLoading" @click="panZoom.fitToStage()">
            适应窗口
          </button>
          <button type="button" class="tb-btn" :disabled="isLoading" @click="panZoom.zoomToActual()">
            100%
          </button>
          <span class="sub-sep"></span>
        </template>

        <template v-if="activeTarget?.group">
          <button
            v-for="fmt in activeTarget.group.formats"
            :key="fmt.filename"
            type="button"
            class="tb-btn dl-btn"
            :title="`下载 ${fmt.filename} (${formatFileSize(fmt.size_bytes)})`"
            @click="downloadFile(fmt.filename)"
          >
            下载 {{ fmt.format.toUpperCase() }}
          </button>
        </template>
        <button
          v-else-if="activeTarget"
          type="button"
          class="tb-btn dl-btn"
          @click="downloadFile(activeTarget.filename)"
        >
          下载 {{ activeTarget.format.toUpperCase() }}
        </button>

        <button type="button" class="tb-btn" @click="store.closeFigurePreview()">
          返回交互编辑
        </button>
      </div>
    </div>

    <!-- 单一样式源变动提示栏：提示按新样式重新渲染，绝不做假联动 -->
    <div v-if="store.isPublicationStale" class="stale-banner" data-testid="pub-stale-banner">
      <span>左侧样式或树拓扑已更新，当前预览为旧版图件。</span>
      <button
        type="button"
        class="btn-rerender"
        :disabled="store.isRenderingPublication"
        data-testid="pub-rerender-btn"
        @click="handleRerender"
      >
        {{ store.isRenderingPublication ? '正在重新渲染...' : '按当前样式重新渲染' }}
      </button>
    </div>

    <div
      v-if="activeTarget"
      ref="stageRef"
      class="preview-stage"
      :class="{ dragging: panZoom.isDragging.value, 'is-image': isImageTarget }"
      @wheel.prevent="panZoom.onWheel"
      @pointerdown="panZoom.onPointerDown"
      @pointermove="panZoom.onPointerMove"
      @pointerup="panZoom.onPointerUp"
      @pointercancel="panZoom.onPointerUp"
      @dblclick="panZoom.toggleFitOrActual"
    >
      <template v-if="isImageTarget">
        <img
          v-show="!loadError"
          :key="previewUrl"
          :src="previewUrl"
          :alt="activeTarget.filename"
          draggable="false"
          class="preview-img"
          :style="panZoom.imgStyle.value"
          @load="onImageLoad"
          @error="onImageError"
        />

        <div v-if="isLoading" class="stage-overlay">
          <div class="overlay-card">正在加载图件...</div>
        </div>

        <div v-if="loadError" class="stage-overlay">
          <div class="overlay-card">
            <div class="err-title">{{ loadError }}</div>
            <button type="button" class="tb-btn" @click="store.refreshFigurePreviewVersion()">
              重试加载
            </button>
          </div>
        </div>
      </template>

      <iframe
        v-else-if="isPdfTarget"
        :key="previewUrl"
        :src="previewUrl"
        class="pdf-frame"
        title="PDF 预览"
      />

      <div v-else class="stage-overlay">
        <div class="overlay-card">
          <div class="err-title">当前格式 ({{ activeTarget.format.toUpperCase() }}) 暂不支持网页内直接预览</div>
          <button type="button" class="tb-btn dl-btn" @click="downloadFile(activeTarget.filename)">
            下载查看 ({{ activeTarget.filename }})
          </button>
        </div>
      </div>
    </div>

    <div v-else class="stage-overlay static-empty">
      <div class="overlay-card">
        <div class="err-title">暂无可预览图件</div>
        <div class="empty-sub">请先在左侧「高清出图」分页生成矢量图件。</div>
      </div>
    </div>

    <div v-if="activeTarget" class="pub-statusbar">
      <div class="status-meta">
        <span class="meta-name">{{ activeTarget.filename }}</span>
        <span class="meta-sep">|</span>
        <span>{{ activeTarget.format.toUpperCase() }}</span>
        <span class="meta-sep">|</span>
        <span>{{ formatFileSize(activeTarget.sizeBytes) }}</span>
        <template v-if="panZoom.naturalW.value > 0 && panZoom.naturalH.value > 0">
          <span class="meta-sep">|</span>
          <span>{{ panZoom.naturalW.value }} × {{ panZoom.naturalH.value }} px</span>
        </template>
      </div>
      <div class="status-hint">
        {{
          isImageTarget
            ? '滚轮缩放 · 左键拖拽平移 · 双击切换适应/100%'
            : '可使用上方工具栏切换版式或下载文件'
        }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.pub-preview-wrap { flex: 1; display: flex; flex-direction: column; min-height: 0; background: #e2e8f0; position: relative; }
.pub-subbar { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 7px 14px; background: #ffffff; border-bottom: 1px solid #cbd5e1; flex-wrap: wrap; }
.subbar-left, .subbar-right { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.pill-btn { padding: 4px 10px; border-radius: 999px; border: 1px solid #cbd5e1; background: #f8fafc; color: #334155; font-size: 11px; font-weight: 600; cursor: pointer; }
.pill-btn:hover { border-color: #0f766e; color: #0f766e; }
.pill-btn.active { background: #0f766e; border-color: #0f766e; color: #ffffff; }
.pill-btn.itol-pill.active { background: #2563eb; border-color: #2563eb; }
.sub-sep { width: 1px; height: 16px; background: #cbd5e1; margin: 0 2px; }
.fmt-switch { display: inline-flex; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden; background: #f8fafc; }
.fmt-btn { border: none; background: transparent; padding: 4px 8px; font-size: 11px; font-weight: 600; color: #475569; cursor: pointer; }
.fmt-btn.active { background: #0f172a; color: #ffffff; }
.tb-btn { padding: 4px 9px; border: 1px solid #cbd5e1; border-radius: 6px; background: #ffffff; color: #334155; font-size: 11px; font-weight: 600; cursor: pointer; }
.tb-btn:hover:not(:disabled) { border-color: #2563eb; color: #2563eb; background: #eff6ff; }
.tb-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.tb-btn.dl-btn { border-color: #99f6e4; background: #f0fdfa; color: #0f766e; }
.tb-btn.dl-btn:hover { border-color: #0f766e; background: #ccfbf1; color: #115e59; }
.zoom-readout { min-width: 44px; text-align: center; font-size: 11px; font-weight: 700; color: #334155; font-variant-numeric: tabular-nums; }
.stale-banner { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 6px 14px; background: #eff6ff; border-bottom: 1px solid #bfdbfe; font-size: 12px; color: #1e40af; }
.btn-rerender { padding: 4px 10px; border: none; border-radius: 6px; background: #2563eb; color: #ffffff; font-size: 11px; font-weight: 700; cursor: pointer; white-space: nowrap; }
.btn-rerender:hover:not(:disabled) { background: #1d4ed8; }
.btn-rerender:disabled { opacity: 0.6; cursor: not-allowed; }
.preview-stage { position: relative; flex: 1; min-height: 0; overflow: hidden; background-color: #e2e8f0; background-image: radial-gradient(#cbd5e1 1px, transparent 1px); background-size: 16px 16px; user-select: none; }
.preview-stage.is-image { cursor: grab; }
.preview-stage.is-image.dragging { cursor: grabbing; }
.preview-img { position: absolute; top: 0; left: 0; display: block; max-width: none; max-height: none; background: #ffffff; box-shadow: 0 10px 30px rgba(15, 23, 42, 0.16); border-radius: 2px; will-change: transform; }
.pdf-frame { width: 100%; height: 100%; border: none; background: #ffffff; }
.stage-overlay { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; pointer-events: auto; }
.stage-overlay.static-empty { position: relative; flex: 1; }
.overlay-card { background: rgba(255, 255, 255, 0.96); border: 1px solid #cbd5e1; border-radius: 10px; padding: 18px 24px; box-shadow: 0 8px 24px rgba(15, 23, 42, 0.1); display: flex; flex-direction: column; align-items: center; gap: 10px; font-size: 13px; color: #334155; }
.err-title { font-weight: 700; color: #0f172a; }
.empty-sub { font-size: 12px; color: #64748b; }
.pub-statusbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 5px 14px; background: #f8fafc; border-top: 1px solid #cbd5e1; font-size: 11px; color: #475569; flex-wrap: wrap; }
.status-meta { display: flex; align-items: center; gap: 6px; }
.meta-name { font-family: monospace; font-weight: 600; color: #0f172a; }
.meta-sep { color: #cbd5e1; }
.status-hint { color: #64748b; }
</style>
