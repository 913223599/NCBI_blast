<script setup lang="ts">
/**
 * 按属表归类的宿主种属多选筛选器。
 * 勾选属 = 该属全部物种；展开「细分」可按种多选；值为物种名列表，直接对应后端 host_species（逗号分隔）。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type { SpeciesGroup } from '../../utils/hostSpeciesGroups'

interface Props {
  groups: SpeciesGroup[]
  modelValue: string[]
  total?: number
  placeholder?: string
  testid?: string
  align?: 'left' | 'right'
}

const props = withDefaults(defineProps<Props>(), {
  total: 0,
  placeholder: '全部种属',
  testid: 'species-genus-filter',
  align: 'left',
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: string[]): void
}>()

const root = ref<HTMLElement | null>(null)
const open = ref(false)
const expanded = ref<Set<string>>(new Set())

const selectedSet = computed(() => new Set(props.modelValue))

const selectedHostCount = computed(() => {
  let sum = 0
  for (const group of props.groups) {
    for (const item of group.species) {
      if (selectedSet.value.has(item.name)) {
        sum += item.count
      }
    }
  }
  return sum
})

const summary = computed(() => {
  if (props.modelValue.length === 0) return `${props.placeholder}（${props.total}）`
  const count = selectedHostCount.value > 0 ? selectedHostCount.value : props.total
  return `已选 ${props.modelValue.length} 种（${count}）`
})

function groupState(group: SpeciesGroup): 'all' | 'partial' | 'none' {
  if (group.species.length === 0) return 'none'
  const hit = group.species.filter((item) => selectedSet.value.has(item.name)).length
  if (hit === 0) return 'none'
  return hit === group.species.length ? 'all' : 'partial'
}

function toggleGenus(group: SpeciesGroup): void {
  const names = group.species.map((item) => item.name)
  const state = groupState(group)
  const next = new Set(props.modelValue)
  if (state === 'all') {
    for (const name of names) next.delete(name)
  } else {
    for (const name of names) next.add(name)
  }
  emit('update:modelValue', [...next])
}

function toggleSpecies(name: string): void {
  const next = new Set(props.modelValue)
  if (next.has(name)) next.delete(name)
  else next.add(name)
  emit('update:modelValue', [...next])
}

function toggleExpand(code: string): void {
  const next = new Set(expanded.value)
  if (next.has(code)) next.delete(code)
  else next.add(code)
  expanded.value = next
}

function clearAll(): void {
  emit('update:modelValue', [])
}

function onDocumentClick(event: MouseEvent): void {
  if (!open.value) return
  if (root.value && !root.value.contains(event.target as Node)) open.value = false
}

function onWindowKeydown(event: KeyboardEvent): void {
  if (open.value && event.key === 'Escape') {
    open.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  window.addEventListener('keydown', onWindowKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocumentClick)
  window.removeEventListener('keydown', onWindowKeydown)
})
</script>

<template>
  <div ref="root" class="species-filter">
    <button type="button" class="wb-select species-trigger" :data-testid="testid" @click="open = !open">
      <span class="species-summary">{{ summary }}</span>
      <span class="species-caret">▾</span>
    </button>

    <div
      v-if="open"
      class="species-panel"
      :class="{ 'align-right': align === 'right' }"
      :data-testid="`${testid}-panel`"
      @click.stop
    >
      <button type="button" class="species-reset" :data-testid="`${testid}-all`" @click="clearAll">
        {{ placeholder }}（{{ total }}）
      </button>

      <div v-for="group in groups" :key="group.code" class="genus-row">
        <div class="genus-line">
          <label class="genus-check">
            <input
              type="checkbox"
              :checked="groupState(group) === 'all'"
              :data-testid="`${testid}-genus-${group.code}`"
              @change="toggleGenus(group)"
            />
            <span class="genus-code">{{ group.code }}</span>
            <span class="genus-state" v-if="groupState(group) === 'partial'">部分</span>
            <span class="genus-count">（{{ group.count }}）</span>
          </label>
          <button
            v-if="group.species.length > 1"
            type="button"
            class="genus-expand"
            :data-testid="`${testid}-expand-${group.code}`"
            @click="toggleExpand(group.code)"
          >
            {{ expanded.has(group.code) ? '收起' : '细分' }}
          </button>
        </div>
        <div v-if="expanded.has(group.code)" class="species-list">
          <label v-for="item in group.species" :key="item.name" class="species-item">
            <input
              type="checkbox"
              :checked="selectedSet.has(item.name)"
              :data-testid="`${testid}-species-${item.name}`"
              @change="toggleSpecies(item.name)"
            />
            <span>{{ item.name }}（{{ item.count }}）</span>
          </label>
        </div>
      </div>

      <p v-if="groups.length === 0" class="species-empty">暂无种属数据</p>
    </div>
  </div>
</template>

<style scoped>
.species-filter {
  position: relative;
  min-width: 150px;
}

.species-trigger {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  text-align: left;
  cursor: pointer;
}

.species-summary {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.species-caret {
  color: #94a3b8;
  font-size: 0.66rem;
}

.species-panel {
  position: absolute;
  z-index: 60;
  top: calc(100% + 4px);
  left: 0;
  width: max(250px, 100%);
  max-height: 320px;
  overflow-y: auto;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.16);
  padding: 6px;
}

.species-panel.align-right {
  left: auto;
  right: 0;
}

.species-reset {
  width: 100%;
  text-align: left;
  border: none;
  background: #f8fafc;
  border-radius: 6px;
  padding: 5px 8px;
  font-size: 0.74rem;
  color: #475569;
  cursor: pointer;
  margin-bottom: 4px;
}

.species-reset:hover {
  background: #eff6ff;
  color: #1d4ed8;
}

.genus-row {
  border-radius: 6px;
  padding: 2px 4px;
}

.genus-row:hover {
  background: #f8fafc;
}

.genus-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.genus-check {
  display: flex;
  align-items: baseline;
  gap: 4px;
  flex: 1;
  min-width: 0;
  cursor: pointer;
  font-size: 0.72rem;
  color: #334155;
}

.genus-code {
  font-family: monospace;
  font-weight: 700;
  color: #1d4ed8;
}

.genus-state {
  font-size: 0.62rem;
  color: #b45309;
}

.genus-count {
  color: #94a3b8;
  flex-shrink: 0;
}

.genus-expand {
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 0.66rem;
  cursor: pointer;
  padding: 0 4px;
  flex-shrink: 0;
}

.species-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 2px 0 4px 20px;
}

.species-item {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 0.7rem;
  color: #475569;
  cursor: pointer;
}

.species-empty {
  margin: 6px 8px;
  font-size: 0.7rem;
  color: #94a3b8;
}
</style>
