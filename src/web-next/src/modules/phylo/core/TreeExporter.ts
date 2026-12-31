import { exportSvgElementAsPng, exportSvgElementAsSvg } from '../../../utils/svgExport'

export class TreeExporter {
  static downloadText(content: string, filename: string, mime = 'text/plain;charset=utf-8'): void {
    const blob = new Blob([content], { type: mime })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  static exportSVG(svgEl: SVGSVGElement | null, filename = 'phylo_tree.svg'): void {
    exportSvgElementAsSvg(svgEl, filename)
  }

  static async exportPNG(svgEl: SVGSVGElement | null, filename = 'phylo_tree_300dpi.png'): Promise<void> {
    await exportSvgElementAsPng(svgEl, filename, {
      scale: 3,
      maxDim: 8192,
      fallbackWidth: 800,
      fallbackHeight: 600,
      background: '#ffffff',
    })
  }
}
