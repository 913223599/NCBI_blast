<script setup lang="ts">
/**
 * CatalogModule - 菌株与噬菌体分离式台账及保藏入库工作区
 * 统一收敛为「分类切换 + 即时检索 + 保藏入库 + 导入下拉 + 关联生信任务」单行工具栏。
 */
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import BatchImportDialog from '../../../../components/strain/BatchImportDialog.vue'
import BatchLinkTasksModal from '../../../../components/strain/BatchLinkTasksModal.vue'
import StrainImportPanel from '../../../../components/strain/StrainImportPanel.vue'
import StrainListContainer from '../../../../components/strain/list/StrainListContainer.vue'
import type { LedgerMode } from '../../../../components/strain/list/ledgerColumns'
import { useI18n } from '../../../../locales'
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
let route: ReturnType<typeof useRoute> | undefined
try {
  route = useRoute()
} catch {
  route = undefined
}

const showBatchImport = ref(false)
const showBatchLinkTasks = ref(false)
const showImportMenu = ref(false)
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
  ledgerMode.value = mode
}

watch(
  () => strain.importText,
  (val) => {
    if (val.trim()) {
      showImportDrawer.value = true
    }
  },
)

function handleBatchImported(): void {
  strain.refreshFreezerOccupancy(false)
}

function openBatchImportDialog(): void {
  showImportMenu.value = false
  showBatchImport.value = true
}

function openQuickImportMode(mode: 'text' | 'ncbi'): void {
  showImportMenu.value = false
  strain.switchInputMode(mode)
  showImportDrawer.value = true
}
</script>

<template>
  <div class="catalog-module">
    <div class="catalog-toolbar">
      <div class="toolbar-actions-left">
        <div
          class="ledger-mode-tabs"
          data-testid="catalog-ledger-tabs"
          role="tablist"
          aria-label="台账分类切换"
        >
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

        <input
          v-model="strain.searchFilters.keyword"
          type="search"
          class="toolbar-search"
          data-testid="catalog-inline-search"
          :placeholder="isPhageView ? '搜索噬菌体编号 / 原编号 / 宿主...' : '搜索菌株编号 / 物种 / 原编号 / 来源...'"
        />
      </div>

      <div class="toolbar-actions-right">
        <button
          type="button"
          class="wb-btn-primary toolbar-compact-btn"
          data-testid="catalog-open-preservation-btn"
          @click="strain.openPreservationWorkbench({ sampleType: activeDefaultSampleType })"
        >
          {{ isPhageView ? '+ 噬菌体保藏入库' : '+ 保藏入库' }}{{ strain.preservationQueue.length > 0 ? ` (${strain.preservationQueue.length})` : '' }}
        </button>

        <div class="import-menu-wrap" @mouseleave="showImportMenu = false">
          <button
            type="button"
            class="wb-btn-outline toolbar-compact-btn"
            data-testid="catalog-import-menu-btn"
            @click="showImportMenu = !showImportMenu"
          >
            导入 ▾
          </button>
          <div v-if="showImportMenu" class="import-dropdown">
            <button
              type="button"
              class="import-opt"
              data-testid="catalog-batch-import-btn"
              @click="openBatchImportDialog"
            >
              Excel / CSV 批量导入
            </button>
            <button
              type="button"
              class="import-opt"
              data-testid="catalog-toggle-import-btn"
              @click="openQuickImportMode('text')"
            >
              文本粘贴快捷导入
            </button>
            <button
              type="button"
              class="import-opt"
              data-testid="catalog-ncbi-import-btn"
              @click="openQuickImportMode('ncbi')"
            >
              NCBI 拉取入库
            </button>
          </div>
        </div>

        <button
          type="button"
          class="wb-btn-outline toolbar-compact-btn"
          data-testid="catalog-link-tasks-btn"
          @click="showBatchLinkTasks = true"
        >
          关联生信任务
        </button>
      </div>
    </div>

    <div class="catalog-workspace">
      <div class="catalog-list-pane">
        <StrainListContainer :ledger-mode="ledgerMode" />
      </div>

      <aside v-if="showImportDrawer" class="catalog-import-drawer wb-card">
        <div class="drawer-header">
          <span class="drawer-title">序列文本 / NCBI 快捷导入</span>
          <button
            type="button"
            class="wb-btn-outline toolbar-compact-btn"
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
  gap: 8px;
  padding: 8px 16px;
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

.toolbar-search {
  width: 240px;
  max-width: 40vw;
  height: 30px;
  padding: 0 10px;
  border: 1px solid #cbd5e1;
  border-radius: 7px;
  font-size: 0.78rem;
  color: #0f172a;
  background: #f8fafc;
}

.toolbar-search:focus {
  outline: none;
  border-color: #2563eb;
  background: #ffffff;
}

.toolbar-compact-btn {
  padding: 5px 11px;
  font-size: 0.78rem;
}

.import-menu-wrap {
  position: relative;
}

.import-dropdown {
  position: absolute;
  top: calc(100% + 4px);
  right: 0;
  min-width: 168px;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.12);
  padding: 4px;
  z-index: 60;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.import-opt {
  text-align: left;
  border: none;
  background: transparent;
  padding: 6px 10px;
  border-radius: 5px;
  font-size: 0.78rem;
  font-weight: 600;
  color: #334155;
  cursor: pointer;
  white-space: nowrap;
}

.import-opt:hover {
  background: #eff6ff;
  color: #1d4ed8;
}

.ledger-mode-tabs {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.ledger-tab-btn {
  padding: 4px 11px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font-size: 0.76rem;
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
  gap: 12px;
  padding: 10px 14px;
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
  width: 360px;
  flex-shrink: 0;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
}

.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid #e2e8f0;
}

.drawer-title {
  font-size: 0.84rem;
  font-weight: 700;
  color: #1e293b;
}

.drawer-body {
  min-height: 0;
  overflow-y: auto;
}
</style>
