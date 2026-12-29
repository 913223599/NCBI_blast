<script setup lang="ts">
/**
 * SearchableSampleSelect - 全站唯一公共历史任务 / 样本选择器
 * 支持两种形态：
 * 1. displayMode="dropdown"（默认）：可搜索单选下拉选择器，完整兼容全站既有 8+ 处调用；
 * 2. displayMode="inline"：参考历史记录卡片风格的展开式单选 / 多选列表（含引擎/类型/环状标签、
 *    指标胶囊条、分类过滤、时间排序与一键全选），用于共线性分析配置与科研绘图工坊侧栏。
 */
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'

export interface SampleOptionTag {
  label: string
  tone?: 'purple' | 'blue' | 'green' | 'teal' | 'amber' | 'red' | 'slate'
}

export interface SampleOptionStat {
  label: string
  value: string
}

export interface SampleOption {
  id: string
  name: string
  type?: string
  cdsCount?: number
  countLabel?: string
  length?: number
  createdAt?: string
  timestamp?: number | string
  subtitle?: string
  isExternal?: boolean
  tags?: SampleOptionTag[]
  stats?: SampleOptionStat[]
  searchText?: string
  raw?: unknown
}

export interface SampleCategoryTab {
  value: string
  label: string
}

interface Props {
  modelValue?: string
  selectedIds?: string[]
  options?: SampleOption[]
  displayMode?: 'dropdown' | 'inline'
  multiple?: boolean
  compact?: boolean
  maxHeight?: string
  maxSelect?: number
  placeholder?: string
  disabled?: boolean
  showImportOption?: boolean
  importLabel?: string
  tagVariant?: 'a' | 'b' | 'default'
  showCategoryTabs?: boolean
  categories?: SampleCategoryTab[]
  showSearch?: boolean
  showSort?: boolean
  showSelectAll?: boolean
  searchPlaceholder?: string
  emptyText?: string
  countUnit?: string
  itemTestId?: string
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  modelValue: '',
  selectedIds: () => [],
  options: () => [],
  displayMode: 'dropdown',
  multiple: false,
  compact: false,
  maxHeight: '340px',
  maxSelect: 20,
  placeholder: '请选择样本或任务...',
  disabled: false,
  showImportOption: true,
  importLabel: '选择并导入本地外部文件 (.gbk / .gb / .faa)...',
  tagVariant: 'default',
  showCategoryTabs: true,
  categories: () => [],
  showSearch: true,
  showSort: false,
  showSelectAll: false,
  searchPlaceholder: '搜索名称 / ID / 类型...',
  emptyText: '未找到匹配记录',
  countUnit: '个可选项',
  itemTestId: 'sample-select-card',
  loading: false,
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
  (e: 'update:selectedIds', value: string[]): void
  (e: 'change', value: string, item?: SampleOption): void
  (e: 'toggle', item: SampleOption): void
  (e: 'select-all-visible', items: SampleOption[]): void
  (e: 'import'): void
}>()

const isOpen = ref(false)
const searchQuery = ref('')
const selectedCategory = ref<string>('all')
const sortOrder = ref<'desc' | 'asc'>('desc')
const containerRef = ref<HTMLElement | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)

const selectedOption = computed(() => {
  if (!props.modelValue) return null
  return props.options.find((opt) => opt.id === props.modelValue) || null
})

const selectedIdSet = computed<Set<string>>(() => {
  if (props.multiple) {
    return new Set(props.selectedIds)
  }
  const single = props.modelValue || props.selectedIds[0] || ''
  return single ? new Set([single]) : new Set()
})

function isExternalOption(opt: SampleOption): boolean {
  const t = (opt.type || '').toUpperCase()
  return Boolean(opt.isExternal || t.includes('EXT') || opt.id.startsWith('EXT_'))
}

function isPhageOption(opt: SampleOption): boolean {
  const t = (opt.type || '').toUpperCase()
  return !isExternalOption(opt) && (t.includes('PHAGE') || t.includes('VIRUS') || t.includes('噬菌体'))
}

function parseTimestamp(raw?: number | string): number {
  if (typeof raw === 'number' && Number.isFinite(raw)) {
    return raw > 1e12 ? raw : raw * 1000
  }
  if (typeof raw === 'string' && raw.trim()) {
    const parsed = Date.parse(raw.replace(' ', 'T'))
    if (Number.isFinite(parsed)) return parsed
  }
  return 0
}

function formatOptionTime(opt: SampleOption): string {
  const ms = parseTimestamp(opt.timestamp ?? opt.createdAt)
  if (!ms) return opt.createdAt || ''
  const d = new Date(ms)
  const now = new Date()
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  if (d.toDateString() === now.toDateString()) {
    const ss = String(d.getSeconds()).padStart(2, '0')
    return `${hh}:${mm}:${ss}`
  }
  return `${d.getMonth() + 1}-${d.getDate()} ${hh}:${mm}`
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

const hasCustomCategories = computed(() => props.categories.length > 0)

const hasMultipleCategories = computed(() => {
  if (!props.showCategoryTabs || hasCustomCategories.value) return false
  const nonZero = [categoryStats.value.phage, categoryStats.value.host, categoryStats.value.ext].filter(
    (n) => n > 0
  )
  return nonZero.length > 1
})

function matchesCategory(opt: SampleOption, cat: string): boolean {
  const up = cat.toUpperCase()
  if (up === 'ALL') return true
  if (hasCustomCategories.value) {
    const optType = (opt.type || '').toUpperCase()
    if (up === 'PHAGE') return isPhageOption(opt)
    if (up === 'BACTERIA' || up === 'HOST') return !isExternalOption(opt) && !isPhageOption(opt)
    return optType === up
  }
  if (cat === 'phage') return isPhageOption(opt)
  if (cat === 'host') return !isExternalOption(opt) && !isPhageOption(opt)
  if (cat === 'ext') return isExternalOption(opt)
  return true
}

const filteredOptions = computed(() => {
  let list = props.options

  if (hasCustomCategories.value || hasMultipleCategories.value) {
    list = list.filter((opt) => matchesCategory(opt, selectedCategory.value))
  }

  const q = searchQuery.value.trim().toLowerCase()
  if (q) {
    list = list.filter((opt) => {
      const tagText = (opt.tags || []).map((t) => t.label).join(' ')
      const haystack = [
        opt.name,
        opt.id,
        opt.type || '',
        opt.subtitle || '',
        opt.countLabel || '',
        opt.searchText || '',
        tagText,
      ]
        .join(' ')
        .toLowerCase()
      return haystack.includes(q)
    })
  }

  if (props.showSort) {
    return [...list].sort((a, b) => {
      const ta = parseTimestamp(a.timestamp ?? a.createdAt)
      const tb = parseTimestamp(b.timestamp ?? b.createdAt)
      if (ta === tb) return 0
      return sortOrder.value === 'desc' ? tb - ta : ta - tb
    })
  }

  return list
})

function resolveOptionMetaBadge(opt: SampleOption): string {
  if (opt.countLabel) return opt.countLabel
  if (opt.cdsCount !== undefined) return `${opt.cdsCount} CDS`
  return ''
}

function resolveOptionTags(opt: SampleOption): SampleOptionTag[] {
  if (opt.tags && opt.tags.length > 0) return opt.tags
  const fallback: SampleOptionTag[] = []
  if (opt.type) {
    const tone = isPhageOption(opt) ? 'blue' : isExternalOption(opt) ? 'purple' : 'amber'
    fallback.push({ label: opt.type, tone })
  }
  const metaBadge = resolveOptionMetaBadge(opt)
  if (metaBadge) fallback.push({ label: metaBadge, tone: 'green' })
  return fallback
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
  emit('toggle', opt)
  isOpen.value = false
}

function handleInlineCardClick(opt: SampleOption): void {
  if (props.disabled) return
  if (props.multiple) {
    const next = [...props.selectedIds]
    const idx = next.indexOf(opt.id)
    if (idx >= 0) {
      next.splice(idx, 1)
    } else if (next.length < props.maxSelect) {
      next.push(opt.id)
    }
    emit('update:selectedIds', next)
    emit('toggle', opt)
    return
  }
  emit('update:modelValue', opt.id)
  emit('update:selectedIds', [opt.id])
  emit('change', opt.id, opt)
  emit('toggle', opt)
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

function toggleSortOrder(): void {
  sortOrder.value = sortOrder.value === 'desc' ? 'asc' : 'desc'
}

function handleClickOutside(event: MouseEvent): void {
  if (props.displayMode !== 'dropdown') return
  if (containerRef.value && !containerRef.value.contains(event.target as Node)) {
    isOpen.value = false
  }
}

function handleKeydown(e: KeyboardEvent): void {
  if (props.displayMode === 'dropdown' && e.key === 'Escape' && isOpen.value) {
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
    <!-- 模式 A：内联历史卡片单/多选列表 -->
    <div v-if="displayMode === 'inline'" class="sss-inline-root" :class="{ 'is-compact': compact }">
      <div
        v-if="showSearch || hasCustomCategories || hasMultipleCategories || showSort || (showSelectAll && multiple)"
        class="sss-inline-toolbar"
      >
        <div v-if="showSearch" class="sss-inline-search-row">
          <div class="search-input-wrap">
            <svg class="search-icon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <circle cx="11" cy="11" r="8" />
              <line x1="21" y1="21" x2="16.65" y2="16.65" />
            </svg>
            <input
              v-model="searchQuery"
              type="text"
              class="search-input"
              :placeholder="searchPlaceholder"
            />
            <button
              v-if="searchQuery"
              type="button"
              class="clear-search-btn"
              title="清除搜索"
              @click="searchQuery = ''"
            >
              &times;
            </button>
          </div>
          <button
            v-if="showSort"
            type="button"
            class="sss-tool-btn"
            :title="sortOrder === 'desc' ? '当前：最新优先，点击切换最早优先' : '当前：最早优先，点击切换最新优先'"
            @click="toggleSortOrder"
          >
            {{ sortOrder === 'desc' ? '最新' : '最早' }}
          </button>
        </div>

        <div v-if="hasCustomCategories || hasMultipleCategories || (showSelectAll && multiple)" class="sss-inline-filter-row">
          <div v-if="hasCustomCategories" class="sss-cat-group">
            <button
              v-for="cat in categories"
              :key="cat.value"
              type="button"
              class="sss-cat-btn"
              :class="{ active: selectedCategory.toUpperCase() === cat.value.toUpperCase() }"
              @click="selectedCategory = cat.value"
            >
              {{ cat.label }}
            </button>
          </div>
          <div v-else-if="hasMultipleCategories" class="sss-cat-group">
            <button
              type="button"
              class="sss-cat-btn"
              :class="{ active: selectedCategory === 'all' }"
              @click="selectedCategory = 'all'"
            >
              全部 ({{ categoryStats.all }})
            </button>
            <button
              v-if="categoryStats.host > 0"
              type="button"
              class="sss-cat-btn"
              :class="{ active: selectedCategory === 'host' }"
              @click="selectedCategory = 'host'"
            >
              细菌 ({{ categoryStats.host }})
            </button>
            <button
              v-if="categoryStats.phage > 0"
              type="button"
              class="sss-cat-btn"
              :class="{ active: selectedCategory === 'phage' }"
              @click="selectedCategory = 'phage'"
            >
              噬菌体 ({{ categoryStats.phage }})
            </button>
          </div>

          <button
            v-if="showSelectAll && multiple"
            type="button"
            class="sss-select-all-btn"
            :disabled="filteredOptions.length === 0"
            @click="emit('select-all-visible', filteredOptions)"
          >
            全选当前 ({{ Math.min(filteredOptions.length, maxSelect) }})
          </button>
        </div>
      </div>

      <div class="sss-card-list" :style="{ maxHeight }">
        <button
          v-for="opt in filteredOptions"
          :key="opt.id"
          type="button"
          :data-testid="itemTestId"
          class="sss-card"
          :class="{ 'is-selected': selectedIdSet.has(opt.id) }"
          @click="handleInlineCardClick(opt)"
        >
          <div class="sss-card-top">
            <span class="sss-check" :class="{ checked: selectedIdSet.has(opt.id), radio: !multiple }">
              <svg
                v-if="selectedIdSet.has(opt.id)"
                width="10"
                height="10"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="3.2"
                aria-hidden="true"
              >
                <polyline points="20 6 9 17 4 12" />
              </svg>
            </span>
            <span class="sss-card-title" :title="`${opt.name} (${opt.id})`">{{ opt.name }}</span>
            <span v-if="formatOptionTime(opt)" class="sss-card-time">{{ formatOptionTime(opt) }}</span>
          </div>

          <div v-if="resolveOptionTags(opt).length > 0" class="sss-card-tags">
            <span
              v-for="(tag, tIdx) in resolveOptionTags(opt)"
              :key="`${opt.id}-tag-${tIdx}`"
              class="sss-tag"
              :class="`tone-${tag.tone || 'slate'}`"
            >
              {{ tag.label }}
            </span>
          </div>

          <div v-if="opt.stats && opt.stats.length > 0" class="sss-card-stats">
            <span v-for="(st, sIdx) in opt.stats" :key="`${opt.id}-st-${sIdx}`">
              {{ st.label }}: <b>{{ st.value }}</b>
            </span>
          </div>
          <div v-else-if="opt.subtitle" class="sss-card-subtitle">{{ opt.subtitle }}</div>
        </button>

        <div v-if="filteredOptions.length === 0" class="sss-inline-empty">
          {{ emptyText }}
        </div>
      </div>
    </div>

    <!-- 模式 B（默认）：全站兼容下拉单选选择器 -->
    <template v-else>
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
    </template>
  </div>
</template>

<style scoped src="./searchableSampleSelect.css"></style>
