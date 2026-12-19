import { describe, expect, it } from 'vitest'
import { formatNodeDisplayLabel, PhyloTreeModel } from '../TreeModel'
import { PhyloTreeLayout } from '../TreeLayout'
import { createSvgNodesGroup, resolveFontStack } from '../TreeSvgRenderer'
import { buildPhyloExportSvg } from '../TreeExportBuilder'
import {
  buildStarPolygonPoints,
  buildTopGenusColorMap,
  computeNiceScaleValue,
  detectMonophyleticClades,
  isFormalTaxonName,
  JOURNAL_THEMES,
  mapHostToPhylum,
  splitTaxonomicLabelSegments,
} from '../JournalTheme'
import type { TreeVisualSettings } from '../../types/phylo'

const DEFAULT_VISUAL: TreeVisualSettings = {
  layout: 'rect',
  useBranchLengths: true,
  showLabels: true,
  labelFormat: 'name_acc',
  showSupport: true,
  supportThreshold: 50,
  fontSize: 13,
  fontFamily: 'sans-serif',
  showScaleBar: true,
  rowSpacing: 24,
  sortMode: 'original',
  searchQuery: '',
  showMetadataStrips: true,
  highlightStrongUfboot: true,
  journalTheme: 'nature',
  alignTipLabels: true,
  showCladeShading: true,
  italicizeTaxa: true,
  smartLabelCull: true,
}

describe('PhyloCore TreeModel & Layout', () => {
  it('parses quoted labels, scientific lengths, and bootstrap supports', () => {
    const model = new PhyloTreeModel()
    const root = model.parse("(('Taxon A':1.5e-3,Taxon_B:0.02)92:0.05,(Taxon_C:0.08,Taxon_D:0.04)78:0.03);")
    expect(root).not.toBeNull()
    expect(model.leaves.map((l) => l.name)).toEqual(['Taxon A', 'Taxon_B', 'Taxon_C', 'Taxon_D'])
    const firstInternal = root!.children[0]!
    expect(firstInternal.support).toBe(92)
    expect(model.toNewick()).toContain("'Taxon A'")
  })

  it('parses and preserves dual SH-aLRT/UFBoot supports and applies metadata strips', () => {
    const model = new PhyloTreeModel()
    const root = model.parse('((Query_Phage:0.02,Ref_A:0.03)98.5/100:0.05,Outgroup_X:0.2);')
    expect(root).not.toBeNull()
    const inner = root!.children[0]!
    expect(inner.alrt).toBe(98.5)
    expect(inner.ufboot).toBe(100)
    expect(inner.supportLabel).toBe('98.5/100')
    expect(model.toNewick()).toContain('98.5/100')

    const baseBounds = PhyloTreeLayout.compute(model, DEFAULT_VISUAL)
    model.applyNodeMetadata({
      Query_Phage: { role: 'query', genome_length: 42500 },
      Ref_A: { role: 'ictv_rep', genus: 'Warsawvirus', genome_length: 40200 },
      Outgroup_X: { role: 'outgroup', genus: 'Teseptimavirus', genome_length: 39800 },
    })
    expect(model.hasNodeMetadata).toBe(true)
    expect(model.maxGenomeLength).toBe(42500)

    const metaBounds = PhyloTreeLayout.compute(model, DEFAULT_VISUAL)
    expect(metaBounds.maxX).toBeGreaterThan(baseBounds.maxX)
  })

  it('supports midpoint and outgroup rerooting without dropping leaf names', () => {
    const model = new PhyloTreeModel()
    model.parse('((A:0.1,B:0.1)95:0.2,C:0.6,D:0.3);')
    model.rerootMidpoint()
    expect(model.root!.children.length).toBe(2)
    expect(model.leaves.map((l) => l.name).sort()).toEqual(['A', 'B', 'C', 'D'])

    const targetD = model.leaves.find((l) => l.name === 'D')!
    model.rerootOutgroup(targetD.id)
    expect(model.leaves.map((l) => l.name).sort()).toEqual(['A', 'B', 'C', 'D'])
  })

  it('prunes selected leaves and whole clades while collapsing unary nodes', () => {
    const model = new PhyloTreeModel()
    model.parse('((A:0.10,B:0.20)90:0.05,(C:0.30,D:0.40)80:0.15);')
    const cladeNames = model.leafNamesUnder(model.root!.children[1]!.id)
    expect(cladeNames.sort()).toEqual(['C', 'D'])

    const removed = model.pruneLeaves(['B'])
    expect(removed).toEqual(['B'])
    expect(model.allLeafNames().sort()).toEqual(['A', 'C', 'D'])
    expect(model.toNewick()).not.toContain('B')
    const leafA = model.leaves.find((leaf) => leaf.name === 'A')!
    expect(leafA.branchLength).toBeCloseTo(0.15, 6)

    const removedClade = model.pruneLeaves(cladeNames)
    expect(removedClade.sort()).toEqual(['C', 'D'])
    expect(model.allLeafNames()).toEqual(['A'])

    // 不允许一次剔除全部叶节点（保持原树不变）
    const before = model.toNewick()
    expect(model.pruneLeaves(['A'])).toEqual([])
    expect(model.toNewick()).toBe(before)
  })

  it('supports ladderize sorting and clade collapsing', () => {
    const model = new PhyloTreeModel()
    model.parse('(((A:0.1,B:0.1):0.1,C:0.2):0.1,D:0.3);')
    model.applySorting('ladder-right')
    expect(model.leaves[0]!.name).toBe('D')

    const clade = model.root!.children[1]!
    model.toggleCollapse(clade.id)
    expect(model.leaves.length).toBe(2)
  })

  it('computes rectangular, circular, and unrooted layouts cleanly', () => {
    const model = new PhyloTreeModel()
    model.parse('((A:0.1,B:0.2)90:0.1,(C:0.15,D:0.25)85:0.1);')

    for (const layout of ['rect', 'circular', 'unrooted'] as const) {
      const bounds = PhyloTreeLayout.compute(model, { ...DEFAULT_VISUAL, layout })
      expect(bounds.maxX).toBeGreaterThan(bounds.minX)
      expect(bounds.maxY).toBeGreaterThan(bounds.minY)
      for (const leaf of model.leaves) {
        expect(Number.isFinite(leaf.x)).toBe(true)
        expect(Number.isFinite(leaf.y)).toBe(true)
      }
    }
  })

  it('expands rectangular maxX dynamically for long taxon names', () => {
    const shortModel = new PhyloTreeModel()
    shortModel.parse('(A:0.1,B:0.2,C:0.3);')
    const shortBounds = PhyloTreeLayout.compute(shortModel, DEFAULT_VISUAL)

    const longModel = new PhyloTreeModel()
    longModel.parse('(Very_Long_Phage_Genome_Assembly_Scaffold_Identifier_001:0.1,B:0.2,C:0.3);')
    const longBounds = PhyloTreeLayout.compute(longModel, DEFAULT_VISUAL)

    expect(longBounds.maxX).toBeGreaterThan(shortBounds.maxX)
  })

  it('formats phage display labels across name_acc, name, and accession modes', () => {
    const refNode = {
      name: 'AY587007',
      meta: { role: 'ictv_rep' as const, description: 'Escherichia phage T5, complete genome' },
    }
    expect(formatNodeDisplayLabel(refNode, 'name_acc')).toBe('Escherichia phage T5 (AY587007)')
    expect(formatNodeDisplayLabel(refNode, 'name')).toBe('Escherichia phage T5')
    expect(formatNodeDisplayLabel(refNode, 'accession')).toBe('AY587007')

    const queryNode = {
      name: 'T5-E1_asm',
      meta: { role: 'query' as const, description: 'Should be ignored for queries' },
    }
    expect(formatNodeDisplayLabel(queryNode, 'name_acc')).toBe('T5-E1_asm')
  })

  it('preserves leaf metadata descriptions and dual support values across reroot and sorting', () => {
    const model = new PhyloTreeModel()
    model.parse('((Query_Phage:0.02,AY587007:0.03)98.5/100:0.05,(Ref_B:0.1,NC_055913:0.25)91/96:0.1);')
    model.applyNodeMetadata({
      Query_Phage: { role: 'query', genome_length: 104500 },
      AY587007: {
        role: 'ictv_rep',
        genus: 'Tequintavirus',
        description: 'Escherichia phage T5',
        genome_length: 121750,
      },
      Ref_B: {
        role: 'neighbor',
        genus: 'Vequintavirus',
        description: 'Escherichia phage FFH2',
        genome_length: 139000,
      },
      NC_055913: {
        role: 'outgroup',
        genus: 'Thalassavirus',
        description: 'Vibrio phage Gary',
        genome_length: 128300,
      },
    })

    model.rerootMidpoint()
    model.applySorting('ladder-right')
    const og = model.leaves.find((l) => l.name === 'NC_055913')!
    model.rerootOutgroup(og.id)

    const ayLeaf = model.leaves.find((l) => l.name === 'AY587007')!
    expect(ayLeaf.meta?.description).toBe('Escherichia phage T5')
    expect(formatNodeDisplayLabel(ayLeaf, 'name_acc')).toBe('Escherichia phage T5 (AY587007)')
    expect(model.hasNodeMetadata).toBe(true)
    const dualSupportNodes = Array.from(model.nodesById.values()).filter((n) => !n.isLeaf && n.supportLabel)
    expect(dualSupportNodes.some((n) => n.supportLabel === '98.5/100' && n.ufboot === 100)).toBe(true)
  })

  it('provides publication journal palettes, italic taxon splitting, nice scales, and clade detection', () => {
    expect(Object.keys(JOURNAL_THEMES)).toEqual(['nature', 'lancet', 'okabe_ito', 'monochrome'])
    expect(computeNiceScaleValue(0.0024)).toBe(0.002)
    expect(computeNiceScaleValue(0.14)).toBe(0.1)
    expect(computeNiceScaleValue(0.16)).toBe(0.2)
    expect(mapHostToPhylum('Escherichia coli K12')).toBe('Pseudomonadota')
    expect(mapHostToPhylum('Mycobacterium smegmatis')).toBe('Actinomycetota')
    expect(isFormalTaxonName('Tequintavirus')).toBe(true)
    expect(isFormalTaxonName('Unclassified')).toBe(false)

    expect(splitTaxonomicLabelSegments('Escherichia phage T5 (AY587007)')).toEqual([
      { text: 'Escherichia', italic: true },
      { text: ' phage T5 (AY587007)', italic: false },
    ])
    expect(splitTaxonomicLabelSegments('测试中文噬菌体01')).toEqual([
      { text: '测试中文噬菌体01', italic: false },
    ])

    const starPts = buildStarPolygonPoints(10, 10, 6, 2.5)
    expect(starPts.split(' ').length).toBe(10)

    const model = new PhyloTreeModel()
    model.parse('((Q1:0.01,(R1:0.02,R2:0.02)99:0.01)96:0.03,OG:0.2);')
    model.applyNodeMetadata({
      Q1: { role: 'query', host: 'Escherichia' },
      R1: { role: 'ictv_rep', genus: 'Tequintavirus', host: 'Escherichia' },
      R2: { role: 'neighbor', genus: 'Tequintavirus', host: 'Salmonella' },
      OG: { role: 'outgroup', genus: 'Thalassavirus', host: 'Vibrio' },
    })
    const clades = detectMonophyleticClades(model.root!, model.leaves, model.genusColors)
    expect(clades.length).toBe(1)
    expect(clades[0]!.taxonName).toBe('Tequintavirus')
    expect(clades[0]!.leafStartIdx).toBe(0)
    expect(clades[0]!.leafEndIdx).toBe(2)

    const manyLeaves = Array.from({ length: 16 }, (_, idx) => ({
      name: `L${idx}`,
      meta: { role: idx === 0 ? ('query' as const) : ('neighbor' as const), genus: `Genus${idx}` },
    }))
    const topMap = buildTopGenusColorMap(manyLeaves as any, 'nature', 6)
    expect(topMap.genusColors.size).toBe(6)
    expect(new Set(topMap.genusColors.values()).size).toBe(6)
    expect(topMap.otherGenera.size).toBe(10)

    // 仅在 genusColors 映射表中的属才生成单系背景阴影，未配色属不涂灰
    const filteredClades = detectMonophyleticClades(
      model.root!,
      model.leaves,
      new Map<string, string>()
    )
    expect(filteredClades.length).toBe(0)
  })

  it('scales rectangular width smoothly for small trees and expands for large trees', () => {
    const smallModel = new PhyloTreeModel()
    smallModel.parse('((A:0.05,B:0.08)92:0.04,(C:0.06,D:0.07)88:0.03);')
    const smallBounds = PhyloTreeLayout.compute(smallModel, { ...DEFAULT_VISUAL, rowSpacing: 24 })
    expect(smallBounds.tipAlignX).toBeLessThan(420)
    expect(smallBounds.tipAlignX).toBeGreaterThanOrEqual(240)
    // 少样本应自动拉大行距（>=34），避免缩成细扁横杠
    const leafYs = smallModel.leaves.map((l) => l.y)
    expect(Math.abs(leafYs[1]! - leafYs[0]!)).toBeGreaterThanOrEqual(34)

    const leaves26 = Array.from({ length: 26 }, (_, i) => `T${i}:0.05`).join(',')
    const largeModel = new PhyloTreeModel()
    largeModel.parse(`(${leaves26});`)
    const largeBounds = PhyloTreeLayout.compute(largeModel, { ...DEFAULT_VISUAL, rowSpacing: 24 })
    expect(largeBounds.tipAlignX).toBe(720)
  })

  it('resolves font stacks and respects showScaleBar in exported SVG', () => {
    expect(resolveFontStack('sans-serif')).toContain('Arial')
    expect(resolveFontStack('serif')).toContain('Times New Roman')
    expect(resolveFontStack('monospace')).toContain('Consolas')

    const model = new PhyloTreeModel()
    model.parse('((A:0.05,B:0.08)92:0.04,(C:0.06,D:0.07)88:0.03);')
    const serifSettings: TreeVisualSettings = {
      ...DEFAULT_VISUAL,
      fontFamily: 'serif',
      showScaleBar: false,
    }
    const bounds = PhyloTreeLayout.compute(model, serifSettings)
    const nodesGroup = createSvgNodesGroup({
      model,
      settings: serifSettings,
      bounds,
      theme: JOURNAL_THEMES.nature,
      cullBox: null,
      interactive: false,
      transformScale: 1,
      onBindClick: () => {},
    })
    const firstText = nodesGroup.querySelector('text')
    expect(firstText?.getAttribute('font-family')).toContain('Times New Roman')

    const svgNoBar = buildPhyloExportSvg(model, serifSettings, bounds, JOURNAL_THEMES.nature, 1)
    expect(svgNoBar).not.toBeNull()
    expect(svgNoBar!.textContent || '').not.toContain('substitutions/site')

    const svgWithBar = buildPhyloExportSvg(
      model,
      { ...serifSettings, showScaleBar: true },
      bounds,
      JOURNAL_THEMES.nature,
      1
    )
    expect(svgWithBar).not.toBeNull()
    expect(svgWithBar!.textContent || '').toContain('substitutions/site')
  })
})
