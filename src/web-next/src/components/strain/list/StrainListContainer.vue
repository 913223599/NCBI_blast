<template>
  <div class="list-view-container">
    <!-- 工具栏 -->
    <StrainListToolbar
      :selected-count="strainStore.selectedCount"
      :total-count="strainStore.totalRecords"
      :filtered-count="strainStore.filteredCount"
      :is-all-selected="isAllSelected"
      :show-advanced-search="showAdvancedSearch"
      :active-filter-count="activeFilterCount"
      @toggleSelectAll="handleToggleSelectAll"
      @invertSelect="handleInvertSelect"
      @selectUnbound="handleSelectUnbound"
      @selectBound="handleSelectBound"
      @selectSameBox="handleSelectSameBox"
      @clearSelection="handleClearSelection"
      @deleteSelected="handleDeleteSelected"
      @exportSelected="handleExportSelected"
      @printSelected="handlePrintSelected"
      @toggleSearch="showAdvancedSearch = !showAdvancedSearch"
    />

    <div class="main-content-layout">
      <!-- 数据表格区域 -->
      <div class="table-area">
        <StrainListTable
          :records="groupedRecords"
          :selected-ids="strainStore.selectedRecords"
          :active-id="strainStore.activeRecord?.id"
          :visibility="columnVisibility"
          :sort-key="strainStore.searchFilters.sortKey"
          :sort-order="strainStore.searchFilters.sortOrder"
          :is-all-selected="isAllSelected"
          :is-indeterminate="isIndeterminate"
          @rowClick="handleRowClick"
          @toggleSelect="handleToggleSelect"
          @toggleSelectAll="handleToggleSelectAll"
          @shiftSelect="handleShiftSelect"
          @viewDetail="handleViewDetail"
          @deleteRow="handleDeleteRow"
          @locateSample="handleLocateSample"
          @sort="key => strainStore.toggleSort(key)"
        />
        
        <!-- 性能截断提示 -->
        <div v-if="strainStore.filteredCount > RENDER_LIMIT" class="render-limit-notice">
          仅显示前 {{ RENDER_LIMIT }} 条结果 (共 {{ strainStore.filteredCount }} 条)
        </div>
      </div>

      <!-- 右侧高级搜索侧边栏 -->
      <Transition name="slide-right">
        <div v-if="showAdvancedSearch" class="sidebar-overlay">
          <StrainListAdvancedSearch 
            :stats="filterStats"
            :initial-columns="columnVisibility"
            @close="showAdvancedSearch = false" 
            @updateColumns="val => Object.assign(columnVisibility, val)"
          />
        </div>
      </Transition>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, reactive } from 'vue'
import { useRouter } from 'vue-router'
import { useStrainStore, type StrainRecord } from '../../../stores/strain'
import { parseTubeSlotLabels } from '../../../stores/strain/freezerNaming'
import { useAppStore } from '../../../stores/app'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
import { strainRecordsToLabelRecords } from '../../../views/Strain/modules/labelPrint/engine/recordMapper'
import type { StrainDeleteResult } from '../../../bridge/domains/settingsAndStrain'
import StrainListAdvancedSearch from './StrainListAdvancedSearch.vue'
import StrainListToolbar from './StrainListToolbar.vue'
import StrainListTable from './StrainListTable.vue'

const RENDER_LIMIT = 2000
const strainStore = useStrainStore()
const appStore = useAppStore()
const confirmDialog = useConfirmDialog()
let router: ReturnType<typeof useRouter> | undefined
try {
  router = useRouter()
} catch {
  router = undefined
}

const showAdvancedSearch = ref(false)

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

const columnVisibility = reactive({
  sampleCode: true,
  species: true,
  strain: true,
  sampleType: true,
  country: true,
  source: true,
  host: true,
  collectionDate: true,
  location: true,
  accession: false,
  name: false,
  sequenceType: false,
  addedAt: false,
})

const activeFilterCount = computed(() => {
  const f = strainStore.searchFilters
  let count = 0
  if (f.keyword) count++
  if (f.species) count++
  if (f.sampleType) count++
  if (f.sequenceType) count++
  if (f.country) count++
  if (f.dateFrom || f.dateTo) count++
  return count
})

const displayedRecords = computed(() => {
  return strainStore.filteredRecords.slice(0, RENDER_LIMIT)
})

// 按菌株编号优先、登录号兜底分组，将同编号的备份菌株折叠显示
const groupedRecords = computed(() => {
  const groupMap = new Map<string, StrainRecord[]>()
  for (const record of displayedRecords.value) {
    const key = record.sampleCode || record.accession || `no-code-${record.id}`
    const bucket = groupMap.get(key)
    if (bucket) {
      bucket.push(record)
    } else {
      groupMap.set(key, [record])
    }
  }

  // 转换为数组格式，每个组只保留第一条记录作为代表
  const result: Array<{ representative: StrainRecord; duplicates: StrainRecord[] }> = []
  for (const records of groupMap.values()) {
    if (records.length > 0) {
      result.push({
        representative: records[0]!,
        duplicates: records.slice(1)
      })
    }
  }
  return result
})

const filterStats = computed(() => {
  const records = strainStore.filteredRecords
  const total = records.length
  if (total === 0) return null
  
  const typeMap: Record<string, number> = {}
  records.forEach(r => {
    const type = r.sampleType || 'Other'
    typeMap[type] = (typeMap[type] || 0) + 1
  })
  
  return {
    total,
    types: Object.entries(typeMap).map(([rawType, count]) => ({
      name: SAMPLE_TYPE_LABELS[rawType] || rawType,
      type: rawType,
      count,
      percent: Math.round((count / total) * 100)
    })).sort((a, b) => b.count - a.count)
  }
})

const isAllSelected = computed(() => {
  if (strainStore.filteredCount === 0) return false
  return strainStore.filteredRecords.every((r) => strainStore.selectedRecords.has(r.id))
})

const isIndeterminate = computed(() => {
  if (strainStore.filteredCount === 0 || isAllSelected.value) return false
  return strainStore.filteredRecords.some((r) => strainStore.selectedRecords.has(r.id))
})

function handleToggleSelectAll(checked: boolean) {
  if (checked) strainStore.selectAll()
  else strainStore.clearSelection()
}

function handleInvertSelect() {
  const ids = strainStore.filteredRecords.map((r) => r.id)
  strainStore.invertSelection(ids)
}

function handleSelectUnbound() {
  const ids = strainStore.filteredRecords
    .filter((r) => !(r.freezerId && r.boxId))
    .map((r) => r.id)
  const count = strainStore.selectByIds(ids, 'replace')
  appStore.showNotification(`已选中未入冰箱记录 ${count} 条`, 'info')
}

function handleSelectBound() {
  const ids = strainStore.filteredRecords
    .filter((r) => Boolean(r.freezerId && r.boxId))
    .map((r) => r.id)
  const count = strainStore.selectByIds(ids, 'replace')
  appStore.showNotification(`已选中已入冰箱记录 ${count} 条`, 'info')
}

function handleSelectSameBox() {
  const added = strainStore.selectSameBoxRecords(strainStore.filteredRecords)
  appStore.showNotification(
    added > 0 ? `已追加勾选同冻存盒样本 ${added} 条` : '当前选中盒内已全部勾选或无物理盒号归属',
    'info',
  )
}

function handleClearSelection() {
  strainStore.clearSelection()
}

function handleToggleSelect(id: string) {
  strainStore.toggleSelect(id)
}

function handleShiftSelect(fromId: string, toId: string, allIds: string[]) {
  strainStore.shiftSelectRange(fromId, toId, allIds)
}

function handleRowClick(record: StrainRecord) {
  strainStore.setActiveRecord(record)
}

function handleViewDetail(record: StrainRecord) {
  strainStore.setActiveRecord(record)
}

function handleLocateSample(record: StrainRecord): void {
  if (!record.freezerId || !record.boxId) return
  strainStore.requestLocateIn3D({
    mode: 'single',
    target: {
      freezerId: record.freezerId,
      shelfId: record.shelfId,
      cabinetId: record.cabinetId,
      drawerId: record.drawerId,
      boxId: record.boxId,
      position: record.position,
      positions: parseTubeSlotLabels(record.position, record.metadata),
      sampleCode: record.sampleCode,
      species: record.species,
    },
  })
  if (router && typeof router.push === 'function') {
    void router.push('/strain/storage')
  }
}

function formatRemoteFailureDetail(res: StrainDeleteResult): string {
  if (res.failedRemote && res.failedRemote.length > 0) {
    return res.failedRemote
      .map((item) => {
        const code = item.sample_code || ''
        const sheet = item.sheet_name ? `(${item.sheet_name})` : ''
        const reason = item.reason || '远端清理失败'
        return `${code}${sheet}: ${reason}`.trim()
      })
      .join('；')
  }
  return res.message || '部分远端共享表格未能同步清理'
}

function notifyDeleteResult(res: StrainDeleteResult, fallbackCount: number) {
  if (!res.success) {
    appStore.showNotification(res.message || '删除或同步清理远端失败', 'error')
    return
  }
  const deletedCount = res.deletedCount ?? res.deletedIds?.length ?? fallbackCount
  if (res.partial === true) {
    const detail = formatRemoteFailureDetail(res)
    appStore.showNotification(
      `部分删除成功（已删除 ${deletedCount} 条），但远端同步清理存在失败：${detail}`,
      'warning',
    )
    return
  }
  const remoteCount = res.remoteClearedCodes?.length ?? 0
  appStore.showNotification(
    remoteCount > 0
      ? `已删除 ${deletedCount} 条记录（同步清理远端 ${remoteCount} 株）`
      : `已删除 ${deletedCount} 条记录`,
    'success',
  )
}

async function handleDeleteRow(id: string) {
  const ok = await confirmDialog.confirm({
    title: '删除记录',
    message: '删除本地台账时，将同步清空在线共享表格对应菌株行内容（保留预铺保存位置孔位），确认继续？',
    confirmText: '确认删除',
    danger: true,
  })
  if (!ok) return
  const res = await strainStore.removeRecord(id)
  notifyDeleteResult(res, 1)
}

async function handleDeleteSelected() {
  const count = strainStore.selectedCount
  if (count === 0) return
  const ok = await confirmDialog.confirm({
    title: '批量删除记录',
    message: `已选中 ${count} 条记录。删除本地台账时，将同步清空在线共享表格对应菌株行内容（保留预铺保存位置孔位），确认继续？`,
    confirmText: '批量删除',
    danger: true,
  })
  if (!ok) return
  const ids = Array.from(strainStore.selectedRecords)
  const res = await strainStore.removeRecordsBatch(ids)
  notifyDeleteResult(res, ids.length)
}

function handleExportSelected() {
  const count = strainStore.selectedCount
  if (count === 0) return
  
  const content = strainStore.exportSelected('csv')
  const blob = new Blob([content], { type: 'text/csv;charset=utf-8;' })
  const link = document.createElement('a')
  const url = URL.createObjectURL(blob)
  
  link.setAttribute('href', url)
  link.setAttribute('download', `Strain_Export_${new Date().getTime()}.csv`)
  link.style.visibility = 'hidden'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  
  appStore.showNotification(`已成功导出 ${count} 条记录`, 'success')
}

function handlePrintSelected() {
  const selected = strainStore.records.filter((r) => strainStore.selectedRecords.has(r.id))
  if (selected.length === 0) return
  const labelRecords = strainRecordsToLabelRecords(selected, true)
  strainStore.openLabelPrintModal({
    title: `台账选中样本 (${selected.length} 株)`,
    rawStrainRecords: selected,
    records: labelRecords,
    suggestedTemplateId: 'cryovial_2ml_dm',
    expandTubes: true,
  })
}
</script>

<style scoped>
.list-view-container {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: white;
  border-radius: 12px;
  overflow: hidden;
  box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
  contain: content;
}

.main-content-layout {
  flex: 1;
  display: flex;
  flex-direction: row;
  min-height: 0;
  position: relative; /* 为绝对定位的抽屉提供基准 */
  background: white;
}

.table-area {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  z-index: 10;
}

/* 抽屉式侧边栏动画 */
.slide-right-enter-active,
.slide-right-leave-active {
  transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
}

.slide-right-enter-from,
.slide-right-leave-to {
  transform: translateX(100%);
}

.sidebar-overlay {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  z-index: 50;
  width: 320px;
  background: white;
  box-shadow: -5px 0 20px rgba(0,0,0,0.1);
}

.render-limit-notice {
  padding: 8px;
  background: #fffbeb;
  color: #b45309;
  font-size: 0.75rem;
  text-align: center;
  border-top: 1px solid #fef3c7;
}
</style>
