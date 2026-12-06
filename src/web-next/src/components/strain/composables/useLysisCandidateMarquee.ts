import { ref, type ComputedRef, type Ref } from 'vue'
import type { StrainRecord } from '../../../stores/strain'
import type { SpotGrade } from '../../../utils/lysisGrading'

const CANDIDATE_DRAG_THRESHOLD = 5
const CANDIDATE_AUTOSCROLL_EDGE = 24
const CANDIDATE_AUTOSCROLL_STEP = 12

interface CandidateDragState {
  pointerId: number | undefined
  /** 当前拖拽工具：选择模式勾选 / 画笔模式标记 */
  tool: 'select' | 'brush'
  erasing: boolean
  grade: SpotGrade
  /** 按下时命中的卡片（用于区分单击与拖拽） */
  paintCardId: string
  startClientX: number
  startClientY: number
  lastClientX: number
  lastClientY: number
  mode: 'select' | 'deselect'
  baseline: Set<string>
  baselineMarks: Map<string, SpotGrade>
  activated: boolean
}

export interface UseLysisCandidateMarqueeOptions {
  candidateGridRef: Ref<HTMLElement | null>
  candidateMode: Ref<'select' | 'brush'>
  brushErasing: Ref<boolean>
  brushGrade: Ref<SpotGrade>
  selectedIds: Ref<Set<string>>
  brushMarks: Ref<Map<string, SpotGrade>>
  targetById: ComputedRef<Map<string, StrainRecord>>
  isLinked: (record: StrainRecord) => boolean
}

function isInteractiveCandidateTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null
  return Boolean(el?.closest('input, button, select, textarea, a'))
}

function collectIntersectedCards(
  grid: HTMLElement,
  rect: { left: number; right: number; top: number; bottom: number },
): Array<{ id: string; linked: boolean }> {
  const hits: Array<{ id: string; linked: boolean }> = []
  const cards = grid.querySelectorAll<HTMLElement>('.candidate-card[data-record-id]')
  for (const card of cards) {
    const cardRect = card.getBoundingClientRect()
    const intersects =
      cardRect.left < rect.right &&
      cardRect.right > rect.left &&
      cardRect.top < rect.bottom &&
      cardRect.bottom > rect.top
    if (!intersects) continue
    const id = card.dataset.recordId || ''
    if (!id) continue
    hits.push({ id, linked: card.dataset.linked === '1' })
  }
  return hits
}

/**
 * 裂解关联候选网格交互组合式函数：
 * 支持选择模式矩形框选、画笔单击/框选标记、橡皮擦清除及边缘自动滚动。
 */
export function useLysisCandidateMarquee(options: UseLysisCandidateMarqueeOptions) {
  const {
    candidateGridRef,
    candidateMode,
    brushErasing,
    brushGrade,
    selectedIds,
    brushMarks,
    targetById,
    isLinked,
  } = options

  const dragActive = ref(false)
  const marquee = ref({ left: 0, top: 0, width: 0, height: 0 })

  let dragState: CandidateDragState | null = null
  let autoscrollFrame: number | null = null

  function erasePendingById(recordId: string): void {
    if (brushMarks.value.has(recordId)) {
      const nextMarks = new Map(brushMarks.value)
      nextMarks.delete(recordId)
      brushMarks.value = nextMarks
    }
    if (selectedIds.value.has(recordId)) {
      const nextSelected = new Set(selectedIds.value)
      nextSelected.delete(recordId)
      selectedIds.value = nextSelected
    }
  }

  /** 画笔单击：把当前等级标记到单个候选；橡皮擦则清除该候选标记 */
  function applyBrushById(recordId: string): void {
    const record = targetById.value.get(recordId)
    if (!record || isLinked(record)) return
    if (brushErasing.value) {
      erasePendingById(recordId)
      return
    }
    const nextMarks = new Map(brushMarks.value)
    nextMarks.set(recordId, brushGrade.value)
    brushMarks.value = nextMarks
    if (selectedIds.value.has(recordId)) {
      const nextSelected = new Set(selectedIds.value)
      nextSelected.delete(recordId)
      selectedIds.value = nextSelected
    }
  }

  function updateMarqueeSelection(clientX: number, clientY: number): void {
    const state = dragState
    const grid = candidateGridRef.value
    if (!state || !grid || !state.activated) return
    const rect = grid.getBoundingClientRect()
    const clampedX = Math.min(Math.max(clientX, rect.left), rect.right)
    const clampedY = Math.min(Math.max(clientY, rect.top), rect.bottom)
    const viewportRect = {
      left: Math.min(state.startClientX, clampedX),
      right: Math.max(state.startClientX, clampedX),
      top: Math.min(state.startClientY, clampedY),
      bottom: Math.max(state.startClientY, clampedY),
    }
    marquee.value = {
      left: viewportRect.left - rect.left + grid.scrollLeft,
      top: viewportRect.top - rect.top + grid.scrollTop,
      width: viewportRect.right - viewportRect.left,
      height: viewportRect.bottom - viewportRect.top,
    }
    const hits = collectIntersectedCards(grid, viewportRect)
    if (state.tool === 'brush') {
      // 画笔框选：以起拖时的标记为基线，矩形内统一刷成当前等级或橡皮擦清除
      const nextMarks = new Map(state.baselineMarks)
      const nextSelected = new Set(state.baseline)
      for (const hit of hits) {
        if (hit.linked) continue
        if (state.erasing) {
          nextMarks.delete(hit.id)
          nextSelected.delete(hit.id)
        } else {
          nextMarks.set(hit.id, state.grade)
          nextSelected.delete(hit.id)
        }
      }
      brushMarks.value = nextMarks
      selectedIds.value = nextSelected
      return
    }
    const next = new Set(state.baseline)
    const nextMarks = new Map(brushMarks.value)
    for (const hit of hits) {
      if (hit.linked) continue
      if (state.mode === 'select') {
        if (!nextMarks.has(hit.id)) next.add(hit.id)
      } else {
        next.delete(hit.id)
        nextMarks.delete(hit.id)
      }
    }
    selectedIds.value = next
    brushMarks.value = nextMarks
  }

  function runAutoscrollTick(): void {
    autoscrollFrame = null
    const state = dragState
    const grid = candidateGridRef.value
    if (!state || !grid || !state.activated) return
    const rect = grid.getBoundingClientRect()
    let delta = 0
    if (state.lastClientY < rect.top + CANDIDATE_AUTOSCROLL_EDGE) delta = -CANDIDATE_AUTOSCROLL_STEP
    else if (state.lastClientY > rect.bottom - CANDIDATE_AUTOSCROLL_EDGE) delta = CANDIDATE_AUTOSCROLL_STEP
    if (!delta) return
    const maxScrollTop = Math.max(0, grid.scrollHeight - grid.clientHeight)
    const nextScrollTop = Math.min(Math.max(0, grid.scrollTop + delta), maxScrollTop)
    if (nextScrollTop !== grid.scrollTop) {
      grid.scrollTop = nextScrollTop
      updateMarqueeSelection(state.lastClientX, state.lastClientY)
    }
    scheduleAutoscroll()
  }

  function scheduleAutoscroll(): void {
    if (autoscrollFrame !== null || !dragState?.activated) return
    autoscrollFrame = window.requestAnimationFrame(runAutoscrollTick)
  }

  function onCandidatePointerMove(event: PointerEvent): void {
    const state = dragState
    if (!state) return
    if (!state.activated) {
      const dx = event.clientX - state.startClientX
      const dy = event.clientY - state.startClientY
      if (Math.hypot(dx, dy) < CANDIDATE_DRAG_THRESHOLD) return
      state.activated = true
      dragActive.value = true
    }
    event.preventDefault()
    state.lastClientX = event.clientX
    state.lastClientY = event.clientY
    updateMarqueeSelection(event.clientX, event.clientY)
    scheduleAutoscroll()
  }

  function stopCandidateDrag(): void {
    window.removeEventListener('pointermove', onCandidatePointerMove)
    window.removeEventListener('pointerup', onCandidatePointerUp)
    window.removeEventListener('pointercancel', onCandidatePointerUp)
    if (autoscrollFrame !== null) {
      window.cancelAnimationFrame(autoscrollFrame)
      autoscrollFrame = null
    }
    dragState = null
    dragActive.value = false
  }

  function onCandidatePointerUp(event: PointerEvent): void {
    const state = dragState
    if (!state) return
    if (state.pointerId !== undefined && event.pointerId !== undefined && event.pointerId !== state.pointerId) {
      return
    }
    const wasActive = state.activated
    const tool = state.tool
    const paintCardId = state.paintCardId
    stopCandidateDrag()
    if (!wasActive) {
      // 画笔模式：未达到拖拽阈值视为单击，直接标记/清除该候选
      if (tool === 'brush' && paintCardId) applyBrushById(paintCardId)
      return
    }
    // 拖拽结束后只抑制落在候选网格内的 click，避免触达卡片 label 造成二次切换；
    // 网格外的正常点击（如模式/橡皮擦按钮）不应被拦截
    const suppressClick = (clickEvent: Event): void => {
      const target = clickEvent.target as HTMLElement | null
      if (!target?.closest('.candidate-grid')) return
      clickEvent.stopPropagation()
      clickEvent.preventDefault()
    }
    window.addEventListener('click', suppressClick, { capture: true, once: true })
    window.setTimeout(() => {
      window.removeEventListener('click', suppressClick, { capture: true })
    }, 0)
  }

  function onCandidatePointerDown(event: PointerEvent): void {
    if (event.button !== 0 || (event.pointerType && event.pointerType !== 'mouse')) return
    if (isInteractiveCandidateTarget(event.target)) return
    const grid = candidateGridRef.value
    if (!grid) return
    // 排除滚动条区域，避免拖动滚动条时误触发框选（无布局环境如测试中 clientWidth 为 0 时跳过）
    if (grid.clientWidth > 0 && grid.clientHeight > 0) {
      const gridRect = grid.getBoundingClientRect()
      const offsetX = event.clientX - gridRect.left - grid.clientLeft
      const offsetY = event.clientY - gridRect.top - grid.clientTop
      if (
        offsetX < 0 ||
        offsetY < 0 ||
        offsetX > grid.clientWidth ||
        offsetY > grid.clientHeight
      ) {
        return
      }
    }
    const card = (event.target as HTMLElement | null)?.closest<HTMLElement>('.candidate-card')
    const cardId = card?.dataset.recordId || ''
    dragState = {
      pointerId: event.pointerId,
      tool: candidateMode.value,
      erasing: brushErasing.value,
      grade: brushGrade.value,
      paintCardId: cardId,
      startClientX: event.clientX,
      startClientY: event.clientY,
      lastClientX: event.clientX,
      lastClientY: event.clientY,
      // 从已选卡片起拖为反选，其余情况为选中
      mode: cardId && selectedIds.value.has(cardId) ? 'deselect' : 'select',
      baseline: new Set(selectedIds.value),
      baselineMarks: new Map(brushMarks.value),
      activated: false,
    }
    window.addEventListener('pointermove', onCandidatePointerMove)
    window.addEventListener('pointerup', onCandidatePointerUp)
    window.addEventListener('pointercancel', onCandidatePointerUp)
  }

  return {
    dragActive,
    marquee,
    onCandidatePointerDown,
    stopCandidateDrag,
    erasePendingById,
  }
}
