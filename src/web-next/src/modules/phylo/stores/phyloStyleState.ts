/**
 * phyloStyleState.ts - 系统发育树交互视图与发表级出图的单一样式事实源
 * 所有布局、字体、字号、主题、枝长、标尺与注释开关统一收口于此，消除多套控件状态分裂。
 */
import { reactive, ref } from 'vue'
import type {
  PublicationFigureRequest,
  PublicationStyleOptions,
  TreeVisualSettings,
} from '../types/phylo'

export function createPhyloStyleState() {
  const visual = reactive<TreeVisualSettings>({
    layout: 'rect',
    useBranchLengths: true,
    showLabels: true,
    labelFormat: 'name_acc',
    showSupport: true,
    supportThreshold: 80,
    fontSize: 13,
    fontFamily: 'sans-serif',
    showScaleBar: true,
    rowSpacing: 26,
    sortMode: 'original',
    searchQuery: '',
    showMetadataStrips: true,
    highlightStrongUfboot: true,
    journalTheme: 'nature',
    alignTipLabels: true,
    showCladeShading: true,
    italicizeTaxa: true,
    smartLabelCull: true,
  })

  const publicationConfig = reactive<PublicationStyleOptions>({
    layout: 'circular',
    formats: ['pdf', 'svg', 'png'],
    dpi: 300,
    support_style: 'dots',
    journal_width: 'auto',
    label_density: 'auto',
    clade_shading_mode: 'query_clade',
    show_genus_strip: true,
    show_host_strip: true,
    show_genome_length: true,
    show_gc_bar: true,
    show_query_star: true,
    top_genera_limit: 10,
    subtree_max_leaves: 32,
    show_figure_title: false,
    ladderize: true,
    title: '',
  })

  const lastRenderedSignature = ref<string | null>(null)
  const isRenderingPublication = ref(false)

  function buildPublicationRequest(): PublicationFigureRequest {
    const trimmedTitle = publicationConfig.title.trim()
    const fontScale = Math.max(0.65, Math.min(1.6, Number((visual.fontSize / 13).toFixed(2))))
    const supportStyle = visual.showSupport
      ? publicationConfig.support_style === 'none'
        ? 'dots'
        : publicationConfig.support_style
      : 'none'
    const effCladeMode = visual.showCladeShading
      ? publicationConfig.clade_shading_mode === 'none'
        ? 'query_clade'
        : publicationConfig.clade_shading_mode
      : 'none'

    return {
      layout: publicationConfig.layout,
      formats: publicationConfig.formats.length > 0 ? [...publicationConfig.formats] : ['pdf', 'svg', 'png'],
      dpi: publicationConfig.dpi,
      use_branch_lengths: visual.useBranchLengths,
      support_style: supportStyle,
      show_genus_strip: visual.showMetadataStrips && publicationConfig.show_genus_strip,
      show_host_strip: visual.showMetadataStrips && publicationConfig.show_host_strip,
      show_genome_length: visual.showMetadataStrips && publicationConfig.show_genome_length,
      show_gc_bar: visual.showMetadataStrips && publicationConfig.show_gc_bar,
      show_clade_shading: visual.showCladeShading,
      clade_shading_mode: effCladeMode,
      show_query_star: publicationConfig.show_query_star,
      palette: visual.journalTheme,
      font_family: visual.fontFamily,
      font_scale: fontScale,
      show_scale_bar: visual.showScaleBar,
      journal_width: publicationConfig.journal_width,
      label_density: publicationConfig.label_density,
      top_genera_limit: publicationConfig.top_genera_limit,
      subtree_max_leaves: publicationConfig.subtree_max_leaves,
      show_figure_title: publicationConfig.show_figure_title || Boolean(trimmedTitle),
      ladderize: publicationConfig.ladderize,
      label_format: visual.labelFormat,
      title: trimmedTitle || null,
    }
  }

  function computeRenderSignature(newick: string): string {
    return JSON.stringify({
      newick: (newick || '').trim(),
      req: buildPublicationRequest(),
    })
  }

  function markPublicationRendered(newick: string): void {
    lastRenderedSignature.value = computeRenderSignature(newick)
  }

  function resetRenderSignature(): void {
    lastRenderedSignature.value = null
  }

  function isPublicationStale(newick: string, hasFigures: boolean): boolean {
    if (!hasFigures || !lastRenderedSignature.value) return false
    return computeRenderSignature(newick) !== lastRenderedSignature.value
  }

  return {
    visual,
    publicationConfig,
    lastRenderedSignature,
    isRenderingPublication,
    buildPublicationRequest,
    computeRenderSignature,
    markPublicationRendered,
    resetRenderSignature,
    isPublicationStale,
  }
}
