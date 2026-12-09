<script setup lang="ts">
/**
 * PlateOrderDialog - 板布局顺序编辑器
 * 弹出一整张板，拖拽点位到目标位置即可插入；也可选中后输入序号移动。
 * 结果是一串点位标签顺序（point_order），交给后端在建板时依次分配噬菌体。
 */
import { computed, ref, watch } from 'vue'
import type { PlateLayout } from '../../../../../utils/plateLayout'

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
  title?: string
  confirmText?: string
}

const props = withDefaults(defineProps<Props>(), {
  currentOrder: null,
  phageSequence: () => [],
  phageByLabel: () => ({}),
  title: '板布局与点位顺序',
  confirmText: '应用顺序',
})

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'apply', order: string[]): void
}>()

const order = ref<string[]>([])
const dragIndex = ref<number | null>(null)
const selectedIndex = ref<number | null>(null)
const moveTo = ref<number | null>(null)
const hoverIndex = ref<number | null>(null)

const points = computed(() => props.layout.points)
const byLabel = computed(() => new Map(points.value.map((point) => [point.label, point])))

const displayOrder = computed(() =>
  order.value
    .map((label) => byLabel.value.get(label))
    .filter((point): point is NonNullable<typeof point> => Boolean(point))
)

function initOrder(): void {
  const labels = points.value.map((point) => point.label)
  const valid = new Set(labels)
  const source = (props.currentOrder && props.currentOrder.length ? props.currentOrder : props.defaultOrder).filter(
    (label) => valid.has(label)
  )
  const seen = new Set(source)
  const rest = labels.filter((label) => !seen.has(label))
  order.value = [...source, ...rest]
  selectedIndex.value = null
  dragIndex.value = null
  moveTo.value = null
  hoverIndex.value = null
}

watch(
  () => props.open,
  (open) => {
    if (open) initOrder()
  },
  { immediate: true }
)

function moveItem(from: number, to: number): void {
  if (from === to) return
  if (from < 0 || from >= order.value.length || to < 0 || to >= order.value.length) return
  const next = [...order.value]
  const [item] = next.splice(from, 1)
  if (item === undefined) return
  next.splice(to, 0, item)
  order.value = next
}

function onDrop(targetIndex: number): void {
  if (dragIndex.value === null) return
  moveItem(dragIndex.value, targetIndex)
  dragIndex.value = null
  hoverIndex.value = null
}

function onDragStart(index: number): void {
  dragIndex.value = index
  selectedIndex.value = index
}

function select(index: number): void {
  selectedIndex.value = index
  moveTo.value = index + 1
}

/** 当前顺序下该点位对应的噬菌体：单板模式按标签取，模板模式按「第几位」取 */
function phageFor(label: string, index: number): string {
  const bound = props.phageByLabel[label]
  if (bound) return bound
  return props.phageSequence[index] || ''
}

function moveSelectedTo(): void {
  if (selectedIndex.value === null || moveTo.value === null) return
  const target = Math.max(1, Math.min(order.value.length, Math.round(moveTo.value)))
  moveItem(selectedIndex.value, target - 1)
  selectedIndex.value = target - 1
  moveTo.value = target
}

function applyPreset(mode: 'row' | 'col' | 'serpentine'): void {
  const sorted = [...points.value].sort((a, b) => {
    const rowA = a.row ?? 0
    const rowB = b.row ?? 0
    if (mode === 'col') {
      return (a.col ?? 0) - (b.col ?? 0) || rowA - rowB
    }
    if (rowA !== rowB) return rowA - rowB
    const dir = mode === 'serpentine' && rowA % 2 === 1 ? -1 : 1
    return dir * ((a.col ?? 0) - (b.col ?? 0))
  })
  order.value = sorted.map((point) => point.label)
}

function reverseOrder(): void {
  order.value = [...order.value].reverse()
}

function resetOrder(): void {
  order.value = [...props.defaultOrder]
}

function confirm(): void {
  emit('apply', [...order.value])
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="order-overlay" data-testid="plate-order-dialog" @click.self="emit('close')">
      <div class="order-shell" role="dialog" aria-modal="true">
        <header class="order-header">
          <div>
            <h3>{{ title }}</h3>
            <p>拖动点位到目标位置即可插入；也可选中点位后输入目标序号。顺序决定「第几个噬菌体分到哪个点位」。</p>
          </div>
          <button type="button" class="wb-btn-outline" data-testid="order-close-btn" @click="emit('close')">
            关闭
          </button>
        </header>

        <div class="order-body">
          <div class="order-canvas" :class="layout.shape === 'round' ? 'canvas-round' : 'canvas-square'">
            <button
              v-for="(point, idx) in displayOrder"
              :key="point.label"
              type="button"
              class="order-well"
              :class="{
                selected: selectedIndex === idx,
                dragging: dragIndex === idx,
                hovered: hoverIndex === idx,
              }"
              :style="{ left: `${point.x * 100}%`, top: `${point.y * 100}%` }"
              draggable="true"
              :data-testid="`order-well-${point.label}`"
              @dragstart="onDragStart(idx)"
              @dragend="dragIndex = null; hoverIndex = null"
              @dragover.prevent="hoverIndex = idx"
              @drop.prevent="onDrop(idx)"
              @click="select(idx)"
            >
              <span class="order-seq">{{ idx + 1 }}</span>
              <span class="order-label">{{ point.label }}</span>
              <span v-if="phageFor(point.label, idx)" class="order-phage">
                {{ phageFor(point.label, idx) }}
              </span>
            </button>
          </div>

          <aside class="order-side">
            <p class="order-count">共 {{ order.length }} 个点位</p>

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
                <input
                  :value="selectedIndex !== null ? displayOrder[selectedIndex]?.label ?? '' : ''"
                  class="wb-input"
                  readonly
                />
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

            <p class="order-hint">
              提示：拖拽只是「改顺序」，不会移动点位在板上的物理位置；生成后每个宿主/分段都会按该顺序分配噬菌体。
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
  width: min(860px, 96vw);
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

.order-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 220px;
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

.order-canvas.canvas-round {
  border-radius: 50%;
}

.order-well {
  position: absolute;
  transform: translate(-50%, -50%);
  width: clamp(40px, 4.6vw, 54px);
  height: clamp(40px, 4.6vw, 54px);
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

.order-seq {
  font-size: 0.72rem;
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
  max-width: 52px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
