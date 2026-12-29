<script setup lang="ts">
import { computed } from 'vue'
import type { StorageItemEntry } from '../../bridge/domains/storage'
import { BioEmptyState } from '../ui'
import { useI18n } from '../../locales'
import { shouldSubmitOnEnter } from '../../utils/ime'
import type { StorageFilterPreset } from './useStoragePanel'

interface Props {
  categoryName: string
  categoryDescription: string
  groupColor: string
  relRoots: string[]
  totalBytes: number
  items: StorageItemEntry[]
  loading: boolean
  isCleaning: boolean
  filterPreset: StorageFilterPreset
  sortBy: string
  sortOrder: string
  searchQuery: string
  selectedPaths: Set<string>
  selectedCount: number
  selectedBytes: number
  allSelectableChecked: boolean
  selectableCount: number
  formatBytes: (b: number) => string
  formatTimestamp: (ts: number) => string
}

const props = defineProps<Props>()

const emit = defineEmits<{
  back: []
  'update:searchQuery': [val: string]
  'set-filter': [preset: StorageFilterPreset]
  'change-sort': [val: string]
  'trigger-search': []
  'toggle-item': [item: StorageItemEntry]
  'toggle-all': [checked: boolean]
  'delete-selected': []
  'open-dir': [relPath: string]
}>()

const { t } = useI18n()

const sortValue = computed(() => `${props.sortBy}:${props.sortOrder}`)

function onSearchKeydown(event: KeyboardEvent): void {
  if (shouldSubmitOnEnter(event)) {
    emit('trigger-search')
  }
}

function onSearchInput(event: Event): void {
  const target = event.target as HTMLInputElement | null
  emit('update:searchQuery', target?.value ?? '')
}

function onSortChange(event: Event): void {
  const target = event.target as HTMLSelectElement | null
  if (target) emit('change-sort', target.value)
}

function onSelectAllChange(event: Event): void {
  const target = event.target as HTMLInputElement | null
  emit('toggle-all', Boolean(target?.checked))
}
</script>

<template>
  <section class="storage-detail-view" aria-labelledby="storage-detail-heading">
    <div class="storage-detail-topbar">
      <button type="button" class="storage-back-btn" @click="emit('back')">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <polyline points="15 18 9 12 15 6"></polyline>
        </svg>
        <span>{{ t('storage.back_overview') }}</span>
      </button>

      <div class="storage-header-actions">
        <button
          v-if="relRoots.length > 0"
          type="button"
          class="p-btn p-btn-outline storage-btn-sm"
          @click="emit('open-dir', relRoots[0]!)"
        >
          {{ t('storage.open_dir_btn') }}
        </button>
      </div>
    </div>

    <div class="storage-list-card">
      <div class="storage-section-head">
        <div>
          <h3 id="storage-detail-heading">
            <span class="storage-dot" :style="{ backgroundColor: groupColor }"></span>
            <span>{{ categoryName }}</span>
          </h3>
          <p class="storage-section-sub">{{ categoryDescription }} ({{ relRoots.join(', ') }})</p>
        </div>
        <div class="storage-cat-size">{{ formatBytes(totalBytes) }}</div>
      </div>

      <div class="storage-toolbar">
        <div class="storage-chip-group" role="group" :aria-label="t('storage.filter_all')">
          <button
            type="button"
            class="storage-chip"
            :class="{ active: filterPreset === 'all' }"
            @click="emit('set-filter', 'all')"
          >
            {{ t('storage.filter_all') }}
          </button>
          <button
            type="button"
            class="storage-chip"
            :class="{ active: filterPreset === '7d' }"
            @click="emit('set-filter', '7d')"
          >
            {{ t('storage.filter_7d') }}
          </button>
          <button
            type="button"
            class="storage-chip"
            :class="{ active: filterPreset === '30d' }"
            @click="emit('set-filter', '30d')"
          >
            {{ t('storage.filter_30d') }}
          </button>
          <button
            type="button"
            class="storage-chip"
            :class="{ active: filterPreset === '100mb' }"
            @click="emit('set-filter', '100mb')"
          >
            {{ t('storage.filter_100mb') }}
          </button>
        </div>

        <div class="storage-filter-controls">
          <label for="storage-detail-search" class="visually-hidden">{{ t('storage.search_aria') }}</label>
          <input
            id="storage-detail-search"
            type="search"
            class="storage-search-input"
            :value="searchQuery"
            :placeholder="t('storage.search_placeholder')"
            @input="onSearchInput"
            @keydown="onSearchKeydown"
          />

          <label for="storage-detail-sort" class="visually-hidden">{{ t('storage.sort_label') }}</label>
          <select id="storage-detail-sort" class="storage-sort-select" :value="sortValue" @change="onSortChange">
            <option value="size:desc">{{ t('storage.sort_size_desc') }}</option>
            <option value="size:asc">{{ t('storage.sort_size_asc') }}</option>
            <option value="mtime:desc">{{ t('storage.sort_mtime_desc') }}</option>
            <option value="mtime:asc">{{ t('storage.sort_mtime_asc') }}</option>
            <option value="name:asc">{{ t('storage.sort_name_asc') }}</option>
          </select>
        </div>
      </div>

      <div v-if="loading" class="storage-progress-wrap">
        <label for="storage-detail-progress" class="storage-progress-label">{{ t('storage.scanning') }}</label>
        <progress id="storage-detail-progress" class="storage-native-progress"></progress>
      </div>

      <div v-if="items.length > 0" class="storage-select-all-row">
        <label for="storage-select-all-checkbox" class="storage-checkbox-label">
          <input
            id="storage-select-all-checkbox"
            data-testid="select-all-checkbox"
            type="checkbox"
            :checked="allSelectableChecked"
            :disabled="selectableCount === 0 || isCleaning"
            @change="onSelectAllChange"
          />
          <span>{{ t('storage.select_all') }}</span>
        </label>
        <span class="storage-section-sub">{{ items.length }}</span>
      </div>

      <BioEmptyState
        v-if="!loading && items.length === 0"
        :title="t('storage.detail_empty')"
        :compact="true"
        icon="inbox"
      />

      <div v-else class="storage-item-list">
        <div
          v-for="(item, idx) in items"
          :key="item.rel_path"
          class="storage-item-row"
          :class="{ locked: item.locked }"
        >
          <div class="storage-item-left">
            <input
              :id="`storage-item-cb-${idx}`"
              type="checkbox"
              class="storage-item-checkbox"
              :data-rel-path="item.rel_path"
              :checked="selectedPaths.has(item.rel_path)"
              :disabled="item.locked || isCleaning"
              @change="emit('toggle-item', item)"
            />
            <label :for="`storage-item-cb-${idx}`" class="storage-item-info">
              <div class="storage-item-name">{{ item.name }}</div>
              <div class="storage-item-meta">
                <span>{{ item.rel_path }}</span>
                <span>{{ item.file_count }} files</span>
                <span>{{ formatTimestamp(item.mtime) }}</span>
                <span v-if="item.locked" class="storage-lock-pill" :title="item.lock_reason">
                  {{ item.lock_reason || t('storage.locked_badge') }}
                </span>
              </div>
            </label>
          </div>

          <div class="storage-item-right">
            <div class="storage-item-size">{{ formatBytes(item.size_bytes) }}</div>
            <button
              type="button"
              class="p-btn p-btn-outline storage-btn-sm"
              @click="emit('open-dir', item.rel_path)"
            >
              {{ t('storage.open_dir_btn') }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="selectedCount > 0" class="storage-sticky-bar">
      <div class="storage-sticky-summary">
        {{ t('storage.selected_summary', { count: selectedCount, size: formatBytes(selectedBytes) }) }}
      </div>
      <button
        type="button"
        data-testid="delete-selected-btn"
        class="p-btn storage-btn-danger storage-btn-sm"
        :disabled="isCleaning"
        @click="emit('delete-selected')"
      >
        {{ isCleaning ? t('storage.cleaning') : t('storage.delete_selected_btn', { count: selectedCount }) }}
      </button>
    </div>
  </section>
</template>

<style scoped src="./storagePanel.css"></style>
