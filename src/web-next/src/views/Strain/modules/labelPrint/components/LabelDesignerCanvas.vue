<script setup lang="ts">
/**
 * LabelDesignerCanvas - 工业级标签可视化设计画布
 * 支持 4x Retina 渲染、毫米标尺、拖拽定位、网格吸附与键盘方向键 1-dot/5-dot 微调。
 */
import { computed, nextTick, ref, watch } from 'vue'
import type {
  LabelElement,
  LabelElementType,
  LabelPrintRecord,
} from '../../../../../bridge/domains/biobankLabelPrint'
import { getElementBoundingBox, renderLabelCanvas } from '../engine/canvasRenderer'
import type { ComputedMediaSpec } from '../engine/mediaSpecs'

const props = defineProps<{
  elements: LabelElement[]
  sampleData: LabelPrintRecord
  spec: ComputedMediaSpec
  selectedIndex: number | null
  showGridDots: boolean
  snapToGrid: boolean
  zoom: number
  canUndo: boolean
  canRedo: boolean
}>()

const emit = defineEmits<{
  (e: 'select', index: number | null): void
  (e: 'update-element', index: number, field: keyof LabelElement, value: number | string | boolean, recordHistory?: boolean): void
  (e: 'add-element', kind: LabelElementType | 'filled_rect'): void
  (e: 'remove-element', index: number): void
  (e: 'align', action: 'center_h' | 'center_v' | 'left' | 'right' | 'top' | 'bottom'): void
  (e: 'undo'): void
  (e: 'redo'): void
  (e: 'toggle-grid'): void
  (e: 'toggle-snap'): void
  (e: 'update:zoom', val: number): void
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
const dragState = ref<{
  index: number
  startMouseX: number
  startMouseY: number
  origX: number
  origY: number
  origCx?: number
  origCy?: number
  origX2?: number
  origY2?: number
} | null>(null)

const rulerTicks = computed(() => {
  const count = Math.floor(props.spec.single_width_mm)
  return Array.from({ length: count + 1 }, (_, i) => i)
})

const selectionBoxes = computed(() => {
  return props.elements.map((el, index) => ({
    index,
    el,
    box: getElementBoundingBox(el, props.sampleData, props.spec.single_width_dots),
  }))
})

function redraw(): void {
  renderLabelCanvas(canvasRef.value, props.elements, props.sampleData, {
    logicalW: props.spec.single_width_dots,
    logicalH: props.spec.single_height_dots,
    is_combo: Boolean(props.spec.is_combo),
    showGridDots: props.showGridDots,
    spec: props.spec,
  })
}

watch(
  [() => props.elements, () => props.sampleData, () => props.spec, () => props.showGridDots],
  async () => {
    await nextTick()
    redraw()
  },
  { deep: true, immediate: true }
)

function startDrag(ev: PointerEvent, idx: number): void {
  const el = props.elements[idx]
  if (!el || el.locked || el.hidden) return
  ev.stopPropagation()
  emit('select', idx)
  dragState.value = {
    index: idx,
    startMouseX: ev.clientX,
    startMouseY: ev.clientY,
    origX: el.x || 0,
    origY: el.y || 0,
    origCx: el.cx,
    origCy: el.cy,
    origX2: el.x2,
    origY2: el.y2,
  }
  const target = ev.currentTarget as HTMLElement | null
  target?.setPointerCapture?.(ev.pointerId)
}

function onPointerMove(ev: PointerEvent): void {
  const ds = dragState.value
  if (!ds) return
  const scale = Math.max(0.4, props.zoom)
  let dx = Math.round((ev.clientX - ds.startMouseX) / scale)
  let dy = Math.round((ev.clientY - ds.startMouseY) / scale)
  if (props.snapToGrid) {
    dx = Math.round(dx / 4) * 4
    dy = Math.round(dy / 4) * 4
  }
  const el = props.elements[ds.index]
  if (!el) return
  if (el.type === 'circle' && typeof ds.origCx === 'number' && typeof ds.origCy === 'number') {
    emit('update-element', ds.index, 'cx', ds.origCx + dx, false)
    emit('update-element', ds.index, 'cy', ds.origCy + dy, false)
  } else {
    emit('update-element', ds.index, 'x', ds.origX + dx, false)
    emit('update-element', ds.index, 'y', ds.origY + dy, false)
    if (el.type === 'line' && typeof ds.origX2 === 'number' && typeof ds.origY2 === 'number') {
      emit('update-element', ds.index, 'x2', ds.origX2 + dx, false)
      emit('update-element', ds.index, 'y2', ds.origY2 + dy, false)
    }
  }
}

function onPointerUp(): void {
  if (!dragState.value) return
  const idx = dragState.value.index
  const el = props.elements[idx]
  dragState.value = null
  if (el) {
    emit('update-element', idx, 'x', el.x || 0, true)
  }
}

function handleStageKeydown(ev: KeyboardEvent): void {
  if (props.selectedIndex === null) return
  const el = props.elements[props.selectedIndex]
  if (!el) return
  const step = ev.shiftKey ? 5 : 1
  if (ev.key === 'ArrowLeft') {
    ev.preventDefault()
    emit('update-element', props.selectedIndex, el.type === 'circle' ? 'cx' : 'x', ((el.type === 'circle' ? el.cx : el.x) || 0) - step, true)
  } else if (ev.key === 'ArrowRight') {
    ev.preventDefault()
    emit('update-element', props.selectedIndex, el.type === 'circle' ? 'cx' : 'x', ((el.type === 'circle' ? el.cx : el.x) || 0) + step, true)
  } else if (ev.key === 'ArrowUp') {
    ev.preventDefault()
    emit('update-element', props.selectedIndex, el.type === 'circle' ? 'cy' : 'y', ((el.type === 'circle' ? el.cy : el.y) || 0) - step, true)
  } else if (ev.key === 'ArrowDown') {
    ev.preventDefault()
    emit('update-element', props.selectedIndex, el.type === 'circle' ? 'cy' : 'y', ((el.type === 'circle' ? el.cy : el.y) || 0) + step, true)
  } else if (ev.key === 'Delete' || ev.key === 'Backspace') {
    ev.preventDefault()
    emit('remove-element', props.selectedIndex)
  }
}
</script>

<template>
  <div class="designer-shell">
    <div class="ribbon-bar">
      <div class="tool-group">
        <span class="group-title">插入:</span>
        <button type="button" class="wb-btn-outline" data-testid="designer-add-text" @click="emit('add-element', 'text')">+ 文本</button>
        <button type="button" class="wb-btn-outline" data-testid="designer-add-barcode" @click="emit('add-element', 'barcode')">+ 条形码</button>
        <button type="button" class="wb-btn-outline" data-testid="designer-add-dm" @click="emit('add-element', 'datamatrix')">+ DM码</button>
        <button type="button" class="wb-btn-outline" @click="emit('add-element', 'qr')">+ QR码</button>
        <button type="button" class="wb-btn-outline" @click="emit('add-element', 'line')">+ 直线</button>
        <button type="button" class="wb-btn-outline" @click="emit('add-element', 'rect')">+ 矩形</button>
        <button type="button" class="wb-btn-outline" @click="emit('add-element', 'filled_rect')">+ 反白块</button>
        <button type="button" class="wb-btn-outline" @click="emit('add-element', 'circle')">+ 圆框</button>
      </div>

      <div class="tool-group">
        <button type="button" class="wb-btn-outline" :disabled="!canUndo" @click="emit('undo')">撤销</button>
        <button type="button" class="wb-btn-outline" :disabled="!canRedo" @click="emit('redo')">重做</button>
        <button type="button" class="wb-btn-outline" :disabled="selectedIndex === null" @click="emit('align', 'center_h')">水平居中</button>
        <button type="button" class="wb-btn-outline" :disabled="selectedIndex === null" @click="emit('align', 'center_v')">垂直居中</button>
      </div>

      <div class="tool-group">
        <button type="button" class="wb-btn-outline" :class="{ active: showGridDots }" @click="emit('toggle-grid')">网格</button>
        <button type="button" class="wb-btn-outline" :class="{ active: snapToGrid }" @click="emit('toggle-snap')">吸附</button>
        <label class="zoom-label">
          <span>缩放 {{ Math.round(zoom * 100) }}%</span>
          <input
            type="range"
            min="0.8"
            max="2.5"
            step="0.1"
            :value="zoom"
            @input="emit('update:zoom', parseFloat(($event.target as HTMLInputElement).value))"
          />
        </label>
      </div>
    </div>

    <div
      class="canvas-viewport"
      tabindex="0"
      @click="emit('select', null)"
      @keydown="handleStageKeydown"
    >
      <div
        class="stage-scaler"
        :style="{
          width: `${spec.single_width_dots}px`,
          transform: `scale(${zoom})`,
          transformOrigin: 'top center',
        }"
      >
        <div class="mm-ruler" :style="{ width: `${spec.single_width_dots}px` }">
          <span
            v-for="mm in rulerTicks"
            :key="mm"
            class="mm-tick"
            :style="{ left: `${mm * spec.dots_per_mm}px` }"
          >
            {{ mm % 5 === 0 ? mm : '' }}
          </span>
        </div>

        <div
          class="canvas-container"
          :style="{ width: `${spec.single_width_dots}px`, height: `${spec.single_height_dots}px` }"
        >
          <canvas ref="canvasRef" class="design-canvas" />
          <div class="overlay-layer">
            <template v-for="item in selectionBoxes" :key="item.index">
              <div
                v-if="!item.el.hidden && !item.el.locked"
                class="element-hitbox"
                :class="{ selected: selectedIndex === item.index }"
                :style="{
                  left: `${item.box.x}px`,
                  top: `${item.box.y}px`,
                  width: `${Math.max(10, item.box.w)}px`,
                  height: `${Math.max(8, item.box.h)}px`,
                }"
                @pointerdown="startDrag($event, item.index)"
                @pointermove="onPointerMove"
                @pointerup="onPointerUp"
              />
            </template>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.designer-shell {
  display: flex;
  flex-direction: column;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #ffffff;
  overflow: hidden;
}
.ribbon-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  justify-content: space-between;
  align-items: center;
  padding: 8px 12px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
}
.tool-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}
.group-title {
  font-size: 0.75rem;
  font-weight: 700;
  color: #64748b;
  margin-right: 4px;
}
.wb-btn-outline {
  padding: 4px 8px;
  font-size: 0.75rem;
}
.wb-btn-outline.active {
  background: #eff6ff;
  border-color: #2563eb;
  color: #1d4ed8;
}
.zoom-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.75rem;
  color: #475569;
  margin-left: 4px;
}
.canvas-viewport {
  min-height: 250px;
  padding: 18px 16px 64px;
  background: #e2e8f0;
  display: flex;
  justify-content: center;
  overflow: auto;
  outline: none;
}
.stage-scaler {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
}
.mm-ruler {
  position: relative;
  height: 16px;
  background: #cbd5e1;
  border-radius: 3px 3px 0 0;
  font-size: 9px;
  color: #334155;
}
.mm-tick {
  position: absolute;
  top: 2px;
  border-left: 1px solid #64748b;
  padding-left: 2px;
  height: 12px;
  line-height: 10px;
}
.canvas-container {
  position: relative;
  box-shadow: 0 8px 20px rgba(15, 23, 42, 0.18);
  background: #ffffff;
}
.design-canvas {
  display: block;
}
.overlay-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
.element-hitbox {
  position: absolute;
  pointer-events: auto;
  cursor: move;
  border: 1px dashed transparent;
}
.element-hitbox:hover {
  border-color: rgba(37, 99, 235, 0.5);
}
.element-hitbox.selected {
  border: 1.5px solid #2563eb;
  background: rgba(37, 99, 235, 0.08);
}
</style>
