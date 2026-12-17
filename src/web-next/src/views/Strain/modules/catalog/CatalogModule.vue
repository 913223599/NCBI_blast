<script setup lang="ts">
/**
 * CatalogModule - 菌株与噬菌体分离式台账及入库工作区
 * 支持按「菌株台账 / 噬菌体台账 / 全部样本」分栏检索管理，并直连五大入库与标签打印链路。
 */
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import BatchImportDialog from '../../../../components/strain/BatchImportDialog.vue'
import BatchLinkTasksModal from '../../../../components/strain/BatchLinkTasksModal.vue'
import SampleEntryDialog from '../../../../components/strain/SampleEntryDialog.vue'
import StrainImportPanel from '../../../../components/strain/StrainImportPanel.vue'
import StrainListContainer from '../../../../components/strain/list/StrainListContainer.vue'
import type { LedgerMode } from '../../../../components/strain/list/ledgerColumns'
import { useI18n } from '../../../../locales'
import { useAppStore } from '../../../../stores/app'
import { useStrainStore } from '../../../../stores/strain'
import { isBacteriaType, isPhageType } from '../../../../stores/strain/sampleTypeUtils'

const props = withDefaults(
  defineProps<{
    initialMode?: LedgerMode
  }>(),
  {
    initialMode: 'bacteria',
  },
)

const { t } = useI18n()
const strain = useStrainStore()
const appStore = useAppStore()
let route: ReturnType<typeof useRoute> | undefined
try {
  route = useRoute()
} catch {
  route = undefined
}

const showQuickEntry = ref(false)
const showBatchImport = ref(false)
const showBatchLinkTasks = ref(false)
const showImportDrawer = ref(Boolean(strain.importText.trim()))
const ledgerMode = ref<LedgerMode>(props.initialMode)

watch(
  () => props.initialMode,
  (nextMode) => {
    ledgerMode.value = nextMode
  },
)

watch(
  () => [route?.path, route?.query?.tab],
  ([path, tab]) => {
    const tabStr = Array.isArray(tab) ? tab[0] : tab
    if (tabStr === 'all') {
      ledgerMode.value = 'all'
      return
    }
    if (typeof path === 'string' && path.includes('phage-catalog')) {
      ledgerMode.value = 'phage'
    } else if (typeof path === 'string' && path.includes('/catalog')) {
      ledgerMode.value = 'bacteria'
    }
  },
  { immediate: true },
)

const isPhageView = computed(() => ledgerMode.value === 'phage')
const activeDefaultSampleType = computed<'Bacteria' | 'Phage'>(() =>
  isPhageView.value ? 'Phage' : 'Bacteria',
)

const ledgerCounts = computed(() => {
  let bacteria = 0
  let phage = 0
  for (const r of strain.records) {
    if (isPhageType(r.sampleType)) phage += 1
    else if (isBacteriaType(r.sampleType)) bacteria += 1
  }
  return {
    bacteria,
    phage,
    all: strain.records.length,
  }
})

function switchLedgerMode(mode: LedgerMode): void {
  // 仅切换工作台内部的台账视图：分类页处于工作台内嵌卡片与独立台账页中，
  // 此处不得发起路由跳转，否则会把「全部/其他样本」等分类点击变成离开当前工作台。
  ledgerMode.value = mode
}

watch(
  () => strain.importText,
  (val) => {
    if (val.trim()) {
      showImportDrawer.value = true
    }
  }
)

function handleQuickEntrySaved(): void {
  showQuickEntry.value = false
  strain.refreshFreezerOccupancy(false)
}

function handleBatchImported(): void {
  strain.refreshFreezerOccupancy(false)
}

function openQuickImportMode(mode: 'text' | 'ncbi'): void {
  strain.switchInputMode(mode)
  showImportDrawer.value = true
}

function handleExportFormat(format: 'csv' | 'fasta' | 'json'): void {
  if (strain.selectedCount === 0) return
  const content = strain.exportSelected(format)
  if (!content) {
    appStore.showNotification(
      format === 'fasta' ? '所选记录不包含可导出的序列' : '当前无可导出内容',
      'warning'
    )
    return
  }

  const mimeMap: Record<'csv' | 'fasta' | 'json', string> = {
    csv: 'text/csv;charset=utf-8;',
    fasta: 'text/plain;charset=utf-8;',
    json: 'application/json;charset=utf-8;',
  }
  const blob = new Blob([content], { type: mimeMap[format] })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.setAttribute('href', url)
  const prefix = isPhageView.value ? 'Phage_Export' : 'Strain_Export'
  link.setAttribute('download', `${prefix}_${Date.now()}.${format}`)
  link.style.visibility = 'hidden'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
  appStore.showNotification(`已导出 ${strain.selectedCount} 条记录 (${format.toUpperCase()})`, 'success')
}
</script>

<template>
  <div class="catalog-module">
    <div class="catalog-toolbar">
      <div class="toolbar-actions-left">
        <div class="ledger-mode-tabs" data-testid="catalog-ledger-tabs" role="tablist" aria-label="台账分类切换">
          <button
            type="button"
            class="ledger-tab-btn"
            :class="{ active: ledgerMode === 'bacteria' }"
            data-testid="ledger-tab-bacteria"
            @click="switchLedgerMode('bacteria')"
          >
            {{ t('strain.catalog.tab_bacteria') }} ({{ ledgerCounts.bacteria }})
          </button>
          <button
            type="button"
            class="ledger-tab-btn phage-tab"
            :class="{ active: ledgerMode === 'phage' }"
            data-testid="ledger-tab-phage"
            @click="switchLedgerMode('phage')"
          >
            {{ t('strain.catalog.tab_phage') }} ({{ ledgerCounts.phage }})
          </button>
          <button
            type="button"
            class="ledger-tab-btn"
            :class="{ active: ledgerMode === 'all' }"
            data-testid="ledger-tab-all"
            @click="switchLedgerMode('all')"
          >
            {{ t('strain.catalog.tab_all') }} ({{ ledgerCounts.all }})
          </button>
        </div>

        <button
          type="button"
          class="wb-btn-primary toolbar-compact-btn"
          data-testid="catalog-open-preservation-btn"
          @click="strain.openPreservationWorkbench({ sampleType: activeDefaultSampleType })"
        >
          {{ isPhageView ? '+ 噬菌体批量保藏' : '+ 批量保藏' }}{{ strain.preservationQueue.length > 0 ? ` (${strain.preservationQueue.length})` : '' }}
        </button>

        <button
          type="button"
          class="wb-btn-outline toolbar-compact-btn"
          data-testid="catalog-quick-entry-btn"
          @click="showQuickEntry = true"
        >
          {{ isPhageView ? '+ 噬菌体快速入库' : t('strain.hub.quick_entry') }}
        </button>

        <button
          type="button"
          class="wb-btn-outline"
          data-testid="catalog-batch-import-btn"
          @click="showBatchImport = true"
        >
          {{ isPhageView ? '噬菌体批量导入' : t('strain.toolbar.batch_import') }}
        </button>

        <button
          type="button"
          class="wb-btn-outline"
          :class="{ active: showImportDrawer && strain.inputMode === 'text' }"
          data-testid="catalog-toggle-import-btn"
          @click="showImportDrawer = !showImportDrawer"
        >
          {{ showImportDrawer ? '收起快捷导入' : '文本 / NCBI 快捷导入' }}
        </button>

        <button
          v-if="!showImportDrawer"
          type="button"
          class="wb-btn-outline"
          data-testid="catalog-ncbi-import-btn"
          @click="openQuickImportMode('ncbi')"
        >
          NCBI 拉取入库
        </button>

        <button
          type="button"
          class="wb-btn-outline"
          data-testid="catalog-link-tasks-btn"
          @click="showBatchLinkTasks = true"
        >
          关联生信任务
        </button>
      </div>

      <div class="toolbar-actions-right">
        <span class="export-label">导出已选 ({{ strain.selectedCount }})：</span>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="catalog-export-csv-btn"
          :disabled="strain.selectedCount === 0"
          @click="handleExportFormat('csv')"
        >
          CSV
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="catalog-export-fasta-btn"
          :disabled="strain.selectedCount === 0"
          @click="handleExportFormat('fasta')"
        >
          FASTA
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="catalog-export-json-btn"
          :disabled="strain.selectedCount === 0"
          @click="handleExportFormat('json')"
        >
          JSON
        </button>
      </div>
    </div>

    <div class="catalog-workspace">
      <div class="catalog-list-pane">
        <StrainListContainer :ledger-mode="ledgerMode" />
      </div>

      <aside v-if="showImportDrawer" class="catalog-import-drawer wb-card">
        <div class="drawer-header">
          <span class="drawer-title">序列文本 / NCBI 快捷入库</span>
          <button
            type="button"
            class="wb-btn-outline"
            data-testid="catalog-close-import-btn"
            @click="showImportDrawer = false"
          >
            关闭
          </button>
        </div>
        <div class="drawer-body">
          <StrainImportPanel :default-sample-type="activeDefaultSampleType" />
        </div>
      </aside>
    </div>

    <SampleEntryDialog
      v-if="showQuickEntry"
      :logical-mode="true"
      :default-sample-type="activeDefaultSampleType"
      @close="showQuickEntry = false"
      @saved="handleQuickEntrySaved"
    />

    <BatchImportDialog
      v-if="showBatchImport"
      :default-sample-type="activeDefaultSampleType"
      @close="showBatchImport = false"
      @imported="handleBatchImported"
    />

    <BatchLinkTasksModal
      v-if="showBatchLinkTasks"
      :open="showBatchLinkTasks"
      @close="showBatchLinkTasks = false"
    />
  </div>
</template>

<style scoped>
.catalog-module {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: #f8fafc;
  overflow: hidden;
}

.catalog-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 20px;
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
  flex-shrink: 0;
}

.toolbar-actions-left,
.toolbar-actions-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.toolbar-compact-btn {
  padding: 6px 12px;
  font-size: 0.8rem;
}

.export-label {
  font-size: 0.78rem;
  color: #64748b;
  font-weight: 600;
}

.wb-btn-outline.active {
  background: #eff6ff;
  border-color: #2563eb;
  color: #2563eb;
}

.ledger-mode-tabs {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  margin-right: 6px;
}

.ledger-tab-btn {
  padding: 5px 12px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s, color 0.15s;
}

.ledger-tab-btn:hover {
  color: #1e293b;
}

.ledger-tab-btn.active {
  background: #ffffff;
  color: #2563eb;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.ledger-tab-btn.phage-tab.active {
  color: #6d28d9;
}

.catalog-workspace {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 16px;
  padding: 16px 20px;
  overflow: hidden;
}

.catalog-list-pane {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.catalog-import-drawer {
  width: 370px;
  flex-shrink: 0;
  min-height: 0;
  overflow-y: auto;
  padding: 14px;
}

.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 10px;
  border-bottom: 1px solid #e2e8f0;
}

.drawer-title {
  font-size: 0.86rem;
  font-weight: 700;
  color: #1e293b;
}

.drawer-body {
  min-height: 0;
  overflow-y: auto;
}
</style>
