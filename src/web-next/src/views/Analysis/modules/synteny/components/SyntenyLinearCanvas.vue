<script setup lang="ts">
/**
 * SyntenyLinearCanvas - 交互式多基因组线性共线性丝带视图
 * 复用 genomeTrackKernel 坐标比例尺、基因箭头、功能色板、Ctrl+滚轮缩放与 SVG/PNG 导出原语。
 */
import { computed, ref } from 'vue'
import {
  buildLinearArrowPath,
  calculateNiceTickStep,
  createLinearScale,
  exportSvgElement,
  formatLength,
  formatTickLabel,
  getFeatureColor,
  shouldHandleWheelZoom,
} from '../../../../../utils/genomeTrackKernel'
import type {
  SyntenyBlock,
  SyntenyFeature,
  SyntenyGenomeTrack,
  SyntenyResult,
} from '../types'

const props = defineProps<{
  result: SyntenyResult
}>()

const emit = defineEmits<{
  (e: 'extract-region', payload: { genomeId: string; label: string; start: number; end: number; contigId?: string }): void
}>()

const svgRef = ref<SVGSVGElement | null>(null)
const ribbonStyle = ref<'bezier' | 'trapezoid'>('bezier')
const scaleMode = ref<'proportional' | 'normalized'>('proportional')
const showGenes = ref<boolean>(true)
const showInversionsOnly = ref<boolean>(false)
const minIdentityFilter = ref<number>(0)
const minLengthFilter = ref<number>(0)
const trackOrderMode = ref<'original' | 'suggested'>('original')

// 视口缩放与平移（按比例 0..1 管理，同时兼容比例模式和等宽模式）
const zoomLevel = ref<number>(1)
const panOffset = ref<number>(0)
const isPanning = ref<boolean>(false)
let panStartX = 0
let panOriginOffset = 0

const selectedBlock = ref<SyntenyBlock | null>(null)
const selectedFeature = ref<{ track: SyntenyGenomeTrack; feature: SyntenyFeature } | null>(null)

const orderedTracks = computed<SyntenyGenomeTrack[]>(() => {
  const tracks = props.result.genomes || []
  if (trackOrderMode.value === 'suggested' && props.result.suggested_order?.length === tracks.length) {
    const byId = new Map(tracks.map((g) => [g.genome_id, g]))
    const ordered = props.result.suggested_order
      .map((gid) => byId.get(gid))
      .filter((g): g is SyntenyGenomeTrack => Boolean(g))
    if (ordered.length === tracks.length) return ordered
  }
  return tracks
})

const maxGenomeLen = computed(() =>
  Math.max(1, ...orderedTracks.value.map((g) => g.total_length || 1))
)

const SVG_W = 1080
const LABEL_W = 188
const RIGHT_PAD = 24
const PLOT_W = SVG_W - LABEL_W - RIGHT_PAD
const ROW_GAP = 108
const TOP_PAD = 44
const BOTTOM_PAD = 34

const svgHeight = computed(() =>
  Math.max(240, TOP_PAD + Math.max(0, orderedTracks.value.length - 1) * ROW_GAP + 54 + BOTTOM_PAD)
)

const viewRange = computed(() => {
  const visibleSpan = 1 / Math.max(1, zoomLevel.value)
  const clampedStart = Math.max(0, Math.min(1 - visibleSpan, panOffset.value))
  return { start: clampedStart, end: clampedStart + visibleSpan }
})

const axisScale = computed(() =>
  createLinearScale(
    viewRange.value.start * maxGenomeLen.value,
    viewRange.value.end * maxGenomeLen.value,
    LABEL_W,
    PLOT_W
  )
)

function bpToScreenX(bp: number, trackLen: number): number {
  const denom = scaleMode.value === 'normalized' ? Math.max(1, trackLen) : maxGenomeLen.value
  const frac = bp / denom
  const span = Math.max(1e-6, viewRange.value.end - viewRange.value.start)
  return LABEL_W + ((frac - viewRange.value.start) / span) * PLOT_W
}

function rowY(rowIdx: number): number {
  return TOP_PAD + rowIdx * ROW_GAP
}

const ticks = computed(() => {
  if (scaleMode.value === 'normalized') {
    return [0, 0.25, 0.5, 0.75, 1].map((frac) => ({
      x: bpToScreenX(frac * maxGenomeLen.value, maxGenomeLen.value),
      label: `${Math.round(frac * 100)}%`,
    }))
  }
  const s = axisScale.value
  const step = calculateNiceTickStep(s.span, 7)
  const first = Math.ceil(s.viewStart / step) * step
  const out: Array<{ x: number; label: string }> = []
  for (let v = first; v <= s.viewEnd; v += step) {
    out.push({ x: s.toX(v), label: formatTickLabel(v, maxGenomeLen.value) })
  }
  return out
})

const trackIndexMap = computed(() => {
  const m = new Map<string, number>()
  orderedTracks.value.forEach((g, idx) => m.set(g.genome_id, idx))
  return m
})

const trackLenMap = computed(() => {
  const m = new Map<string, number>()
  orderedTracks.value.forEach((g) => m.set(g.genome_id, g.total_length || 1))
  return m
})

const visibleRibbons = computed(() => {
  const idxMap = trackIndexMap.value
  const lenMap = trackLenMap.value
  const ribbons: Array<{
    block: SyntenyBlock
    path: string
    fill: string
    opacity: number
  }> = []

  for (const blk of props.result.blocks || []) {
    if (blk.identity < minIdentityFilter.value) continue
    if (blk.length_bp < minLengthFilter.value) continue
    if (showInversionsOnly.value && blk.event_type === 'collinear') continue

    const idxT = idxMap.get(blk.target_genome_id)
    const idxQ = idxMap.get(blk.query_genome_id)
    if (idxT === undefined || idxQ === undefined) continue
    // 线性视图仅渲染相邻两行丝带，保持视觉层次清晰
    if (Math.abs(idxT - idxQ) !== 1) continue

    const topIsTarget = idxT < idxQ
    const topIdx = topIsTarget ? idxT : idxQ
    const botIdx = topIsTarget ? idxQ : idxT

    const topLen = lenMap.get(topIsTarget ? blk.target_genome_id : blk.query_genome_id) || 1
    const botLen = lenMap.get(topIsTarget ? blk.query_genome_id : blk.target_genome_id) || 1

    const topS = bpToScreenX(topIsTarget ? blk.t_start : blk.q_start, topLen)
    const topE = bpToScreenX(topIsTarget ? blk.t_end : blk.q_end, topLen)
    const botS = bpToScreenX(topIsTarget ? blk.q_start : blk.t_start, botLen)
    const botE = bpToScreenX(topIsTarget ? blk.q_end : blk.t_end, botLen)

    if (Math.max(topE, botE) < LABEL_W - 20 || Math.min(topS, botS) > LABEL_W + PLOT_W + 20) {
      continue
    }

    const y1 = rowY(topIdx) + 12
    const y2 = rowY(botIdx) - 12
    const yMid = (y1 + y2) * 0.5

    const bLeft = blk.event_type === 'inversion' ? botE : botS
    const bRight = blk.event_type === 'inversion' ? botS : botE

    const path =
      ribbonStyle.value === 'bezier'
        ? `M ${topS.toFixed(1)} ${y1} L ${topE.toFixed(1)} ${y1} C ${topE.toFixed(1)} ${yMid}, ${bRight.toFixed(1)} ${yMid}, ${bRight.toFixed(1)} ${y2} L ${bLeft.toFixed(1)} ${y2} C ${bLeft.toFixed(1)} ${yMid}, ${topS.toFixed(1)} ${yMid}, ${topS.toFixed(1)} ${y1} Z`
        : `M ${topS.toFixed(1)} ${y1} L ${topE.toFixed(1)} ${y1} L ${bRight.toFixed(1)} ${y2} L ${bLeft.toFixed(1)} ${y2} Z`

    const fill =
      blk.event_type === 'inversion'
        ? '#dc2626'
        : blk.event_type === 'translocation'
          ? '#7c3aed'
          : '#2563eb'
    const opacity = Math.max(0.22, Math.min(0.68, (blk.identity - 40) / 80))
    ribbons.push({ block: blk, path, fill, opacity })
  }
  return ribbons
})

const MAX_ARROW_GENES = 850
const OVERVIEW_GENE_BINS = 420

interface RenderedGeneArrow {
  mode: 'arrow'
  key: string
  path: string
  fill: string
  title: string
  feature: SyntenyFeature
}

interface RenderedGeneBin {
  mode: 'bin'
  key: string
  x: number
  width: number
  y: number
  height: number
  fill: string
  title: string
  startBp: number
  endBp: number
  firstFeature: SyntenyFeature
}

type RenderedGeneItem = RenderedGeneArrow | RenderedGeneBin

function lowerBoundFeatureEnd(features: SyntenyFeature[], targetBp: number): number {
  let lo = 0
  let hi = features.length
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if ((features[mid]?.start ?? 0) < targetBp) {
      lo = mid + 1
    } else {
      hi = mid
    }
  }
  // 向前略微回退，确保跨过 visStartBp 边界的长基因不被漏掉
  let idx = Math.max(0, lo - 1)
  while (idx > 0 && (features[idx - 1]?.end ?? 0) >= targetBp) {
    idx -= 1
  }
  return idx
}

const trackGeneLayers = computed<Map<string, { mode: 'arrow' | 'bin'; items: RenderedGeneItem[]; totalInView: number }>>(() => {
  const result = new Map<string, { mode: 'arrow' | 'bin'; items: RenderedGeneItem[]; totalInView: number }>()
  if (!showGenes.value) return result

  const { start: viewStartFrac, end: viewEndFrac } = viewRange.value
  const tracks = orderedTracks.value

  for (let rIdx = 0; rIdx < tracks.length; rIdx++) {
    const track = tracks[rIdx]!
    const feats = track.features || []
    if (!feats.length) {
      result.set(track.genome_id, { mode: 'arrow', items: [], totalInView: 0 })
      continue
    }

    const denom = scaleMode.value === 'normalized' ? Math.max(1, track.total_length) : maxGenomeLen.value
    const visStartBp = Math.max(0, viewStartFrac * denom)
    const visEndBp = Math.min(track.total_length, viewEndFrac * denom)

    const inView: SyntenyFeature[] = []
    const startIdx = lowerBoundFeatureEnd(feats, visStartBp)
    for (let i = startIdx; i < feats.length; i++) {
      const f = feats[i]!
      if (f.start > visEndBp) break
      if (f.end >= visStartBp) {
        inView.push(f)
      }
    }

    const cy = rowY(rIdx)
    if (inView.length <= MAX_ARROW_GENES) {
      const arrows: RenderedGeneItem[] = inView.map((feat, idx) => ({
        mode: 'arrow',
        key: `${track.genome_id}_a_${feat.locus_tag}_${feat.start}_${idx}`,
        path: buildLinearArrowPath({
          x1: bpToScreenX(feat.start, track.total_length),
          x2: bpToScreenX(feat.end, track.total_length),
          yTop: cy - 7.5,
          yBot: cy + 7.5,
          strand: feat.strand,
        }),
        fill: feat.predicted ? '#64748b' : getFeatureColor(feat.feature_type, feat.category, feat.product),
        title: `${feat.locus_tag}: ${feat.product} (${feat.start.toLocaleString()}..${feat.end.toLocaleString()} bp, ${feat.strand})`,
        feature: feat,
      }))
      result.set(track.genome_id, { mode: 'arrow', items: arrows, totalInView: inView.length })
      continue
    }

    // 超高密度全览态：按屏幕像素桶跨全视口均匀聚合，确保整条基因组 0%~100% 均有基因展示且不卡顿
    const binWidthPx = PLOT_W / OVERVIEW_GENE_BINS
    const buckets = new Map<
      number,
      {
        xMin: number
        xMax: number
        first: SyntenyFeature
        last: SyntenyFeature
        annotatedRep: SyntenyFeature | null
        count: number
      }
    >()

    for (const feat of inView) {
      const x1 = Math.max(LABEL_W, Math.min(LABEL_W + PLOT_W, bpToScreenX(feat.start, track.total_length)))
      const x2 = Math.max(LABEL_W, Math.min(LABEL_W + PLOT_W, bpToScreenX(feat.end, track.total_length)))
      const midX = (x1 + x2) * 0.5
      const bIdx = Math.max(0, Math.min(OVERVIEW_GENE_BINS - 1, Math.floor((midX - LABEL_W) / binWidthPx)))
      const existing = buckets.get(bIdx)
      if (!existing) {
        buckets.set(bIdx, {
          xMin: Math.min(x1, x2),
          xMax: Math.max(x1, x2),
          first: feat,
          last: feat,
          annotatedRep: feat.predicted ? null : feat,
          count: 1,
        })
      } else {
        existing.xMin = Math.min(existing.xMin, x1, x2)
        existing.xMax = Math.max(existing.xMax, x1, x2)
        existing.last = feat
        if (!existing.annotatedRep && !feat.predicted) {
          existing.annotatedRep = feat
        }
        existing.count += 1
      }
    }

    const bins: RenderedGeneItem[] = []
    const sortedBucketKeys = Array.from(buckets.keys()).sort((a, b) => a - b)
    for (const bIdx of sortedBucketKeys) {
      const b = buckets.get(bIdx)!
      const rep = b.annotatedRep || b.first
      const fill = rep.predicted ? '#475569' : getFeatureColor(rep.feature_type, rep.category, rep.product)
      const rangeLabel =
        b.count === 1
          ? `${b.first.locus_tag}: ${b.first.product}`
          : `${b.first.locus_tag} .. ${b.last.locus_tag}（共 ${b.count} 个基因，点击放大查看明细）`
      bins.push({
        mode: 'bin',
        key: `${track.genome_id}_b_${bIdx}`,
        x: b.xMin,
        width: Math.max(1.4, b.xMax - b.xMin),
        y: cy - 5.5,
        height: 11,
        fill,
        title: `${rangeLabel} | ${b.first.start.toLocaleString()}..${b.last.end.toLocaleString()} bp`,
        startBp: b.first.start,
        endBp: b.last.end,
        firstFeature: rep,
      })
    }
    result.set(track.genome_id, { mode: 'bin', items: bins, totalInView: inView.length })
  }
  return result
})

const nonAdjacentPairCount = computed(() =>
  (props.result.pair_metrics || []).filter((pm) => !pm.is_adjacent).length
)

const adjacentPairCount = computed(() =>
  Math.max(0, (props.result.pair_metrics || []).length - nonAdjacentPairCount.value)
)

const hasDenseGeneOverview = computed(() => {
  for (const layer of trackGeneLayers.value.values()) {
    if (layer.mode === 'bin') return true
  }
  return false
})

function focusGeneBin(track: SyntenyGenomeTrack, item: RenderedGeneBin): void {
  const denom = scaleMode.value === 'normalized' ? Math.max(1, track.total_length) : maxGenomeLen.value
  const centerFrac = ((item.startBp + item.endBp) * 0.5) / Math.max(1, denom)
  const targetZoom = Math.max(zoomLevel.value * 2.5, Math.min(40, Math.ceil((track.features.length || 1) / (MAX_ARROW_GENES * 0.55))))
  const nextZoom = Math.max(1, Math.min(80, Number(targetZoom.toFixed(2))))
  const nextSpan = 1 / nextZoom
  zoomLevel.value = nextZoom
  panOffset.value = Math.max(0, Math.min(1 - nextSpan, centerFrac - nextSpan * 0.5))
  selectedFeature.value = { track, feature: item.firstFeature }
  selectedBlock.value = null
}

function zoomBy(factor: number): void {
  const prevSpan = 1 / zoomLevel.value
  const center = panOffset.value + prevSpan * 0.5
  const nextZoom = Math.max(1, Math.min(80, Number((zoomLevel.value * factor).toFixed(2))))
  const nextSpan = 1 / nextZoom
  zoomLevel.value = nextZoom
  panOffset.value = Math.max(0, Math.min(1 - nextSpan, center - nextSpan * 0.5))
}

function resetViewport(): void {
  zoomLevel.value = 1
  panOffset.value = 0
}

function onSvgWheel(e: WheelEvent): void {
  if (!shouldHandleWheelZoom(e)) return
  e.preventDefault()
  zoomBy(e.deltaY < 0 ? 1.3 : 1 / 1.3)
}

function onMouseDown(e: MouseEvent): void {
  if (zoomLevel.value <= 1) return
  isPanning.value = true
  panStartX = e.clientX
  panOriginOffset = panOffset.value
}

function onMouseMove(e: MouseEvent): void {
  if (!isPanning.value) return
  const dx = e.clientX - panStartX
  const span = 1 / zoomLevel.value
  const deltaFrac = -(dx / Math.max(200, PLOT_W)) * span
  panOffset.value = Math.max(0, Math.min(1 - span, panOriginOffset + deltaFrac))
}

function onMouseUp(): void {
  isPanning.value = false
}

function exportCanvas(fmt: 'svg' | 'png'): void {
  if (!svgRef.value) return
  exportSvgElement(svgRef.value, `${props.result.task_name || 'synteny_linear'}.${fmt}`, fmt)
}

function genomeLabel(gid: string): string {
  return props.result.genomes.find((g) => g.genome_id === gid)?.label || gid
}

function eventLabel(ev: SyntenyBlock['event_type']): string {
  if (ev === 'inversion') return '倒位 (Inversion)'
  if (ev === 'translocation') return '易位 (Translocation)'
  return '正向共线性 (Collinear)'
}
</script>

<template>
  <div class="linear-canvas-wrap">
    <div class="canvas-toolbar">
      <div class="tb-group">
        <label>丝带风格:</label>
        <button type="button" class="tb-btn" :class="{ active: ribbonStyle === 'bezier' }" @click="ribbonStyle = 'bezier'">
          贝塞尔曲线
        </button>
        <button type="button" class="tb-btn" :class="{ active: ribbonStyle === 'trapezoid' }" @click="ribbonStyle = 'trapezoid'">
          梯形直带
        </button>
      </div>

      <div class="tb-group">
        <label>坐标比例:</label>
        <button type="button" class="tb-btn" :class="{ active: scaleMode === 'proportional' }" @click="scaleMode = 'proportional'">
          真实长度
        </button>
        <button type="button" class="tb-btn" :class="{ active: scaleMode === 'normalized' }" @click="scaleMode = 'normalized'">
          等宽拉伸
        </button>
      </div>

      <div v-if="result.suggested_order.length > 2" class="tb-group">
        <label>轨道排序:</label>
        <button type="button" class="tb-btn" :class="{ active: trackOrderMode === 'original' }" @click="trackOrderMode = 'original'">
          原始顺序
        </button>
        <button type="button" class="tb-btn" :class="{ active: trackOrderMode === 'suggested' }" @click="trackOrderMode = 'suggested'">
          按相似度梯度
        </button>
      </div>

      <div class="tb-group slider-group">
        <label>一致度 >= {{ minIdentityFilter }}%</label>
        <input v-model.number="minIdentityFilter" type="range" min="0" max="99" step="1" />
      </div>

      <div class="tb-group slider-group">
        <label>最小长度 >= {{ formatLength(minLengthFilter) }}</label>
        <input v-model.number="minLengthFilter" type="range" min="0" :max="Math.min(50000, Math.round(maxGenomeLen * 0.25))" step="250" />
      </div>

      <label class="tb-chk">
        <input v-model="showGenes" type="checkbox" />
        <span>显示基因</span>
      </label>
      <label class="tb-chk">
        <input v-model="showInversionsOnly" type="checkbox" />
        <span>仅看倒位/易位</span>
      </label>

      <div class="tb-group zoom-group">
        <button type="button" class="tb-btn" @click="zoomBy(1.4)">放大</button>
        <button type="button" class="tb-btn" @click="zoomBy(1 / 1.4)" :disabled="zoomLevel <= 1">缩小</button>
        <button type="button" class="tb-btn" @click="resetViewport" :disabled="zoomLevel <= 1">重置 ({{ zoomLevel.toFixed(1) }}x)</button>
        <button type="button" class="tb-btn" @click="exportCanvas('svg')">导出 SVG</button>
        <button type="button" class="tb-btn" @click="exportCanvas('png')">导出 PNG</button>
      </div>
    </div>

    <div class="svg-stage" @wheel="onSvgWheel" @mousedown="onMouseDown" @mousemove="onMouseMove" @mouseup="onMouseUp" @mouseleave="onMouseUp">
      <svg
        ref="svgRef"
        class="synteny-linear-svg"
        :viewBox="`0 0 ${SVG_W} ${svgHeight}`"
        role="img"
        aria-label="多基因组共线性丝带图"
      >
        <defs>
          <clipPath id="synteny-plot-clip">
            <rect :x="LABEL_W" y="0" :width="PLOT_W" :height="svgHeight" />
          </clipPath>
        </defs>

        <!-- 顶部标尺 -->
        <line :x1="LABEL_W" y1="22" :x2="LABEL_W + PLOT_W" y2="22" stroke="#94a3b8" stroke-width="1" />
        <g v-for="(tk, idx) in ticks" :key="'tk-' + idx">
          <line :x1="tk.x" y1="18" :x2="tk.x" y2="26" stroke="#64748b" stroke-width="1" />
          <text :x="tk.x" y="14" text-anchor="middle" font-size="10" fill="#475569">{{ tk.label }}</text>
        </g>

        <!-- 共线性连接丝带 -->
        <g clip-path="url(#synteny-plot-clip)">
          <path
            v-for="item in visibleRibbons"
            :key="item.block.block_id"
            data-testid="synteny-ribbon-path"
            :d="item.path"
            :fill="item.fill"
            :fill-opacity="selectedBlock?.block_id === item.block.block_id ? 0.88 : item.opacity"
            :stroke="selectedBlock?.block_id === item.block.block_id ? '#0f172a' : 'none'"
            stroke-width="1.2"
            class="ribbon-item"
            @click.stop="
              selectedBlock = item.block;
              selectedFeature = null
            "
          >
            <title>
              {{ genomeLabel(item.block.target_genome_id) }} ({{ item.block.t_start }}..{{ item.block.t_end }}) &lt;-&gt;
              {{ genomeLabel(item.block.query_genome_id) }} ({{ item.block.q_start }}..{{ item.block.q_end }}) |
              {{ eventLabel(item.block.event_type) }} | 一致度 {{ item.block.identity }}% | 长度 {{ formatLength(item.block.length_bp) }}
            </title>
          </path>
        </g>

        <!-- 每条基因组轨道、Contig 边界与基因箭头 -->
        <g v-for="(track, rIdx) in orderedTracks" :key="track.genome_id">
          <!-- 左侧名称标签 -->
          <text :x="LABEL_W - 12" :y="rowY(rIdx) - 1" text-anchor="end" font-size="11.5" font-weight="700" fill="#0f172a">
            {{ track.label.length > 22 ? track.label.slice(0, 20) + '...' : track.label }}
          </text>
          <text :x="LABEL_W - 12" :y="rowY(rIdx) + 13" text-anchor="end" font-size="9.5" fill="#64748b">
            {{ formatLength(track.total_length) }} · {{ track.contig_count }}c {{ track.is_reference ? '[Ref]' : '' }}
          </text>

          <g clip-path="url(#synteny-plot-clip)">
            <!-- Contig 分段色条 -->
            <g v-for="(ctg, cIdx) in track.contigs" :key="`${track.genome_id}:${ctg.contig_id}`">
              <rect
                :x="bpToScreenX(ctg.offset_start, track.total_length)"
                :y="rowY(rIdx) - 9"
                :width="Math.max(1.5, bpToScreenX(ctg.offset_end, track.total_length) - bpToScreenX(ctg.offset_start, track.total_length))"
                height="18"
                rx="2"
                :fill="ctg.unplaced ? '#fef3c7' : ctg.flipped ? '#fee2e2' : cIdx % 2 === 0 ? '#e2e8f0' : '#cbd5e1'"
                stroke="#475569"
                stroke-width="0.7"
              >
                <title>
                  {{ ctg.contig_id }} ({{ formatLength(ctg.length) }}, GC {{ ctg.gc_percent }}%)
                  {{ ctg.flipped ? ' [已自动翻转定向]' : '' }}
                  {{ ctg.unplaced ? ' [未定位至参考]' : '' }}
                  {{ ctg.circular_shift_bp > 0 ? ` [环状旋转 ${ctg.circular_shift_bp} bp]` : '' }}
                </title>
              </rect>
              <line
                v-if="cIdx > 0"
                :x1="bpToScreenX(ctg.offset_start, track.total_length)"
                :y1="rowY(rIdx) - 13"
                :x2="bpToScreenX(ctg.offset_start, track.total_length)"
                :y2="rowY(rIdx) + 13"
                stroke="#334155"
                stroke-width="1"
                stroke-dasharray="2 2"
              />
            </g>

            <!-- 叠加 CDS / 预测 ORF 基因箭头（按视口动态裁剪，高密度全览自动聚合覆盖全长） -->
            <template v-if="showGenes && (trackGeneLayers.get(track.genome_id)?.items.length ?? 0) > 0">
              <template
                v-for="item in trackGeneLayers.get(track.genome_id)?.items || []"
                :key="item.key"
              >
                <path
                  v-if="item.mode === 'arrow'"
                  data-testid="synteny-gene-item"
                  data-render-mode="arrow"
                  :d="item.path"
                  :fill="item.fill"
                  fill-opacity="0.88"
                  stroke="#1e293b"
                  stroke-width="0.3"
                  class="gene-arrow"
                  @click.stop="
                    selectedFeature = { track, feature: item.feature };
                    selectedBlock = null
                  "
                >
                  <title>{{ item.title }}</title>
                </path>
                <rect
                  v-else
                  data-testid="synteny-gene-item"
                  data-render-mode="bin"
                  :x="item.x"
                  :y="item.y"
                  :width="item.width"
                  :height="item.height"
                  rx="1"
                  :fill="item.fill"
                  fill-opacity="0.72"
                  class="gene-arrow"
                  @click.stop="focusGeneBin(track, item)"
                >
                  <title>{{ item.title }}</title>
                </rect>
              </template>
            </template>
          </g>
        </g>
      </svg>
    </div>

    <div class="legend-strip">
      <span class="leg-item"><i class="swatch blue"></i>正向共线性</span>
      <span class="leg-item"><i class="swatch red"></i>反向倒位</span>
      <span class="leg-item"><i class="swatch purple"></i>易位重排</span>
      <span class="leg-item"><i class="swatch pink"></i>已自动翻转 Contig</span>
      <span class="leg-item"><i class="swatch amber"></i>未定位 Contig（潜在质粒/外源片段）</span>
      <span class="leg-hint">
        <template v-if="nonAdjacentPairCount > 0">
          当前范围共 {{ result.summary.pair_count }} 对（线性图仅展相邻 {{ adjacentPairCount }} 对，非相邻 {{ nonAdjacentPairCount }} 对请在「点阵图」「明细表」或「ANI 汇总」查看）；
        </template>
        <template v-if="hasDenseGeneOverview">全览态已按像素聚合显示全长基因分布，放大或点击基因区段可逐个查看箭头；</template>
        按住 Ctrl + 滚轮缩放，缩放后可左键拖拽平移；点击任意丝带或基因查看明细
      </span>
    </div>

    <!-- 点击丝带或基因的下方紧凑详情卡片 -->
    <div v-if="selectedBlock" class="inspector-bar">
      <div class="ins-main">
        <strong>{{ eventLabel(selectedBlock.event_type) }} · {{ selectedBlock.block_id }}</strong>
        <span>
          {{ genomeLabel(selectedBlock.target_genome_id) }} [{{ selectedBlock.target_contig }}: {{ selectedBlock.t_start.toLocaleString() }}..{{ selectedBlock.t_end.toLocaleString() }} bp]
          &lt;-&gt;
          {{ genomeLabel(selectedBlock.query_genome_id) }} [{{ selectedBlock.query_contig }}: {{ selectedBlock.q_start.toLocaleString() }}..{{ selectedBlock.q_end.toLocaleString() }} bp]
        </span>
        <span>一致度 <b>{{ selectedBlock.identity }}%</b> · 长度 <b>{{ formatLength(selectedBlock.length_bp) }}</b> · 链向 <b>{{ selectedBlock.strand }}</b> · 合并片段 {{ selectedBlock.hit_count }}</span>
      </div>
      <div class="ins-actions">
        <button
          type="button"
          class="tb-btn active"
          @click="
            emit('extract-region', {
              genomeId: selectedBlock.query_genome_id,
              label: genomeLabel(selectedBlock.query_genome_id),
              start: selectedBlock.q_start,
              end: selectedBlock.q_end,
            })
          "
        >
          提取查询区段发往 BLAST
        </button>
        <button type="button" class="tb-btn" @click="selectedBlock = null">关闭</button>
      </div>
    </div>

    <div v-else-if="selectedFeature" class="inspector-bar">
      <div class="ins-main">
        <strong>{{ selectedFeature.feature.locus_tag }} ({{ selectedFeature.track.label }})</strong>
        <span>产物：{{ selectedFeature.feature.product }} · 分类：{{ selectedFeature.feature.category || '未分类' }}</span>
        <span>坐标：{{ selectedFeature.feature.contig_id }} {{ selectedFeature.feature.start.toLocaleString() }}..{{ selectedFeature.feature.end.toLocaleString() }} bp ({{ selectedFeature.feature.strand }})</span>
      </div>
      <div class="ins-actions">
        <button type="button" class="tb-btn" @click="selectedFeature = null">关闭</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.linear-canvas-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.canvas-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  border-radius: 8px;
}
.tb-group {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--text-secondary);
}
.tb-group label {
  font-weight: 600;
}
.slider-group input[type='range'] {
  width: 90px;
}
.tb-btn {
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  color: var(--text-primary);
  font-size: 11.5px;
  padding: 3px 8px;
  border-radius: 5px;
  cursor: pointer;
}
.tb-btn.active {
  background: var(--accent-blue);
  color: var(--bg-card);
  border-color: var(--accent-blue);
}
.tb-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.tb-chk {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--text-primary);
  cursor: pointer;
}
.zoom-group {
  margin-left: auto;
}
.svg-stage {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
  user-select: none;
}
.synteny-linear-svg {
  width: 100%;
  height: auto;
  display: block;
}
.ribbon-item {
  cursor: pointer;
  transition: fill-opacity 0.15s;
}
.ribbon-item:hover {
  fill-opacity: 0.85;
}
.gene-arrow {
  cursor: pointer;
}
.legend-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 14px;
  font-size: 11.5px;
  color: var(--text-secondary);
}
.leg-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.swatch {
  width: 12px;
  height: 12px;
  border-radius: 3px;
  display: inline-block;
}
.swatch.blue { background: #2563eb; }
.swatch.red { background: #dc2626; }
.swatch.purple { background: #7c3aed; }
.swatch.pink { background: #fee2e2; border: 1px solid #94a3b8; }
.swatch.amber { background: #fef3c7; border: 1px solid #94a3b8; }
.leg-hint {
  margin-left: auto;
  color: var(--text-muted);
  font-size: 11px;
}
.inspector-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
  background: var(--tone-info-bg);
  border: 1px solid var(--tone-info-border);
  border-radius: 8px;
  flex-wrap: wrap;
}
.ins-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
  color: var(--text-primary);
}
.ins-actions {
  display: flex;
  gap: 6px;
}
</style>
