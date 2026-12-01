<script setup lang="ts">
/**
 * CatalogModule - 菌毒种台账与入库工作区
 * 整合高级检索台账列表、逻辑快速入库、批量分区导入、文本/NCBI 快捷导入与多格式导出。
 */
import { ref, watch } from 'vue'
import BatchImportDialog from '../../../../components/strain/BatchImportDialog.vue'
import SampleEntryDialog from '../../../../components/strain/SampleEntryDialog.vue'
import StrainImportPanel from '../../../../components/strain/StrainImportPanel.vue'
import StrainListContainer from '../../../../components/strain/list/StrainListContainer.vue'
import { useI18n } from '../../../../locales'
import { useAppStore } from '../../../../stores/app'
import { useStrainStore } from '../../../../stores/strain'

const { t } = useI18n()
const strain = useStrainStore()
const appStore = useAppStore()

const showQuickEntry = ref(false)
const showBatchImport = ref(false)
const showImportDrawer = ref(Boolean(strain.importText.trim()))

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
  link.setAttribute('download', `Strain_Export_${Date.now()}.${format}`)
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
        <button
          type="button"
          class="wb-btn-primary toolbar-compact-btn"
          data-testid="catalog-open-preservation-btn"
          @click="strain.openPreservationWorkbench()"
        >
          + 批量保藏{{ strain.preservationQueue.length > 0 ? ` (${strain.preservationQueue.length})` : '' }}
        </button>

        <button
          type="button"
          class="wb-btn-outline toolbar-compact-btn"
          data-testid="catalog-quick-entry-btn"
          @click="showQuickEntry = true"
        >
          {{ t('strain.hub.quick_entry') }}
        </button>

        <button
          type="button"
          class="wb-btn-outline"
          data-testid="catalog-batch-import-btn"
          @click="showBatchImport = true"
        >
          {{ t('strain.toolbar.batch_import') }}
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
        <StrainListContainer />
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
          <StrainImportPanel />
        </div>
      </aside>
    </div>

    <SampleEntryDialog
      v-if="showQuickEntry"
      :logical-mode="true"
      @close="showQuickEntry = false"
      @saved="handleQuickEntrySaved"
    />

    <BatchImportDialog
      v-if="showBatchImport"
      @close="showBatchImport = false"
      @imported="handleBatchImported"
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
