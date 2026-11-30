// -*- coding: utf-8 -*-
/**
 * genomeTrackKernel.ts - 统一基因组 SVG 渲染内核
 *
 * 收口所有基因组/操作子/泛基因组共线性图谱共享的：
 * 1. 极坐标与线性比例尺几何原语
 * 2. 基因箭头、弧带与 GC/概率波形矢量路径原语
 * 3. 视口滚轮缩放判定与 SVG/PNG 导出原语
 * 4. 统一功能大类视觉色板与三级分类判定规则
 */

export interface Point2D {
  x: number
  y: number
}

export interface LinearScale {
  viewStart: number
  viewEnd: number
  plotLeft: number
  plotWidth: number
  span: number
  toX: (bp: number) => number
  clampX: (bp: number) => number
  toBp: (x: number) => number
}

export interface LinearArrowOptions {
  x1: number
  x2: number
  yTop: number
  yBot: number
  strand?: string | number | null
  minWidthForArrow?: number
  maxArrowWidth?: number
  arrowRatio?: number
}

export interface CircularArcOptions {
  cx?: number
  cy?: number
  startBp: number
  endBp: number
  totalLen: number
  innerR: number
  outerR: number
  strand?: string | number | null
  withArrow?: boolean
  minDegForArrow?: number
  maxArrowDeg?: number
  arrowRatio?: number
  minSpanDeg?: number
}

export interface SequenceWindowBin {
  startBp: number
  endBp: number
  midBp: number
  gcRatio: number
  gcPct: number
  gcDiff: number
  gcSkew: number
}

export interface WaveformSample {
  bp: number
  value: number
}

export interface LinearWaveformOptions {
  samples: WaveformSample[]
  scale: LinearScale
  baselineY: number
  amplitude: number
  minVal?: number
  maxVal?: number
}

export interface LinearWaveformResult {
  polyline: string
  areaPath: string
}

export interface CircularWaveformOptions {
  samples: WaveformSample[]
  totalLen: number
  cx?: number
  cy?: number
  baseRadius: number
  amplitude: number
  minVal?: number
  maxVal?: number
  minRadius?: number
  maxRadius?: number
  closed?: boolean
  minSamples?: number
}

export interface CircularSplitBandSample {
  startBp: number
  endBp: number
  value: number
}

export interface CircularSplitBandOptions {
  samples: CircularSplitBandSample[]
  totalLen: number
  cx?: number
  cy?: number
  innerR: number
  outerR: number
  maxAbsVal?: number
}

export interface CircularSplitBandResult {
  baselineRadius: number
  posPath: string
  negPath: string
}

export interface ExportSvgOptions {
  scale?: number
  background?: string
  onExported?: () => void
}

export interface FunctionalCategoryMeta {
  label: string
  color: string
  hoverColor: string
}

// ============================================================================
// 1. 几何与比例尺原语
// ============================================================================

export function polarToCartesian(cx: number, cy: number, r: number, angleDeg: number): Point2D {
  const angleInRadians = ((angleDeg - 90) * Math.PI) / 180.0
  return {
    x: cx + r * Math.cos(angleInRadians),
    y: cy + r * Math.sin(angleInRadians),
  }
}

export function bpToAngle(bp: number, totalLen: number): number {
  if (!Number.isFinite(totalLen) || totalLen <= 0) return 0
  return (bp / totalLen) * 360
}

export function calculateNiceTickStep(spanBp: number, targetTicks = 8): number {
  const safeSpan = Math.max(1, Number.isFinite(spanBp) ? spanBp : 1)
  if (safeSpan < 10) return 1
  const safeTarget = Math.max(1, targetTicks)
  const roughStep = safeSpan / safeTarget
  const mag = Math.pow(10, Math.floor(Math.log10(roughStep)))
  const norm = roughStep / mag
  let nice = 1
  if (norm >= 5) nice = 5
  else if (norm >= 2) nice = 2
  return Math.max(1, Math.round(nice * mag))
}

export function formatBpAxis(bp: number): string {
  const val = Math.round(bp)
  const abs = Math.abs(val)
  if (abs >= 1_000_000) return `${(val / 1_000_000).toFixed(2)} Mb`
  if (abs >= 1_000) return `${(val / 1_000).toFixed(1)} kb`
  return `${val} bp`
}

export function formatTickLabel(bp: number, totalLen?: number): string {
  if (bp === 0) return '0 bp'
  const abs = Math.abs(bp)
  const scaleRef = totalLen && totalLen > 0 ? Math.max(abs, totalLen) : abs
  if (abs >= 1_000_000 || (scaleRef >= 5_000_000 && abs >= 100_000)) {
    const mb = bp / 1_000_000
    return Number.isInteger(mb) ? `${mb} Mb` : `${mb.toFixed(1)} Mb`
  }
  if (abs >= 1_000) {
    const kb = bp / 1_000
    return Number.isInteger(kb) ? `${kb} kb` : `${kb.toFixed(1)} kb`
  }
  return `${bp} bp`
}

export function formatLength(len: number): string {
  if (!len) return '0 bp'
  if (len >= 1_000_000) return `${(len / 1_000_000).toFixed(2)} Mb`
  if (len >= 1_000) return `${(len / 1_000).toFixed(2)} kb`
  return `${len} bp`
}

export function createLinearScale(
  viewStart: number,
  viewEnd: number,
  plotLeft: number,
  plotWidth: number
): LinearScale {
  const span = Math.max(1, viewEnd - viewStart)
  const safePlotW = Math.max(1e-6, plotWidth)
  const plotRight = plotLeft + plotWidth

  const toX = (bp: number): number => plotLeft + ((bp - viewStart) / span) * plotWidth
  const clampX = (bp: number): number => Math.max(plotLeft, Math.min(plotRight, toX(bp)))
  const toBp = (x: number): number => viewStart + ((x - plotLeft) / safePlotW) * span

  return {
    viewStart,
    viewEnd,
    plotLeft,
    plotWidth,
    span,
    toX,
    clampX,
    toBp,
  }
}

// ============================================================================
// 2. 矢量路径原语
// ============================================================================

export function isForwardStrand(strand?: string | number | null): boolean {
  if (typeof strand === 'number') return strand >= 0
  if (typeof strand === 'string') {
    const s = strand.trim()
    return s !== '-' && s !== '-1'
  }
  return true
}

export function buildLinearArrowPath(opts: LinearArrowOptions): string {
  const {
    x1,
    x2,
    yTop,
    yBot,
    strand = '+',
    minWidthForArrow = 3,
    maxArrowWidth = 8,
    arrowRatio = 0.35,
  } = opts
  const startX = Math.min(x1, x2)
  const endX = Math.max(x1, x2)
  const w = endX - startX
  if (w <= 0) return ''

  const yMid = (yTop + yBot) / 2
  if (w < minWidthForArrow) {
    return `M ${startX.toFixed(1)} ${yTop.toFixed(1)} L ${endX.toFixed(1)} ${yTop.toFixed(1)} L ${endX.toFixed(1)} ${yBot.toFixed(1)} L ${startX.toFixed(1)} ${yBot.toFixed(1)} Z`
  }

  const aw = Math.min(maxArrowWidth, w * arrowRatio)
  if (isForwardStrand(strand)) {
    const neckX = endX - aw
    return `M ${startX.toFixed(1)} ${yTop.toFixed(1)} L ${neckX.toFixed(1)} ${yTop.toFixed(1)} L ${endX.toFixed(1)} ${yMid.toFixed(1)} L ${neckX.toFixed(1)} ${yBot.toFixed(1)} L ${startX.toFixed(1)} ${yBot.toFixed(1)} Z`
  }
  const neckX = startX + aw
  return `M ${startX.toFixed(1)} ${yMid.toFixed(1)} L ${neckX.toFixed(1)} ${yTop.toFixed(1)} L ${endX.toFixed(1)} ${yTop.toFixed(1)} L ${endX.toFixed(1)} ${yBot.toFixed(1)} L ${neckX.toFixed(1)} ${yBot.toFixed(1)} Z`
}

export function buildCircularArcPath(opts: CircularArcOptions): string {
  const {
    cx = 0,
    cy = 0,
    startBp,
    endBp,
    totalLen,
    innerR,
    outerR,
    strand = '+',
    withArrow = true,
    minDegForArrow = 0.5,
    maxArrowDeg = 2.5,
    arrowRatio = 0.35,
    minSpanDeg = 0,
  } = opts
  if (!Number.isFinite(totalLen) || totalLen <= 0) return ''

  const sAng = bpToAngle(startBp, totalLen)
  const rawEAng = bpToAngle(endBp, totalLen)
  const eAng = Math.min(359.95, Math.max(sAng + minSpanDeg, rawEAng))
  const diff = eAng - sAng
  if (diff <= 0) return ''

  if (!withArrow || diff < minDegForArrow) {
    const large = diff > 180 ? 1 : 0
    const p1 = polarToCartesian(cx, cy, outerR, sAng)
    const p2 = polarToCartesian(cx, cy, outerR, eAng)
    const p3 = polarToCartesian(cx, cy, innerR, eAng)
    const p4 = polarToCartesian(cx, cy, innerR, sAng)
    return `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)} A ${outerR} ${outerR} 0 ${large} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)} L ${p3.x.toFixed(2)} ${p3.y.toFixed(2)} A ${innerR} ${innerR} 0 ${large} 0 ${p4.x.toFixed(2)} ${p4.y.toFixed(2)} Z`
  }

  const arrowAng = Math.min(maxArrowDeg, diff * arrowRatio)
  const large = diff - arrowAng > 180 ? 1 : 0
  const midR = 0.5 * (innerR + outerR)

  if (isForwardStrand(strand)) {
    const p1 = polarToCartesian(cx, cy, outerR, sAng)
    const p2 = polarToCartesian(cx, cy, outerR, eAng - arrowAng)
    const pTip = polarToCartesian(cx, cy, midR, eAng)
    const p3 = polarToCartesian(cx, cy, innerR, eAng - arrowAng)
    const p4 = polarToCartesian(cx, cy, innerR, sAng)
    return `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)} A ${outerR} ${outerR} 0 ${large} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)} L ${pTip.x.toFixed(2)} ${pTip.y.toFixed(2)} L ${p3.x.toFixed(2)} ${p3.y.toFixed(2)} A ${innerR} ${innerR} 0 ${large} 0 ${p4.x.toFixed(2)} ${p4.y.toFixed(2)} Z`
  }

  const pTip = polarToCartesian(cx, cy, midR, sAng)
  const p1 = polarToCartesian(cx, cy, outerR, sAng + arrowAng)
  const p2 = polarToCartesian(cx, cy, outerR, eAng)
  const p3 = polarToCartesian(cx, cy, innerR, eAng)
  const p4 = polarToCartesian(cx, cy, innerR, sAng + arrowAng)
  return `M ${pTip.x.toFixed(2)} ${pTip.y.toFixed(2)} L ${p1.x.toFixed(2)} ${p1.y.toFixed(2)} A ${outerR} ${outerR} 0 ${large} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)} L ${p3.x.toFixed(2)} ${p3.y.toFixed(2)} A ${innerR} ${innerR} 0 ${large} 0 ${p4.x.toFixed(2)} ${p4.y.toFixed(2)} Z`
}

export function computeSequenceWindowBins(rawSequence: string, windowCount = 400): SequenceWindowBin[] {
  const seq = (rawSequence || '').toUpperCase()
  const len = seq.length
  if (!len) return []

  let totalG = 0
  let totalC = 0
  for (let i = 0; i < len; i++) {
    const ch = seq[i]
    if (ch === 'G') totalG++
    else if (ch === 'C') totalC++
  }
  const avgGcRatio = (totalG + totalC) / len

  const segments = Math.max(1, Math.min(len, windowCount))
  const bins: SequenceWindowBin[] = []

  for (let i = 0; i < segments; i++) {
    const startBp = Math.floor((i * len) / segments)
    const endBp = Math.max(startBp + 1, Math.floor(((i + 1) * len) / segments))
    let g = 0
    let c = 0
    for (let j = startBp; j < endBp; j++) {
      const ch = seq[j]
      if (ch === 'G') g++
      else if (ch === 'C') c++
    }
    const span = Math.max(1, endBp - startBp)
    const gcRatio = (g + c) / span
    const gcSkew = g + c === 0 ? 0 : (g - c) / (g + c)
    bins.push({
      startBp,
      endBp,
      midBp: 0.5 * (startBp + endBp),
      gcRatio,
      gcPct: gcRatio * 100,
      gcDiff: gcRatio - avgGcRatio,
      gcSkew,
    })
  }
  return bins
}

export function buildLinearWaveform(opts: LinearWaveformOptions): LinearWaveformResult {
  const { samples, scale, baselineY, amplitude, minVal = -1, maxVal = 1 } = opts
  if (!samples.length) return { polyline: '', areaPath: '' }

  const pts: string[] = []
  for (const s of samples) {
    const clampedBp = Math.max(scale.viewStart, Math.min(scale.viewEnd, s.bp))
    const x = scale.toX(clampedBp).toFixed(1)
    const clampedVal = Math.max(minVal, Math.min(maxVal, s.value))
    const y = (baselineY - clampedVal * amplitude).toFixed(1)
    pts.push(`${x},${y}`)
  }

  const firstPt = pts[0]
  const lastPt = pts[pts.length - 1]
  if (!firstPt || !lastPt) return { polyline: '', areaPath: '' }

  const firstX = firstPt.split(',')[0]
  const lastX = lastPt.split(',')[0]
  return {
    polyline: pts.join(' '),
    areaPath: `M ${firstX} ${baselineY} L ${pts.join(' L ')} L ${lastX} ${baselineY} Z`,
  }
}

export function buildCircularWaveform(opts: CircularWaveformOptions): string {
  const {
    samples,
    totalLen,
    cx = 0,
    cy = 0,
    baseRadius,
    amplitude,
    minVal = -1,
    maxVal = 1,
    minRadius,
    maxRadius,
    closed = true,
    minSamples = 3,
  } = opts
  if (!Number.isFinite(totalLen) || totalLen <= 0 || samples.length < minSamples) return ''

  const pts: string[] = []
  for (const s of samples) {
    const ang = bpToAngle(s.bp, totalLen)
    const clampedVal = Math.max(minVal, Math.min(maxVal, s.value))
    let r = baseRadius + clampedVal * amplitude
    if (typeof minRadius === 'number') r = Math.max(minRadius, r)
    if (typeof maxRadius === 'number') r = Math.min(maxRadius, r)
    const p = polarToCartesian(cx, cy, r, ang)
    pts.push(`${p.x.toFixed(1)},${p.y.toFixed(1)}`)
  }
  if (!pts.length) return ''
  return closed ? `M ${pts.join(' L ')} Z` : `M ${pts.join(' L ')}`
}

export function buildCircularSplitBand(opts: CircularSplitBandOptions): CircularSplitBandResult {
  const {
    samples,
    totalLen,
    cx = 0,
    cy = 0,
    innerR,
    outerR,
    maxAbsVal = 1,
  } = opts
  const baselineRadius = (innerR + outerR) / 2
  if (!Number.isFinite(totalLen) || totalLen <= 0 || !samples.length) {
    return { baselineRadius, posPath: '', negPath: '' }
  }

  const halfSpan = (outerR - innerR) / 2
  const safeMax = Math.max(1e-6, maxAbsVal)
  const posSegs: string[] = []
  const negSegs: string[] = []

  for (const s of samples) {
    const ratio = Math.max(-1, Math.min(1, s.value / safeMax))
    const valR = Math.max(innerR, Math.min(outerR, baselineRadius + ratio * halfSpan))
    const startAng = bpToAngle(s.startBp, totalLen)
    const endAng = bpToAngle(s.endBp, totalLen)

    const base1 = polarToCartesian(cx, cy, baselineRadius, startAng)
    const base2 = polarToCartesian(cx, cy, baselineRadius, endAng)
    const val1 = polarToCartesian(cx, cy, valR, startAng)
    const val2 = polarToCartesian(cx, cy, valR, endAng)
    const seg = `M ${base1.x},${base1.y} L ${val1.x},${val1.y} L ${val2.x},${val2.y} L ${base2.x},${base2.y} Z`

    if (s.value >= 0) posSegs.push(seg)
    else negSegs.push(seg)
  }

  return {
    baselineRadius,
    posPath: posSegs.join(' '),
    negPath: negSegs.join(' '),
  }
}

// ============================================================================
// 3. 视口交互与导出原语
// ============================================================================

export function shouldHandleWheelZoom(e: Pick<WheelEvent, 'ctrlKey' | 'metaKey'>): boolean {
  return Boolean(e.ctrlKey || e.metaKey)
}

function triggerDownloadUrl(url: string, downloadName: string): void {
  const link = document.createElement('a')
  link.href = url
  link.download = downloadName
  link.click()
}

export function exportSvgElement(
  svgEl: SVGSVGElement,
  filename: string,
  format: 'svg' | 'png',
  options?: ExportSvgOptions
): void {
  const baseName = filename.replace(/\.(svg|png)$/i, '') || 'genome_map'
  const downloadName = `${baseName}.${format}`
  const serializer = new XMLSerializer()
  const rawSvg = serializer.serializeToString(svgEl)

  if (format === 'svg') {
    const blob = new Blob([`<?xml version="1.0" encoding="UTF-8"?>\n${rawSvg}`], {
      type: 'image/svg+xml;charset=utf-8',
    })
    const url = URL.createObjectURL(blob)
    triggerDownloadUrl(url, downloadName)
    URL.revokeObjectURL(url)
    options?.onExported?.()
    return
  }

  const bbox = svgEl.getBoundingClientRect()
  const width = Math.max(1, bbox.width || Number(svgEl.getAttribute('width')) || 1200)
  const height = Math.max(1, bbox.height || Number(svgEl.getAttribute('height')) || 900)
  const scale = options?.scale ?? 2

  const canvas = document.createElement('canvas')
  canvas.width = width * scale
  canvas.height = height * scale
  const ctx = canvas.getContext('2d')
  if (!ctx) return

  ctx.scale(scale, scale)
  ctx.fillStyle = options?.background ?? '#ffffff'
  ctx.fillRect(0, 0, width, height)

  const svgBlob = new Blob([rawSvg], { type: 'image/svg+xml;charset=utf-8' })
  const url = URL.createObjectURL(svgBlob)
  const img = new Image()

  img.onload = () => {
    ctx.drawImage(img, 0, 0, width, height)
    URL.revokeObjectURL(url)
    const pngUrl = canvas.toDataURL('image/png')
    triggerDownloadUrl(pngUrl, downloadName)
    options?.onExported?.()
  }
  img.onerror = () => {
    URL.revokeObjectURL(url)
  }
  img.src = url
}

// ============================================================================
// 4. 统一功能分类与着色表
// ============================================================================

export const FUNCTIONAL_CATEGORIES: Record<string, FunctionalCategoryMeta> = {
  'Head & Packaging': {
    label: '头部与衣壳包装 (Head & Packaging)',
    color: '#0284c7',
    hoverColor: '#0369a1',
  },
  'Tail & Host Interaction': {
    label: '尾部与尾丝吸附 (Tail & Host)',
    color: '#06b6d4',
    hoverColor: '#0891b2',
  },
  'Replication & Repair': {
    label: 'DNA复制与重组修复 (Replication)',
    color: '#f59e0b',
    hoverColor: '#d97706',
  },
  Lysis: {
    label: '宿主裂解系统 (Lysis System)',
    color: '#f43f5e',
    hoverColor: '#e11d48',
  },
  'Transcription & Regulation': {
    label: '转录调控与开关 (Regulation)',
    color: '#10b981',
    hoverColor: '#059669',
  },
  'Defense & Host Interaction': {
    label: '宿主防御与互作 (Defense / Acr)',
    color: '#8b5cf6',
    hoverColor: '#7c3aed',
  },
  'Metabolism & AMG': {
    label: '辅助代谢基因 (Metabolism & AMG)',
    color: '#eab308',
    hoverColor: '#ca8a04',
  },
  'Integration & Excision': {
    label: '溶原整合与切除 (Integration)',
    color: '#6366f1',
    hoverColor: '#4f46e5',
  },
  'Other Functional': {
    label: '其他功能蛋白 (Other)',
    color: '#64748b',
    hoverColor: '#475569',
  },
  Hypothetical: {
    label: '假定蛋白与未表征 (Hypothetical)',
    color: '#94a3b8',
    hoverColor: '#64748b',
  },
}

export const CATEGORY_ALIAS_MAP: Record<string, string> = {
  packaging: 'Head & Packaging',
  structural: 'Head & Packaging',
  capsid: 'Head & Packaging',
  head: 'Head & Packaging',
  'head & packaging': 'Head & Packaging',
  'head and packaging': 'Head & Packaging',
  tail: 'Tail & Host Interaction',
  'tail & host interaction': 'Tail & Host Interaction',
  fiber: 'Tail & Host Interaction',
  connector: 'Tail & Host Interaction',
  lysis: 'Lysis',
  'lysis system': 'Lysis',
  integration: 'Integration & Excision',
  'integration & excision': 'Integration & Excision',
  'integration and excision': 'Integration & Excision',
  excision: 'Integration & Excision',
  defense: 'Defense & Host Interaction',
  'defense & host interaction': 'Defense & Host Interaction',
  acr: 'Defense & Host Interaction',
  replication: 'Replication & Repair',
  'replication & repair': 'Replication & Repair',
  repair: 'Replication & Repair',
  regulation: 'Transcription & Regulation',
  transcription: 'Transcription & Regulation',
  'transcription & regulation': 'Transcription & Regulation',
  'transcription regulation': 'Transcription & Regulation',
  metabolism: 'Metabolism & AMG',
  'metabolism & amg': 'Metabolism & AMG',
  amg: 'Metabolism & AMG',
  other: 'Other Functional',
  'other functional': 'Other Functional',
  hypothetical: 'Hypothetical',
  'unknown function': 'Hypothetical',
}

export function normalizeCategoryName(raw?: string | null): string {
  if (!raw) return 'Hypothetical'
  const trimmed = raw.trim()
  if (!trimmed) return 'Hypothetical'
  if (trimmed in FUNCTIONAL_CATEGORIES) return trimmed
  const lower = trimmed.toLowerCase()
  return CATEGORY_ALIAS_MAP[lower] || trimmed
}

function matchCanonicalCategory(raw?: string | null): string | null {
  if (!raw) return null
  const trimmed = raw.trim()
  if (!trimmed) return null
  if (trimmed in FUNCTIONAL_CATEGORIES) return trimmed
  const lower = trimmed.toLowerCase()
  return CATEGORY_ALIAS_MAP[lower] || null
}

const HYPOTHETICAL_CORE_PATTERNS: RegExp[] = [
  /^(?:conserved\s+|putative\s+|phage\s+|bacteriophage\s+|predicted\s+)*(?:hypothetical|hyphothetical|uncharacterized|uncharacterised)\b/i,
  /\b(?:unknown|unkown|unknwon)\s+function\b/i,
  /^unknown(?:\s+(?:protein|function))?$/i,
  /^(?:putative|predicted|conserved)\s+(?:phage\s+|bacteriophage\s+|prophage\s+)?protein$/i,
  /^(?:putative\s+|conserved\s+)?phage\s+protein(?:\s+gp\d+(?:[./_]\d+)*)?$/i,
  /^(?:bacteriophage|prophage)\s+[a-z0-9_-]+\s+protein\b/i,
  /^unnamed(?:\s+protein(?:\s+product)?)?$/i,
  /^(?:pfam\s*:\s*)?(?:phage\s+)?(?:protein\s+)?gp\d+(?:[./_\s]\s*(?:gp)?\d+)*(?:\s+(?:domain-containing|family)\s+protein)?$/i,
  /^orf\s*\d+$/i,
  /\b(?:duf|upf)\s*\d+\b/i,
  /^pha\s*\d+(?:\s+domain-containing\s+protein)?$/i,
  /^(?:none|na|unassigned|unsorted)$/i,
]

export function isHypotheticalName(text?: string | null): boolean {
  const normalized = (text || '').trim().replace(/_/g, ' ')
  if (!normalized) return true
  return HYPOTHETICAL_CORE_PATTERNS.some((re) => re.test(normalized))
}

const STRUCTURAL_ROLE_CATEGORY_MAP: Array<{ prefix: RegExp; category: string }> = [
  { prefix: /^(?:PORTAL|TERL|TERS|MCP|HEAD_)/i, category: 'Head & Packaging' },
  {
    prefix: /^(?:CONN_|COLLAR_|TSP|TTP|MTP|TAP|TMP|TTPA_B|INTERNAL_VIRION|TAIL_|BASEPLATE_|DIT|FIBRITIN_)/i,
    category: 'Tail & Host Interaction',
  },
  { prefix: /^LYSIS$/i, category: 'Lysis' },
  { prefix: /^INTEGRASE$/i, category: 'Integration & Excision' },
]

// 精简核心关键词兜底表（仅用于缺失后端 /category 与结构化 /note 时的兜底推断）
const CONCISE_KEYWORD_FALLBACK: Array<{ category: string; pattern: RegExp; guard?: RegExp }> = [
  {
    category: 'Tail & Host Interaction',
    pattern:
      /\b(tail|baseplate|base\s*plate|tape\s*measure|fibritin|neck\s*protein|neck\s*whisker|collar|receptor[- ]binding|adhesin|depolymerase|tailspike|tail\s*fiber|tail\s*fibre|pectate\s*lyase|sialidase|hyaluronidase)\b/i,
    guard: /\bhead\s+fiber\b/i,
  },
  {
    category: 'Head & Packaging',
    pattern:
      /\b(capsid|capsomer|coat\s*protein|portal|terminase|head\s*protein|major\s*head|minor\s*head|head\s*fiber|scaffold|scaffolding|prohead|virion\s*structural|internal\s*virion|head-tail\s*connector)\b/i,
  },
  {
    category: 'Lysis',
    pattern:
      /\b(endolysin|lysin|holin|antiholin|spanin|muramidase|amidase|endopeptidase|peptidoglycan\s*hydrolase|murein\s*hydrolase|lytic\s*transglycosylase|lysozyme|lysis)\b/i,
    guard: /\b(deamidase|amidotransferase)\b/i,
  },
  {
    category: 'Integration & Excision',
    pattern: /\b(integrase|excisionase|transposase|recombinase|invertase|intein|xis|rdf)\b/i,
    guard: /\b(exonuclease|endonuclease|holliday|rusa|ruvc|recu|uvsx|reca|rad51|homologous)\b/i,
  },
  {
    category: 'Transcription & Regulation',
    pattern:
      /\b(rna\s*polymerase|repressor|anti-?repressor|activator|transcriptional|transcription|regulator|sigma\s*factor|anti-?terminator|anti-?sigma|helix-turn-helix|hth|cro)\b/i,
  },
  {
    category: 'Replication & Repair',
    pattern:
      /\b(dna\s*polymerase|polymerase|helicase|primase|ligase|ssb|single[- ]strand(?:ed)?\s*(?:dna|binding)|topoisomerase|gyrase|endonuclease|exonuclease|nuclease|dna\s*repair|dna\s*replication|holliday|reca|ruv[abc]|rusa|uvsx|clamp\s*loader|reverse\s*transcriptase)\b/i,
    guard: /\b(anti-?restriction|coenzyme\s*a\s*ligase|coa\s*ligase)\b/i,
  },
  {
    category: 'Defense & Host Interaction',
    pattern:
      /\b(anti-?crispr|acr\b|crispr|cas\d+|anti-?defense|restriction|methyltransferase|methylase|superinfection|abortive\s*infection|toxin-antitoxin|antitoxin|toxin|immunity|virulence|hemolysin|beta-lactamase)\b/i,
  },
  {
    category: 'Metabolism & AMG',
    pattern:
      /\b(dutpase|ribonucleotide\s*reductase|thioredoxin|glutaredoxin|ferredoxin|folate|thymidylate\s*synthase|thymidine\s*kinase|phoh|mazg|photosystem|auxiliary\s*metabolic|amg|kinase|phosphatase|synthase|synthetase|reductase|dehydrogenase|transferase|hydrolase|isomerase|lyase|oxidase|deaminase)\b/i,
  },
]

function matchKeywordFallback(rawText: string): string | null {
  const normalized = rawText.toLowerCase().replace(/_/g, ' ').replace(/%3b/g, ';')
  for (const rule of CONCISE_KEYWORD_FALLBACK) {
    if (rule.guard && rule.guard.test(normalized)) continue
    if (rule.pattern.test(normalized)) return rule.category
  }
  return null
}

function parseStructuredNoteCategory(note?: string | null): string | null {
  if (!note) return null
  const regex = /(?:category|function|structuralrole|structural_role|phold\s+structure)\s*[:=]\s*([^;\n|]+)/gi
  let match: RegExpExecArray | null
  while ((match = regex.exec(note)) !== null) {
    const rawVal = (match[1] || '').trim().replace(/^["']|["']$/g, '')
    if (!rawVal) continue

    const canonical = matchCanonicalCategory(rawVal)
    if (canonical) return canonical

    for (const roleRule of STRUCTURAL_ROLE_CATEGORY_MAP) {
      if (roleRule.prefix.test(rawVal)) return roleRule.category
    }

    const keywordCat = matchKeywordFallback(rawVal)
    if (keywordCat) return keywordCat
  }
  return null
}

export function resolveFeatureCategory(
  explicitCategory?: string | null,
  product?: string | null,
  note?: string | null
): string {
  // 1. 优先校验并采信后端或结构化显式分类，不再用正则覆写
  const canonicalExplicit = matchCanonicalCategory(explicitCategory)
  if (canonicalExplicit) return canonicalExplicit

  // 2. 其次解析 /note 中的结构化标签 (function= / structuralrole= / category=)
  const noteCategory = parseStructuredNoteCategory(note)
  if (noteCategory) return noteCategory

  // 3. 最后使用精简核心关键词表兜底
  const prod = (product || '').trim()
  if (!prod || isHypotheticalName(prod)) return 'Hypothetical'

  return matchKeywordFallback(prod) || 'Other Functional'
}

export function inferCategoryFromText(product?: string | null, note?: string | null): string {
  return resolveFeatureCategory(undefined, product, note)
}

export function getFeatureColor(type: string, category?: string, product?: string): string {
  const t = (type || '').toLowerCase()
  if (t === 'trna') return '#14b8a6'
  if (t === 'rrna') return '#6366f1'
  if (t === 'tmrna') return '#a855f7'
  if (t === 'crispr') return '#ec4899'
  if (t === 'orf') return '#f43f5e'
  if (t === 'enzyme') return '#06b6d4'

  const cat = resolveFeatureCategory(category, product)
  return FUNCTIONAL_CATEGORIES[cat]?.color || '#64748b'
}
