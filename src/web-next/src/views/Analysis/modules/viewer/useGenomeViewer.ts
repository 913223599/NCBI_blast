/**
 * useGenomeViewer - 基因组环形/线性序列图谱视口、解析、过滤、轨迹与导出状态管理
 * 从 GenomeViewerModule.vue 拆解而出，聚焦计算与交互逻辑。
 */
import { computed, nextTick, onActivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { getBridge } from '../../../../bridge'
import { useWorkflowBusStore } from '../../../../stores/workflowBus'
import { parseGenBank, parseFasta, type GenomeFeature } from './utils/parser'
import { calculateGC, calculateEnzymes } from './utils/calculations'
import {
  bpToAngle,
  calculateNiceTickStep,
  createLinearScale,
  exportSvgElement,
  formatTickLabel,
  polarToCartesian,
  shouldHandleWheelZoom,
} from '../../../../utils/genomeTrackKernel'
import { extractFeatureSequence, translateDNA } from './utils/sequence'
import { copyTextToClipboard } from '../../../../utils/clipboard'
import { createLogger } from '../../../../utils/logger'
const logger = createLogger('useGenomeViewer')

export interface GenomeViewerProps {
  initialGbk?: string
  initialName?: string
}

export function useGenomeViewer(props: GenomeViewerProps) {
  const activePinia = getActivePinia()
  const workflowBus = activePinia ? useWorkflowBusStore(activePinia) : null

  const fileName = ref('')
  const sequenceLength = ref(0)
  const rawSequence = ref('')
  const features = ref<GenomeFeature[]>([])
  const viewMode = ref<'circular' | 'linear'>('circular')
  const isComputing = ref(false)
  const toastMessage = ref('')
  const isSidebarCollapsed = ref(false)
  const canvasArea = ref<HTMLElement | null>(null)
  const canvasWidth = ref(960)
  let resizeObserver: ResizeObserver | null = null

  const searchQuery = ref('')
  const selectedCategoryFilter = ref('ALL')
  const strandFilter = ref('ALL')
  const highlightedCategory = ref('')
  const selectedFeature = ref<GenomeFeature | null>(null)
  const hoverFeature = ref<GenomeFeature | null>(null)

  const showGC = ref(true)
  const showEnzymes = ref(false)
  const showPositions = ref(true)

  const outerRadius = 245
  const innerRadius = 180
  const midSplitRadius = 212.5
  const gcBaselineR = 150
  const skewBaselineR = 110
  const centerCardRadius = 75

  const zoomScale = ref(1)
  const panX = ref(0)
  const panY = ref(0)
  let isPanning = false
  let startMouseX = 0
  let startMouseY = 0
  let initialPanX = 0
  let initialPanY = 0

  const tooltipX = ref(0)
  const tooltipY = ref(0)
  const svgRef = ref<SVGSVGElement | null>(null)

  const computedLinearBaseWidth = computed(() => Math.max(640, (canvasWidth.value || 960) - 96))
  const computedLinearWidth = computed(() => Math.round(computedLinearBaseWidth.value * zoomScale.value))

  const overallGC = computed(() => {
    if (!rawSequence.value || rawSequence.value.length === 0) return 0
    const seq = rawSequence.value.toUpperCase()
    let gcCount = 0
    for (let i = 0; i < seq.length; i++) {
      if (seq[i] === 'G' || seq[i] === 'C') gcCount++
    }
    return Number(((gcCount / seq.length) * 100).toFixed(2))
  })

  const prophageOverlayFeatures = computed(() =>
    features.value.filter((f: GenomeFeature) => f.type === 'prophage_region')
  )

  const baseTrackFeatures = computed(() =>
    features.value.filter((f: GenomeFeature) => f.type !== 'prophage_region')
  )

  const categoryCounts = computed(() => {
    const counts: Record<string, number> = {}
    for (const f of baseTrackFeatures.value) {
      const cat = f.category || 'Hypothetical'
      counts[cat] = (counts[cat] || 0) + 1
    }
    return counts
  })

  function matchesSearchAndFilter(f: GenomeFeature): boolean {
    if (searchQuery.value) {
      const q = searchQuery.value.toLowerCase()
      const matchName = (f.name || '').toLowerCase().includes(q)
      const matchLocus = (f.locus_tag || '').toLowerCase().includes(q)
      const matchProduct = (f.product || '').toLowerCase().includes(q)
      const matchGene = (f.gene || '').toLowerCase().includes(q)
      if (!matchName && !matchLocus && !matchProduct && !matchGene) return false
    }
    if (selectedCategoryFilter.value !== 'ALL' && f.category !== selectedCategoryFilter.value) {
      return false
    }
    if (strandFilter.value !== 'ALL' && f.strand !== strandFilter.value) {
      return false
    }
    return true
  }

  function isFeatureDimmed(f: GenomeFeature): boolean {
    if (selectedFeature.value) {
      if (selectedFeature.value.type === 'prophage_region') {
        return !(f.start >= selectedFeature.value.start && f.end <= selectedFeature.value.end)
      }
      return selectedFeature.value !== f
    }
    if (highlightedCategory.value) {
      return f.category !== highlightedCategory.value
    }
    if (searchQuery.value || selectedCategoryFilter.value !== 'ALL' || strandFilter.value !== 'ALL') {
      return !matchesSearchAndFilter(f)
    }
    return false
  }

  const filteredFeatures = computed(() => baseTrackFeatures.value.filter(matchesSearchAndFilter))

  const gcPaths = computed(() => {
    if (!rawSequence.value || !showGC.value) {
      return {
        gcPathData: '',
        gcHighPathData: '',
        gcLowPathData: '',
        gcSkewPosPathData: '',
        gcSkewNegPathData: '',
        gcBaselineRadius: gcBaselineR,
        skewBaselineRadius: skewBaselineR,
      }
    }
    return calculateGC(
      rawSequence.value,
      { innerR: 132, outerR: 168 },
      { innerR: 95, outerR: 125 }
    )
  })

  const enzymes = computed(() => {
    if (!rawSequence.value || !showEnzymes.value) return []
    return calculateEnzymes(rawSequence.value)
  })

  const renderCircularEnzymes = computed(() => enzymes.value.slice(0, 36))

  const circularTicks = computed(() => {
    if (!sequenceLength.value) return []
    const len = sequenceLength.value
    const step = calculateNiceTickStep(len, 8)
    const ticks = []
    for (let pos = 0; pos < len; pos += step) {
      const angle = bpToAngle(pos, len)
      const isMajor = pos % (step * 5) === 0 || pos === 0
      const p1 = polarToCartesian(0, 0, outerRadius + 8, angle)
      const p2 = polarToCartesian(0, 0, outerRadius + (isMajor ? 18 : 13), angle)
      ticks.push({ x1: p1.x, y1: p1.y, x2: p2.x, y2: p2.y, major: isMajor, pos })
    }
    return ticks
  })

  const majorCircularTicks = computed(() => {
    if (!sequenceLength.value) return []
    const len = sequenceLength.value
    const step = calculateNiceTickStep(len, 8) * 5
    const ticks = []
    for (let pos = 0; pos < len; pos += step) {
      const angle = bpToAngle(pos, len)
      const p = polarToCartesian(0, 0, outerRadius + 32, angle)
      ticks.push({
        tx: p.x,
        ty: p.y,
        label: formatTickLabel(pos, len),
        anchor: angle > 10 && angle < 170 ? 'start' : angle > 190 && angle < 350 ? 'end' : 'middle',
      })
    }
    return ticks
  })

  const linearTicks = computed(() => {
    if (!sequenceLength.value) return []
    const len = sequenceLength.value
    const step = calculateNiceTickStep(len, 8)
    const scale = createLinearScale(0, len, 0, computedLinearWidth.value)
    const ticks = []
    for (let pos = 0; pos <= len; pos += step) {
      ticks.push({ x: scale.toX(pos), major: pos % (step * 5) === 0 || pos === 0, pos })
    }
    return ticks
  })

  const majorLinearTicks = computed(() => {
    if (!sequenceLength.value) return []
    const len = sequenceLength.value
    const step = calculateNiceTickStep(len, 8) * 5
    const scale = createLinearScale(0, len, 0, computedLinearWidth.value)
    const ticks = []
    for (let pos = 0; pos <= len; pos += step) {
      ticks.push({ x: scale.toX(pos), label: formatTickLabel(pos, len) })
    }
    return ticks
  })

  function selectFeature(feat: GenomeFeature) {
    selectedFeature.value = feat
  }

  function toggleHighlightCategory(catKey: string) {
    highlightedCategory.value = highlightedCategory.value === catKey ? '' : catKey
  }

  function handleCanvasClick(e: MouseEvent) {
    const target = e.target as HTMLElement
    if (target.tagName === 'svg' || target.classList.contains('svg-container')) {
      selectedFeature.value = null
    }
  }

  function showToast(msg: string) {
    toastMessage.value = msg
    setTimeout(() => {
      toastMessage.value = ''
    }, 2000)
  }

  function updateCanvasWidth(): void {
    const w = canvasArea.value?.clientWidth
    if (typeof w === 'number' && w > 0) {
      canvasWidth.value = w
    }
  }

  function resetView() {
    zoomScale.value = 1
    panY.value = 0
    if (viewMode.value === 'linear') {
      updateCanvasWidth()
      const vw = canvasWidth.value || 960
      const targetW = computedLinearBaseWidth.value
      panX.value = Math.max(24, Math.round((vw - targetW) / 2))
    } else {
      panX.value = 0
    }
  }

  function toggleSidebar(): void {
    isSidebarCollapsed.value = !isSidebarCollapsed.value
    void nextTick(() => {
      updateCanvasWidth()
      if (viewMode.value === 'linear') {
        resetView()
      }
    })
  }

  function handleZoom(e: WheelEvent) {
    if (!shouldHandleWheelZoom(e)) return
    e.preventDefault()
    const delta = e.deltaY > 0 ? -0.1 : 0.1
    const prevScale = zoomScale.value
    const nextScale = Number(Math.min(Math.max(0.4, prevScale + delta), 4.5).toFixed(2))
    if (viewMode.value === 'linear' && nextScale !== prevScale) {
      const vw = canvasWidth.value || 960
      const centerRatio = (vw / 2 - panX.value) / Math.max(1, computedLinearBaseWidth.value * prevScale)
      zoomScale.value = nextScale
      panX.value = Math.round(vw / 2 - centerRatio * computedLinearBaseWidth.value * nextScale)
    } else {
      zoomScale.value = nextScale
    }
  }

  function zoomIn() {
    const prevScale = zoomScale.value
    const nextScale = Math.min(4.5, Number((prevScale + 0.2).toFixed(2)))
    if (viewMode.value === 'linear' && nextScale !== prevScale) {
      const vw = canvasWidth.value || 960
      const centerRatio = (vw / 2 - panX.value) / Math.max(1, computedLinearBaseWidth.value * prevScale)
      zoomScale.value = nextScale
      panX.value = Math.round(vw / 2 - centerRatio * computedLinearBaseWidth.value * nextScale)
    } else {
      zoomScale.value = nextScale
    }
  }

  function zoomOut() {
    const prevScale = zoomScale.value
    const nextScale = Math.max(0.4, Number((prevScale - 0.2).toFixed(2)))
    if (viewMode.value === 'linear' && nextScale !== prevScale) {
      const vw = canvasWidth.value || 960
      const centerRatio = (vw / 2 - panX.value) / Math.max(1, computedLinearBaseWidth.value * prevScale)
      zoomScale.value = nextScale
      panX.value = Math.round(vw / 2 - centerRatio * computedLinearBaseWidth.value * nextScale)
    } else {
      zoomScale.value = nextScale
    }
  }

  function startPan(e: MouseEvent) {
    if (e.button !== 0) return
    isPanning = true
    startMouseX = e.clientX
    startMouseY = e.clientY
    initialPanX = panX.value
    initialPanY = panY.value
  }

  function doPan(e: MouseEvent) {
    if (!isPanning) {
      tooltipX.value = e.clientX + 16
      tooltipY.value = e.clientY + 16
      return
    }
    panX.value = initialPanX + (e.clientX - startMouseX)
    panY.value = initialPanY + (e.clientY - startMouseY)
  }

  function endPan() {
    isPanning = false
  }

  function loadSequenceData(content: string, name: string) {
    isComputing.value = true
    setTimeout(() => {
      try {
        if (content.includes('LOCUS') || content.includes('FEATURES')) {
          const parsed = parseGenBank(content)
          rawSequence.value = parsed.sequence
          sequenceLength.value = parsed.sequence.length
          features.value = parsed.features
        } else {
          const parsed = parseFasta(content)
          rawSequence.value = parsed.sequence
          sequenceLength.value = parsed.sequence.length
          features.value = []
        }
        fileName.value = name
        resetView()
      } catch (err) {
        logger.error('解析序列失败:', err)
      } finally {
        isComputing.value = false
      }
    }, 50)
  }

  function handleFileUpload(e: Event) {
    const input = e.target as HTMLInputElement
    if (!input.files || input.files.length === 0) return
    const file = input.files[0]
    if (!file) return
    fileName.value = file.name
    const reader = new FileReader()
    reader.onload = (event) => {
      const text = event.target?.result as string
      loadSequenceData(text, file.name)
    }
    reader.readAsText(file)
  }

  async function copySequence() {
    if (!selectedFeature.value) return
    const seq = extractFeatureSequence(
      rawSequence.value,
      selectedFeature.value.start,
      selectedFeature.value.end,
      selectedFeature.value.strand
    )
    const ok = await copyTextToClipboard(seq)
    const label = selectedFeature.value.type === 'prophage_region' ? '前噬菌体区段核酸序列' : '核酸 CDS 序列'
    showToast(ok ? `${label}已成功复制到剪贴板` : '复制失败，请检查剪贴板权限')
  }

  async function copyTranslation() {
    if (!selectedFeature.value) return
    let trans = selectedFeature.value.translation
    if (!trans && rawSequence.value) {
      const dna = extractFeatureSequence(
        rawSequence.value,
        selectedFeature.value.start,
        selectedFeature.value.end,
        selectedFeature.value.strand
      )
      trans = translateDNA(dna)
    }
    const ok = await copyTextToClipboard(trans || '')
    showToast(ok ? '蛋白质多肽翻译序列已成功复制到剪贴板' : '复制失败，请检查剪贴板权限')
  }

  function exportImage(format: 'png' | 'svg') {
    if (!svgRef.value) return
    exportSvgElement(svgRef.value, fileName.value || 'genome_map', format, {
      onExported: () => {
        showToast(format === 'svg' ? 'SVG 矢量图已成功导出' : 'PNG 高清图片已成功导出')
      },
    })
  }

  async function consumeWorkflowArtifact(): Promise<void> {
    if (!workflowBus) return
    const artifact = workflowBus.consume('viewer')
    if (!artifact) return
    try {
      if (artifact.sequenceText?.trim()) {
        loadSequenceData(artifact.sequenceText.trim(), artifact.label || 'Upstream_Sequence.gbk')
        showToast(`已载入上游序列: ${artifact.label || 'Upstream_Sequence.gbk'}`)
        return
      }
      if (artifact.sourceModule === 'phage_structure' && artifact.sourceTaskId) {
        const bridge = getBridge()
        if (typeof bridge.get_phage_structure_gbk === 'function') {
          const res = (await bridge.get_phage_structure_gbk(artifact.sourceTaskId)) as {
            gbkText?: string
            taskName?: string
          }
          if (res?.gbkText) {
            loadSequenceData(res.gbkText, artifact.label || res.taskName || 'Phage_Structure.gbk')
            showToast(`已载入结构预测图谱: ${artifact.label || res.taskName}`)
            return
          }
        }
      }
      const targetPath = artifact.gbkPath || artifact.fastaPath || artifact.filePath
      if (targetPath && typeof window !== 'undefined' && window.electronAPI?.readFile) {
        const content = await window.electronAPI.readFile(targetPath)
        if (content) {
          const fname = targetPath.split(/[\\/]/).pop() || artifact.label || 'Sequence.gbk'
          loadSequenceData(content, fname)
          showToast(`已载入上游文件: ${fname}`)
        }
      }
    } catch (err) {
      logger.warn('消费 workflowBus viewer 载荷失败:', err)
    }
  }

  watch(viewMode, () => {
    void nextTick(() => {
      updateCanvasWidth()
      resetView()
    })
  })

  if (workflowBus) {
    watch(
      () => workflowBus.pendingByTarget.viewer,
      (pending) => {
        if (pending) {
          void consumeWorkflowArtifact()
        }
      }
    )
  }

  onMounted(() => {
    updateCanvasWidth()
    if (canvasArea.value && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        updateCanvasWidth()
      })
      resizeObserver.observe(canvasArea.value)
    }
    void consumeWorkflowArtifact()
  })

  onActivated(() => {
    updateCanvasWidth()
    void consumeWorkflowArtifact()
  })

  onUnmounted(() => {
    if (resizeObserver) {
      resizeObserver.disconnect()
      resizeObserver = null
    }
  })

  watch(
    () => props.initialGbk,
    (newGbk) => {
      if (newGbk) {
        loadSequenceData(newGbk, props.initialName || 'Annotated_Phage.gbk')
      }
    },
    { immediate: true }
  )

  return {
    fileName,
    sequenceLength,
    rawSequence,
    features,
    viewMode,
    isComputing,
    toastMessage,
    isSidebarCollapsed,
    canvasArea,
    canvasWidth,
    searchQuery,
    selectedCategoryFilter,
    strandFilter,
    highlightedCategory,
    selectedFeature,
    hoverFeature,
    showGC,
    showEnzymes,
    showPositions,
    outerRadius,
    innerRadius,
    midSplitRadius,
    gcBaselineR,
    skewBaselineR,
    centerCardRadius,
    zoomScale,
    panX,
    panY,
    tooltipX,
    tooltipY,
    svgRef,
    computedLinearWidth,
    overallGC,
    prophageOverlayFeatures,
    baseTrackFeatures,
    categoryCounts,
    filteredFeatures,
    gcPaths,
    enzymes,
    renderCircularEnzymes,
    circularTicks,
    majorCircularTicks,
    linearTicks,
    majorLinearTicks,
    isFeatureDimmed,
    selectFeature,
    toggleHighlightCategory,
    toggleSidebar,
    handleCanvasClick,
    handleZoom,
    zoomIn,
    zoomOut,
    resetView,
    startPan,
    doPan,
    endPan,
    handleFileUpload,
    copySequence,
    copyTranslation,
    exportImage,
  }
}
