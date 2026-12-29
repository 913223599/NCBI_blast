<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { safeCloseDialog, safeShowModal } from '../../../../../utils/dialogHelper'
import { photoUrl } from '../detectionReportApi'
import type { PhotoCropRect, ReportPhoto } from '../detectionReportTypes'

const props = defineProps<{
  projectId: string
  photo: ReportPhoto | null
  busy: boolean
}>()

const emit = defineEmits<{
  (
    e: 'save',
    payload: { photo_id: string; crop: PhotoCropRect; width_cm: number; height_cm: number }
  ): void
  (e: 'rotate', photoId: string, angle: 90 | -90): void
  (e: 'close'): void
}>()

type AspectPreset = '1:1' | '4:3' | '3:4' | 'free'
type DragHandle = 'move' | 'n' | 's' | 'e' | 'w' | 'nw' | 'ne' | 'sw' | 'se'

const MIN_FRAC = 0.05
const MIN_CM = 2.0
const MAX_CM = 15.0
const TWO_COL_LIMIT_CM = 7.8

const dialogRef = ref<HTMLDialogElement | null>(null)
const stageRef = ref<HTMLDivElement | null>(null)

const crop = ref<PhotoCropRect>({ x: 0, y: 0, w: 1, h: 1 })
const widthCm = ref(6.0)
const heightCm = ref(6.0)
const aspectPreset = ref<AspectPreset>('1:1')

let activeDrag: {
  handle: DragHandle
  startX: number
  startY: number
  startCrop: PhotoCropRect
  stageW: number
  stageH: number
  pointerId: number
  target: HTMLElement
} | null = null

const rawImageUrl = computed(() =>
  props.photo ? photoUrl(props.projectId, props.photo.id, { raw: true, rev: props.photo.sha256.slice(0, 8) }) : ''
)

const isTwoColumn = computed(() => widthCm.value <= TWO_COL_LIMIT_CM)

const targetPixelRatio = computed<number | null>(() => {
  if (aspectPreset.value === '1:1') return 1
  if (aspectPreset.value === '4:3') return 4 / 3
  if (aspectPreset.value === '3:4') return 3 / 4
  return null
})

function defaultSquareCrop(width: number, height: number): PhotoCropRect {
  const wPx = Math.max(1, width)
  const hPx = Math.max(1, height)
  const side = Math.min(wPx, hPx)
  const cw = side / wPx
  const ch = side / hPx
  return {
    x: round4((1 - cw) / 2),
    y: round4((1 - ch) / 2),
    w: round4(cw),
    h: round4(ch),
  }
}

function round4(val: number): number {
  return Math.round(val * 10000) / 10000
}

function round1(val: number): number {
  return Math.round(val * 10) / 10
}

function clamp(val: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, val))
}

function detectPreset(wCm: number, hCm: number): AspectPreset {
  const r = wCm / Math.max(0.1, hCm)
  if (Math.abs(r - 1) < 0.03) return '1:1'
  if (Math.abs(r - 4 / 3) < 0.04) return '4:3'
  if (Math.abs(r - 3 / 4) < 0.04) return '3:4'
  return 'free'
}

function centeredCropForRatio(ratio: number, imgW: number, imgH: number): PhotoCropRect {
  const imgRatio = Math.max(1, imgW) / Math.max(1, imgH)
  let cw = 1
  let ch = 1
  if (imgRatio > ratio) {
    cw = ratio / imgRatio
    ch = 1
  } else {
    cw = 1
    ch = imgRatio / ratio
  }
  return {
    x: round4((1 - cw) / 2),
    y: round4((1 - ch) / 2),
    w: round4(cw),
    h: round4(ch),
  }
}

function initFromPhoto(photo: ReportPhoto): void {
  const wCm = typeof photo.width_cm === 'number' ? clamp(photo.width_cm, MIN_CM, MAX_CM) : 6.0
  const hCm = typeof photo.height_cm === 'number' ? clamp(photo.height_cm, MIN_CM, MAX_CM) : 6.0
  widthCm.value = round1(wCm)
  heightCm.value = round1(hCm)
  aspectPreset.value = detectPreset(wCm, hCm)
  crop.value = photo.crop ? { ...photo.crop } : defaultSquareCrop(photo.width, photo.height)
}

function applyPreset(preset: AspectPreset): void {
  aspectPreset.value = preset
  if (!props.photo) return
  if (preset === '1:1') {
    widthCm.value = 6.0
    heightCm.value = 6.0
    crop.value = defaultSquareCrop(props.photo.width, props.photo.height)
  } else if (preset === '4:3') {
    widthCm.value = 6.0
    heightCm.value = 4.5
    crop.value = centeredCropForRatio(4 / 3, props.photo.width, props.photo.height)
  } else if (preset === '3:4') {
    widthCm.value = 4.5
    heightCm.value = 6.0
    crop.value = centeredCropForRatio(3 / 4, props.photo.width, props.photo.height)
  }
}

function resetToFullImage(): void {
  aspectPreset.value = 'free'
  crop.value = { x: 0, y: 0, w: 1, h: 1 }
}

function onPointerDown(handle: DragHandle, ev: PointerEvent): void {
  const stage = stageRef.value
  const target = ev.currentTarget as HTMLElement | null
  if (!stage || !target || !props.photo) return
  const rect = stage.getBoundingClientRect()
  if (rect.width < 10 || rect.height < 10) return
  ev.preventDefault()
  ev.stopPropagation()
  target.setPointerCapture(ev.pointerId)
  activeDrag = {
    handle,
    startX: ev.clientX,
    startY: ev.clientY,
    startCrop: { ...crop.value },
    stageW: rect.width,
    stageH: rect.height,
    pointerId: ev.pointerId,
    target,
  }
}

function onPointerMove(ev: PointerEvent): void {
  if (!activeDrag || ev.pointerId !== activeDrag.pointerId) return
  const { handle, startX, startY, startCrop, stageW, stageH } = activeDrag
  const dx = (ev.clientX - startX) / stageW
  const dy = (ev.clientY - startY) / stageH

  if (handle === 'move') {
    crop.value = {
      x: round4(clamp(startCrop.x + dx, 0, 1 - startCrop.w)),
      y: round4(clamp(startCrop.y + dy, 0, 1 - startCrop.h)),
      w: startCrop.w,
      h: startCrop.h,
    }
    return
  }

  let left = startCrop.x
  let top = startCrop.y
  let right = startCrop.x + startCrop.w
  let bottom = startCrop.y + startCrop.h

  if (handle.includes('w')) left = clamp(startCrop.x + dx, 0, right - MIN_FRAC)
  if (handle.includes('e')) right = clamp(startCrop.x + startCrop.w + dx, left + MIN_FRAC, 1)
  if (handle.includes('n')) top = clamp(startCrop.y + dy, 0, bottom - MIN_FRAC)
  if (handle.includes('s')) bottom = clamp(startCrop.y + startCrop.h + dy, top + MIN_FRAC, 1)

  const ratio = targetPixelRatio.value
  if (ratio !== null && props.photo) {
    // 归一化坐标系下: (w * imgW) / (h * imgH) = ratio => h = w * imgRatio / ratio
    const imgRatio = Math.max(1, props.photo.width) / Math.max(1, props.photo.height)
    const normFactor = imgRatio / ratio
    let w = right - left
    let h = bottom - top

    if (handle === 'n' || handle === 's') {
      w = h / normFactor
      const cx = (startCrop.x + startCrop.x + startCrop.w) / 2
      if (w > 1) {
        w = 1
        h = w * normFactor
      }
      left = clamp(cx - w / 2, 0, 1 - w)
      right = left + w
      if (handle === 'n') top = clamp(bottom - h, 0, bottom - MIN_FRAC)
      else bottom = clamp(top + h, top + MIN_FRAC, 1)
      h = bottom - top
      w = h / normFactor
      left = clamp(cx - w / 2, 0, 1 - w)
      right = left + w
    } else if (handle === 'e' || handle === 'w') {
      h = w * normFactor
      const cy = (startCrop.y + startCrop.y + startCrop.h) / 2
      if (h > 1) {
        h = 1
        w = h / normFactor
      }
      top = clamp(cy - h / 2, 0, 1 - h)
      bottom = top + h
      if (handle === 'w') left = clamp(right - w, 0, right - MIN_FRAC)
      else right = clamp(left + w, left + MIN_FRAC, 1)
      w = right - left
      h = w * normFactor
      top = clamp(cy - h / 2, 0, 1 - h)
      bottom = top + h
    } else {
      const targetH = w * normFactor
      if (targetH >= MIN_FRAC) {
        if (handle.includes('n')) {
          const newTop = bottom - targetH
          if (newTop < 0) {
            top = 0
            h = bottom
            w = h / normFactor
            if (handle.includes('w')) left = clamp(right - w, 0, right - MIN_FRAC)
            else right = clamp(left + w, left + MIN_FRAC, 1)
          } else {
            top = newTop
          }
        } else {
          const newBottom = top + targetH
          if (newBottom > 1) {
            bottom = 1
            h = 1 - top
            w = h / normFactor
            if (handle.includes('w')) left = clamp(right - w, 0, right - MIN_FRAC)
            else right = clamp(left + w, left + MIN_FRAC, 1)
          } else {
            bottom = newBottom
          }
        }
      }
    }
  }

  const finalW = clamp(right - left, MIN_FRAC, 1 - left)
  const finalH = clamp(bottom - top, MIN_FRAC, 1 - top)
  crop.value = {
    x: round4(clamp(left, 0, 1 - finalW)),
    y: round4(clamp(top, 0, 1 - finalH)),
    w: round4(finalW),
    h: round4(finalH),
  }
}

function onPointerUp(ev: PointerEvent): void {
  if (!activeDrag || ev.pointerId !== activeDrag.pointerId) return
  try {
    activeDrag.target.releasePointerCapture(ev.pointerId)
  } catch {
    // 忽略已释放句柄
  }
  activeDrag = null
}

function onWidthInput(val: number): void {
  const clamped = clamp(Number.isFinite(val) ? val : 6.0, MIN_CM, MAX_CM)
  widthCm.value = round1(clamped)
  const ratio = targetPixelRatio.value
  if (ratio !== null) {
    const h = clamp(clamped / ratio, MIN_CM, MAX_CM)
    heightCm.value = round1(h)
  }
}

function onHeightInput(val: number): void {
  const clamped = clamp(Number.isFinite(val) ? val : 6.0, MIN_CM, MAX_CM)
  heightCm.value = round1(clamped)
  const ratio = targetPixelRatio.value
  if (ratio !== null) {
    const w = clamp(clamped * ratio, MIN_CM, MAX_CM)
    widthCm.value = round1(w)
  }
}

function handleSave(): void {
  if (!props.photo) return
  emit('save', {
    photo_id: props.photo.id,
    crop: {
      x: round4(clamp(crop.value.x, 0, 1 - MIN_FRAC)),
      y: round4(clamp(crop.value.y, 0, 1 - MIN_FRAC)),
      w: round4(clamp(crop.value.w, MIN_FRAC, 1 - crop.value.x)),
      h: round4(clamp(crop.value.h, MIN_FRAC, 1 - crop.value.y)),
    },
    width_cm: round1(clamp(widthCm.value, MIN_CM, MAX_CM)),
    height_cm: round1(clamp(heightCm.value, MIN_CM, MAX_CM)),
  })
  if (dialogRef.value) safeCloseDialog(dialogRef.value)
}

function handleCancel(): void {
  if (dialogRef.value) safeCloseDialog(dialogRef.value)
  emit('close')
}

function onDialogClose(): void {
  emit('close')
}

watch(
  () => [props.photo?.id, props.photo?.sha256] as const,
  ([nextId, _nextSha]) => {
    const dlg = dialogRef.value
    if (!dlg) return
    const next = props.photo
    if (next && nextId) {
      initFromPhoto(next)
      if (!dlg.open) safeShowModal(dlg)
    } else if (dlg.open) {
      safeCloseDialog(dlg)
    }
  }
)

const cropBoxStyle = computed(() => ({
  left: `${crop.value.x * 100}%`,
  top: `${crop.value.y * 100}%`,
  width: `${crop.value.w * 100}%`,
  height: `${crop.value.h * 100}%`,
}))
</script>

<template>
  <dialog
    ref="dialogRef"
    class="dr-dialog dr-crop-dialog"
    closedby="any"
    aria-labelledby="dr-crop-title"
    @close="onDialogClose"
  >
    <div class="dr-dialog-header dr-bar-between">
      <div>
        <h4 id="dr-crop-title">附图裁切与尺寸设置</h4>
        <p v-if="photo" class="dr-section-sub" style="margin: 2px 0 0">
          {{ photo.filename }}（原图 {{ photo.width }} × {{ photo.height }} px）
        </p>
      </div>
      <span class="dr-chip info" data-testid="crop-layout-badge">
        {{ widthCm.toFixed(1) }} × {{ heightCm.toFixed(1) }} cm · {{ isTwoColumn ? '双栏并排' : '单栏大图' }}
      </span>
    </div>

    <div v-if="photo" class="dr-dialog-body dr-crop-body">
      <div class="dr-crop-toolbar">
        <div class="dr-pill-group" role="group" aria-label="裁切比例预设">
          <button
            type="button"
            class="dr-pill-btn"
            :class="{ active: aspectPreset === '1:1' }"
            data-testid="crop-preset-1-1"
            @click="applyPreset('1:1')"
          >
            默认方形 1:1 (6×6 cm)
          </button>
          <button
            type="button"
            class="dr-pill-btn"
            :class="{ active: aspectPreset === '4:3' }"
            @click="applyPreset('4:3')"
          >
            横版 4:3 (6×4.5 cm)
          </button>
          <button
            type="button"
            class="dr-pill-btn"
            :class="{ active: aspectPreset === '3:4' }"
            @click="applyPreset('3:4')"
          >
            竖版 3:4 (4.5×6 cm)
          </button>
          <button
            type="button"
            class="dr-pill-btn"
            :class="{ active: aspectPreset === 'free' }"
            @click="applyPreset('free')"
          >
            自由比例
          </button>
        </div>
        <div class="dr-bar-right" style="gap: 6px">
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy"
            data-testid="crop-rotate-left-btn"
            @click="emit('rotate', photo.id, -90)"
          >
            左转 90°
          </button>
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy"
            data-testid="crop-rotate-right-btn"
            @click="emit('rotate', photo.id, 90)"
          >
            右转 90°
          </button>
          <button type="button" class="dr-btn sm" @click="resetToFullImage">恢复全图</button>
        </div>
      </div>

      <div class="dr-crop-stage-wrap">
        <div
          ref="stageRef"
          class="dr-crop-stage"
        >
          <img :src="rawImageUrl" :alt="photo.filename" class="dr-crop-img" draggable="false" />
          <div
            class="dr-crop-box"
            :style="cropBoxStyle"
            data-testid="crop-box"
            @pointerdown="onPointerDown('move', $event)"
            @pointermove="onPointerMove"
            @pointerup="onPointerUp"
            @pointercancel="onPointerUp"
          >
            <div class="dr-crop-grid-lines" aria-hidden="true"></div>
            <span
              class="dr-crop-handle nw"
              role="presentation"
              @pointerdown="onPointerDown('nw', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
            <span
              class="dr-crop-handle n"
              role="presentation"
              @pointerdown="onPointerDown('n', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
            <span
              class="dr-crop-handle ne"
              role="presentation"
              @pointerdown="onPointerDown('ne', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
            <span
              class="dr-crop-handle w"
              role="presentation"
              @pointerdown="onPointerDown('w', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
            <span
              class="dr-crop-handle e"
              role="presentation"
              @pointerdown="onPointerDown('e', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
            <span
              class="dr-crop-handle sw"
              role="presentation"
              @pointerdown="onPointerDown('sw', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
            <span
              class="dr-crop-handle s"
              role="presentation"
              @pointerdown="onPointerDown('s', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
            <span
              class="dr-crop-handle se"
              role="presentation"
              @pointerdown="onPointerDown('se', $event)"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            ></span>
          </div>
        </div>
      </div>

      <div class="dr-crop-size-row">
        <div class="dr-field" style="width: 130px">
          <label for="dr-crop-w">导出宽度 (cm)</label>
          <input
            id="dr-crop-w"
            type="number"
            class="dr-input compact"
            :min="MIN_CM"
            :max="MAX_CM"
            step="0.5"
            :value="widthCm"
            @change="onWidthInput(Number(($event.target as HTMLInputElement).value))"
          />
        </div>
        <div class="dr-field" style="width: 130px">
          <label for="dr-crop-h">导出高度 (cm)</label>
          <input
            id="dr-crop-h"
            type="number"
            class="dr-input compact"
            :min="MIN_CM"
            :max="MAX_CM"
            step="0.5"
            :value="heightCm"
            @change="onHeightInput(Number(($event.target as HTMLInputElement).value))"
          />
        </div>
        <p class="dr-section-sub" style="margin: 0; flex: 1; min-width: 220px">
          拖动四边或四角调整裁切范围，拖动框内平移画面。导出宽度 ≤ 7.8 cm 时相邻附图自动双栏并排，超出则单栏居中显示。
        </p>
      </div>
    </div>

    <div class="dr-dialog-footer">
      <button type="button" class="dr-btn" @click="handleCancel">取消</button>
      <button
        type="button"
        class="dr-btn primary"
        :disabled="busy || !photo"
        data-testid="crop-save-btn"
        @click="handleSave"
      >
        保存裁切与尺寸
      </button>
    </div>
  </dialog>
</template>
