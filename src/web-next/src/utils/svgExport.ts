/**
 * svgExport.ts - 全站统一可编辑 SVG 与 PNG 矢量导出工具
 *
 * 契约：
 * - SVG 导出保留全部原生 <text> 节点（绝不将文本路径化），自动补全 UTF-8 XML 声明与 SVG 命名空间；
 * - 可选克隆插入纯白背景矩形，不污染页面原始 DOM；
 * - PNG 光栅化统一支持最大边长护栏（默认 8192 px）与 ObjectURL 及时回收。
 */

const SVG_NS = 'http://www.w3.org/2000/svg'
const SVG_MIME = 'image/svg+xml;charset=utf-8'

export interface SvgExportOptions {
  /** 可选背景色（传入如 '#ffffff' 时仅在克隆副本底层插入背景矩形，不修改原 DOM） */
  background?: string
  /** 导出完成后的回调 */
  onExported?: () => void
}

export interface PngExportOptions extends SvgExportOptions {
  /** 期望缩放倍率，默认 2 */
  scale?: number
  /** 画布最大边长像素上限，防止超大图触发 Canvas 溢出，默认 8192 */
  maxDim?: number
  /** 默认宽/高兜底（当 DOM 未挂载或尺寸为 0 时使用） */
  fallbackWidth?: number
  fallbackHeight?: number
}

function triggerAnchorDownload(url: string, downloadName: string): void {
  const link = document.createElement('a')
  link.href = url
  link.download = downloadName
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

/** 规范化导出文件名后缀为 .svg 或 .png */
export function ensureSvgFilename(filename: string, ext: 'svg' | 'png'): string {
  const baseName = filename.trim().replace(/\.(svg|png)$/i, '') || 'figure'
  return `${baseName}.${ext}`
}

/** 补全 UTF-8 XML 声明与 SVG 根命名空间，保留原生可编辑 <text> 元素 */
export function normalizeEditableSvgString(rawSvg: string): string {
  let content = rawSvg.trim()
  if (!content) return ''
  // 若 <svg 根标签缺少 xmlns，自动补充以兼容 Illustrator / Inkscape / PPT
  if (/<svg\b(?![^>]*\bxmlns=)/i.test(content)) {
    content = content.replace(/<svg\b/i, `<svg xmlns="${SVG_NS}"`)
  }
  if (!/^<\?xml\b/i.test(content)) {
    content = `<?xml version="1.0" encoding="UTF-8"?>\n${content}`
  }
  return content
}

/** 将 SVG DOM 元素序列化为可编辑 SVG 文本；可选插入背景矩形且不污染原始 DOM */
export function serializeSvgElement(
  svgEl: SVGSVGElement,
  options?: { background?: string }
): string {
  const bgColor = options?.background?.trim()
  const targetSvg = bgColor ? (svgEl.cloneNode(true) as SVGSVGElement) : svgEl
  if (bgColor) {
    if (!targetSvg.getAttribute('xmlns')) {
      targetSvg.setAttribute('xmlns', SVG_NS)
    }
    const bgRect = document.createElementNS(SVG_NS, 'rect')
    bgRect.setAttribute('width', '100%')
    bgRect.setAttribute('height', '100%')
    bgRect.setAttribute('fill', bgColor)
    targetSvg.insertBefore(bgRect, targetSvg.firstChild)
  }
  const serialized = new XMLSerializer().serializeToString(targetSvg)
  return normalizeEditableSvgString(serialized)
}

/** 直接导出 SVG 字符串为 UTF-8 .svg 文件 */
export function exportSvgString(
  rawSvg: string,
  filename: string,
  options?: SvgExportOptions
): void {
  const normalized = normalizeEditableSvgString(rawSvg)
  if (!normalized) return
  const blob = new Blob([normalized], { type: SVG_MIME })
  const url = URL.createObjectURL(blob)
  try {
    triggerAnchorDownload(url, ensureSvgFilename(filename, 'svg'))
    options?.onExported?.()
  } finally {
    URL.revokeObjectURL(url)
  }
}

/** 将 SVG DOM 元素导出为可编辑 UTF-8 .svg 文件 */
export function exportSvgElementAsSvg(
  svgEl: SVGSVGElement | null,
  filename: string,
  options?: SvgExportOptions
): void {
  if (!svgEl) return
  const svgXml = serializeSvgElement(svgEl, { background: options?.background })
  exportSvgString(svgXml, filename, { onExported: options?.onExported })
}

/** 将 SVG DOM 元素光栅化并导出为 .png 文件（内置白底与 maxDim 安全护栏） */
export async function exportSvgElementAsPng(
  svgEl: SVGSVGElement | null,
  filename: string,
  options?: PngExportOptions
): Promise<void> {
  if (!svgEl) return
  const bbox = svgEl.getBoundingClientRect()
  const fallbackW = options?.fallbackWidth ?? 1200
  const fallbackH = options?.fallbackHeight ?? 900
  const width = Math.max(1, bbox.width || Number(svgEl.getAttribute('width')) || fallbackW)
  const height = Math.max(1, bbox.height || Number(svgEl.getAttribute('height')) || fallbackH)
  const desiredScale = options?.scale ?? 2
  const maxDim = options?.maxDim ?? 8192
  const scale = Math.max(1, Math.min(desiredScale, maxDim / Math.max(width, height)))
  const background = options?.background ?? '#ffffff'

  const rawSvg = serializeSvgElement(svgEl)
  const svgBlob = new Blob([rawSvg], { type: SVG_MIME })
  const svgUrl = URL.createObjectURL(svgBlob)

  try {
    const img = new Image()
    await new Promise<void>((resolve, reject) => {
      img.onload = () => resolve()
      img.onerror = () => reject(new Error('SVG 光栅化失败'))
      img.src = svgUrl
    })
    const canvas = document.createElement('canvas')
    canvas.width = Math.round(width * scale)
    canvas.height = Math.round(height * scale)
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    ctx.fillStyle = background
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    ctx.scale(scale, scale)
    ctx.drawImage(img, 0, 0, width, height)

    const downloadName = ensureSvgFilename(filename, 'png')
    const pngUrl = canvas.toDataURL('image/png')
    triggerAnchorDownload(pngUrl, downloadName)
    options?.onExported?.()
  } finally {
    URL.revokeObjectURL(svgUrl)
  }
}
