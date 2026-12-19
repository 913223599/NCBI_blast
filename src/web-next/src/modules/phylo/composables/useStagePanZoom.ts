/**
 * useStagePanZoom.ts - 发表级静态图件预览舞台缩放、拖拽与尺寸适配控制器
 */
import { computed, onMounted, onUnmounted, ref, type CSSProperties, type Ref } from 'vue'

const MIN_SCALE = 0.08
const MAX_SCALE = 8.0

export function useStagePanZoom(
  stageRef: Ref<HTMLElement | null>,
  isImageTarget: Ref<boolean>,
  isLoading: Ref<boolean>,
  loadError: Ref<string>
) {
  const scale = ref<number>(1)
  const tx = ref<number>(0)
  const ty = ref<number>(0)
  const naturalW = ref<number>(0)
  const naturalH = ref<number>(0)
  const isFitMode = ref<boolean>(true)
  const isDragging = ref<boolean>(false)

  let dragStartX = 0
  let dragStartY = 0
  let originTx = 0
  let originTy = 0
  let activePointerId: number | null = null
  let resizeObserver: ResizeObserver | null = null

  const imgStyle = computed<CSSProperties>(() => {
    const base: CSSProperties = {
      transform: `translate(${tx.value}px, ${ty.value}px) scale(${scale.value})`,
      transformOrigin: '0 0',
    }
    if (naturalW.value > 0 && naturalH.value > 0) {
      base.width = `${naturalW.value}px`
      base.height = `${naturalH.value}px`
    }
    return base
  })

  const zoomPercent = computed<number>(() => Math.round(scale.value * 100))

  function clampScale(val: number): number {
    return Math.max(MIN_SCALE, Math.min(MAX_SCALE, val))
  }

  function resetStage(): void {
    naturalW.value = 0
    naturalH.value = 0
    isFitMode.value = true
  }

  function fitToStage(): void {
    const stageEl = stageRef.value
    if (!stageEl || naturalW.value <= 0 || naturalH.value <= 0) return
    const sw = stageEl.clientWidth
    const sh = stageEl.clientHeight
    if (!sw || !sh) return
    const pad = 28
    const availW = Math.max(80, sw - pad * 2)
    const availH = Math.max(80, sh - pad * 2)
    const fit = Math.min(availW / naturalW.value, availH / naturalH.value, 2.0)
    scale.value = clampScale(fit)
    tx.value = (sw - naturalW.value * scale.value) / 2
    ty.value = (sh - naturalH.value * scale.value) / 2
    isFitMode.value = true
  }

  function zoomToActual(): void {
    const stageEl = stageRef.value
    if (!stageEl || naturalW.value <= 0 || naturalH.value <= 0) return
    const sw = stageEl.clientWidth
    const sh = stageEl.clientHeight
    if (!sw || !sh) return
    scale.value = 1
    tx.value = (sw - naturalW.value) / 2
    ty.value = (sh - naturalH.value) / 2
    isFitMode.value = false
  }

  function toggleFitOrActual(): void {
    if (!isImageTarget.value || naturalW.value <= 0) return
    if (isFitMode.value) {
      zoomToActual()
    } else {
      fitToStage()
    }
  }

  function zoomAtClientPoint(factor: number, clientX: number, clientY: number): void {
    const stageEl = stageRef.value
    if (!stageEl || !isImageTarget.value) return
    const rect = stageEl.getBoundingClientRect()
    const px = clientX - rect.left
    const py = clientY - rect.top
    const next = clampScale(scale.value * factor)
    const ratio = next / scale.value
    tx.value = px - (px - tx.value) * ratio
    ty.value = py - (py - ty.value) * ratio
    scale.value = next
    isFitMode.value = false
  }

  function zoomByCenter(factor: number): void {
    const stageEl = stageRef.value
    if (!stageEl) return
    const rect = stageEl.getBoundingClientRect()
    zoomAtClientPoint(factor, rect.left + rect.width / 2, rect.top + rect.height / 2)
  }

  function onWheel(e: WheelEvent): void {
    if (!isImageTarget.value || isLoading.value || loadError.value) return
    const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15
    zoomAtClientPoint(factor, e.clientX, e.clientY)
  }

  function onPointerDown(e: PointerEvent): void {
    if (!isImageTarget.value || e.button !== 0 || isLoading.value || loadError.value) return
    const stageEl = stageRef.value
    if (!stageEl) return
    activePointerId = e.pointerId
    dragStartX = e.clientX
    dragStartY = e.clientY
    originTx = tx.value
    originTy = ty.value
    isDragging.value = true
    stageEl.setPointerCapture(e.pointerId)
  }

  function onPointerMove(e: PointerEvent): void {
    if (!isDragging.value || activePointerId !== e.pointerId) return
    tx.value = originTx + (e.clientX - dragStartX)
    ty.value = originTy + (e.clientY - dragStartY)
    isFitMode.value = false
  }

  function onPointerUp(e: PointerEvent): void {
    if (activePointerId !== e.pointerId) return
    const stageEl = stageRef.value
    if (stageEl && stageEl.hasPointerCapture(e.pointerId)) {
      stageEl.releasePointerCapture(e.pointerId)
    }
    activePointerId = null
    isDragging.value = false
  }

  function setNaturalSize(w: number, h: number): void {
    naturalW.value = w
    naturalH.value = h
    fitToStage()
  }

  onMounted(() => {
    if (stageRef.value && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        if (isFitMode.value && naturalW.value > 0 && naturalH.value > 0) {
          fitToStage()
        }
      })
      resizeObserver.observe(stageRef.value)
    }
  })

  onUnmounted(() => {
    if (resizeObserver) {
      resizeObserver.disconnect()
      resizeObserver = null
    }
  })

  return {
    naturalW,
    naturalH,
    isDragging,
    imgStyle,
    zoomPercent,
    resetStage,
    setNaturalSize,
    fitToStage,
    zoomToActual,
    toggleFitOrActual,
    zoomByCenter,
    onWheel,
    onPointerDown,
    onPointerMove,
    onPointerUp,
  }
}
