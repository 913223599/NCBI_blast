import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import GenomeViewerModule from '../../views/Analysis/modules/viewer/GenomeViewerModule.vue'
import StructuralOperonTrack from '../../views/Analysis/modules/phage_structure/components/StructuralOperonTrack.vue'
import { inferClusterCategory } from '../../views/Analysis/modules/pan_genomics/utils/pangenomeVariants'
import {
  FUNCTIONAL_CATEGORIES as RENDER_CATEGORIES,
  getCircularPath,
  getLinearPath,
  inferCategoryFromText as renderInferCategory,
  isHypotheticalName as renderIsHypothetical,
} from '../../views/Analysis/modules/viewer/utils/render'
import {
  FUNCTIONAL_CATEGORIES,
  bpToAngle,
  buildCircularArcPath,
  buildCircularSplitBand,
  buildCircularWaveform,
  buildLinearArrowPath,
  buildLinearWaveform,
  calculateNiceTickStep,
  computeSequenceWindowBins,
  createLinearScale,
  exportSvgElement,
  formatBpAxis,
  formatLength,
  formatTickLabel,
  getFeatureColor,
  inferCategoryFromText,
  isHypotheticalName,
  normalizeCategoryName,
  polarToCartesian,
  resolveFeatureCategory,
  shouldHandleWheelZoom,
} from '../genomeTrackKernel'

describe('genomeTrackKernel 统一基因组 SVG 渲染内核', () => {
  describe('几何与比例尺原语', () => {
    it('polarToCartesian 以 12 点钟方向为 0 度顺时针计算直角坐标', () => {
      const top = polarToCartesian(100, 200, 50, 0)
      expect(top.x).toBeCloseTo(100, 4)
      expect(top.y).toBeCloseTo(150, 4)

      const right = polarToCartesian(100, 200, 50, 90)
      expect(right.x).toBeCloseTo(150, 4)
      expect(right.y).toBeCloseTo(200, 4)

      const bottom = polarToCartesian(100, 200, 50, 180)
      expect(bottom.x).toBeCloseTo(100, 4)
      expect(bottom.y).toBeCloseTo(250, 4)

      const left = polarToCartesian(100, 200, 50, 270)
      expect(left.x).toBeCloseTo(50, 4)
      expect(left.y).toBeCloseTo(200, 4)
    })

    it('bpToAngle 正确转换坐标到角度并防御异常总长', () => {
      expect(bpToAngle(0, 1000)).toBe(0)
      expect(bpToAngle(250, 1000)).toBe(90)
      expect(bpToAngle(500, 1000)).toBe(180)
      expect(bpToAngle(100, 0)).toBe(0)
      expect(bpToAngle(100, -50)).toBe(0)
    })

    it('calculateNiceTickStep 按 1-2-5 对数阶梯生成漂亮步长', () => {
      expect(calculateNiceTickStep(1000, 8)).toBe(100)
      expect(calculateNiceTickStep(3000, 8)).toBe(200)
      expect(calculateNiceTickStep(16000, 8)).toBe(2000)
      expect(calculateNiceTickStep(45000, 8)).toBe(5000)
      expect(calculateNiceTickStep(500000, 8)).toBe(50000)
    })

    it('formatBpAxis / formatTickLabel / formatLength 准确格式化 bp/kb/Mb', () => {
      expect(formatBpAxis(500)).toBe('500 bp')
      expect(formatBpAxis(1500)).toBe('1.5 kb')
      expect(formatBpAxis(2500000)).toBe('2.50 Mb')

      expect(formatTickLabel(0)).toBe('0 bp')
      expect(formatTickLabel(500)).toBe('500 bp')
      expect(formatTickLabel(2000)).toBe('2 kb')
      expect(formatTickLabel(2500)).toBe('2.5 kb')
      expect(formatTickLabel(2000000, 4000000)).toBe('2 Mb')

      expect(formatLength(0)).toBe('0 bp')
      expect(formatLength(1250)).toBe('1.25 kb')
      expect(formatLength(1500000)).toBe('1.50 Mb')
    })

    it('createLinearScale 正确完成正反坐标映射与视口裁剪', () => {
      const scale = createLinearScale(1000, 5000, 48, 800)
      expect(scale.span).toBe(4000)
      expect(scale.toX(1000)).toBe(48)
      expect(scale.toX(3000)).toBe(448)
      expect(scale.toX(5000)).toBe(848)
      expect(scale.clampX(0)).toBe(48)
      expect(scale.clampX(9000)).toBe(848)
      expect(scale.toBp(448)).toBeCloseTo(3000, 4)
    })
  })

  describe('矢量路径原语', () => {
    it('buildLinearArrowPath 支持正反链箭头与极窄矩形退化', () => {
      const plusPath = buildLinearArrowPath({
        x1: 10,
        x2: 110,
        yTop: 20,
        yBot: 40,
        strand: '+',
        minWidthForArrow: 4,
        maxArrowWidth: 8,
      })
      expect(plusPath).toContain('M 10.0 20.0')
      expect(plusPath).toContain('L 110.0 30.0')
      expect(plusPath.endsWith('Z')).toBe(true)

      const minusPath = buildLinearArrowPath({
        x1: 10,
        x2: 110,
        yTop: 20,
        yBot: 40,
        strand: -1,
        minWidthForArrow: 4,
        maxArrowWidth: 8,
      })
      expect(minusPath).toContain('M 10.0 30.0')
      expect(minusPath).toContain('L 18.0 20.0')

      const narrowPath = buildLinearArrowPath({
        x1: 10,
        x2: 12,
        yTop: 20,
        yBot: 40,
        strand: '+',
        minWidthForArrow: 5,
      })
      expect(narrowPath).toBe('M 10.0 20.0 L 12.0 20.0 L 12.0 40.0 L 10.0 40.0 Z')
    })

    it('buildCircularArcPath 支持带箭头基因与无箭头包络弧带', () => {
      const arrowArc = buildCircularArcPath({
        startBp: 0,
        endBp: 1000,
        totalLen: 4000,
        innerR: 180,
        outerR: 210,
        strand: '+',
        withArrow: true,
      })
      expect(arrowArc.startsWith('M ')).toBe(true)
      expect(arrowArc).toContain(' A 210 210 0 0 1 ')
      expect(arrowArc.endsWith('Z')).toBe(true)

      const bandArc = buildCircularArcPath({
        startBp: 0,
        endBp: 3000,
        totalLen: 4000,
        innerR: 163,
        outerR: 204,
        withArrow: false,
      })
      expect(bandArc).toContain(' A 204 204 0 1 1 ')
      expect(bandArc).toContain(' A 163 163 0 1 0 ')

      expect(
        buildCircularArcPath({
          startBp: 0,
          endBp: 100,
          totalLen: 0,
          innerR: 10,
          outerR: 20,
        })
      ).toBe('')
    })

    it('computeSequenceWindowBins 与波形原语正确计算 GC / Skew 轨迹', () => {
      expect(computeSequenceWindowBins('')).toEqual([])
      const seq = 'GGGGCCCC'.repeat(5) + 'AAAATTTT'.repeat(5)
      const bins = computeSequenceWindowBins(seq, 10)
      expect(bins).toHaveLength(10)
      expect(bins[0]?.startBp).toBe(0)
      expect(bins[bins.length - 1]?.endBp).toBe(seq.length)
      expect(bins[0]?.gcRatio).toBeCloseTo(1, 4)
      expect(bins[9]?.gcRatio).toBeCloseTo(0, 4)

      const scale = createLinearScale(0, seq.length, 0, 200)
      const linearWf = buildLinearWaveform({
        samples: bins.map((b) => ({ bp: b.midBp, value: b.gcRatio })),
        scale,
        baselineY: 100,
        amplitude: 40,
        minVal: 0,
        maxVal: 1,
      })
      expect(linearWf.polyline.split(' ')).toHaveLength(10)
      expect(linearWf.areaPath.startsWith('M ')).toBe(true)
      expect(linearWf.areaPath.endsWith('Z')).toBe(true)

      const circWf = buildCircularWaveform({
        samples: bins.map((b) => ({ bp: b.midBp, value: b.gcRatio })),
        totalLen: seq.length,
        baseRadius: 120,
        amplitude: 20,
        minVal: 0,
        maxVal: 1,
      })
      expect(circWf.startsWith('M ')).toBe(true)
      expect(circWf.endsWith('Z')).toBe(true)

      const splitBand = buildCircularSplitBand({
        samples: bins.map((b) => ({ startBp: b.startBp, endBp: b.endBp, value: b.gcDiff })),
        totalLen: seq.length,
        innerR: 132,
        outerR: 168,
        maxAbsVal: 0.35,
      })
      expect(splitBand.baselineRadius).toBe(150)
      expect(splitBand.posPath).toContain('M ')
      expect(splitBand.negPath).toContain('M ')
    })
  })

  describe('视口交互与导出原语', () => {
    it('shouldHandleWheelZoom 仅放行 Ctrl 或 Meta 组合滚轮', () => {
      expect(shouldHandleWheelZoom(new WheelEvent('wheel', { deltaY: -100 }))).toBe(false)
      expect(shouldHandleWheelZoom(new WheelEvent('wheel', { deltaY: -100, ctrlKey: true }))).toBe(true)
      expect(shouldHandleWheelZoom(new WheelEvent('wheel', { deltaY: -100, metaKey: true }))).toBe(true)
    })

    it('exportSvgElement 触发 SVG 矢量导出并自动补全后缀', () => {
      const svgEl = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
      svgEl.setAttribute('width', '200')
      svgEl.setAttribute('height', '100')

      const createObjectUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-svg')
      const revokeObjectUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
      const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
      const onExported = vi.fn()

      exportSvgElement(svgEl, 'test_map', 'svg', { onExported })

      expect(createObjectUrlSpy).toHaveBeenCalledTimes(1)
      expect(clickSpy).toHaveBeenCalledTimes(1)
      expect(revokeObjectUrlSpy).toHaveBeenCalledWith('blob:mock-svg')
      expect(onExported).toHaveBeenCalledTimes(1)

      createObjectUrlSpy.mockRestore()
      revokeObjectUrlSpy.mockRestore()
      clickSpy.mockRestore()
    })
  })

  describe('统一功能分类与着色表', () => {
    it('FUNCTIONAL_CATEGORIES 包含标准 10 大功能类且颜色合法', () => {
      expect(Object.keys(FUNCTIONAL_CATEGORIES)).toHaveLength(10)
      expect(FUNCTIONAL_CATEGORIES['Head & Packaging']?.color).toBe('#0284c7')
      expect(FUNCTIONAL_CATEGORIES['Tail & Host Interaction']?.color).toBe('#06b6d4')
      expect(FUNCTIONAL_CATEGORIES.Lysis?.color).toBe('#f43f5e')
      expect(FUNCTIONAL_CATEGORIES.Hypothetical?.color).toBe('#94a3b8')
    })

    it('resolveFeatureCategory 优先采信后端显式分类与别名，不被正则覆写', () => {
      expect(resolveFeatureCategory('Head & Packaging', 'hypothetical protein')).toBe('Head & Packaging')
      expect(resolveFeatureCategory('tail', 'unknown product')).toBe('Tail & Host Interaction')
      expect(resolveFeatureCategory('lysis system', '')).toBe('Lysis')
      expect(normalizeCategoryName('packaging')).toBe('Head & Packaging')
    })

    it('resolveFeatureCategory 支持结构化 /note 标签 (function=/structuralrole=/category=)', () => {
      expect(resolveFeatureCategory(undefined, 'unknown', 'category=Lysis')).toBe('Lysis')
      expect(resolveFeatureCategory(undefined, '', 'function=head and packaging; score=0.9')).toBe(
        'Head & Packaging'
      )
      expect(resolveFeatureCategory(undefined, '', 'structuralrole=TAIL_FIBER_RBP')).toBe(
        'Tail & Host Interaction'
      )
      expect(resolveFeatureCategory(undefined, '', 'structuralrole=MCP')).toBe('Head & Packaging')
    })

    it('resolveFeatureCategory 核心关键词兜底与兼容导出正确命中所有核心类别', () => {
      expect(resolveFeatureCategory(undefined, 'major capsid protein')).toBe('Head & Packaging')
      expect(resolveFeatureCategory(undefined, 'phage terminase large subunit')).toBe('Head & Packaging')
      expect(resolveFeatureCategory(undefined, 'receptor-binding tail fiber')).toBe(
        'Tail & Host Interaction'
      )
      expect(resolveFeatureCategory(undefined, 'endolysin')).toBe('Lysis')
      expect(resolveFeatureCategory(undefined, 'phage integrase')).toBe('Integration & Excision')
      expect(resolveFeatureCategory(undefined, 'DNA polymerase')).toBe('Replication & Repair')
      expect(resolveFeatureCategory(undefined, 'transcriptional regulator')).toBe(
        'Transcription & Regulation'
      )
      expect(resolveFeatureCategory(undefined, 'anti-CRISPR protein')).toBe('Defense & Host Interaction')
      expect(resolveFeatureCategory(undefined, 'thioredoxin')).toBe('Metabolism & AMG')
      expect(resolveFeatureCategory(undefined, 'hypothetical protein')).toBe('Hypothetical')
      expect(resolveFeatureCategory(undefined, 'putative prophage protein')).toBe('Hypothetical')

      expect(inferCategoryFromText('major capsid protein')).toBe('Head & Packaging')
      expect(inferCategoryFromText('hypothetical protein')).toBe('Hypothetical')
      expect(isHypotheticalName('hypothetical protein')).toBe(true)
      expect(isHypotheticalName('DUF1234 domain-containing protein')).toBe(true)
      expect(isHypotheticalName('major capsid protein')).toBe(false)

      expect(getFeatureColor('tRNA')).toBe('#14b8a6')
      expect(getFeatureColor('CDS', undefined, 'endolysin')).toBe('#f43f5e')
      expect(getFeatureColor('CDS', 'Head & Packaging', 'hypothetical protein')).toBe('#0284c7')
    })
  })

  describe('组件内核集成与兼容层回归验证', () => {
    afterEach(() => {
      vi.useRealTimers()
    })

    it('GenomeViewerModule 普通滚轮不拦截页面滚动，仅 Ctrl+滚轮触发缩放拦截', async () => {
      vi.useFakeTimers()
      const gbk = [
        'LOCUS       Test_Phage              2000 bp    DNA     linear   PHG 30-NOV-2026',
        'FEATURES             Location/Qualifiers',
        '     CDS             100..600',
        '                     /locus_tag="TP_0001"',
        '                     /product="major capsid protein"',
        'ORIGIN',
        `        1 ${'ATGCGTACGT'.repeat(200)}`,
        '//',
      ].join('\n')

      const wrapper = mount(GenomeViewerModule, {
        props: {
          initialGbk: gbk,
          initialName: 'Test_Phage.gbk',
        },
      })
      await vi.advanceTimersByTimeAsync(100)

      const svgContainer = wrapper.find('.svg-container').element
      const plainWheel = new WheelEvent('wheel', { deltaY: -120, cancelable: true })
      svgContainer.dispatchEvent(plainWheel)
      expect(plainWheel.defaultPrevented).toBe(false)

      const ctrlWheel = new WheelEvent('wheel', { deltaY: -120, ctrlKey: true, cancelable: true })
      svgContainer.dispatchEvent(ctrlWheel)
      expect(ctrlWheel.defaultPrevented).toBe(true)

      wrapper.unmount()
    })

    it('StructuralOperonTrack 复用内核线性箭头路径原语渲染操作子轨道', () => {
      const wrapper = mount(StructuralOperonTrack, {
        props: {
          genomeLengthBp: 20000,
          proteins: [
            {
              locus_tag: 'ORF_01',
              start: 1000,
              end: 3000,
              strand: '+',
              length_aa: 666,
              product: 'major capsid protein',
              structural_role: 'MCP',
              role_label_cn: '主衣壳蛋白',
              phrog_id: 'PHROG_1',
              hmm_score: 120,
              ptf_is_tail: false,
              ptf_tail_prob: 0.05,
              ptf_pfam: '',
            },
          ],
        },
      })

      const paths = wrapper.findAll('path.gene-poly')
      expect(paths).toHaveLength(1)
      expect(paths[0]?.attributes('d')).toContain('M ')
      expect(paths[0]?.attributes('d')).toContain('Z')
    })

    it('pangenomeVariants.inferClusterCategory 优先消费 c.category 再回退 resolveFeatureCategory', () => {
      expect(
        inferClusterCategory({
          group_id: 'OG_1',
          category: 'Head & Packaging',
          representative_product: 'hypothetical protein',
        })
      ).toBe('Head & Packaging')

      expect(
        inferClusterCategory({
          group_id: 'OG_2',
          representative_product: 'receptor-binding tail fiber',
        })
      ).toBe('Tail & Host Interaction')
    })

    it('viewer/utils/render.ts 薄兼容层保持原有导出契约一致', () => {
      expect(RENDER_CATEGORIES).toBe(FUNCTIONAL_CATEGORIES)
      expect(renderInferCategory('endolysin')).toBe('Lysis')
      expect(renderIsHypothetical('hypothetical protein')).toBe(true)
      expect(getCircularPath({ start: 0, end: 500, strand: '+' }, 2000, { innerR: 180, outerR: 210 })).toContain(
        'M '
      )
      expect(
        getLinearPath({ start: 0, end: 500, strand: '+' }, 2000, 1000, { linearY: 10, rowHeight: 20 })
      ).toContain('M ')
    })
  })
})
