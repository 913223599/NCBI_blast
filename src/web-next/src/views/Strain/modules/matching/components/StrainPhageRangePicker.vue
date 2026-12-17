<script setup lang="ts">
/**
 * StrainPhageRangePicker - 通用宿主菌 / 噬菌体双栏范围选株器
 * 支持属/种多级筛选与整属选中、编号区间回车选中、关键词检索、全选/清空以及鼠标拖拽框选（含反选）。
 * 供「实验设计」与「自定义组合覆盖率测算」共同复用。
 */
import { computed, ref } from 'vue'
import GenusFilterSelect from './GenusFilterSelect.vue'
import { useAppStore } from '../../../../../stores/app'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import {
  buildGenusGroups,
  compareCodeText,
  compareRecordCode,
  filterPickerRecords,
  genusOf,
  matchesGenusFilter,
  parseCodeRange,
  recordLabel,
} from '../utils/rangePicker'
import type { RangePickerRecord } from '../utils/rangePicker'

interface Props {
  hosts: RangePickerRecord[]
  phages: RangePickerRecord[]
  selectedHostIds: string[]
  selectedPhageIds: string[]
  hostTitle?: string
  phageTitle?: string
  hostCountHint?: string
  phageCountHint?: string
  hostRangePlaceholder?: string
  phageRangePlaceholder?: string
  hostEmptyText?: string
  phageEmptyText?: string
  /** 是否按编号自然排序展示候选列表（默认 true） */
  autoSort?: boolean
  /** 可选自定义列表最大高度（CSS 值），未传时沿用默认响应式高度 */
  listMaxHeight?: string
}

const props = withDefaults(defineProps<Props>(), {
  hostTitle: '宿主菌',
  phageTitle: '噬菌体',
  hostCountHint: '',
  phageCountHint: '',
  hostRangePlaceholder: '编号区间：HJBV0001-HJBV0012 回车选中',
  phageRangePlaceholder: '编号区间：HJV0001-HJV0030 回车选中',
  hostEmptyText: '没有匹配的宿主菌株',
  phageEmptyText: '没有匹配的噬菌体',
  autoSort: true,
  listMaxHeight: '',
})

const emit = defineEmits<{
  (e: 'update:selectedHostIds', ids: string[]): void
  (e: 'update:selectedPhageIds', ids: string[]): void
}>()

const appStore = useAppStore()

const hostKeyword = ref('')
const phageKeyword = ref('')
const hostGenusSel = ref<string[]>([])
const hostSpeciesSel = ref<string[]>([])
const phageGenusSel = ref<string[]>([])
const phageSpeciesSel = ref<string[]>([])
const hostRange = ref('')
const phageRange = ref('')

const hostListRef = ref<HTMLElement | null>(null)
const phageListRef = ref<HTMLElement | null>(null)
let suppressNextClick = false
const dragState = ref<{
  kind: 'host' | 'phage'
  startX: number
  startY: number
  currentX: number
  currentY: number
  deselecting: boolean
} | null>(null)

const sortedHosts = computed(() =>
  props.autoSort ? [...props.hosts].sort(compareRecordCode) : props.hosts
)
const sortedPhages = computed(() =>
  props.autoSort ? [...props.phages].sort(compareRecordCode) : props.phages
)

const hostGenusOptions = computed(() => buildGenusGroups(sortedHosts.value))
const phageGenusOptions = computed(() => buildGenusGroups(sortedPhages.value))

const hostCandidates = computed(() =>
  filterPickerRecords(sortedHosts.value, hostKeyword.value).filter((record) =>
    matchesGenusFilter(record, hostGenusSel.value, hostSpeciesSel.value)
  )
)
const phageCandidates = computed(() =>
  filterPickerRecords(sortedPhages.value, phageKeyword.value).filter((record) =>
    matchesGenusFilter(record, phageGenusSel.value, phageSpeciesSel.value)
  )
)

const listInlineStyle = computed(() =>
  props.listMaxHeight ? { maxHeight: props.listMaxHeight } : undefined
)

const marqueeStyle = computed(() => {
  const drag = dragState.value
  if (!drag) return {}
  const left = Math.min(drag.startX, drag.currentX)
  const top = Math.min(drag.startY, drag.currentY)
  return {
    left: `${left}px`,
    top: `${top}px`,
    width: `${Math.abs(drag.currentX - drag.startX)}px`,
    height: `${Math.abs(drag.currentY - drag.startY)}px`,
  }
})

function currentIds(kind: 'host' | 'phage'): string[] {
  return kind === 'host' ? props.selectedHostIds : props.selectedPhageIds
}

function setListSelection(kind: 'host' | 'phage', ids: string[]): void {
  if (kind === 'host') emit('update:selectedHostIds', ids)
  else emit('update:selectedPhageIds', ids)
}

function toggleId(kind: 'host' | 'phage', id: string): void {
  const list = currentIds(kind)
  const next = list.includes(id) ? list.filter((item) => item !== id) : [...list, id]
  setListSelection(kind, next)
}

function selectAll(kind: 'host' | 'phage'): void {
  const ids = (kind === 'host' ? hostCandidates.value : phageCandidates.value).map((r) => r.id)
  setListSelection(kind, ids)
}

function clearSelection(kind: 'host' | 'phage'): void {
  setListSelection(kind, [])
}

function selectGenus(kind: 'host' | 'phage'): void {
  const genera = kind === 'host' ? hostGenusSel.value : phageGenusSel.value
  const speciesNames = kind === 'host' ? hostSpeciesSel.value : phageSpeciesSel.value
  const pool = kind === 'host' ? sortedHosts.value : sortedPhages.value
  if (genera.length === 0 && speciesNames.length === 0) {
    setListSelection(kind, pool.map((record) => record.id))
    appStore.showNotification(`已选中全部 ${pool.length} 个样本`, 'success')
    return
  }
  const ids = pool
    .filter((record) => matchesGenusFilter(record, genera, speciesNames))
    .map((record) => record.id)
  const hint = [
    genera.length ? `${genera.join('/')} 属` : '',
    speciesNames.length ? `${speciesNames.join('/')} 种` : '',
  ]
    .filter(Boolean)
    .join(' + ')
  setListSelection(kind, ids)
  appStore.showNotification(`已选中 ${hint} 的 ${ids.length} 个样本`, 'success')
}

function applyCodeRange(kind: 'host' | 'phage'): void {
  const raw = kind === 'host' ? hostRange.value : phageRange.value
  const parsed = parseCodeRange(raw)
  if (!parsed) {
    appStore.showNotification('编号区间格式示例：HJBV0001-HJBV0010', 'warning')
    return
  }
  const pool = kind === 'host' ? sortedHosts.value : sortedPhages.value
  const hits = pool.filter((record) => {
    const code = recordLabel(record).toUpperCase()
    return compareCodeText(code, parsed.start) >= 0 && compareCodeText(code, parsed.end) <= 0
  })
  setListSelection(kind, hits.map((r) => r.id))
  if (kind === 'host') hostRange.value = ''
  else phageRange.value = ''
  appStore.showNotification(
    hits.length ? `已按编号区间选中 ${hits.length} 个${kind === 'host' ? '宿主' : '噬菌体'}` : '区间内没有匹配编号',
    hits.length ? 'success' : 'info'
  )
}

function onEnterApplyRange(kind: 'host' | 'phage', event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  applyCodeRange(kind)
}

function listEl(kind: 'host' | 'phage'): HTMLElement | null {
  return kind === 'host' ? hostListRef.value : phageListRef.value
}

function onItemClick(kind: 'host' | 'phage', id: string): void {
  if (suppressNextClick) {
    suppressNextClick = false
    return
  }
  toggleId(kind, id)
}

function onListPointerDown(kind: 'host' | 'phage', event: PointerEvent): void {
  if (event.button !== 0) return
  const target = event.target as HTMLElement
  if (target.closest('input, button, textarea, a')) return
  const container = listEl(kind)
  if (!container) return
  suppressNextClick = false
  const origin = target.closest<HTMLElement>('[data-record-id]')
  const originId = origin?.dataset.recordId
  const current = currentIds(kind)
  const rect = container.getBoundingClientRect()
  const x = event.clientX - rect.left
  const y = event.clientY - rect.top
  dragState.value = {
    kind,
    startX: x,
    startY: y,
    currentX: x,
    currentY: y,
    deselecting: Boolean(originId && current.includes(originId)),
  }
  if (typeof container.setPointerCapture === 'function') {
    try {
      container.setPointerCapture(event.pointerId)
    } catch {
      // 部分测试环境不支持指针捕获，忽略即可
    }
  }
}

function onListPointerMove(event: PointerEvent): void {
  const drag = dragState.value
  if (!drag) return
  const container = listEl(drag.kind)
  if (!container) return
  const rect = container.getBoundingClientRect()
  dragState.value = {
    ...drag,
    currentX: event.clientX - rect.left,
    currentY: event.clientY - rect.top,
  }
}

function onListPointerUp(): void {
  const drag = dragState.value
  dragState.value = null
  if (!drag) return
  const container = listEl(drag.kind)
  if (!container) return
  const rect = container.getBoundingClientRect()
  const left = Math.min(drag.startX, drag.currentX) + rect.left
  const right = Math.max(drag.startX, drag.currentX) + rect.left
  const top = Math.min(drag.startY, drag.currentY) + rect.top
  const bottom = Math.max(drag.startY, drag.currentY) + rect.top
  if (right - left < 4 && bottom - top < 4) return
  suppressNextClick = true

  const hits: string[] = []
  container.querySelectorAll<HTMLElement>('[data-record-id]').forEach((node) => {
    const itemRect = node.getBoundingClientRect()
    const intersects =
      itemRect.left < right && itemRect.right > left && itemRect.top < bottom && itemRect.bottom > top
    if (intersects) {
      const id = node.dataset.recordId
      if (id) hits.push(id)
    }
  })
  if (hits.length === 0) return
  const current = currentIds(drag.kind)
  const hitSet = new Set(hits)
  const next = drag.deselecting
    ? current.filter((id) => !hitSet.has(id))
    : Array.from(new Set([...current, ...hits]))
  setListSelection(drag.kind, next)
}
</script>

<template>
  <div class="scope-grid">
    <!-- 左栏：宿主菌 -->
    <div class="scope-column">
      <div class="scope-toolbar">
        <strong>{{ hostTitle }}</strong>
        <span class="scope-count">{{ selectedHostIds.length }}/{{ sortedHosts.length }}</span>
        <span v-if="hostCountHint" class="scope-note">{{ hostCountHint }}</span>
        <span class="scope-actions">
          <slot name="host-extra-actions" />
          <button type="button" class="mini-btn" @click="selectAll('host')">全选筛选</button>
          <button type="button" class="mini-btn" @click="clearSelection('host')">清空</button>
        </span>
      </div>
      <div class="genus-row">
        <GenusFilterSelect
          v-model="hostGenusSel"
          v-model:species-value="hostSpeciesSel"
          :genera="hostGenusOptions"
          :total="sortedHosts.length"
          testid="host-genus-select"
        />
        <button
          type="button"
          class="mini-btn"
          data-testid="select-host-genus-btn"
          @click="selectGenus('host')"
        >
          整属选中
        </button>
      </div>
      <div class="range-row">
        <input
          v-model="hostRange"
          class="wb-input range-input"
          data-testid="host-range-input"
          :placeholder="hostRangePlaceholder"
          @keydown.enter="onEnterApplyRange('host', $event)"
        />
        <button type="button" class="mini-btn" @click="applyCodeRange('host')">应用</button>
      </div>
      <input v-model="hostKeyword" class="wb-input" placeholder="按编号 / 名称 / 物种检索" />
      <div
        ref="hostListRef"
        class="list-shell"
        @pointerdown="onListPointerDown('host', $event)"
        @pointermove="onListPointerMove($event)"
        @pointerup="onListPointerUp()"
        @pointercancel="dragState = null"
      >
        <ul class="record-list" :style="listInlineStyle" data-testid="host-candidate-list">
          <li
            v-for="record in hostCandidates"
            :key="record.id"
            :data-record-id="record.id"
            class="record-item"
            :class="{ selected: selectedHostIds.includes(record.id) }"
            :title="[recordLabel(record), record.species, record.metaText].filter(Boolean).join(' · ')"
            @click="onItemClick('host', record.id)"
          >
            <input
              type="checkbox"
              :checked="selectedHostIds.includes(record.id)"
              :data-testid="`host-check-${record.id}`"
              @click.stop
              @change="toggleId('host', record.id)"
            />
            <span class="record-code">{{ recordLabel(record) }}</span>
            <span class="record-genus">{{ genusOf(record) }}</span>
            <span v-if="record.species" class="record-species">{{ record.species }}</span>
            <span v-else-if="record.metaText" class="record-meta">{{ record.metaText }}</span>
            <span v-if="record.tagText" class="record-tag" :class="record.tagTone || 'info'">
              {{ record.tagText }}
            </span>
          </li>
          <li v-if="hostCandidates.length === 0" class="record-empty">{{ hostEmptyText }}</li>
        </ul>
        <div v-if="dragState?.kind === 'host'" class="list-marquee" :style="marqueeStyle" />
      </div>
    </div>

    <!-- 右栏：噬菌体 -->
    <div class="scope-column">
      <div class="scope-toolbar">
        <strong>{{ phageTitle }}</strong>
        <span class="scope-count">{{ selectedPhageIds.length }}/{{ sortedPhages.length }}</span>
        <span v-if="phageCountHint" class="scope-note">{{ phageCountHint }}</span>
        <span class="scope-actions">
          <slot name="phage-extra-actions" />
          <button type="button" class="mini-btn" @click="selectAll('phage')">全选筛选</button>
          <button type="button" class="mini-btn" @click="clearSelection('phage')">清空</button>
        </span>
      </div>
      <div class="genus-row">
        <GenusFilterSelect
          v-model="phageGenusSel"
          v-model:species-value="phageSpeciesSel"
          :genera="phageGenusOptions"
          :total="sortedPhages.length"
          testid="phage-genus-select"
        />
        <button
          type="button"
          class="mini-btn"
          data-testid="select-phage-genus-btn"
          @click="selectGenus('phage')"
        >
          整属选中
        </button>
      </div>
      <div class="range-row">
        <input
          v-model="phageRange"
          class="wb-input range-input"
          data-testid="phage-range-input"
          :placeholder="phageRangePlaceholder"
          @keydown.enter="onEnterApplyRange('phage', $event)"
        />
        <button type="button" class="mini-btn" @click="applyCodeRange('phage')">应用</button>
      </div>
      <input v-model="phageKeyword" class="wb-input" placeholder="按编号 / 名称 / 物种检索" />
      <div
        ref="phageListRef"
        class="list-shell"
        @pointerdown="onListPointerDown('phage', $event)"
        @pointermove="onListPointerMove($event)"
        @pointerup="onListPointerUp()"
        @pointercancel="dragState = null"
      >
        <ul class="record-list" :style="listInlineStyle" data-testid="phage-candidate-list">
          <li
            v-for="record in phageCandidates"
            :key="record.id"
            :data-record-id="record.id"
            class="record-item"
            :class="{ selected: selectedPhageIds.includes(record.id) }"
            :title="[recordLabel(record), record.species, record.metaText].filter(Boolean).join(' · ')"
            @click="onItemClick('phage', record.id)"
          >
            <input
              type="checkbox"
              :checked="selectedPhageIds.includes(record.id)"
              :data-testid="`phage-check-${record.id}`"
              @click.stop
              @change="toggleId('phage', record.id)"
            />
            <span class="record-code">{{ recordLabel(record) }}</span>
            <span class="record-genus">{{ genusOf(record) }}</span>
            <span v-if="record.metaText" class="record-meta">{{ record.metaText }}</span>
            <span v-else-if="record.species" class="record-species">{{ record.species }}</span>
            <span v-if="record.tagText" class="record-tag" :class="record.tagTone || 'info'">
              {{ record.tagText }}
            </span>
          </li>
          <li v-if="phageCandidates.length === 0" class="record-empty">{{ phageEmptyText }}</li>
        </ul>
        <div v-if="dragState?.kind === 'phage'" class="list-marquee" :style="marqueeStyle" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.scope-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.scope-column {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.scope-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 0.76rem;
  color: #334155;
}

.scope-count {
  font-size: 0.7rem;
  color: #1d4ed8;
  background: #eff6ff;
  border-radius: 999px;
  padding: 0 6px;
}

.scope-note {
  font-size: 0.68rem;
  color: #64748b;
}

.scope-actions {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.mini-btn {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 5px;
  padding: 2px 7px;
  font-size: 0.7rem;
  color: #475569;
  cursor: pointer;
  white-space: nowrap;
}

.mini-btn:hover {
  border-color: #93c5fd;
  color: #1d4ed8;
}

.range-row,
.genus-row {
  display: flex;
  gap: 4px;
}

.genus-row :deep(.genus-filter) {
  flex: 1;
  min-width: 0;
}

.range-input {
  flex: 1;
  min-width: 0;
}

.list-shell {
  position: relative;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #f8fafc;
  overflow: hidden;
  touch-action: none;
}

.record-list {
  list-style: none;
  margin: 0;
  padding: 4px;
  max-height: clamp(280px, calc(100vh - 480px), 760px);
  overflow-y: auto;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 0 6px;
  user-select: none;
}

.record-item {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 0.72rem;
  color: #1e293b;
  padding: 1px 3px;
  border-radius: 4px;
  cursor: pointer;
  height: 20px;
  min-width: 0;
}

.record-item:hover {
  background: #eef2ff;
}

.record-item.selected {
  background: #dbeafe;
}

.record-item input[type='checkbox'] {
  width: 12px;
  height: 12px;
  margin: 0;
  flex-shrink: 0;
}

.record-code {
  font-weight: 600;
  white-space: nowrap;
  font-size: 0.7rem;
}

.record-species {
  color: #64748b;
  font-style: italic;
  font-size: 0.66rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.record-meta {
  color: #475569;
  font-size: 0.65rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.record-genus {
  font-size: 0.58rem;
  color: #64748b;
  border: 1px solid #e2e8f0;
  border-radius: 3px;
  padding: 0 3px;
  line-height: 1.3;
  flex-shrink: 0;
}

.record-tag {
  font-size: 0.58rem;
  border-radius: 3px;
  padding: 0 3px;
  line-height: 1.3;
  flex-shrink: 0;
  margin-left: auto;
}

.record-tag.danger {
  color: #b91c1c;
  background: #fee2e2;
}

.record-tag.info {
  color: #1d4ed8;
  background: #dbeafe;
}

.record-tag.success {
  color: #15803d;
  background: #dcfce7;
}

.record-empty {
  font-size: 0.74rem;
  color: #94a3b8;
  padding: 6px;
  grid-column: 1 / -1;
}

.list-marquee {
  position: absolute;
  border: 1px dashed #1d4ed8;
  background: rgba(37, 99, 235, 0.12);
  pointer-events: none;
}

@media (min-width: 1600px) {
  .record-list {
    grid-template-columns: repeat(auto-fill, minmax(138px, 1fr));
  }
}

@media (max-width: 1180px) {
  .record-list {
    max-height: 240px;
  }
}

@media (max-width: 720px) {
  .scope-grid {
    grid-template-columns: 1fr;
  }
}
</style>
