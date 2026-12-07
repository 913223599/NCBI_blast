/**
 * 高保真 4x Retina Canvas 渲染器与动态数据插值引擎
 * 对齐后端光栅化点阵坐标系与贝迪 THT-163-499 模切底纸效果。
 */
import type { LabelElement, LabelPrintRecord } from '../../../../../bridge/domains/biobankLabelPrint'
import { drawCode128, drawCode39, drawDataMatrix, drawQRMatrix } from './barcodeEncoder'
import type { ComputedMediaSpec } from './mediaSpecs'

const DPR = 4

let cachedMeasureCtx: CanvasRenderingContext2D | null = null
function getMeasureCtx(): CanvasRenderingContext2D | null {
  if (cachedMeasureCtx) return cachedMeasureCtx
  if (typeof document === 'undefined') return null
  const canvas = document.createElement('canvas')
  cachedMeasureCtx = canvas.getContext('2d')
  return cachedMeasureCtx
}

export interface ElementBoundingBox {
  x: number
  y: number
  w: number
  h: number
}

export interface LabelRenderOptions {
  logicalW?: number
  logicalH?: number
  is_combo?: boolean
  showGridDots?: boolean
  spec?: Partial<ComputedMediaSpec>
}

const KNOWN_OPTIONAL_PLACEHOLDERS = [
  'name',
  'latin_name',
  'subtitle',
  'vial_id',
  'code',
  'sn',
  'location',
  'passage',
  'tube_order',
  'original_code',
  'phage_original_code',
  'host',
  'initial_host',
  'optimal_host',
  'titer',
  'storage_medium',
  'lifestyle',
  'sample_type',
  'title',
  'user',
  'model',
  'sample_code',
  'box_code',
  'source_flag',
] as const

export function interpolateLabelText(
  rawText: string | undefined,
  data?: Partial<LabelPrintRecord> | null
): string {
  if (!rawText) return ''
  let str = String(rawText)
  const itemData: Record<string, string | number | undefined> = data ? { ...data } : {}

  for (const [k, rawVal] of Object.entries(itemData)) {
    const val = rawVal !== undefined && rawVal !== null ? String(rawVal) : ''
    str = str.replace(new RegExp(`\\{${k}\\}`, 'g'), val)
  }

  str = str.replace(/\{inspector\}/g, String(itemData.inspector || 'QC-01'))
  str = str.replace(/\{batch\}/g, String(itemData.batch || 'B2026-A'))

  const now = new Date()
  str = str.replace(/\{date(?::([^}]+))?\}/g, (_match, param: string | undefined) => {
    const targetDate = new Date(now.getTime())
    let format = 'YYYY-MM-DD'
    if (param) {
      if (param.startsWith('+') && param.endsWith('d')) {
        const days = parseInt(param.slice(1, -1), 10) || 0
        targetDate.setDate(targetDate.getDate() + days)
      } else if (param.startsWith('+') && param.endsWith('y')) {
        const years = parseInt(param.slice(1, -1), 10) || 0
        targetDate.setFullYear(targetDate.getFullYear() + years)
      } else {
        format = param
      }
    }

    const yyyy = targetDate.getFullYear()
    const mm = String(targetDate.getMonth() + 1).padStart(2, '0')
    const dd = String(targetDate.getDate()).padStart(2, '0')
    const hh = String(targetDate.getHours()).padStart(2, '0')
    const ii = String(targetDate.getMinutes()).padStart(2, '0')
    const ss = String(targetDate.getSeconds()).padStart(2, '0')

    if (format === 'YYYYMMDD') return `${yyyy}${mm}${dd}`
    if (format === 'YYYY/MM/DD') return `${yyyy}/${mm}/${dd}`
    if (format === 'HH:mm:ss') return `${hh}:${ii}:${ss}`
    if (format === 'YYYY-MM-DD HH:mm') return `${yyyy}-${mm}-${dd} ${hh}:${ii}`
    return `${yyyy}-${mm}-${dd}`
  })

  for (const optKey of KNOWN_OPTIONAL_PLACEHOLDERS) {
    if (str.includes(`{${optKey}}`)) {
      str = str.replace(new RegExp(`\\{${optKey}\\}`, 'g'), '')
    }
  }

  return str
}

export function getElementBoundingBox(
  el: LabelElement,
  data?: Partial<LabelPrintRecord> | null,
  maxW = 280
): ElementBoundingBox {
  const type = el.type || 'text'
  const x = Math.round(el.x || 0)
  const y = Math.round(el.y || 0)

  if (type === 'text') {
    const content = interpolateLabelText(el.content, data)
    const size = Math.round(el.size || 13)
    const isBold = el.bold ? '600 ' : 'normal '
    let fontFam = "'Microsoft YaHei', 'PingFang SC', sans-serif"
    if (el.font_family === 'arial') fontFam = 'Arial, sans-serif'
    else if (el.font_family === 'simhei') fontFam = "'SimHei', sans-serif"
    else if (el.font_family === 'simsun') fontFam = "'SimSun', serif"

    const mCtx = getMeasureCtx()
    let textW = Math.max(8, content.length * Math.round(size * 0.65))
    if (mCtx) {
      mCtx.font = `${isBold}${size}px ${fontFam}`
      mCtx.textBaseline = 'top'
      textW = Math.max(8, Math.ceil(mCtx.measureText(content || '').width))
    }

    if (el.invert) {
      const padX = 4
      const padY = 2
      let bgX = x - padX
      if (el.align === 'center') bgX = Math.round(x - textW / 2 - padX)
      else if (el.align === 'right') bgX = Math.round(x - textW - padX)
      return { x: bgX, y: y - padY, w: textW + padX * 2, h: size + padY * 2 }
    }

    const padY = Math.max(2, Math.round(size * 0.1))
    const padX = 2
    const boxH = Math.max(12, Math.round(size * 1.06) + padY * 2)
    const boxW = textW + padX * 2
    let boxX = x - padX
    if (el.align === 'center') boxX = Math.round(x - textW / 2 - padX)
    else if (el.align === 'right') boxX = Math.round(x - textW - padX)
    return { x: boxX, y: y - padY, w: boxW, h: boxH }
  }

  if (type === 'barcode') {
    const h = Math.round(el.h || 45)
    let calcW: number
    if (el.w && el.w > 0) {
      calcW = Math.round(el.w)
    } else {
      const isCombo = maxW >= 260 && x < 184
      calcW = isCombo ? Math.max(40, 182 - 2 * x) : Math.max(60, maxW - 2 * x)
    }
    return { x, y, w: calcW, h }
  }

  if (type === 'qr') {
    const mag = Math.round(el.mag || 3)
    const size = mag * 22
    return { x, y, w: size, h: size }
  }

  if (type === 'datamatrix') {
    const size = Math.round(el.size || 36)
    return { x, y, w: size, h: size }
  }

  if (type === 'circle') {
    const r = Math.round(el.r || 38)
    const cx = Math.round(el.cx ?? x + r)
    const cy = Math.round(el.cy ?? y + r)
    return { x: cx - r, y: cy - r, w: r * 2, h: r * 2 }
  }

  if (type === 'line') {
    const x2 = Math.round(el.x2 ?? x + 100)
    const y2 = Math.round(el.y2 ?? y)
    return {
      x: Math.min(x, x2),
      y: Math.min(y, y2) - 2,
      w: Math.max(10, Math.abs(x2 - x)),
      h: Math.max(6, Math.abs(y2 - y) + 4),
    }
  }

  if (type === 'rect') {
    return {
      x,
      y,
      w: Math.round(el.w || maxW - 4),
      h: Math.round(el.h || 100),
    }
  }

  return { x, y, w: 30, h: 30 }
}

function drawRoundedRectPath(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
  radius: number
): void {
  const maxR = Math.max(0, Math.min(width / 2, height / 2))
  const r = Math.min(Math.max(0, radius || 0), maxR)
  ctx.beginPath()
  if (r <= 0) {
    ctx.rect(x, y, width, height)
  } else if (typeof ctx.roundRect === 'function') {
    ctx.roundRect(x, y, width, height, r)
  } else {
    ctx.moveTo(x + r, y)
    ctx.arcTo(x + width, y, x + width, y + height, r)
    ctx.arcTo(x + width, y + height, x, y + height, r)
    ctx.arcTo(x, y + height, x, y, r)
    ctx.arcTo(x, y, x + width, y, r)
  }
  ctx.closePath()
}

function drawComboBackdrop(
  ctx: CanvasRenderingContext2D,
  logicalW: number,
  logicalH: number,
  spec?: Partial<ComputedMediaSpec>
): void {
  ctx.fillStyle = '#e2e8f0'
  ctx.fillRect(0, 0, logicalW, logicalH)

  const bodyW = spec?.body_width_dots || 182
  ctx.save()
  ctx.fillStyle = '#ffffff'
  drawRoundedRectPath(ctx, 2, 2, bodyW, logicalH - 4, 3)
  ctx.fill()
  ctx.strokeStyle = '#cbd5e1'
  ctx.lineWidth = 1
  ctx.stroke()
  ctx.restore()

  const tearX = bodyW + 6
  ctx.save()
  ctx.setLineDash([3, 3])
  ctx.strokeStyle = '#94a3b8'
  ctx.beginPath()
  ctx.moveTo(tearX, 2)
  ctx.lineTo(tearX, logicalH - 2)
  ctx.stroke()
  ctx.restore()

  const capR = spec?.cap_diameter_dots ? Math.round(spec.cap_diameter_dots / 2) : 38
  ctx.save()
  ctx.fillStyle = '#ffffff'
  ctx.beginPath()
  ctx.arc(235, Math.round(logicalH / 2), capR, 0, 2 * Math.PI)
  ctx.fill()
  ctx.strokeStyle = '#cbd5e1'
  ctx.lineWidth = 1
  ctx.stroke()
  ctx.restore()
}

function drawSingleElement(
  ctx: CanvasRenderingContext2D,
  el: LabelElement,
  data: Partial<LabelPrintRecord> | null | undefined,
  logicalW: number,
  isCombo: boolean,
  spec?: Partial<ComputedMediaSpec>
): void {
  const type = el.type || 'text'
  const x = Math.round(el.x || 0)
  const y = Math.round(el.y || 0)

  if (type === 'text') {
    const content = interpolateLabelText(el.content, data)
    if (!content) return
    const size = Math.round(el.size || 13)
    const isBold = el.bold ? '600 ' : 'normal '
    let fontFam = "'Microsoft YaHei', 'PingFang SC', sans-serif"
    if (el.font_family === 'arial') fontFam = 'Arial, sans-serif'
    else if (el.font_family === 'simhei') fontFam = "'SimHei', sans-serif"
    else if (el.font_family === 'simsun') fontFam = "'SimSun', serif"

    ctx.font = `${isBold}${size}px ${fontFam}`
    ctx.textAlign = (el.align as CanvasTextAlign) || 'left'
    ctx.textBaseline = 'top'

    if (el.invert) {
      const textW = Math.ceil(ctx.measureText(content).width)
      const padX = 4
      const padY = 2
      let bgX = x - padX
      if (el.align === 'center') bgX = Math.round(x - textW / 2 - padX)
      else if (el.align === 'right') bgX = Math.round(x - textW - padX)

      ctx.fillStyle = '#000000'
      drawRoundedRectPath(ctx, bgX, y - padY, textW + padX * 2, size + padY * 2, 2)
      ctx.fill()
      ctx.fillStyle = '#ffffff'
    } else {
      ctx.fillStyle = '#000000'
    }
    ctx.fillText(content, x, y)
    return
  }

  if (type === 'circle') {
    const r = Math.round(el.r || 38)
    const cx = Math.round(el.cx ?? x + r)
    const cy = Math.round(el.cy ?? y + r)
    ctx.beginPath()
    ctx.arc(cx, cy, r, 0, 2 * Math.PI)
    if (el.dashed) ctx.setLineDash([3, 2])
    if (el.filled) {
      ctx.fillStyle = '#000000'
      ctx.fill()
    } else {
      ctx.strokeStyle = '#000000'
      ctx.lineWidth = Math.max(1, Math.round(el.thickness || 1))
      ctx.stroke()
    }
    return
  }

  if (type === 'line') {
    const x2 = Math.round(el.x2 ?? x + 100)
    const y2 = Math.round(el.y2 ?? y)
    ctx.strokeStyle = '#000000'
    ctx.lineWidth = Math.max(1, Math.round(el.width || el.thickness || 1))
    if (el.dashed) ctx.setLineDash([3, 2])
    ctx.beginPath()
    ctx.moveTo(x + 0.5, y + 0.5)
    ctx.lineTo(x2 + 0.5, y2 + 0.5)
    ctx.stroke()
    return
  }

  if (type === 'rect') {
    const rectW = Math.round(el.w || 50)
    const rectH = Math.round(el.h || 50)
    const lineW = Math.max(1, Math.round(el.thickness || el.width || 1))
    const radius = Math.max(0, Math.round(el.corner_radius || el.radius || el.rounding || 0))
    ctx.setLineDash(el.dashed ? [3, 2] : [])

    if (el.filled) {
      ctx.fillStyle = '#000000'
      if (radius > 0) {
        drawRoundedRectPath(ctx, x, y, rectW, rectH, radius)
        ctx.fill()
      } else {
        ctx.fillRect(x, y, rectW, rectH)
      }
    } else {
      ctx.strokeStyle = '#000000'
      ctx.lineWidth = lineW
      const offset = lineW % 2 === 1 ? 0.5 : 0
      if (radius > 0) {
        drawRoundedRectPath(ctx, x + offset, y + offset, rectW, rectH, radius)
        ctx.stroke()
      } else {
        ctx.strokeRect(x + offset, y + offset, rectW, rectH)
      }
    }
    return
  }

  if (type === 'barcode') {
    const code = interpolateLabelText(el.content, data)
    const barH = Math.round(el.h || 45)
    const showText = el.show_text !== false
    const comboBodyW = spec?.body_width_dots || 182
    const defaultW =
      isCombo && x < comboBodyW ? Math.max(40, comboBodyW - 2 * x) : Math.max(60, logicalW - 2 * x)
    const barcodeW = el.w && el.w > 0 ? Math.round(el.w) : defaultW
    const opts = { font_size: el.font_size || el.size || 10, font_family: el.font_family || 'arial' }
    if (el.barcode_type === 'code39') {
      drawCode39(ctx, code, x, y, barcodeW, barH, showText, opts)
    } else {
      drawCode128(ctx, code, x, y, barcodeW, barH, showText, opts)
    }
    return
  }

  if (type === 'qr') {
    const qrData = interpolateLabelText(el.content, data)
    const mag = Math.round(el.mag || 3)
    drawQRMatrix(ctx, qrData, x, y, mag * 22)
    return
  }

  if (type === 'datamatrix') {
    const dmData = interpolateLabelText(el.content, data)
    drawDataMatrix(ctx, dmData, x, y, Math.round(el.size || 36))
  }
}

export function renderLabelCanvas(
  canvas: HTMLCanvasElement | null,
  elements: LabelElement[],
  data?: Partial<LabelPrintRecord> | null,
  options: LabelRenderOptions = {}
): void {
  if (!canvas) return
  const logicalW = options.logicalW || 240
  const logicalH = options.logicalH || 120

  if (canvas.width !== logicalW * DPR || canvas.height !== logicalH * DPR) {
    canvas.width = logicalW * DPR
    canvas.height = logicalH * DPR
    canvas.style.width = `${logicalW}px`
    canvas.style.height = `${logicalH}px`
  }

  const ctx = canvas.getContext('2d')
  if (!ctx) return

  ctx.save()
  ctx.scale(DPR, DPR)
  ctx.imageSmoothingEnabled = true
  ctx.imageSmoothingQuality = 'high'

  const isCombo = Boolean(options.is_combo || options.spec?.is_combo)
  if (isCombo) {
    drawComboBackdrop(ctx, logicalW, logicalH, options.spec)
  } else {
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, logicalW, logicalH)
  }

  if (options.showGridDots) {
    ctx.save()
    ctx.fillStyle = 'rgba(148, 163, 184, 0.4)'
    for (let gx = 8; gx < logicalW; gx += 8) {
      for (let gy = 8; gy < logicalH; gy += 8) {
        ctx.fillRect(gx, gy, 1, 1)
      }
    }
    ctx.restore()
  }

  for (const el of elements) {
    if (el.hidden) continue
    ctx.save()
    if (el.rotation && el.rotation !== 0) {
      const bbox = getElementBoundingBox(el, data, logicalW)
      const cx = bbox.x + bbox.w / 2
      const cy = bbox.y + bbox.h / 2
      ctx.translate(cx, cy)
      ctx.rotate((el.rotation * Math.PI) / 180)
      ctx.translate(-cx, -cy)
    }
    drawSingleElement(ctx, el, data, logicalW, isCombo, options.spec)
    ctx.restore()
  }

  ctx.restore()
}

export function renderBlankLabelCanvas(
  canvas: HTMLCanvasElement | null,
  width = 240,
  height = 120
): void {
  if (!canvas) return
  canvas.width = width * DPR
  canvas.height = height * DPR
  canvas.style.width = `${width}px`
  canvas.style.height = `${height}px`

  const ctx = canvas.getContext('2d')
  if (!ctx) return

  ctx.save()
  ctx.scale(DPR, DPR)
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, width, height)
  ctx.fillStyle = '#94a3b8'
  ctx.font = '12px sans-serif'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText('未打印 / 空白', width / 2, height / 2)
  ctx.restore()
}
