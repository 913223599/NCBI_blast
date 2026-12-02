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
      <h3 class="sidebar-title">{{ t('strain.sidebar.title') }}</h3>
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

    <!-- 样本搜索结果 -->
    <div v-show="viewMode === 'samples'" class="sample-results">
      <div v-if="strain.filteredRecords.length === 0" class="empty-state">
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

  </aside>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { useI18n } from '../../locales'
import { useStrainStore } from '../../stores/strain'
import { useAppStore } from '../../stores/app'
import { useConfirmDialog } from '../../composables/useConfirmDialog'
import type { StrainRecord } from '../../stores/strain'
import { extractLogicalBoxName } from '../../stores/strain/freezerNaming'
import { getTotalCabinets, getTotalDrawers, getTotalBoxes } from '../../stores/strain/freezerStats'
import AppIcon, { resolveSampleTypeIcon } from '../common/AppIcon.vue'

const { t } = useI18n()
const strain = useStrainStore()
const appStore = useAppStore()
const confirmDialog = useConfirmDialog()

const emit = defineEmits(['addFreezer', 'sampleClick', 'locateSample'])

const viewMode = ref<'freezers' | 'samples'>('freezers')
const searchKeyword = ref('')

const groupedRecords = computed(() => {
  const map = new Map<string, { main: StrainRecord, count: number, records: StrainRecord[], positions: string[] }>()
  for (const record of strain.filteredRecords) {
     const key = record.sampleCode || record.accession || record.id
     if (!map.has(key)) {
       map.set(key, { main: record, count: 1, records: [record], positions: [] })
     } else {
       const group = map.get(key)!
       group.count++
       group.records.push(record)
     }
  }
  
  // 仅显示前 300 条侧边栏记录，防止大量 DOM 节点导致卡顿
  // 仅对展示列表前 300 项计算层级路径（getLocationPath）
  const results = Array.from(map.values()).slice(0, 300)
  for (const group of results) {
     // 最多只计算前 3 个位置，避免样本太多时展开的提示框占满屏幕并消耗性能
     const posRecords = group.records.slice(0, 3)
     group.positions = posRecords.map(r => getLocationPath(r))
     if (group.records.length > 3) group.positions.push(t('strain.sidebar.more_positions', { count: group.count }))
  }
  return results
})

let searchTimer: number | null = null

function handleSearch() {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = window.setTimeout(() => {
    strain.setSearchFilter('keyword', searchKeyword.value)
    if (searchKeyword.value) {
      viewMode.value = 'samples'
    }
  }, 300)
}

function clearSearch() {
  searchKeyword.value = ''
  strain.resetFilters()
}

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

const SAMPLE_TYPE_LABELS: Record<string, string> = {
  Bacteria: '细菌',
  Phage: '噬菌体',
  Virus: '病毒',
  Fungi: '真菌',
  Archaea: '古菌',
  Plasmid: '质粒',
  GenomicDNA: '基因组DNA',
  RNA: 'RNA',
  Oligo: '寡核苷酸',
  Library: '文库',
  Protein: '蛋白',
  Enzyme: '酶',
  Antibody: '抗体',
  Peptide: '多肽',
  Antigen: '抗原',
  CompetentCell: '感受态',
  CellLine: '细胞系',
  Sample: '样本',
  Other: '其他',
}

function getSampleTypeLabel(sampleType?: string): string {
  if (!sampleType) return '-'
  return SAMPLE_TYPE_LABELS[sampleType] || sampleType
}

function getSampleTypeClass(sampleType?: string): string {
  if (!sampleType) return 'other'
  const lower = sampleType.toLowerCase()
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

.sidebar-title {
  font-size: 1.1rem;
  font-weight: 700;
  color: #1e293b;
  margin: 0 0 12px 0;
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
.freezer-list,
.sample-results {
  flex: 1;
  overflow-y: auto;
  padding: 12px;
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