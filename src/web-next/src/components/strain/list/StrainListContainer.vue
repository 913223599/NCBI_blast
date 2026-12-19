<template>
  <div class="list-view-container">
    <!-- 工具栏 -->
    <StrainListToolbar
      :busy="deleting"
      :selected-count="strainStore.selectedCount"
      :total-count="ledgerTotalCount"
      :filtered-count="scopedFilteredRecords.length"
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
      @exportFormat="handleExportFormat"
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
          :ledger-mode="props.ledgerMode"
          :sort-key="strainStore.searchFilters.sortKey"
          :sort-order="strainStore.searchFilters.sortOrder"
          :is-all-selected="isAllSelected"
          :is-indeterminate="isIndeterminate"
          :lysis-summary="strainStore.lysisLinkSummary"
          @rowClick="handleRowClick"
          @toggleSelect="handleToggleSelect"
          @toggleSelectAll="handleToggleSelectAll"
          @shiftSelect="handleShiftSelect"
          @viewDetail="handleViewDetail"
          @printRow="handlePrintRow"
          @deleteRow="handleDeleteRow"
          @locateSample="handleLocateSample"
          @openLysisLink="handleOpenLysisLink"
          @sort="key => strainStore.toggleSort(key)"
        />
        
        <!-- 性能截断提示 -->
        <div v-if="scopedFilteredRecords.length > RENDER_LIMIT" class="render-limit-notice">
          仅显示前 {{ RENDER_LIMIT }} 条结果 (共 {{ scopedFilteredRecords.length }} 条)
        </div>
      </div>

      <!-- 右侧高级搜索侧边栏 -->
      <Transition name="slide-right">
        <div v-if="showAdvancedSearch" class="sidebar-overlay">
          <StrainListAdvancedSearch 
            :stats="filterStats"
            :initial-columns="columnVisibility"
            :ledger-mode="props.ledgerMode"
            @close="showAdvancedSearch = false" 
            @updateColumns="val => Object.assign(columnVisibility, val)"
          />
        </div>
      </Transition>
    </div>

    <OperationOverlay
      :visible="deleting"
      title="正在删除记录"
      :detail="deleteProgressText"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, reactive, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useStrainStore, type StrainRecord } from '../../../stores/strain'
import { parseTubeSlotLabels } from '../../../stores/strain/freezerNaming'
import {
  getSampleTypeLabel,
  isBacteriaType,
  isPhageType,
  normalizeSampleType,
  pickDefaultLabelTemplateId,
} from '../../../stores/strain/sampleTypeUtils'
import { useAppStore } from '../../../stores/app'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
import { strainRecordsToLabelRecords } from '../../../views/Strain/modules/labelPrint/engine/recordMapper'
import type { StrainDeleteResult } from '../../../bridge/domains/settingsAndStrain'
import OperationOverlay from '../../common/OperationOverlay.vue'
import StrainListAdvancedSearch from './StrainListAdvancedSearch.vue'
import StrainListToolbar from './StrainListToolbar.vue'
import StrainListTable from './StrainListTable.vue'
import { createColumnVisibilityForMode, type LedgerMode } from './ledgerColumns'

const props = withDefaults(
  defineProps<{
    ledgerMode?: LedgerMode
  }>(),
  {
    ledgerMode: 'all',
  },
)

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
// 删除/远端同步清理为长耗时操作，需要遮罩动画与过程反馈
const deleting = ref(false)
const deleteProgressText = ref('正在删除本地记录并同步清理在线共享表格，等待远端返回…')

const columnVisibility = reactive<Record<string, boolean>>({
  ...createColumnVisibilityForMode(props.ledgerMode),
})

watch(
  () => props.ledgerMode,
  (nextMode, prevMode) => {
    if (nextMode === prevMode) return
    Object.assign(columnVisibility, createColumnVisibilityForMode(nextMode))
    strainStore.clearSelection()
    if (nextMode !== 'all' && strainStore.searchFilters.sampleType) {
      strainStore.setSearchFilter('sampleType', '')
    }
  },
)

// 列表裂解关联计数：记录集变化（入库/删除/远端同步）后重新汇总
watch(
  () => strainStore.records.length,
  () => {
    void strainStore.loadLysisLinkSummary()
  },
  { immediate: true },
)

function matchesLedgerMode(record: StrainRecord): boolean {
  if (props.ledgerMode === 'bacteria') return isBacteriaType(record.sampleType)
  if (props.ledgerMode === 'phage') return isPhageType(record.sampleType)
  return true
}

const ledgerTotalCount = computed(() => {
  if (props.ledgerMode === 'all') return strainStore.totalRecords
  return strainStore.records.filter(matchesLedgerMode).length
})

const scopedFilteredRecords = computed(() => {
  if (props.ledgerMode === 'all') return strainStore.filteredRecords
  return strainStore.filteredRecords.filter(matchesLedgerMode)
})

const activeFilterCount = computed(() => {
  const f = strainStore.searchFilters
  let count = 0
  if (f.keyword) count++
  if (f.species) count++
  if (props.ledgerMode === 'all' && f.sampleType) count++
  if (f.sequenceType) count++
  if (f.country) count++
  if (f.dateFrom || f.dateTo) count++
  if (f.integrityOnly) count++
  if (f.minLength !== null && f.minLength !== undefined && String(f.minLength) !== '') count++
  if (f.maxLength !== null && f.maxLength !== undefined && String(f.maxLength) !== '') count++
  return count
})

const displayedRecords = computed(() => {
  return scopedFilteredRecords.value.slice(0, RENDER_LIMIT)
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
  const records = scopedFilteredRecords.value
  const total = records.length
  if (total === 0) return null
  
  const typeMap: Record<string, number> = {}
  records.forEach(r => {
    const type = normalizeSampleType(r.sampleType)
    typeMap[type] = (typeMap[type] || 0) + 1
  })
  
  return {
    total,
    types: Object.entries(typeMap).map(([rawType, count]) => ({
      name: getSampleTypeLabel(rawType),
      type: rawType,
      count,
      percent: Math.round((count / total) * 100)
    })).sort((a, b) => b.count - a.count)
  }
})

const isAllSelected = computed(() => {
  if (scopedFilteredRecords.value.length === 0) return false
  return scopedFilteredRecords.value.every((r) => strainStore.selectedRecords.has(r.id))
})

const isIndeterminate = computed(() => {
  if (scopedFilteredRecords.value.length === 0 || isAllSelected.value) return false
  return scopedFilteredRecords.value.some((r) => strainStore.selectedRecords.has(r.id))
})

function handleToggleSelectAll(checked: boolean) {
  if (checked) {
    const ids = scopedFilteredRecords.value.map((r) => r.id)
    strainStore.selectByIds(ids, 'replace')
  } else {
    strainStore.clearSelection()
  }
}

function handleInvertSelect() {
  const ids = scopedFilteredRecords.value.map((r) => r.id)
  strainStore.invertSelection(ids)
}

function handleSelectUnbound() {
  const ids = scopedFilteredRecords.value
    .filter((r) => !(r.freezerId && r.boxId))
    .map((r) => r.id)
  const count = strainStore.selectByIds(ids, 'replace')
  appStore.showNotification(`已选中未入冰箱记录 ${count} 条`, 'info')
}

function handleSelectBound() {
  const ids = scopedFilteredRecords.value
    .filter((r) => Boolean(r.freezerId && r.boxId))
    .map((r) => r.id)
  const count = strainStore.selectByIds(ids, 'replace')
  appStore.showNotification(`已选中已入冰箱记录 ${count} 条`, 'info')
}

function handleSelectSameBox() {
  const added = strainStore.selectSameBoxRecords(scopedFilteredRecords.value)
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

function handleOpenLysisLink(record: StrainRecord) {
  strainStore.openLysisLinkDialog({
    recordId: record.id,
    recordName: record.sampleCode || record.name,
    recordType: record.sampleType,
  })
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
  if (deleting.value) return
  const ok = await confirmDialog.confirm({
    title: '删除记录',
    message: '删除本地台账时，将同步清空在线共享表格对应菌株行内容（保留预铺保存位置孔位），确认继续？',
    confirmText: '确认删除',
    danger: true,
  })
  if (!ok) return
  deleting.value = true
  deleteProgressText.value = '正在删除记录并同步清理在线共享表格，等待远端返回…'
  try {
    const res = await strainStore.removeRecord(id)
    notifyDeleteResult(res, 1)
  } finally {
    deleting.value = false
  }
}

async function handleDeleteSelected() {
  const count = strainStore.selectedCount
  if (count === 0 || deleting.value) return
  const ok = await confirmDialog.confirm({
    title: '批量删除记录',
    message: `已选中 ${count} 条记录。删除本地台账时，将同步清空在线共享表格对应菌株行内容（保留预铺保存位置孔位），确认继续？`,
    confirmText: '批量删除',
    danger: true,
  })
  if (!ok) return
  const ids = Array.from(strainStore.selectedRecords)
  deleting.value = true
  deleteProgressText.value = `正在删除 ${ids.length} 条记录并同步清理在线共享表格（${ids.length} 株），等待远端返回…`
  try {
    const res = await strainStore.removeRecordsBatch(ids)
    notifyDeleteResult(res, ids.length)
  } finally {
    deleting.value = false
  }
}

function handleExportFormat(format: 'csv' | 'fasta' | 'json') {
  const count = strainStore.selectedCount
  if (count === 0) return

  const content = strainStore.exportSelected(format)
  if (!content) {
    appStore.showNotification(
      format === 'fasta' ? '所选记录不包含可导出的序列' : '当前无可导出内容',
      'warning',
    )
    return
  }
  const mimeMap: Record<'csv' | 'fasta' | 'json', string> = {
    csv: 'text/csv;charset=utf-8;',
    fasta: 'text/plain;charset=utf-8;',
    json: 'application/json;charset=utf-8;',
  }
  const blob = new Blob([content], { type: mimeMap[format] })
  const link = document.createElement('a')
  const url = URL.createObjectURL(blob)
  const prefix = props.ledgerMode === 'phage' ? 'Phage_Export' : 'Strain_Export'
  link.setAttribute('href', url)
  link.setAttribute('download', `${prefix}_${Date.now()}.${format}`)
  link.style.visibility = 'hidden'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
  appStore.showNotification(`已导出 ${count} 条记录 (${format.toUpperCase()})`, 'success')
}

function handlePrintSelected() {
  const selected = strainStore.records.filter((r) => strainStore.selectedRecords.has(r.id))
  if (selected.length === 0) return
  const labelRecords = strainRecordsToLabelRecords(selected, true)
  const suggestedTemplateId =
    props.ledgerMode === 'phage'
      ? 'phage_cryovial_2ml_dm'
      : pickDefaultLabelTemplateId(labelRecords)
  strainStore.openLabelPrintModal({
    title: `台账选中样本 (${selected.length} 条)`,
    rawStrainRecords: selected,
    records: labelRecords,
    suggestedTemplateId,
    expandTubes: true,
  })
}

function handlePrintRow(record: StrainRecord) {
  const labelRecords = strainRecordsToLabelRecords([record], true)
  strainStore.openLabelPrintModal({
    title: `${record.sampleCode || record.name || '样本'} 标签打印`,
    rawStrainRecords: [record],
    records: labelRecords,
    suggestedTemplateId: pickDefaultLabelTemplateId(labelRecords),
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
