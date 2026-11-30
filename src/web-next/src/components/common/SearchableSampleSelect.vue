<script setup lang="ts">
/**
 * SearchableSampleSelect - 通用可搜索样本 / 历史分析任务 / 组装任务下拉选择器
 * 保持向后兼容原有样本选择 props，同时支持无分类标签的历史任务与组装产物检索。
 */
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'

export interface SampleOption {
  id: string
  name: string
  type?: string
  cdsCount?: number
  countLabel?: string
  length?: number
  createdAt?: string
  subtitle?: string
  isExternal?: boolean
  raw?: unknown
}

interface Props {
  modelValue?: string
  options?: SampleOption[]
  placeholder?: string
  disabled?: boolean
  showImportOption?: boolean
  importLabel?: string
  tagVariant?: 'a' | 'b' | 'default'
  showCategoryTabs?: boolean
  searchPlaceholder?: string
  emptyText?: string
  countUnit?: string
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  modelValue: '',
  options: () => [],
  placeholder: '请选择样本或任务...',
  disabled: false,
  showImportOption: true,
  importLabel: '选择并导入本地外部文件 (.gbk / .gb / .faa)...',
  tagVariant: 'default',
  showCategoryTabs: true,
  searchPlaceholder: '搜索名称 / ID / 类型...',
  emptyText: '未找到匹配记录',
  countUnit: '个可选项',
  loading: false,
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
  (e: 'change', value: string, item?: SampleOption): void
  (e: 'import'): void
}>()

const isOpen = ref(false)
const searchQuery = ref('')
const selectedCategory = ref<string>('all')
const containerRef = ref<HTMLElement | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)

const selectedOption = computed(() => {
  if (!props.modelValue) return null
  return props.options.find((opt) => opt.id === props.modelValue) || null
})

function isExternalOption(opt: SampleOption): boolean {
  const t = (opt.type || '').toUpperCase()
  return Boolean(opt.isExternal || t.includes('EXT') || opt.id.startsWith('EXT_'))
}

function isPhageOption(opt: SampleOption): boolean {
  const t = (opt.type || '').toUpperCase()
  return !isExternalOption(opt) && (t.includes('PHAGE') || t.includes('噬菌体'))
}

const categoryStats = computed(() => {
  let phage = 0
  let host = 0
  let ext = 0

  for (const opt of props.options) {
    if (isExternalOption(opt)) ext++
    else if (isPhageOption(opt)) phage++
    else host++
  }

  return {
    all: props.options.length,
    phage,
    host,
    ext,
  }
})

const hasMultipleCategories = computed(() => {
  if (!props.showCategoryTabs) return false
  const nonZero = [categoryStats.value.phage, categoryStats.value.host, categoryStats.value.ext].filter(
    (n) => n > 0
  )
  return nonZero.length > 1
})

const filteredOptions = computed(() => {
  let list = props.options

  if (hasMultipleCategories.value) {
    if (selectedCategory.value === 'phage') {
      list = list.filter(isPhageOption)
    } else if (selectedCategory.value === 'host') {
      list = list.filter((opt) => !isExternalOption(opt) && !isPhageOption(opt))
    } else if (selectedCategory.value === 'ext') {
      list = list.filter(isExternalOption)
    }
  }

  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return list

  return list.filter((opt) => {
    return (
      opt.name.toLowerCase().includes(q) ||
      opt.id.toLowerCase().includes(q) ||
      (opt.type || '').toLowerCase().includes(q) ||
      (opt.subtitle || '').toLowerCase().includes(q) ||
      (opt.countLabel || '').toLowerCase().includes(q)
    )
  })
})

function resolveOptionMetaBadge(opt: SampleOption): string {
  if (opt.countLabel) return opt.countLabel
  if (opt.cdsCount !== undefined) return `${opt.cdsCount} CDS`
  return ''
}

function toggleDropdown(): void {
  if (props.disabled) return
  isOpen.value = !isOpen.value
  if (isOpen.value) {
    void nextTick(() => {
      searchInputRef.value?.focus()
    })
  }
}

function handleSelect(opt: SampleOption): void {
  emit('update:modelValue', opt.id)
  emit('change', opt.id, opt)
  isOpen.value = false
}

function handleClear(e: Event): void {
  e.stopPropagation()
  emit('update:modelValue', '')
  emit('change', '', undefined)
}

function handleImportClick(): void {
  isOpen.value = false
  emit('import')
}

function handleClickOutside(event: MouseEvent): void {
  if (containerRef.value && !containerRef.value.contains(event.target as Node)) {
    isOpen.value = false
  }
}

function handleKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape' && isOpen.value) {
    isOpen.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', handleClickOutside)
  document.addEventListener('keydown', handleKeydown)
})

onUnmounted(() => {
  document.removeEventListener('click', handleClickOutside)
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div ref="containerRef" class="searchable-sample-select" :class="{ 'is-disabled': disabled }">
    <div
      class="select-trigger"
      :class="[`variant-${tagVariant}`, { 'is-open': isOpen, 'has-selection': !!selectedOption }]"
      @click="toggleDropdown"
    >
      <div class="trigger-content">
        <template v-if="selectedOption">
          <div class="selected-badge">
            <span class="badge-type" :class="(selectedOption.type || 'DEFAULT').toLowerCase()">
              {{ selectedOption.type || 'TASK' }}
            </span>
            <span class="badge-name" :title="selectedOption.name">{{ selectedOption.name }}</span>
            <span v-if="resolveOptionMetaBadge(selectedOption)" class="badge-cds">
              {{ resolveOptionMetaBadge(selectedOption) }}
            </span>
          </div>
        </template>
        <template v-else>
          <span class="placeholder-text">{{ loading ? '正在加载选项...' : placeholder }}</span>
        </template>
      </div>

      <div class="trigger-actions">
        <button
          v-if="selectedOption && !disabled"
          type="button"
          class="btn-clear"
          title="清除选择"
          @click="handleClear"
        >
          &times;
        </button>
        <div class="arrow-icon" :class="{ rotated: isOpen }">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </div>
      </div>
    </div>

    <transition name="popover-fade">
      <div v-if="isOpen" class="select-dropdown-popover">
        <div class="dropdown-header">
          <div class="search-input-wrap">
            <svg class="search-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <circle cx="11" cy="11" r="8" />
              <line x1="21" y1="21" x2="16.65" y2="16.65" />
            </svg>
            <input
              ref="searchInputRef"
              v-model="searchQuery"
              type="text"
              class="search-input"
              :placeholder="searchPlaceholder"
              @click.stop
            />
            <button
              v-if="searchQuery"
              type="button"
              class="clear-search-btn"
              @click.stop="searchQuery = ''"
            >
              &times;
            </button>
          </div>

          <div v-if="hasMultipleCategories" class="category-tabs" @click.stop>
            <button
              type="button"
              class="tab-item"
              :class="{ active: selectedCategory === 'all' }"
              @click="selectedCategory = 'all'"
            >
              全部 ({{ categoryStats.all }})
            </button>
            <button
              v-if="categoryStats.phage > 0"
              type="button"
              class="tab-item"
              :class="{ active: selectedCategory === 'phage' }"
              @click="selectedCategory = 'phage'"
            >
              噬菌体 ({{ categoryStats.phage }})
            </button>
            <button
              v-if="categoryStats.host > 0"
              type="button"
              class="tab-item"
              :class="{ active: selectedCategory === 'host' }"
              @click="selectedCategory = 'host'"
            >
              细菌/宿主 ({{ categoryStats.host }})
            </button>
            <button
              v-if="categoryStats.ext > 0"
              type="button"
              class="tab-item"
              :class="{ active: selectedCategory === 'ext' }"
              @click="selectedCategory = 'ext'"
            >
              外部导入 ({{ categoryStats.ext }})
            </button>
          </div>
        </div>

        <div v-if="showImportOption" class="import-quick-row" @click="handleImportClick">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="17 8 12 3 7 8" />
            <line x1="12" y1="3" x2="12" y2="15" />
          </svg>
          <span>{{ importLabel }}</span>
        </div>

        <div class="options-list-scroll">
          <div
            v-for="opt in filteredOptions"
            :key="opt.id"
            class="option-item"
            :class="{ 'is-selected': opt.id === modelValue }"
            @click="handleSelect(opt)"
          >
            <div class="option-main">
              <div class="option-title-row">
                <span class="opt-name">{{ opt.name }}</span>
                <span class="opt-type-tag" :class="(opt.type || 'DEFAULT').toLowerCase()">
                  {{ opt.type || 'TASK' }}
                </span>
              </div>
              <div class="option-sub-row">
                <span class="opt-id" :title="opt.id">ID: {{ opt.id }}</span>
                <span v-if="resolveOptionMetaBadge(opt)" class="opt-cds">
                  {{ resolveOptionMetaBadge(opt) }}
                </span>
                <span v-if="opt.createdAt" class="opt-date">{{ opt.createdAt }}</span>
                <span v-if="opt.subtitle" class="opt-date">{{ opt.subtitle }}</span>
              </div>
            </div>
            <div v-if="opt.id === modelValue" class="check-mark">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3">
                <polyline points="20 6 9 17 4 12" />
              </svg>
            </div>
          </div>

          <div v-if="filteredOptions.length === 0" class="empty-results">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
              <circle cx="11" cy="11" r="8" />
              <line x1="21" y1="21" x2="16.65" y2="16.65" />
            </svg>
            <p>{{ emptyText }}</p>
            <button
              v-if="searchQuery"
              type="button"
              class="reset-search-btn"
              @click.stop="searchQuery = ''"
            >
              清除搜索条件
            </button>
          </div>
        </div>

        <div class="dropdown-footer">
          <span>共 {{ filteredOptions.length }} {{ countUnit }}</span>
          <span v-if="searchQuery">（已按关键字过滤）</span>
        </div>
      </div>
    </transition>
  </div>
</template>

<style scoped>
.searchable-sample-select { position: relative; width: 100%; font-family: inherit; user-select: none; }
.searchable-sample-select.is-disabled { opacity: 0.6; pointer-events: none; }
.select-trigger {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 38px;
  padding: 5px 10px;
  background: var(--bg-card, #ffffff);
  border: 1.5px solid var(--border-color, #cbd5e1);
  border-radius: 8px;
  cursor: pointer;
  transition: all 0.2s ease;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}
.select-trigger:hover { border-color: #3b82f6; box-shadow: 0 2px 6px rgba(59, 130, 246, 0.1); }
.select-trigger.is-open { border-color: #2563eb; box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.14); }
.select-trigger.variant-a.has-selection { border-color: #3b82f6; background: #f0f7ff; }
.select-trigger.variant-b.has-selection { border-color: #10b981; background: #f0fdf4; }
.trigger-content { flex: 1; min-width: 0; display: flex; align-items: center; }
.placeholder-text { color: var(--text-muted, #94a3b8); font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.selected-badge { display: flex; align-items: center; gap: 7px; min-width: 0; max-width: 100%; }
.badge-type {
  font-size: 10px;
  font-weight: 700;
  padding: 2px 6px;
  border-radius: 4px;
  background: #e2e8f0;
  color: #475569;
  text-transform: uppercase;
  flex-shrink: 0;
}
.badge-type.phage { background: #dbeafe; color: #1d4ed8; }
.badge-type.host, .badge-type.bacteria { background: #fef3c7; color: #b45309; }
.badge-type.external, .badge-type.ext { background: #ede9fe; color: #6d28d9; }
.badge-type.phylo, .badge-type.annotation { background: #ccfbf1; color: #0f766e; }
.badge-name { font-size: 13px; font-weight: 600; color: var(--text-main, #0f172a); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.badge-cds { font-size: 10.5px; font-weight: 600; color: #059669; background: #d1fae5; padding: 2px 6px; border-radius: 10px; flex-shrink: 0; }
.trigger-actions { display: flex; align-items: center; gap: 6px; margin-left: 8px; flex-shrink: 0; }
.btn-clear { border: none; background: transparent; color: #94a3b8; font-size: 16px; line-height: 1; cursor: pointer; padding: 2px 4px; border-radius: 4px; }
.btn-clear:hover { color: #ef4444; background: #fee2e2; }
.arrow-icon { color: #64748b; display: flex; align-items: center; transition: transform 0.2s ease; }
.arrow-icon.rotated { transform: rotate(180deg); }
.select-dropdown-popover {
  position: absolute;
  top: calc(100% + 5px);
  left: 0;
  right: 0;
  z-index: 1000;
  background: var(--bg-card, #ffffff);
  border: 1px solid var(--border-color, #cbd5e1);
  border-radius: 10px;
  box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.15), 0 8px 10px -6px rgba(0, 0, 0, 0.1);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.dropdown-header { padding: 10px; border-bottom: 1px solid #e2e8f0; background: #f8fafc; display: flex; flex-direction: column; gap: 8px; }
.search-input-wrap { position: relative; display: flex; align-items: center; }
.search-icon { position: absolute; left: 10px; color: #94a3b8; pointer-events: none; }
.search-input { width: 100%; height: 32px; padding: 0 28px 0 30px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 12px; color: #0f172a; background: #ffffff; outline: none; box-sizing: border-box; }
.search-input:focus { border-color: #3b82f6; box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.15); }
.clear-search-btn { position: absolute; right: 6px; border: none; background: none; color: #94a3b8; font-size: 14px; cursor: pointer; padding: 2px 4px; }
.category-tabs { display: flex; gap: 4px; overflow-x: auto; }
.tab-item { border: none; background: #e2e8f0; color: #475569; font-size: 11px; font-weight: 600; padding: 3px 8px; border-radius: 4px; cursor: pointer; white-space: nowrap; }
.tab-item.active { background: #3b82f6; color: #ffffff; }
.import-quick-row { display: flex; align-items: center; gap: 8px; padding: 8px 12px; background: #eff6ff; border-bottom: 1px dashed #bfdbfe; color: #2563eb; font-size: 12px; font-weight: 600; cursor: pointer; }
.import-quick-row:hover { background: #dbeafe; }
.options-list-scroll { max-height: 240px; overflow-y: auto; padding: 4px 0; }
.option-item { display: flex; align-items: center; justify-content: space-between; padding: 8px 12px; cursor: pointer; border-bottom: 1px solid #f1f5f9; }
.option-item:last-child { border-bottom: none; }
.option-item:hover { background: #f8fafc; }
.option-item.is-selected { background: #eff6ff; }
.option-main { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 2px; }
.option-title-row { display: flex; align-items: center; gap: 6px; }
.opt-name { font-size: 12.5px; font-weight: 600; color: #0f172a; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.opt-type-tag { font-size: 10px; font-weight: 700; padding: 1px 5px; border-radius: 3px; background: #f1f5f9; color: #64748b; flex-shrink: 0; }
.opt-type-tag.phage { background: #e0e7ff; color: #3730a3; }
.opt-type-tag.host, .opt-type-tag.bacteria { background: #fef3c7; color: #92400e; }
.opt-type-tag.phylo, .opt-type-tag.annotation { background: #ccfbf1; color: #0f766e; }
.option-sub-row { display: flex; align-items: center; gap: 8px; font-size: 11px; color: #64748b; }
.opt-id { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 140px; }
.opt-cds { color: #059669; font-weight: 600; }
.check-mark { color: #2563eb; margin-left: 8px; flex-shrink: 0; }
.empty-results { display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 20px 16px; color: #94a3b8; gap: 6px; }
.empty-results p { margin: 0; font-size: 12px; }
.reset-search-btn { border: 1px solid #cbd5e1; background: #ffffff; color: #3b82f6; font-size: 11.5px; padding: 3px 10px; border-radius: 4px; cursor: pointer; }
.dropdown-footer { padding: 6px 12px; background: #f8fafc; border-top: 1px solid #e2e8f0; display: flex; justify-content: space-between; font-size: 11px; color: #64748b; }
.popover-fade-enter-active, .popover-fade-leave-active { transition: opacity 0.15s ease, transform 0.15s ease; }
.popover-fade-enter-from, .popover-fade-leave-to { opacity: 0; transform: translateY(-4px); }
</style>
