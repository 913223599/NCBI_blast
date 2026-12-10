<script setup lang="ts">
/**
 * 属表多选筛选器：按属码归类，支持多选属，也可展开按种/物种细分多选。
 * 选中「属」时包含该属全部记录；只选「种」时仅匹配该种。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

export interface GenusSpeciesOption {
  name: string
  count: number
}

export interface GenusOption {
  code: string
  count: number
  species: GenusSpeciesOption[]
}

interface Props {
  genera: GenusOption[]
  total: number
  modelValue: string[]
  speciesValue?: string[]
  placeholder?: string
  testid?: string
}

const props = withDefaults(defineProps<Props>(), {
  speciesValue: () => [],
  placeholder: '全部属',
  testid: 'genus-filter',
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: string[]): void
  (e: 'update:speciesValue', value: string[]): void
}>()

const root = ref<HTMLElement | null>(null)
const open = ref(false)
const expanded = ref<Set<string>>(new Set())

const summary = computed(() => {
  const genusCount = props.modelValue.length
  const speciesCount = props.speciesValue.length
  if (genusCount === 0 && speciesCount === 0) return `${props.placeholder}（${props.total}）`
  const parts: string[] = []
  if (genusCount > 0) parts.push(`${genusCount} 属`)
  if (speciesCount > 0) parts.push(`${speciesCount} 种`)
  return `已选 ${parts.join(' / ')}（${props.total}）`
})

function speciesLabel(group: GenusOption): string {
  return group.species.map((item) => item.name).join('/')
}

function toggleGenus(code: string): void {
  const next = props.modelValue.includes(code)
    ? props.modelValue.filter((item) => item !== code)
    : [...props.modelValue, code]
  emit('update:modelValue', next)
  // 选了整属就清掉该属下已选的种，避免重复表达
  if (next.includes(code) && props.speciesValue.length) {
    emit(
      'update:speciesValue',
      props.speciesValue.filter((name) => !groupSpeciesNames(code).includes(name))
    )
  }
}

function groupSpeciesNames(code: string): string[] {
  return props.genera.find((group) => group.code === code)?.species.map((item) => item.name) ?? []
}

function toggleSpecies(code: string, name: string): void {
  const next = props.speciesValue.includes(name)
    ? props.speciesValue.filter((item) => item !== name)
    : [...props.speciesValue, name]
  emit('update:speciesValue', next)
  if (next.includes(name) && props.modelValue.includes(code)) {
    emit(
      'update:modelValue',
      props.modelValue.filter((item) => item !== code)
    )
  }
}

function toggleExpand(code: string): void {
  const next = new Set(expanded.value)
  if (next.has(code)) next.delete(code)
  else next.add(code)
  expanded.value = next
}

function clearAll(): void {
  emit('update:modelValue', [])
  emit('update:speciesValue', [])
}

function onDocumentClick(event: MouseEvent): void {
  if (!root.value) return
  if (!root.value.contains(event.target as Node)) open.value = false
}

onMounted(() => document.addEventListener('click', onDocumentClick))
onBeforeUnmount(() => document.removeEventListener('click', onDocumentClick))
</script>

<template>
  <div ref="root" class="genus-filter">
    <button
      type="button"
      class="wb-select genus-trigger"
      :data-testid="testid"
      @click="open = !open"
    >
      <span class="genus-summary">{{ summary }}</span>
      <span class="genus-caret">▾</span>
    </button>

    <div v-if="open" class="genus-panel" :data-testid="`${testid}-panel`" @click.stop>
      <button type="button" class="genus-reset" :data-testid="`${testid}-all`" @click="clearAll">
        {{ placeholder }}（{{ total }}）
      </button>

      <div v-for="group in genera" :key="group.code" class="genus-row">
        <div class="genus-line">
          <label class="genus-check">
            <input
              type="checkbox"
              :checked="modelValue.includes(group.code)"
              :data-testid="`${testid}-option-${group.code}`"
              @change="toggleGenus(group.code)"
            />
            <span class="genus-code">{{ group.code }}</span>
            <span class="genus-name">{{ speciesLabel(group) }}</span>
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
          <label v-for="species in group.species" :key="species.name" class="species-item">
            <input
              type="checkbox"
              :checked="speciesValue.includes(species.name)"
              :data-testid="`${testid}-species-${species.name}`"
              @change="toggleSpecies(group.code, species.name)"
            />
            <span>{{ species.name }}（{{ species.count }}）</span>
          </label>
        </div>
      </div>
      <p v-if="genera.length === 0" class="genus-empty">暂无属数据</p>
    </div>
  </div>
</template>

<style scoped>
.genus-filter {
  position: relative;
  min-width: 0;
}

.genus-trigger {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  text-align: left;
  cursor: pointer;
}

.genus-summary {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.genus-caret {
  color: #94a3b8;
  font-size: 0.66rem;
}

.genus-panel {
  position: absolute;
  z-index: 40;
  top: calc(100% + 4px);
  left: 0;
  width: max(260px, 100%);
  max-height: 320px;
  overflow-y: auto;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.16);
  padding: 6px;
}

.genus-reset {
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

.genus-reset:hover {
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

.genus-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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

.genus-empty {
  margin: 6px 8px;
  font-size: 0.7rem;
  color: #94a3b8;
}
</style>
