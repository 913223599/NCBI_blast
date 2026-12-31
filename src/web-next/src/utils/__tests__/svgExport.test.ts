import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ensureSvgFilename,
  exportSvgElementAsSvg,
  exportSvgString,
  normalizeEditableSvgString,
  serializeSvgElement,
} from '../svgExport'

const WEB_SRC_ROOT = resolve(__dirname, '../..')

describe('svgExport 全站统一 SVG/PNG 导出核心', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('ensureSvgFilename 自动规范化 .svg / .png 后缀并清理空白', () => {
    expect(ensureSvgFilename('demo_map', 'svg')).toBe('demo_map.svg')
    expect(ensureSvgFilename('demo_map.png', 'svg')).toBe('demo_map.svg')
    expect(ensureSvgFilename('demo_map.SVG', 'png')).toBe('demo_map.png')
    expect(ensureSvgFilename('   ', 'svg')).toBe('figure.svg')
  })

  it('normalizeEditableSvgString 补全 XML 声明与 xmlns，且完整保留原生 <text>', () => {
    const raw = '<svg width="100" height="40"><text x="10" y="20">Editable Label</text></svg>'
    const out = normalizeEditableSvgString(raw)
    expect(out.startsWith('<?xml version="1.0" encoding="UTF-8"?>')).toBe(true)
    expect(out).toContain('xmlns="http://www.w3.org/2000/svg"')
    expect(out).toContain('<text x="10" y="20">Editable Label</text>')
    // 幂等性：重复调用不应叠加两份 XML 声明
    expect(normalizeEditableSvgString(out)).toBe(out)
  })

  it('serializeSvgElement 支持插入背景矩形而不污染原始 DOM', () => {
    const svgEl = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    svgEl.setAttribute('width', '200')
    svgEl.setAttribute('height', '100')
    const textEl = document.createElementNS('http://www.w3.org/2000/svg', 'text')
    textEl.textContent = 'GeneA'
    svgEl.appendChild(textEl)

    const xml = serializeSvgElement(svgEl, { background: '#ffffff' })
    expect(xml).toContain('fill="#ffffff"')
    expect(xml).toContain('<text>GeneA</text>')
    // 原始 DOM 子节点仍只有 textEl
    expect(svgEl.children).toHaveLength(1)
    expect(svgEl.children[0]?.tagName.toLowerCase()).toBe('text')
  })

  it('exportSvgString 与 exportSvgElementAsSvg 均触发 UTF-8 SVG 下载', () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-common-svg')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const onExported = vi.fn()

    exportSvgString('<svg><text>Hi</text></svg>', 'chart_a', { onExported })
    expect(createSpy).toHaveBeenCalledTimes(1)
    expect(clickSpy).toHaveBeenCalledTimes(1)
    expect(revokeSpy).toHaveBeenCalledWith('blob:mock-common-svg')
    expect(onExported).toHaveBeenCalledTimes(1)

    const svgEl = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    svgEl.setAttribute('width', '120')
    svgEl.setAttribute('height', '60')
    exportSvgElementAsSvg(svgEl, 'chart_b', { background: '#ffffff', onExported })
    expect(createSpy).toHaveBeenCalledTimes(2)
    expect(clickSpy).toHaveBeenCalledTimes(2)
    expect(onExported).toHaveBeenCalledTimes(2)
  })

  it('静态守卫：全站 4 处 SVG 导出入口全部复用 svgExport，不再重复手写 XMLSerializer 下载', () => {
    const mustReuseFiles = [
      'utils/genomeTrackKernel.ts',
      'modules/phylo/core/TreeExporter.ts',
      'views/Analysis/modules/pan_genomics/components/landscape/usePopulationLandscape.ts',
      'views/Analysis/modules/pan_genomics/utils/exportLandscapeFigure.ts',
    ]
    for (const rel of mustReuseFiles) {
      const content = readFileSync(resolve(WEB_SRC_ROOT, rel), 'utf-8')
      expect(content, `${rel} 应导入并复用 svgExport`).toContain('svgExport')
      expect(content, `${rel} 不应再直接调用 XMLSerializer`).not.toContain('new XMLSerializer()')
      expect(content, `${rel} 不应再手写 image/svg+xml Blob`).not.toContain('image/svg+xml')
    }
  })
})
