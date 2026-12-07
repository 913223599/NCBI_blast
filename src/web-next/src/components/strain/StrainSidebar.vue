<template>
  <aside class="sidebar-with-search">
    <!-- 搜索栏 -->
    <div class="search-section">
      <div class="search-input-wrapper">
        <span class="search-icon">
          <AppIcon name="search" :size="15" />
        </span>
        <input
          v-model="searchKeyword"
          class="search-input"
          :placeholder="t('strain.sidebar.search_placeholder')"
          @input="handleSearch"
        />
        <button type="button" v-if="searchKeyword" class="clear-btn" @click="clearSearch"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>
    </div>

    <div class="sidebar-header">
      <div class="sidebar-header-row">
        <h3 class="sidebar-title">{{ t('strain.sidebar.title') }}</h3>
        <button
          type="button"
          class="btn-collapse-sidebar"
          data-testid="strain-sidebar-collapse-btn"
          :title="t('strain.sidebar.collapse')"
          @click="emit('update:collapsed', true)"
        >
          {{ t('strain.sidebar.collapse') }}
        </button>
      </div>
      <button type="button" class="btn-add-freezer" @click="emit('addFreezer')">
        <span class="icon">
          <AppIcon name="plus" :size="15" />
        </span>
        <span>{{ t('strain.sidebar.add_freezer') }}</span>
      </button>
    </div>

    <!-- 视图切换 -->
    <div class="view-toggle">
      <button
        type="button"
        class="toggle-btn"
        :class="{ active: viewMode === 'freezers' }"
        @click="viewMode = 'freezers'"
      >
        {{ t('strain.sidebar.tab_freezers') }}
      </button>
      <button
        type="button"
        class="toggle-btn"
        :class="{ active: viewMode === 'samples' }"
        @click="viewMode = 'samples'"
      >
        {{ t('strain.sidebar.tab_samples') }}
      </button>
    </div>

    <!-- 冰箱列表 -->
    <div v-show="viewMode === 'freezers'" class="freezer-list">
      <div v-if="strain.freezers.length === 0" class="empty-state">
        <div class="empty-icon">
          <AppIcon name="freezer" :size="38" />
        </div>
        <p>{{ t('strain.sidebar.empty_freezers') }}</p>
        <p class="empty-hint">{{ t('strain.sidebar.empty_freezers_hint') }}</p>
      </div>

      <div
        v-for="freezer in strain.freezers"
        :key="freezer.id"
        class="freezer-card"
        :class="{ active: strain.activeFreezerId === freezer.id }"
        role="button"
        tabindex="0"
        @click="selectFreezer(freezer.id)"
        @keydown.enter.prevent="selectFreezer(freezer.id)"
        @keydown.space.prevent="selectFreezer(freezer.id)"
      >
        <div class="freezer-icon">
          <AppIcon name="freezer" :size="22" />
        </div>
        <div class="freezer-info">
          <div class="freezer-name">{{ freezer.name }}</div>
          <div class="freezer-meta">
            <span class="meta-item">{{ freezer.model }}</span>
            <span class="meta-divider">·</span>
            <span class="meta-item">{{ freezer.location }}</span>
          </div>
          <div class="freezer-stats">
            {{ t('strain.sidebar.freezer_stats', { cabinets: getTotalCabinets(freezer), drawers: getTotalDrawers(freezer), boxes: getTotalBoxes(freezer) }) }}
          </div>
        </div>
        <button type="button" class="btn-delete" @click.stop="deleteFreezer(freezer.id)" :title="t('strain.sidebar.delete_freezer')"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>
    </div>

    <!-- 样本搜索结果（真分页按需渲染） -->
    <div v-show="viewMode === 'samples'" class="sample-results">
      <div ref="sampleListScrollRef" class="sample-list-scroll">
        <div v-if="totalSampleGroups === 0" class="empty-state">
          <div class="empty-icon">
            <AppIcon name="sample" :size="38" />
          </div>
          <p>{{ t('strain.sidebar.empty_samples') }}</p>
          <p class="empty-hint">{{ t('strain.sidebar.empty_samples_hint') }}</p>
        </div>

        <div
          v-for="group in groupedRecords"
          :key="group.main.id"
          class="sample-card"
          role="button"
          tabindex="0"
          @click="handleSampleClick(group.main)"
          @keydown.enter.prevent="handleSampleClick(group.main)"
          @keydown.space.prevent="handleSampleClick(group.main)"
        >
          <div class="sample-icon">
            <AppIcon :name="resolveSampleTypeIcon(group.main.sampleType)" :size="20" />
          </div>
          <div class="sample-info">
            <div class="sample-name text-with-badge">
              {{ group.main.name }}
              <span v-if="group.count > 1" class="aliquot-badge">{{ t('strain.sidebar.aliquot_badge', { count: group.count }) }}</span>
            </div>
            <div class="sample-meta">
              <span class="meta-badge accession">{{ group.main.sampleCode || group.main.accession || 'N/A' }}</span>
              <span class="type-badge" :class="getSampleTypeClass(group.main.sampleType)">
                {{ getSampleTypeLabel(group.main.sampleType) }}
              </span>
            </div>
            <div 
              class="sample-location tooltip-native" 
              v-if="group.count > 1"
              :title="t('strain.sidebar.multi_location_title', { positions: group.positions.join('\n') })"
            >
              {{ t('strain.sidebar.multi_location_label', { count: group.count }) }}
            </div>
            <div class="sample-location" v-else>
              {{ group.positions[0] }}
            </div>
          </div>
          <button
            v-if="group.main.freezerId && group.main.boxId"
            type="button"
            class="btn-locate-sample"
            title="在 3D 冰箱中定位"
            @click.stop="emit('locateSample', group.main)"
          >
            定位
          </button>
        </div>
      </div>

      <div v-if="totalSampleGroups > 0" class="sample-pagination">
        <span class="page-summary" data-testid="sidebar-sample-page-info">
          {{ t('strain.sidebar.page_summary', { current: currentSamplePage, total: totalSamplePages, count: totalSampleGroups }) }}
        </span>
        <div class="page-controls">
          <select
            v-model.number="samplePageSize"
            class="page-size-select"
            data-testid="sidebar-sample-page-size"
            aria-label="每页显示条数"
          >
            <option v-for="size in SAMPLE_PAGE_SIZE_OPTIONS" :key="size" :value="size">
              {{ t('strain.sidebar.page_size_label', { size }) }}
            </option>
          </select>
          <button
            type="button"
            class="page-btn"
            data-testid="sidebar-sample-prev-btn"
            :disabled="currentSamplePage <= 1"
            @click="goToSamplePage(currentSamplePage - 1)"
          >
            {{ t('strain.sidebar.page_prev') }}
          </button>
          <button
            type="button"
            class="page-btn"
            data-testid="sidebar-sample-next-btn"
            :disabled="currentSamplePage >= totalSamplePages"
            @click="goToSamplePage(currentSamplePage + 1)"
          >
            {{ t('strain.sidebar.page_next') }}
          </button>
        </div>
      </div>
    </div>

  </aside>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from '../../locales'
import { useStrainStore } from '../../stores/strain'
import { useAppStore } from '../../stores/app'
import { useConfirmDialog } from '../../composables/useConfirmDialog'
import type { StrainRecord } from '../../stores/strain'
import { extractLogicalBoxName } from '../../stores/strain/freezerNaming'
import { getTotalCabinets, getTotalDrawers, getTotalBoxes } from '../../stores/strain/freezerStats'
import { getSampleTypeLabel as resolveNormalizedTypeLabel, normalizeSampleType } from '../../stores/strain/sampleTypeUtils'
import AppIcon, { resolveSampleTypeIcon } from '../common/AppIcon.vue'

const SAMPLE_PAGE_SIZE_OPTIONS = [20, 50, 100] as const

const { t } = useI18n()
const strain = useStrainStore()
const appStore = useAppStore()
const confirmDialog = useConfirmDialog()

defineProps<{
  collapsed?: boolean
}>()

const emit = defineEmits<{
  (e: 'addFreezer'): void
  (e: 'sampleClick', record: StrainRecord): void
  (e: 'locateSample', record: StrainRecord): void
  (e: 'update:collapsed', value: boolean): void
}>()

const viewMode = ref<'freezers' | 'samples'>('freezers')
const searchKeyword = ref('')
const samplePage = ref(1)
const samplePageSize = ref<number>(20)
const sampleListScrollRef = ref<HTMLElement | null>(null)

interface RawSampleGroup {
  main: StrainRecord
  count: number
  records: StrainRecord[]
}

const allGroupedEntries = computed<RawSampleGroup[]>(() => {
  const map = new Map<string, RawSampleGroup>()
  for (const record of strain.filteredRecords) {
    const key = record.sampleCode || record.accession || record.id
    const existing = map.get(key)
    if (!existing) {
      map.set(key, { main: record, count: 1, records: [record] })
    } else {
      existing.count += 1
      existing.records.push(record)
    }
  }
  return Array.from(map.values())
})

const totalSampleGroups = computed(() => allGroupedEntries.value.length)
const totalSamplePages = computed(() =>
  Math.max(1, Math.ceil(totalSampleGroups.value / Math.max(1, samplePageSize.value))),
)
const currentSamplePage = computed(() =>
  Math.min(Math.max(1, samplePage.value), totalSamplePages.value),
)

// 仅对当前页切片计算物理路径并渲染卡片，避免海量样本拖慢 UI
const groupedRecords = computed(() => {
  const safeSize = Math.max(1, samplePageSize.value)
  const start = (currentSamplePage.value - 1) * safeSize
  const pageItems = allGroupedEntries.value.slice(start, start + safeSize)
  return pageItems.map((group) => {
    const posRecords = group.records.slice(0, 3)
    const positions = posRecords.map((r) => getLocationPath(r))
    if (group.records.length > 3) {
      positions.push(t('strain.sidebar.more_positions', { count: group.count }))
    }
    return {
      ...group,
      positions,
    }
  })
})

watch(samplePageSize, () => {
  samplePage.value = 1
  if (sampleListScrollRef.value) {
    sampleListScrollRef.value.scrollTop = 0
  }
})

watch(totalSamplePages, (nextTotal) => {
  if (samplePage.value > nextTotal) {
    samplePage.value = nextTotal
  }
})

function goToSamplePage(nextPage: number): void {
  const clamped = Math.min(Math.max(1, nextPage), totalSamplePages.value)
  samplePage.value = clamped
  if (sampleListScrollRef.value) {
    sampleListScrollRef.value.scrollTop = 0
  }
}

let searchTimer: number | null = null

function handleSearch() {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = window.setTimeout(() => {
    samplePage.value = 1
    strain.setSearchFilter('keyword', searchKeyword.value)
    if (searchKeyword.value) {
      viewMode.value = 'samples'
    }
  }, 300)
}

function clearSearch() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  searchKeyword.value = ''
  samplePage.value = 1
  strain.resetFilters()
}

onBeforeUnmount(() => {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
})

function selectFreezer(id: string) {
  strain.setActiveFreezer(id)
}

async function deleteFreezer(id: string) {
  const freezer = strain.freezers.find((f) => f.id === id)
  if (!freezer) return
  
  const ok = await confirmDialog.confirm({
    title: t('strain.sidebar.delete_freezer'),
    message: t('strain.sidebar.delete_freezer_confirm', { name: freezer.name }),
    confirmText: t('strain.sidebar.confirm_delete'),
    danger: true,
  })
  if (ok) {
    strain.removeFreezer(id)
    appStore.showNotification(t('strain.sidebar.deleted_toast'), 'success')
  }
}

function getSampleTypeLabel(sampleType?: string): string {
  if (!sampleType) return '-'
  return resolveNormalizedTypeLabel(sampleType)
}

function getSampleTypeClass(sampleType?: string): string {
  if (!sampleType) return 'other'
  const lower = normalizeSampleType(sampleType).toLowerCase()
  if (lower === 'bacteria' || lower === 'phage' || lower === 'virus' || lower === 'fungi' || lower === 'plasmid' || lower === 'sample') {
    return lower
  }
  return 'other'
}

function handleSampleClick(record: StrainRecord) {
  emit('sampleClick', record)
}


function getLocationPath(record: StrainRecord): string {
  const fId = String(record.freezerId || '').trim().toLowerCase()
  const rawBoxId = String(record.boxId || '').trim()
  const bId = rawBoxId.toLowerCase()
  const pos = String(record.position || '').trim()
  const map = strain.locationMap

  if (fId) {
    const compositeKey = bId ? `${fId}|${bId}` : ''
    const logicalName = extractLogicalBoxName(pos, rawBoxId, record.metadata).toLowerCase()
    const nameKey = logicalName ? `${fId}|name:${logicalName}` : ''
    const fullPath =
      (compositeKey && map[compositeKey]) ||
      (bId && map[bId]) ||
      (nameKey && map[nameKey]) ||
      (logicalName && map[logicalName]) ||
      ''
    if (fullPath) {
      return pos ? `${fullPath} → ${pos}` : fullPath
    }
  }

  return pos || '-'
}
</script>

<style scoped>
.sidebar-with-search {
  width: 320px;
  min-width: 320px;
  background: white;
  border-right: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* 搜索栏 */
.search-section {
  padding: 12px 16px;
  border-bottom: 1px solid #e2e8f0;
  background: #f8fafc;
}

.search-input-wrapper {
  position: relative;
}

.search-icon {
  position: absolute;
  left: 12px;
  top: 50%;
  transform: translateY(-50%);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #94a3b8;
  pointer-events: none;
}

.search-input {
  width: 100%;
  padding: 10px 36px 10px 36px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  font-size: 0.85rem;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
  background: white;
}

.search-input:focus {
  outline: none;
  border-color: #2563eb;
  
}

.clear-btn {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  background: none;
  border: none;
  color: #94a3b8;
  cursor: pointer;
  padding: 4px 6px;
  border-radius: 4px;
  font-size: 0.8rem;
}

.clear-btn:hover {
  background: #f1f5f9;
  color: #1e293b;
}

/* 头部 */
.sidebar-header {
  padding: 16px;
  border-bottom: 1px solid #e2e8f0;
}

.sidebar-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 12px;
}

.sidebar-title {
  font-size: 1.1rem;
  font-weight: 700;
  color: #1e293b;
  margin: 0;
}

.btn-collapse-sidebar {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #475569;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.btn-collapse-sidebar:hover {
  background: #f1f5f9;
  border-color: #94a3b8;
  color: #0f172a;
}

.btn-collapse-sidebar:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 2px;
}

.btn-add-freezer {
  width: 100%;
  padding: 10px 16px;
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  color: white;
  border: none;
  border-radius: 10px;
  font-size: 0.9rem;
  font-weight: 600;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
  
}

.btn-add-freezer:hover {
  transform: translateY(-1px);
  
}

.icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

/* 视图切换 */
.view-toggle {
  display: flex;
  gap: 8px;
  padding: 12px 16px;
  border-bottom: 1px solid #e2e8f0;
  background: #f8fafc;
}

.toggle-btn {
  flex: 1;
  padding: 8px 12px;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  font-size: 0.8rem;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
}

.toggle-btn:hover {
  border-color: #cbd5e1;
  color: #1e293b;
}

.toggle-btn.active {
  background: #2563eb;
  border-color: #2563eb;
  color: white;
}

/* 列表区域 */
.freezer-list {
  flex: 1;
  overflow-y: auto;
  padding: 12px;
}

.sample-results {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.sample-list-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
}

.sample-pagination {
  flex-shrink: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 8px 12px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
}

.page-summary {
  font-size: 0.72rem;
  font-weight: 600;
  color: #475569;
  white-space: nowrap;
}

.page-controls {
  display: flex;
  align-items: center;
  gap: 4px;
}

.page-size-select {
  padding: 3px 6px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 0.72rem;
  cursor: pointer;
}

.page-btn {
  padding: 3px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 0.72rem;
  font-weight: 600;
  cursor: pointer;
}

.page-btn:hover:not(:disabled) {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.page-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.empty-state {
  text-align: center;
  padding: 40px 20px;
  color: #94a3b8;
}

.empty-icon {
  display: flex;
  justify-content: center;
  align-items: center;
  margin-bottom: 12px;
  color: #64748b;
  opacity: 0.5;
}

.empty-state p {
  margin: 4px 0;
  font-size: 0.9rem;
}

.empty-state .empty-hint {
  font-size: 0.8rem;
  color: #cbd5e1;
}

/* 冰箱卡片 */
.freezer-card {
  background: #f8fafc;
  border: 2px solid #e2e8f0;
  border-radius: 12px;
  padding: 14px;
  margin-bottom: 10px;
  cursor: pointer;
  display: flex;
  align-items: flex-start;
  gap: 12px;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
  position: relative;
}

.freezer-card:hover {
  border-color: #cbd5e1;
  background: #f1f5f9;
  transform: translateY(-2px);
  
}

.freezer-card.active {
  border-color: #2563eb;
  background: #eff6ff;
  
}

.freezer-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #2563eb;
  margin-top: 2px;
  flex-shrink: 0;
}

.freezer-info {
  flex: 1;
  min-width: 0;
}

.freezer-name {
  font-size: 0.95rem;
  font-weight: 700;
  color: #1e293b;
  margin-bottom: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.freezer-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.75rem;
  color: #64748b;
  margin-bottom: 4px;
}

.meta-item {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.meta-divider {
  color: #cbd5e1;
}

.freezer-stats {
  font-size: 0.7rem;
  color: #94a3b8;
  font-weight: 600;
}

.btn-delete {
  background: none;
  border: none;
  font-size: 1rem;
  cursor: pointer;
  padding: 4px;
  opacity: 0.6;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
  flex-shrink: 0;
}

.btn-delete:hover {
  opacity: 1;
  transform: scale(1.1);
}

/* 样本卡片 */
.sample-card {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px;
  margin-bottom: 8px;
  cursor: pointer;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
}

.sample-card:hover {
  border-color: #2563eb;
  background: #eff6ff;
  transform: translateX(2px);
}

/* 仅对非首折长样本列表卡启用离屏延迟渲染 */
.sample-card:nth-child(n + 14) {
  content-visibility: auto;
  contain-intrinsic-size: auto none auto 94px;
}

.sample-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #059669;
  margin-top: 2px;
  flex-shrink: 0;
}

.sample-info {
  flex: 1;
  min-width: 0;
}

.text-with-badge {
  display: flex;
  align-items: center;
  gap: 8px;
}

.aliquot-badge {
  background: #fdf2f8;
  color: #db2777;
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.7rem;
  font-weight: 700;
  border: 1px solid #fbcfe8;
}

.sample-location.tooltip-native {
  cursor: help;
  color: #2563eb;
  text-decoration: underline dashed;
  text-underline-offset: 3px;
}

.tt-header {
  font-size: 0.7rem;
  color: #94a3b8;
  margin-bottom: 4px;
  border-bottom: 1px solid #334155;
  padding-bottom: 4px;
}

.tt-row {
  white-space: nowrap;
  font-size: 0.75rem;
  line-height: 1.5;
}

.sample-name {
  font-size: 0.9rem;
  font-weight: 700;
  color: #1e293b;
  margin-bottom: 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sample-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}

.meta-badge {
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.65rem;
  font-weight: 600;
  font-family: 'Courier New', monospace;
}

.meta-badge.accession {
  background: #f1f5f9;
  color: #475569;
}

.type-badge {
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.65rem;
  font-weight: 700;
}

.type-badge.bacteria {
  background: #dcfce7;
  color: #166534;
}

.type-badge.phage {
  background: #ede9fe;
  color: #5b21b6;
}

.type-badge.virus {
  background: #fee2e2;
  color: #991b1b;
}

.type-badge.fungi {
  background: #fef3c7;
  color: #92400e;
}

.type-badge.plasmid {
  background: #e0f2fe;
  color: #075985;
}

.type-badge.sample,
.type-badge.other {
  background: #f1f5f9;
  color: #475569;
}

.sample-location {
  font-size: 0.7rem;
  color: #64748b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.btn-locate-sample {
  flex-shrink: 0;
  align-self: center;
  padding: 4px 8px;
  border: 1px solid #bfdbfe;
  border-radius: 6px;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 0.72rem;
  font-weight: 600;
  line-height: 1.2;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.btn-locate-sample:hover {
  background: #dbeafe;
  border-color: #93c5fd;
}

.btn-locate-sample:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 2px;
}

</style>