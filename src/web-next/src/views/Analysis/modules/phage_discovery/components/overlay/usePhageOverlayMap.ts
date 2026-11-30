/**
 * PhageOverlayMap 线性/环形基因组叠加视图状态与几何投影 Composable
 * 负责视口缩放平移、底图特征抽样与检索、概率/GC 曲线投影、悬浮提示与 SVG 快照导出
 */
import { computed, ref, watch } from 'vue'
import { shouldSubmitOnEnter } from '../../../../../../utils/ime'
import {
  bpToAngle,
  buildCircularArcPath,
  buildCircularWaveform,
  buildLinearArrowPath,
  buildLinearWaveform,
  calculateNiceTickStep,
  createLinearScale,
  exportSvgElement,
  formatBpAxis,
  polarToCartesian,
  shouldHandleWheelZoom,
} from '../../../../../../utils/genomeTrackKernel'
import type {
  PhageBaseFeature,
  PhageBaseTrackBin,
  PhageContigOverlayData,
  PhageContigSummary,
  PhageRegionItem,
  PhageRejectedCandidate,
  PhageScoreTrackBin,
} from '../../types'

export { formatBpAxis }

export interface PhageOverlayMapProps {
  contigs: PhageContigSummary[]
  selectedContigId: string
  overlayData: PhageContigOverlayData | null
  isLoading: boolean
  selectedRegionIndex: number
}

export interface PhageOverlayMapEmits {
  (e: 'update:selectedContigId', contigId: string): void
  (e: 'select-region', region: PhageRegionItem): void
  (e: 'open-overlay-viewer', contigId: string): void
  (e: 'open-region-viewer', regionIndex: number): void
  (e: 'open-annotation', regionIndex?: number): void
  (e: 'open-structure', regionIndex: number): void
}

export interface LinearRenderedFeature {
  feat: PhageBaseFeature
  x1: number
  x2: number
  pathD: string
  color: string
  opacity: number
  isMatched: boolean
}

export const LIN_W = 920
export const LIN_H = 368
export const LIN_PAD_L = 48
export const LIN_PAD_R = 20
export const LIN_PLOT_W = LIN_W - LIN_PAD_L - LIN_PAD_R

export const CIRC_W = 640
export const CIRC_H = 520
export const CIRC_CX = 320
export const CIRC_CY = 260

export function usePhageOverlayMap(props: PhageOverlayMapProps, emit: PhageOverlayMapEmits) {
  const viewMode = ref<'linear' | 'circular'>('linear')
  const showBaseFeatures = ref<boolean>(true)
  const showScoreCurve = ref<boolean>(true)
  const showGcTrack = ref<boolean>(true)
  const showGcSkew = ref<boolean>(true)
  const showRejected = ref<boolean>(true)

  const featureSearch = ref<string>('')
  const searchCursor = ref<number>(0)
  const inspectedFeature = ref<PhageBaseFeature | null>(null)

  function onFeatureSearchKeydown(event: KeyboardEvent) {
    if (shouldSubmitOnEnter(event)) {
      jumpToMatchedFeature(0)
    }
  }

  const hoverTip = ref<{
    visible: boolean
    x: number
    y: number
    title: string
    subtitle: string
    meta: string
    accent: string
  }>({
    visible: false,
    x: 0,
    y: 0,
    title: '',
    subtitle: '',
    meta: '',
    accent: '#2563eb',
  })

  const viewStartBp = ref<number>(0)
  const viewEndBp = ref<number>(1000)

  const circScale = ref<number>(1)
  const circPanX = ref<number>(0)
  const circPanY = ref<number>(0)

  const svgCanvasRef = ref<SVGSVGElement | null>(null)
  let dragActive = false
  let dragMoved = false
  let dragStartX = 0
  let dragStartY = 0
  let dragOriginStartBp = 0
  let dragOriginEndBp = 0
  let dragOriginPanX = 0
  let dragOriginPanY = 0

  const totalLenBp = computed(() => Math.max(1, Number(props.overlayData?.length_bp || 1)))
  const avgGcPct = computed(() => Number(props.overlayData?.gc_percent || 50))
  const allRegions = computed<PhageRegionItem[]>(() => props.overlayData?.regions || [])
  const allRejected = computed<PhageRejectedCandidate[]>(
    () => props.overlayData?.rejected_candidates || []
  )
  const allBaseFeatures = computed<PhageBaseFeature[]>(() => props.overlayData?.base_features || [])
  const allScoreBins = computed<PhageScoreTrackBin[]>(() => props.overlayData?.score_tracks || [])
  const allBaseBins = computed<PhageBaseTrackBin[]>(() => props.overlayData?.base_tracks || [])

  const isGenbankSource = computed(() => props.overlayData?.source_format === 'genbank')
  const hasIntegraseOrTransposase = computed(
    () =>
      isGenbankSource.value &&
      allBaseFeatures.value.some((f) =>
        /(integrase|transposase|recombinase|excisionase)/.test(
          `${f.gene || ''} ${f.product || ''} ${f.note || ''}`.toLowerCase()
        )
      )
  )
  const hasRnaFeatures = computed(
    () =>
      isGenbankSource.value &&
      allBaseFeatures.value.some((f) => {
        const t = (f.type || '').toLowerCase()
        return t === 'trna' || t === 'rrna'
      })
  )
  const baseLayerLabel = computed(() => {
    if (hasRnaFeatures.value) return '底图基因 (CDS/tRNA)'
    if (isGenbankSource.value) return '底图基因 (CDS)'
    return '底图特征 (ORF)'
  })
  const searchPlaceholder = computed(() => {
    if (hasIntegraseOrTransposase.value || hasRnaFeatures.value) {
      return '检索底图基因 (如 gene / product / locus_tag)...'
    }
    if (isGenbankSource.value) {
      return '检索底图基因 (如 locus_tag / gene / product)...'
    }
    return '检索底图 ORF 编号或坐标 (如 ORF_0010)...'
  })
  const activeRegion = computed<PhageRegionItem | null>(() => {
    if (allRegions.value.length === 0) return null
    return (
      allRegions.value.find((r) => r.index === props.selectedRegionIndex) ??
      allRegions.value[0] ??
      null
    )
  })

  watch(
    () => [props.overlayData?.contig_id, props.overlayData?.length_bp],
    ([cid, len]) => {
      if (!cid || !len) return
      viewStartBp.value = 0
      viewEndBp.value = Number(len)
      circScale.value = 1
      circPanX.value = 0
      circPanY.value = 0
      inspectedFeature.value = null
    },
    { immediate: true }
  )

  const matchedFeatureIndices = computed<Set<number>>(() => {
    const kw = featureSearch.value.trim().toLowerCase()
    const out = new Set<number>()
    if (!kw) return out
    for (const f of allBaseFeatures.value) {
      const text = `${f.type} ${f.locus_tag} ${f.gene} ${f.product} ${f.note} ${f.overlay_region_id || ''}`.toLowerCase()
      if (text.includes(kw)) {
        out.add(f.index)
      }
    }
    return out
  })

  const matchedFeatureList = computed<PhageBaseFeature[]>(() => {
    if (matchedFeatureIndices.value.size === 0) return []
    return allBaseFeatures.value.filter((f) => matchedFeatureIndices.value.has(f.index))
  })

  watch(featureSearch, () => {
    searchCursor.value = 0
  })

  function jumpToMatchedFeature(step: number): void {
    const list = matchedFeatureList.value
    if (list.length === 0) return
    const nextIdx = (searchCursor.value + step + list.length) % list.length
    searchCursor.value = nextIdx
    const feat = list[nextIdx]
    if (feat) {
      inspectedFeature.value = feat
      focusInterval(feat.start_bp, feat.end_bp, 6000)
    }
  }

  function focusInterval(startBp: number, endBp: number, flankBp = 5000): void {
    const len = totalLenBp.value
    const s = Math.max(0, startBp - flankBp)
    const e = Math.min(len, endBp + flankBp)
    if (e - s < 2000 && len >= 2000) {
      const mid = 0.5 * (startBp + endBp)
      viewStartBp.value = Math.max(0, Math.round(mid - 1000))
      viewEndBp.value = Math.min(len, Math.round(mid + 1000))
    } else {
      viewStartBp.value = Math.round(s)
      viewEndBp.value = Math.round(e)
    }
    if (viewMode.value === 'circular') {
      viewMode.value = 'linear'
    }
  }

  function focusRegion(region: PhageRegionItem): void {
    emit('select-region', region)
    const pad = Math.max(4000, Math.round(region.length_bp * 0.35))
    focusInterval(region.start_bp, region.end_bp, pad)
  }

  function resetView(): void {
    viewStartBp.value = 0
    viewEndBp.value = totalLenBp.value
    circScale.value = 1
    circPanX.value = 0
    circPanY.value = 0
  }

  function zoomLinear(factor: number, anchorRatio = 0.5): void {
    const len = totalLenBp.value
    const span = Math.max(1000, viewEndBp.value - viewStartBp.value)
    const nextSpan = Math.max(Math.min(len, 1500), Math.min(len, span / factor))
    const anchorBp = viewStartBp.value + span * anchorRatio
    let ns = anchorBp - nextSpan * anchorRatio
    let ne = ns + nextSpan
    if (ns < 0) {
      ne -= ns
      ns = 0
    }
    if (ne > len) {
      ns -= ne - len
      ne = len
    }
    viewStartBp.value = Math.max(0, Math.round(ns))
    viewEndBp.value = Math.min(len, Math.round(ne))
  }

  function zoomCircular(factor: number): void {
    circScale.value = Math.max(0.6, Math.min(8.0, circScale.value * factor))
  }

  const linearZoomFactor = computed(() => {
    const span = Math.max(1, viewEndBp.value - viewStartBp.value)
    return totalLenBp.value / span
  })

  function getBaseFeatureColor(f: PhageBaseFeature): string {
    if (matchedFeatureIndices.value.has(f.index)) return '#eab308'
    const t = (f.type || '').toLowerCase()
    if (t === 'trna') return '#0d9488'
    if (t === 'rrna') return '#6366f1'
    const text = `${f.gene} ${f.product} ${f.note}`.toLowerCase()
    if (/(integrase|transposase|recombinase|excisionase)/.test(text)) return '#9333ea'
    if (f.in_prophage) return '#1d4ed8'
    return '#94a3b8'
  }

  const linearScale = computed(() =>
    createLinearScale(viewStartBp.value, viewEndBp.value, LIN_PAD_L, LIN_PLOT_W)
  )

  function linX(bp: number): number {
    return linearScale.value.toX(bp)
  }

  const linearTicks = computed(() => {
    const s = viewStartBp.value
    const e = viewEndBp.value
    const span = Math.max(1, e - s)
    const step = Math.max(100, calculateNiceTickStep(span, 6))
    const firstTick = Math.ceil(s / step) * step
    const ticks: { x: number; label: string; bp: number }[] = []
    for (let bp = firstTick; bp <= e; bp += step) {
      ticks.push({
        bp,
        x: linX(bp),
        label: formatBpAxis(bp),
      })
    }
    return ticks
  })

  const visibleLinearFeatures = computed<LinearRenderedFeature[]>(() => {
    if (!showBaseFeatures.value) return []
    const vs = viewStartBp.value
    const ve = viewEndBp.value
    const inView = allBaseFeatures.value.filter((f) => f.end_bp >= vs && f.start_bp <= ve)

    let selected: PhageBaseFeature[] = inView
    if (inView.length > 750) {
      const stride = Math.ceil(inView.length / 650)
      selected = inView.filter((f, idx) => {
        if (f.in_prophage || matchedFeatureIndices.value.has(f.index)) return true
        if ((f.type || '').toLowerCase() !== 'cds') return true
        const prod = (f.product || '').toLowerCase()
        if (/(integrase|transposase|recombinase)/.test(prod)) return true
        return idx % stride === 0
      })
    }

    return selected.map((feat) => {
      const rawX1 = Math.max(LIN_PAD_L, Math.min(LIN_W - LIN_PAD_R, linX(feat.start_bp)))
      const rawX2 = Math.max(rawX1 + 2.2, Math.min(LIN_W - LIN_PAD_R, linX(feat.end_bp)))
      const isPlus = feat.strand >= 0
      const yTop = isPlus ? 76 : 108
      const yBot = isPlus ? 96 : 128
      const pathD = buildLinearArrowPath({
        x1: rawX1,
        x2: rawX2,
        yTop,
        yBot,
        strand: isPlus ? '+' : '-',
        minWidthForArrow: 6,
        maxArrowWidth: 6,
        arrowRatio: 0.32,
      })
      const isMatched = matchedFeatureIndices.value.has(feat.index)
      return {
        feat,
        x1: rawX1,
        x2: rawX2,
        pathD,
        color: getBaseFeatureColor(feat),
        opacity: feat.in_prophage || isMatched ? 0.95 : 0.72,
        isMatched,
      }
    })
  })

  const visibleLinearRegions = computed(() => {
    const vs = viewStartBp.value
    const ve = viewEndBp.value
    return allRegions.value
      .filter((r) => r.end_bp >= vs && r.start_bp <= ve)
      .map((reg) => {
        const x1 = Math.max(LIN_PAD_L, Math.min(LIN_W - LIN_PAD_R, linX(reg.start_bp)))
        const x2 = Math.max(x1 + 4, Math.min(LIN_W - LIN_PAD_R, linX(reg.end_bp)))
        return {
          reg,
          x1,
          x2,
          w: x2 - x1,
          cx: 0.5 * (x1 + x2),
          active: reg.index === props.selectedRegionIndex,
        }
      })
  })

  const visibleLinearRejected = computed(() => {
    if (!showRejected.value) return []
    const vs = viewStartBp.value
    const ve = viewEndBp.value
    return allRejected.value
      .filter((r) => r.end_bp >= vs && r.start_bp <= ve)
      .map((rej, idx) => {
        const x1 = Math.max(LIN_PAD_L, Math.min(LIN_W - LIN_PAD_R, linX(rej.start_bp)))
        const x2 = Math.max(x1 + 3, Math.min(LIN_W - LIN_PAD_R, linX(rej.end_bp)))
        return { rej, idx, x1, w: x2 - x1 }
      })
  })

  const linearScoreGeometry = computed(() => {
    const bins = allScoreBins.value
    if (!showScoreCurve.value || bins.length === 0) return null
    const vs = viewStartBp.value
    const ve = viewEndBp.value
    const inView = bins.filter((b) => b.end_bp >= vs && b.start_bp <= ve)
    const useBins = inView.length >= 2 ? inView : bins
    const yTop = 152
    const yBase = 228
    const h = yBase - yTop
    const scale = linearScale.value
    const maxWf = buildLinearWaveform({
      samples: useBins.map((b) => ({ bp: 0.5 * (b.start_bp + b.end_bp), value: b.max_prob })),
      scale,
      baselineY: yBase,
      amplitude: h,
      minVal: 0,
      maxVal: 1,
    })
    const meanWf = buildLinearWaveform({
      samples: useBins.map((b) => ({ bp: 0.5 * (b.start_bp + b.end_bp), value: b.mean_prob })),
      scale,
      baselineY: yBase,
      amplitude: h,
      minVal: 0,
      maxVal: 1,
    })
    if (!maxWf.polyline) return null
    return {
      polylineMax: maxWf.polyline,
      polylineMean: meanWf.polyline,
      areaD: maxWf.areaPath,
      yHalf: yBase - 0.5 * h,
    }
  })

  const linearBaseGeometry = computed(() => {
    const bins = allBaseBins.value
    if (bins.length === 0) return null
    const vs = viewStartBp.value
    const ve = viewEndBp.value
    const inView = bins.filter((b) => b.end_bp >= vs && b.start_bp <= ve)
    const useBins = inView.length >= 2 ? inView : bins

    const gcMidY = 272
    const skewMidY = 326
    const meanGc = avgGcPct.value
    const scale = linearScale.value

    const gcWf = buildLinearWaveform({
      samples: useBins.map((b) => ({
        bp: 0.5 * (b.start_bp + b.end_bp),
        value: (b.gc_pct - meanGc) / 22,
      })),
      scale,
      baselineY: gcMidY,
      amplitude: 20,
      minVal: -1,
      maxVal: 1,
    })
    const skewWf = buildLinearWaveform({
      samples: useBins.map((b) => ({
        bp: 0.5 * (b.start_bp + b.end_bp),
        value: b.gc_skew / 0.5,
      })),
      scale,
      baselineY: skewMidY,
      amplitude: 18,
      minVal: -1,
      maxVal: 1,
    })
    if (!gcWf.polyline || !skewWf.polyline) return null

    return {
      gcPolyline: gcWf.polyline,
      gcAreaD: gcWf.areaPath,
      skewPolyline: skewWf.polyline,
      skewAreaD: skewWf.areaPath,
    }
  })

  const circularTicks = computed(() => {
    const len = totalLenBp.value
    const step = Math.max(1000, calculateNiceTickStep(len, 8))
    const list: { x1: number; y1: number; x2: number; y2: number; tx: number; ty: number; label: string; anchor: string }[] = []
    for (let pos = 0; pos < len; pos += step) {
      const ang = bpToAngle(pos, len)
      const p1 = polarToCartesian(0, 0, 210, ang)
      const p2 = polarToCartesian(0, 0, 217, ang)
      const pt = polarToCartesian(0, 0, 229, ang)
      let anchor = 'middle'
      if (ang > 12 && ang < 168) anchor = 'start'
      else if (ang > 192 && ang < 348) anchor = 'end'
      list.push({
        x1: p1.x,
        y1: p1.y,
        x2: p2.x,
        y2: p2.y,
        tx: pt.x,
        ty: pt.y,
        label: pos === 0 ? '0' : formatBpAxis(pos),
        anchor,
      })
    }
    return list
  })

  const circularBaseFeatures = computed(() => {
    if (!showBaseFeatures.value) return []
    const len = totalLenBp.value
    const feats = allBaseFeatures.value
    let subset = feats
    if (feats.length > 900) {
      const stride = Math.ceil(feats.length / 750)
      subset = feats.filter((f, idx) => {
        if (f.in_prophage || matchedFeatureIndices.value.has(f.index)) return true
        if ((f.type || '').toLowerCase() !== 'cds') return true
        return idx % stride === 0
      })
    }
    return subset.map((feat) => {
      const innerR = feat.strand >= 0 ? 186 : 168
      const outerR = feat.strand >= 0 ? 199 : 181
      return {
        feat,
        d: buildCircularArcPath({
          startBp: feat.start_bp,
          endBp: feat.end_bp,
          totalLen: len,
          innerR,
          outerR,
          strand: feat.strand,
          withArrow: feats.length < 400,
          minDegForArrow: 0.7,
          maxArrowDeg: 2.2,
          arrowRatio: 0.35,
          minSpanDeg: 0.15,
        }),
        color: getBaseFeatureColor(feat),
        isMatched: matchedFeatureIndices.value.has(feat.index),
      }
    })
  })

  const circularRegions = computed(() => {
    const len = totalLenBp.value
    return allRegions.value.map((reg) => {
      const midBp = 0.5 * (reg.start_bp + reg.end_bp)
      const midAng = bpToAngle(midBp, len)
      const p1 = polarToCartesian(0, 0, 206, midAng)
      const p2 = polarToCartesian(0, 0, 232, midAng)
      const anchor = midAng >= 180 ? 'end' : 'start'
      return {
        reg,
        d: buildCircularArcPath({
          startBp: reg.start_bp,
          endBp: reg.end_bp,
          totalLen: len,
          innerR: 163,
          outerR: 204,
          withArrow: false,
          minSpanDeg: 0.15,
        }),
        lineD: `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} L ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`,
        tx: p2.x + (anchor === 'start' ? 4 : -4),
        ty: p2.y,
        anchor,
        active: reg.index === props.selectedRegionIndex,
      }
    })
  })

  const circularRejected = computed(() => {
    if (!showRejected.value) return []
    const len = totalLenBp.value
    return allRejected.value.map((rej, idx) => ({
      rej,
      idx,
      d: buildCircularArcPath({
        startBp: rej.start_bp,
        endBp: rej.end_bp,
        totalLen: len,
        innerR: 164,
        outerR: 203,
        withArrow: false,
        minSpanDeg: 0.15,
      }),
    }))
  })

  const circularScoreRingPath = computed(() => {
    if (!showScoreCurve.value || allScoreBins.value.length === 0) return ''
    return buildCircularWaveform({
      samples: allScoreBins.value.map((b) => ({
        bp: 0.5 * (b.start_bp + b.end_bp),
        value: b.max_prob,
      })),
      totalLen: totalLenBp.value,
      baseRadius: 128,
      amplitude: 28,
      minVal: 0,
      maxVal: 1,
      minSamples: 3,
    })
  })

  const circularGcRingPath = computed(() => {
    if (!showGcTrack.value || allBaseBins.value.length === 0) return ''
    const meanGc = avgGcPct.value
    return buildCircularWaveform({
      samples: allBaseBins.value.map((b) => ({
        bp: 0.5 * (b.start_bp + b.end_bp),
        value: (b.gc_pct - meanGc) / 22,
      })),
      totalLen: totalLenBp.value,
      baseRadius: 104,
      amplitude: 16,
      minVal: -1,
      maxVal: 1,
      minSamples: 3,
    })
  })

  const circularSkewRingPath = computed(() => {
    if (!showGcSkew.value || allBaseBins.value.length === 0) return ''
    return buildCircularWaveform({
      samples: allBaseBins.value.map((b) => ({
        bp: 0.5 * (b.start_bp + b.end_bp),
        value: b.gc_skew / 0.5,
      })),
      totalLen: totalLenBp.value,
      baseRadius: 78,
      amplitude: 12,
      minVal: -1,
      maxVal: 1,
      minSamples: 3,
    })
  })

  function onCanvasWheel(e: WheelEvent): void {
    if (!shouldHandleWheelZoom(e)) return
    e.preventDefault()
    const factor = e.deltaY < 0 ? 1.28 : 1 / 1.28
    if (viewMode.value === 'circular') {
      zoomCircular(factor)
      return
    }
    const rect = svgCanvasRef.value?.getBoundingClientRect()
    let ratio = 0.5
    if (rect && rect.width > 0) {
      const relX = ((e.clientX - rect.left) / rect.width) * LIN_W
      ratio = Math.max(0, Math.min(1, (relX - LIN_PAD_L) / LIN_PLOT_W))
    }
    zoomLinear(factor, ratio)
  }

  function onCanvasMouseDown(e: MouseEvent): void {
    if (e.button !== 0) return
    dragActive = true
    dragMoved = false
    dragStartX = e.clientX
    dragStartY = e.clientY
    dragOriginStartBp = viewStartBp.value
    dragOriginEndBp = viewEndBp.value
    dragOriginPanX = circPanX.value
    dragOriginPanY = circPanY.value
  }

  function onCanvasMouseMove(e: MouseEvent): void {
    if (hoverTip.value.visible) {
      hoverTip.value.x = e.clientX + 14
      hoverTip.value.y = e.clientY + 14
    }
    if (!dragActive) return
    const dx = e.clientX - dragStartX
    const dy = e.clientY - dragStartY
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) {
      dragMoved = true
    }
    if (viewMode.value === 'circular') {
      circPanX.value = dragOriginPanX + dx
      circPanY.value = dragOriginPanY + dy
      return
    }
    const rect = svgCanvasRef.value?.getBoundingClientRect()
    const pxSpan = rect && rect.width > 0 ? rect.width * (LIN_PLOT_W / LIN_W) : LIN_PLOT_W
    const spanBp = dragOriginEndBp - dragOriginStartBp
    const deltaBp = Math.round((-dx / Math.max(10, pxSpan)) * spanBp)
    const len = totalLenBp.value
    let ns = dragOriginStartBp + deltaBp
    let ne = dragOriginEndBp + deltaBp
    if (ns < 0) {
      ne -= ns
      ns = 0
    }
    if (ne > len) {
      ns -= ne - len
      ne = len
    }
    viewStartBp.value = Math.max(0, ns)
    viewEndBp.value = Math.min(len, ne)
  }

  function onCanvasMouseUp(): void {
    dragActive = false
  }

  function showFeatureTip(e: MouseEvent, f: PhageBaseFeature): void {
    const strandLabel = f.strand >= 0 ? '+ 正链' : '- 负链'
    const nameText = f.gene ? `${f.gene} (${f.locus_tag})` : f.locus_tag || `${f.type}_${f.index}`
    const prophageTag = f.overlay_region_id ? `归属前噬菌体: ${f.overlay_region_id}` : `宿主底图 (${f.source})`
    hoverTip.value = {
      visible: true,
      x: e.clientX + 14,
      y: e.clientY + 14,
      title: `[${f.type}] ${nameText}`,
      subtitle: f.product || 'hypothetical protein',
      meta: `${(f.start_bp + 1).toLocaleString()} - ${f.end_bp.toLocaleString()} bp | ${strandLabel} | ${prophageTag}`,
      accent: f.in_prophage ? '#2563eb' : '#0f766e',
    }
  }

  function showRegionTip(e: MouseEvent, r: PhageRegionItem): void {
    hoverTip.value = {
      visible: true,
      x: e.clientX + 14,
      y: e.clientY + 14,
      title: `${r.region_id} (${r.completeness_label})`,
      subtitle: `${r.contig_id}:${r.start_1based.toLocaleString()}-${r.end_1based.toLocaleString()} (${r.length_bp.toLocaleString()} bp)`,
      meta: `Peak ${r.peak_score.toFixed(3)} | Mean ${r.mean_score.toFixed(3)} | ORF ${r.orf_count} | GC ${r.gc_percent}%`,
      accent: '#2563eb',
    }
  }

  function hideHoverTip(): void {
    hoverTip.value.visible = false
  }

  function selectFeatureItem(f: PhageBaseFeature): void {
    inspectedFeature.value = f
    if (f.overlay_region_id) {
      const reg = allRegions.value.find((r) => r.region_id === f.overlay_region_id)
      if (reg) emit('select-region', reg)
    }
  }

  function clearInspectedFeature(): void {
    inspectedFeature.value = null
  }

  function onCanvasBlankClick(): void {
    if (!dragMoved) {
      inspectedFeature.value = null
    }
    dragMoved = false
  }

  function exportSvgSnapshot(): void {
    if (!svgCanvasRef.value) return
    exportSvgElement(
      svgCanvasRef.value,
      `${props.overlayData?.contig_id || 'contig'}_phage_overlay_${viewMode.value}`,
      'svg'
    )
  }

  const minimapIndicator = computed(() => {
    const len = totalLenBp.value
    const leftPct = (viewStartBp.value / len) * 100
    const widthPct = Math.max(1.2, ((viewEndBp.value - viewStartBp.value) / len) * 100)
    return { left: `${leftPct.toFixed(2)}%`, width: `${widthPct.toFixed(2)}%` }
  })

  function onMinimapClick(e: MouseEvent): void {
    const target = e.currentTarget as HTMLElement | null
    if (!target) return
    const rect = target.getBoundingClientRect()
    const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / Math.max(1, rect.width)))
    const centerBp = ratio * totalLenBp.value
    const halfSpan = 0.5 * (viewEndBp.value - viewStartBp.value)
    const len = totalLenBp.value
    let ns = Math.round(centerBp - halfSpan)
    let ne = Math.round(centerBp + halfSpan)
    if (ns < 0) {
      ne -= ns
      ns = 0
    }
    if (ne > len) {
      ns -= ne - len
      ne = len
    }
    viewStartBp.value = Math.max(0, ns)
    viewEndBp.value = Math.min(len, ne)
  }

  return {
    viewMode,
    showBaseFeatures,
    showScoreCurve,
    showGcTrack,
    showGcSkew,
    showRejected,
    featureSearch,
    searchCursor,
    inspectedFeature,
    onFeatureSearchKeydown,
    hoverTip,
    viewStartBp,
    viewEndBp,
    circScale,
    circPanX,
    circPanY,
    svgCanvasRef,
    totalLenBp,
    avgGcPct,
    allRegions,
    allRejected,
    allBaseFeatures,
    allScoreBins,
    allBaseBins,
    isGenbankSource,
    hasIntegraseOrTransposase,
    hasRnaFeatures,
    baseLayerLabel,
    searchPlaceholder,
    activeRegion,
    matchedFeatureIndices,
    matchedFeatureList,
    jumpToMatchedFeature,
    focusInterval,
    focusRegion,
    resetView,
    zoomLinear,
    zoomCircular,
    linearZoomFactor,
    getBaseFeatureColor,
    linX,
    linearTicks,
    visibleLinearFeatures,
    visibleLinearRegions,
    visibleLinearRejected,
    linearScoreGeometry,
    linearBaseGeometry,
    circularTicks,
    circularBaseFeatures,
    circularRegions,
    circularRejected,
    circularScoreRingPath,
    circularGcRingPath,
    circularSkewRingPath,
    onCanvasWheel,
    onCanvasMouseDown,
    onCanvasMouseMove,
    onCanvasMouseUp,
    showFeatureTip,
    showRegionTip,
    hideHoverTip,
    selectFeatureItem,
    clearInspectedFeature,
    onCanvasBlankClick,
    exportSvgSnapshot,
    minimapIndicator,
    onMinimapClick,
    LIN_W,
    LIN_H,
    LIN_PAD_L,
    LIN_PAD_R,
    LIN_PLOT_W,
    CIRC_W,
    CIRC_H,
    CIRC_CX,
    CIRC_CY,
    formatBpAxis,
  }
}
