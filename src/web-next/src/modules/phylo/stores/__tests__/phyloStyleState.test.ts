import { describe, expect, it } from 'vitest'
import { createPhyloStyleState } from '../phyloStyleState'

describe('phyloStyleState single source of truth', () => {
  it('maps visual settings and publication options into PublicationFigureRequest', () => {
    const state = createPhyloStyleState()
    state.visual.journalTheme = 'lancet'
    state.visual.fontFamily = 'serif'
    state.visual.fontSize = 16
    state.visual.useBranchLengths = false
    state.visual.showSupport = false
    state.visual.showScaleBar = false
    state.visual.labelFormat = 'accession'
    state.visual.showCladeShading = false
    state.publicationConfig.layout = 'composite'
    state.publicationConfig.formats = ['pdf', 'svg']
    state.publicationConfig.dpi = 600
    state.publicationConfig.title = 'Test Phage Tree'

    const req = state.buildPublicationRequest()
    expect(req.palette).toBe('lancet')
    expect(req.font_family).toBe('serif')
    expect(req.font_scale).toBeCloseTo(16 / 13, 2)
    expect(req.use_branch_lengths).toBe(false)
    expect(req.support_style).toBe('none')
    expect(req.show_scale_bar).toBe(false)
    expect(req.label_format).toBe('accession')
    expect(req.show_clade_shading).toBe(false)
    expect(req.clade_shading_mode).toBe('none')
    expect(req.layout).toBe('composite')
    expect(req.formats).toEqual(['pdf', 'svg'])
    expect(req.dpi).toBe(600)
    expect(req.show_figure_title).toBe(true)
    expect(req.title).toBe('Test Phage Tree')
  })

  it('tracks stale publication state when visual settings or newick change', () => {
    const state = createPhyloStyleState()
    const nwkA = '(A:0.1,B:0.2);'
    const nwkB = '(A:0.1,B:0.3);'

    // 尚未渲染过时，若有已生成图件则标记为非 stale（历史产物未知基线）
    expect(state.isPublicationStale(nwkA, true)).toBe(false)

    state.markPublicationRendered(nwkA)
    expect(state.isPublicationStale(nwkA, true)).toBe(false)

    state.visual.fontSize = 18
    expect(state.isPublicationStale(nwkA, true)).toBe(true)

    state.visual.fontSize = 13
    expect(state.isPublicationStale(nwkA, true)).toBe(false)

    state.visual.journalTheme = 'okabe_ito'
    expect(state.isPublicationStale(nwkA, true)).toBe(true)

    state.markPublicationRendered(nwkA)
    expect(state.isPublicationStale(nwkA, true)).toBe(false)

    // 拓扑变动（重定根或删枝）后应立即提示重新渲染
    expect(state.isPublicationStale(nwkB, true)).toBe(true)

    // 无已生成图件时不显示 stale 提示
    expect(state.isPublicationStale(nwkB, false)).toBe(false)
  })
})
