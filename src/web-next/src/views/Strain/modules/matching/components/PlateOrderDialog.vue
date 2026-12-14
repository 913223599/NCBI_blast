<script setup lang="ts">
/**
 * PlateOrderDialog - 板布局与点位顺序编辑器
 *
 * 三种拖拽模式，避免「拖过去到底是交换还是插入」的歧义：
 * - 插入（默认）：拖到某个点位前/后插入，画布显示插入标记；
 * - 交换：拖到某个点位上与该点位交换顺序；
 * - 自由摆放：拖到画布任意空白处，把点位放到该坐标（用于不规则摆位）。
 *
 * 模板模式还支持插入/删除「占位孔」（保留位置但不分配噬菌体）。
 */
import { computed, ref, watch } from 'vue'
import { generateRowLayout, MAX_PLATE_CAPACITY } from '../../../../../utils/plateLayout'
import type { PlateLayout, PlatePoint } from '../../../../../utils/plateLayout'

type DragMode = 'insert' | 'swap' | 'free'

interface Props {
  open: boolean
  layout: PlateLayout
  /** 默认顺序（行优先/列优先等算出来的标签序列） */
  defaultOrder: string[]
  /** 当前自定义顺序，可为空 */
  currentOrder?: string[] | null
  /** 模板模式：按「第 N 位」显示将分配到的噬菌体编号 */
  phageSequence?: string[]
  /** 单板模式：按点位标签显示该点位已绑定的噬菌体编号 */
  phageByLabel?: Record<string, string | null>
  /** 是否允许改点位几何（自由摆放、插入/删除占位孔） */
  allowLayoutEditing?: boolean
  title?: string
  confirmText?: string
}

const props = withDefaults(defineProps<Props>(), {
  currentOrder: null,
  phageSequence: () => [],
  phageByLabel: () => ({}),
  allowLayoutEditing: false,
  title: '板布局与点位顺序',
  confirmText: '应用顺序',
})

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'apply', payload: { order: string[]; points: PlatePoint[] }): void
}>()

const canvasRef = ref<HTMLElement | null>(null)
const points = ref<PlatePoint[]>([])
const order = ref<string[]>([])
const mode = ref<DragMode>('insert')
const dragIndex = ref<number | null>(null)
const selectedIndex = ref<number | null>(null)
const moveTo = ref<number | null>(null)
const hoverIndex = ref<number | null>(null)
const dropSide = ref<'before' | 'after'>('before')
const freePreview = ref<{ x: number; y: number } | null>(null)

const MODE_OPTIONS: Array<{ value: DragMode; label: string; hint: string }> = [
  { value: 'insert', label: '插入', hint: '拖到点位前/后插入，其余点位顺延' },
  { value: 'swap', label: '交换', hint: '拖到点位上，与目标点位交换顺序' },
  { value: 'free', label: '自由摆放', hint: '拖到画布空白处，把点位放到该位置' },
]

const visibleModeOptions = computed(() =>
  props.allowLayoutEditing ? MODE_OPTIONS : MODE_OPTIONS.filter((item) => item.value !== 'free')
)

const activeHint = computed(() => MODE_OPTIONS.find((item) => item.value === mode.value)?.hint ?? '')

const byLabel = computed(() => new Map(points.value.map((point) => [point.label, point])))

/** 按当前顺序排好的点位（画布渲染用） */
const orderedPoints = computed(() =>
  order.value
    .map((label) => byLabel.value.get(label))
    .filter((point): point is PlatePoint => Boolean(point))
)

const selectedLabel = computed(() => (selectedIndex.value !== null ? order.value[selectedIndex.value] : ''))
const selectedPoint = computed(() => (selectedLabel.value ? byLabel.value.get(selectedLabel.value) : undefined))

/** 孔位固定序号（按默认行列顺序），不随拖拽变化；拖拽只换噬菌体分配 */
const ordinalByLabel = computed(() => {
  const map: Record<string, number> = {}
  props.defaultOrder.forEach((label, idx) => {
    map[label] = idx + 1
  })
  return map
})

function ordinalOf(label: string): number {
  return ordinalByLabel.value[label] ?? order.value.indexOf(label) + 1
}

function initState(): void {
  points.value = props.layout.points.map((point) => ({ ...point }))
  const labels = points.value.map((point) => point.label)
  const valid = new Set(labels)
  const source = (props.currentOrder && props.currentOrder.length ? props.currentOrder : props.defaultOrder).filter(
    (label) => valid.has(label)
  )
  const seen = new Set(source)
  order.value = [...source, ...labels.filter((label) => !seen.has(label))]
  selectedIndex.value = null
  dragIndex.value = null
  moveTo.value = null
  hoverIndex.value = null
  freePreview.value = null
  if (!props.allowLayoutEditing && mode.value === 'free') {
    mode.value = 'insert'
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) initState()
  },
  { immediate: true }
)

function clamp01(value: number): number {
  return Math.min(0.97, Math.max(0.03, value))
}

function pointFromEvent(event: DragEvent | MouseEvent): { x: number; y: number } | null {
  const rect = canvasRef.value?.getBoundingClientRect()
  if (!rect || rect.width === 0 || rect.height === 0) return null
  return {
    x: clamp01((event.clientX - rect.left) / rect.width),
    y: clamp01((event.clientY - rect.top) / rect.height),
  }
}

function moveItem(from: number, to: number): void {
  if (from === to) return
  if (from < 0 || from >= order.value.length || to < 0 || to >= order.value.length) return
  const next = [...order.value]
  const [item] = next.splice(from, 1)
  if (item === undefined) return
  next.splice(to, 0, item)
  order.value = next
}

function onDragStart(index: number): void {
  dragIndex.value = index
  selectedIndex.value = index
  moveTo.value = index + 1
}

function onWellDragOver(event: DragEvent, index: number): void {
  event.preventDefault()
  hoverIndex.value = index
  if (mode.value === 'free') {
    freePreview.value = pointFromEvent(event)
    return
  }
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  dropSide.value = event.clientX - rect.left < rect.width / 2 ? 'before' : 'after'
}

function onWellDrop(event: DragEvent, index: number): void {
  event.preventDefault()
  event.stopPropagation()
  const from = dragIndex.value
  hoverIndex.value = null
  dragIndex.value = null
  if (from === null) return
  if (mode.value === 'swap') {
    const next = [...order.value]
    const a = next[from]
    const b = next[index]
    if (a && b) {
      next[from] = b
      next[index] = a
      order.value = next
      selectedIndex.value = index
    }
    return
  }
  if (mode.value === 'free') {
    placePointAt(from, pointFromEvent(event))
    return
  }
  const target = index + (dropSide.value === 'after' ? 1 : 0)
  moveItem(from, Math.min(order.value.length - 1, Math.max(0, target > from ? target - 1 : target)))
  selectedIndex.value = Math.min(order.value.length - 1, Math.max(0, target > from ? target - 1 : target))
}

function onCanvasDragOver(event: DragEvent): void {
  if (dragIndex.value === null) return
  event.preventDefault()
  if (mode.value === 'free') {
    freePreview.value = pointFromEvent(event)
  }
}

function onCanvasDrop(event: DragEvent): void {
  const from = dragIndex.value
  if (from === null) return
  event.preventDefault()
  event.stopPropagation()
  if (mode.value === 'free') {
    placePointAt(from, pointFromEvent(event))
  } else if (mode.value === 'insert') {
    // 空白处松手：追加到顺序末尾，并给出明确结果
    moveItem(from, order.value.length - 1)
    selectedIndex.value = order.value.length - 1
  }
  dragIndex.value = null
  freePreview.value = null
}

function placePointAt(orderIndex: number, position: { x: number; y: number } | null): void {
  if (!position) return
  const label = order.value[orderIndex]
  if (!label) return
  const point = byLabel.value.get(label)
  if (!point) return
  point.x = Number(position.x.toFixed(6))
  point.y = Number(position.y.toFixed(6))
  point.row = null
  point.col = null
  points.value = [...points.value]
}

/**
 * 按「行」重新均匀排布有点位：同一行的孔等距、对齐，占位孔也真正并入行内，
 * 不再用固定偏移量斜着塞进去导致错位/重叠。自由摆放（row=null）的点不参与。
 */
function relayoutRows(list: PlatePoint[]): boolean {
  const rows = new Map<number, PlatePoint[]>()
  for (const point of list) {
    if (point.row === null || point.row === undefined) continue
    const bucket = rows.get(point.row) ?? []
    bucket.push(point)
    rows.set(point.row, bucket)
  }
  const keys = [...rows.keys()].sort((a, b) => a - b)
  if (keys.length === 0) return false
  const counts = keys.map((key) => rows.get(key)?.length ?? 0)
  if (counts.reduce((sum, count) => sum + count, 0) > 96) return false
  let grid: PlateLayout
  try {
    grid = generateRowLayout(props.layout.shape, counts)
  } catch {
    return false
  }
  const gridRows = new Map<number, PlatePoint[]>()
  for (const point of grid.points) {
    if (point.row === null) continue
    const bucket = gridRows.get(point.row) ?? []
    bucket.push(point)
    gridRows.set(point.row, bucket)
  }
  keys.forEach((key, rowIdx) => {
    const line = (rows.get(key) ?? []).sort((a, b) => (a.col ?? 999) - (b.col ?? 999))
    const targets = (gridRows.get(rowIdx) ?? []).sort((a, b) => (a.col ?? 0) - (b.col ?? 0))
    line.forEach((point, colIdx) => {
      const target = targets[colIdx]
      if (!target) return
      point.x = target.x
      point.y = target.y
      point.col = target.col
      // 保留原始行号（标签语义），只借用网格的行内坐标
    })
  })
  return true
}

/** 所有点位回到规则网格：自由摆放的坐标被清除，占位孔并入最后一行 */
function resetPositions(): void {
  const list = points.value.map((point) => ({ ...point }))
  const rowKeys = [...new Set(list.filter((point) => point.row !== null).map((point) => point.row as number))].sort(
    (a, b) => a - b
  )
  const fallbackRow = rowKeys.length ? (rowKeys[rowKeys.length - 1] as number) : 0
  for (const point of list) {
    if (point.row === null) {
      point.row = fallbackRow
      point.col = 999
    }
  }
  if (!relayoutRows(list)) return
  points.value = list
}

function select(index: number): void {
  selectedIndex.value = index
  moveTo.value = index + 1
}

function moveSelectedTo(): void {
  if (selectedIndex.value === null || moveTo.value === null) return
  const target = Math.max(1, Math.min(order.value.length, Math.round(moveTo.value)))
  moveItem(selectedIndex.value, target - 1)
  selectedIndex.value = target - 1
  moveTo.value = target
}

function applyPreset(preset: 'row' | 'col' | 'serpentine'): void {
  const sorted = [...points.value].sort((a, b) => {
    const rowA = a.row ?? 0
    const rowB = b.row ?? 0
    if (preset === 'col') {
      return (a.col ?? 0) - (b.col ?? 0) || rowA - rowB
    }
    if (rowA !== rowB) return rowA - rowB
    const dir = preset === 'serpentine' && rowA % 2 === 1 ? -1 : 1
    return dir * ((a.col ?? 0) - (b.col ?? 0))
  })
  order.value = sorted.map((point) => point.label)
}

function reverseOrder(): void {
  order.value = [...order.value].reverse()
}

function resetOrder(): void {
  const valid = new Set(points.value.map((point) => point.label))
  const base = props.defaultOrder.filter((label) => valid.has(label))
  const seen = new Set(base)
  const extras = points.value.map((point) => point.label).filter((label) => !seen.has(label))
  order.value = [...base, ...extras]
}

function insertPlaceholder(): void {
  if (!props.allowLayoutEditing) return
  if (points.value.length >= MAX_PLATE_CAPACITY) return
  const labels = new Set(points.value.map((point) => point.label))
  let serial = 1
  while (labels.has(`P${serial}`)) serial += 1
  const label = `P${serial}`
  const selected = selectedPoint.value
  const rowKeys = [...new Set(points.value.filter((point) => point.row !== null).map((point) => point.row as number))].sort(
    (a, b) => a - b
  )
  const rowCounts = new Map<number, number>()
  for (const point of points.value) {
    if (point.row === null) continue
    rowCounts.set(point.row, (rowCounts.get(point.row) ?? 0) + 1)
  }
  const emptiestRow = rowKeys.reduce<number | null>((best, key) => {
    if (best === null) return key
    return (rowCounts.get(key) ?? 0) < (rowCounts.get(best) ?? 0) ? key : best
  }, null)
  const targetRow = selected?.row ?? emptiestRow ?? 0
  const insertCol = selected && selected.row === targetRow ? (selected.col ?? 0) + 0.5 : 999
  const newPoint: PlatePoint = {
    label,
    index: points.value.length,
    row: targetRow,
    col: insertCol,
    x: 0.5,
    y: 0.5,
    placeholder: true,
  }
  const nextPoints = [...points.value.map((point) => ({ ...point })), newPoint]
  // 并入行后整行重新等距排布：占位孔与同排点位对齐，避免斜插造成的错位/重叠
  relayoutRows(nextPoints)
  points.value = nextPoints
  const insertAt = selectedIndex.value === null ? order.value.length : selectedIndex.value + 1
  const next = [...order.value]
  next.splice(insertAt, 0, label)
  order.value = next
  selectedIndex.value = insertAt
  moveTo.value = insertAt + 1
}

function removeSelectedPlaceholder(): void {
  const point = selectedPoint.value
  if (!props.allowLayoutEditing || !point?.placeholder) return
  const remaining = points.value.filter((item) => item.label !== point.label).map((item) => ({ ...item }))
  relayoutRows(remaining)
  points.value = remaining
  order.value = order.value.filter((label) => label !== point.label)
  selectedIndex.value = null
  moveTo.value = null
}

function phageFor(label: string, orderIndex: number): string {
  const point = byLabel.value.get(label)
  if (point?.placeholder) return ''
  const bound = props.phageByLabel[label]
  if (bound) return bound
  let nonPlaceholderRank = 0
  for (let i = 0; i < orderIndex; i += 1) {
    const prevLabel = order.value[i]
    if (prevLabel && !byLabel.value.get(prevLabel)?.placeholder) {
      nonPlaceholderRank += 1
    }
  }
  return props.phageSequence[nonPlaceholderRank] || ''
}

function confirm(): void {
  emit('apply', { order: [...order.value], points: points.value.map((point) => ({ ...point })) })
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="order-overlay" data-testid="plate-order-dialog" @click.self="emit('close')">
      <div class="order-shell" role="dialog" aria-modal="true">
        <header class="order-header">
          <div>
            <h3>{{ title }}</h3>
            <p>先选拖拽模式再拖点位：{{ activeHint }}。顺序决定「第几个噬菌体分到哪个点位」。</p>
          </div>
          <button type="button" class="wb-btn-outline" data-testid="order-close-btn" @click="emit('close')">
            关闭
          </button>
        </header>

        <div class="mode-bar" data-testid="order-mode-bar">
          <button
            v-for="option in visibleModeOptions"
            :key="option.value"
            type="button"
            class="mode-btn"
            :class="{ active: mode === option.value }"
            :data-testid="`order-mode-${option.value}`"
            @click="mode = option.value"
          >
            {{ option.label }}
          </button>
          <span class="mode-hint">{{ activeHint }}</span>
        </div>

        <div class="order-body">
          <div
            ref="canvasRef"
            class="order-canvas"
            :class="[layout.shape === 'round' ? 'canvas-round' : 'canvas-square', `mode-${mode}`]"
            data-testid="order-canvas"
            @dragover="onCanvasDragOver"
            @drop="onCanvasDrop"
          >
            <button
              v-for="(point, idx) in orderedPoints"
              :key="point.label"
              type="button"
              class="order-well"
              :class="{
                selected: selectedIndex === idx,
                dragging: dragIndex === idx,
                hovered: hoverIndex === idx,
                'drop-before': hoverIndex === idx && dropSide === 'before' && mode === 'insert',
                'drop-after': hoverIndex === idx && dropSide === 'after' && mode === 'insert',
                'drop-swap': hoverIndex === idx && mode === 'swap',
                placeholder: point.placeholder,
              }"
              :style="{ left: `${point.x * 100}%`, top: `${point.y * 100}%` }"
              draggable="true"
              :data-testid="`order-well-${point.label}`"
              @dragstart="onDragStart(idx)"
              @dragend="dragIndex = null; hoverIndex = null; freePreview = null"
              @dragover="onWellDragOver($event, idx)"
              @drop="onWellDrop($event, idx)"
              @click="select(idx)"
            >
              <span class="order-seq">{{ ordinalOf(point.label) }}</span>
              <span class="order-label">{{ point.label }}</span>
              <span v-if="point.placeholder" class="order-placeholder">空孔</span>
              <span v-else-if="phageFor(point.label, idx)" class="order-phage">
                {{ phageFor(point.label, idx) }}
              </span>
            </button>
            <span
              v-if="freePreview"
              class="free-ghost"
              :style="{ left: `${freePreview.x * 100}%`, top: `${freePreview.y * 100}%` }"
            />
          </div>

          <aside class="order-side">
            <p class="order-count">共 {{ order.length }} 个点位（含占位孔）</p>

            <div class="order-presets">
              <button type="button" class="mini-btn" data-testid="order-preset-row" @click="applyPreset('row')">
                行优先
              </button>
              <button type="button" class="mini-btn" data-testid="order-preset-col" @click="applyPreset('col')">
                列优先
              </button>
              <button type="button" class="mini-btn" data-testid="order-preset-serpentine" @click="applyPreset('serpentine')">
                蛇形
              </button>
              <button type="button" class="mini-btn" data-testid="order-reverse-btn" @click="reverseOrder">
                反转
              </button>
              <button type="button" class="mini-btn" data-testid="order-reset-btn" @click="resetOrder">
                重置
              </button>
            </div>

            <div class="order-move">
              <label>
                选中点位
                <input :value="selectedLabel" class="wb-input" readonly />
              </label>
              <label>
                移到第
                <input
                  v-model.number="moveTo"
                  type="number"
                  min="1"
                  :max="order.length"
                  class="wb-input order-move-input"
                  data-testid="order-move-input"
                  :disabled="selectedIndex === null"
                />
                位
              </label>
              <button
                type="button"
                class="wb-btn-outline"
                data-testid="order-move-btn"
                :disabled="selectedIndex === null"
                @click="moveSelectedTo"
              >
                移动
              </button>
            </div>

            <div v-if="allowLayoutEditing" class="layout-tools">
              <button
                type="button"
                class="wb-btn-outline"
                data-testid="insert-placeholder-btn"
                @click="insertPlaceholder"
              >
                在选中位置插入空孔
              </button>
              <button
                type="button"
                class="wb-btn-outline"
                data-testid="remove-placeholder-btn"
                :disabled="!selectedPoint?.placeholder"
                @click="removeSelectedPlaceholder"
              >
                删除选中空孔
              </button>
              <button type="button" class="wb-btn-outline" data-testid="reset-positions-btn" @click="resetPositions">
                重置位置
              </button>
            </div>

            <p class="order-hint">
              提示：孔位序号固定（按行列顺序），拖拽只调整「哪个噬菌体分到哪个孔」，不会改动孔位编号。插入/交换只改顺序；自由摆放只改点位在板上的位置，不改顺序；「重置位置」把所有孔恢复成规则网格。
            </p>
          </aside>
        </div>

        <footer class="order-footer">
          <button type="button" class="wb-btn-outline" @click="emit('close')">取消</button>
          <button type="button" class="wb-btn-primary" data-testid="order-confirm-btn" @click="confirm">
            {{ confirmText }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.order-overlay {
  position: fixed;
  inset: 0;
  z-index: 9999;
  background: rgba(15, 23, 42, 0.42);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
}

.order-shell {
  width: min(900px, 96vw);
  max-height: 92vh;
  background: #f8fafc;
  border-radius: 10px;
  box-shadow: 0 20px 60px rgba(15, 23, 42, 0.3);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.order-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
}

.order-header h3 {
  margin: 0;
  font-size: 0.96rem;
  color: #0f172a;
}

.order-header p {
  margin: 3px 0 0;
  font-size: 0.74rem;
  color: #64748b;
}

.mode-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 16px;
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
}

.mode-btn {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 5px;
  padding: 3px 12px;
  font-size: 0.74rem;
  color: #475569;
  cursor: pointer;
}

.mode-btn.active {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
  font-weight: 700;
}

.mode-hint {
  margin-left: 6px;
  font-size: 0.7rem;
  color: #94a3b8;
}

.order-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 230px;
  gap: 14px;
  padding: 14px 16px;
  overflow-y: auto;
}

.order-canvas {
  position: relative;
  width: 100%;
  aspect-ratio: 1 / 1;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
}

.order-canvas.mode-free {
  border-style: dashed;
  border-color: #93c5fd;
}

.order-canvas.canvas-round {
  border-radius: 50%;
}

.order-well {
  position: absolute;
  transform: translate(-50%, -50%);
  width: clamp(44px, 5vw, 58px);
  height: clamp(44px, 5vw, 58px);
  border-radius: 50%;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 0;
  cursor: grab;
  color: #334155;
}

.order-well:hover {
  border-color: #93c5fd;
}

.order-well.selected {
  border-color: #2563eb;
  box-shadow: 0 0 0 2px #bfdbfe;
}

.order-well.dragging {
  opacity: 0.4;
}

.order-well.hovered {
  border-color: #f59e0b;
  box-shadow: 0 0 0 2px #fde68a;
}

.order-well.drop-swap {
  border-color: #dc2626;
  box-shadow: 0 0 0 2px #fecaca;
}

.order-well.placeholder {
  border-style: dashed;
  background: #f8fafc;
}

/* 插入位置标记：目标点位左/右侧竖线 */
.order-well.drop-before::before,
.order-well.drop-after::after {
  content: '';
  position: absolute;
  top: 4px;
  bottom: 4px;
  width: 3px;
  background: #2563eb;
  border-radius: 2px;
}

.order-well.drop-before::before {
  left: -8px;
}

.order-well.drop-after::after {
  right: -8px;
}

.order-seq {
  font-size: 0.74rem;
  font-weight: 700;
  color: #1d4ed8;
  line-height: 1;
}

.order-label {
  font-size: 0.54rem;
  color: #94a3b8;
  line-height: 1.1;
}

.order-phage {
  font-size: 0.5rem;
  font-weight: 600;
  color: #2563eb;
  line-height: 1.1;
  max-width: 54px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.order-placeholder {
  font-size: 0.5rem;
  font-weight: 700;
  color: #b45309;
  line-height: 1.1;
}

.free-ghost {
  position: absolute;
  width: 18px;
  height: 18px;
  border: 2px dashed #2563eb;
  border-radius: 50%;
  transform: translate(-50%, -50%);
  pointer-events: none;
}

.order-side {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.order-count {
  margin: 0;
  font-size: 0.76rem;
  color: #334155;
  font-weight: 600;
}

.order-presets {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px;
}

.mini-btn {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 5px;
  padding: 3px 6px;
  font-size: 0.72rem;
  color: #475569;
  cursor: pointer;
}

.mini-btn:hover {
  border-color: #93c5fd;
  color: #1d4ed8;
}

.order-move {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.72rem;
  color: #475569;
}

.order-move label {
  display: flex;
  align-items: center;
  gap: 4px;
}

.order-move-input {
  width: 64px;
}

.layout-tools {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.layout-tools .wb-btn-outline {
  padding: 3px 8px;
  font-size: 0.72rem;
}

.order-hint {
  margin: 0;
  font-size: 0.68rem;
  color: #94a3b8;
  line-height: 1.45;
}

.order-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 10px 16px;
  background: #ffffff;
  border-top: 1px solid #e2e8f0;
}

@media (max-width: 820px) {
  .order-body {
    grid-template-columns: 1fr;
  }
}
</style>
