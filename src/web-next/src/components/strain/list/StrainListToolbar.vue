<template>
  <div class="table-toolbar">
    <div class="toolbar-left">
      <span class="record-stats">
        已选 <strong class="highlight">{{ selectedCount }}</strong> / {{ totalCount }} 条
      </span>
      <div class="divider"></div>
      <div class="quick-select-group" role="group" aria-label="快捷多选">
        <button
          type="button"
          class="btn-quick"
          data-testid="strain-quick-invert-btn"
          :disabled="filteredCount === 0"
          @click="emit('invertSelect')"
        >
          反选
        </button>
        <button
          type="button"
          class="btn-quick"
          data-testid="strain-quick-unbound-btn"
          :disabled="filteredCount === 0"
          @click="emit('selectUnbound')"
        >
          未入冰箱
        </button>
        <button
          type="button"
          class="btn-quick"
          data-testid="strain-quick-bound-btn"
          :disabled="filteredCount === 0"
          @click="emit('selectBound')"
        >
          已入冰箱
        </button>
        <button
          type="button"
          class="btn-quick"
          data-testid="strain-quick-same-box-btn"
          :disabled="selectedCount === 0"
          @click="emit('selectSameBox')"
        >
          选同盒
        </button>
        <button
          v-if="selectedCount > 0"
          type="button"
          class="btn-quick subtle"
          data-testid="strain-quick-clear-btn"
          @click="emit('clearSelection')"
        >
          清空
        </button>
      </div>
    </div>

    <div class="toolbar-right">
      <div class="action-group">
        <button
          type="button"
          class="btn-action danger"
          data-testid="strain-batch-delete-btn"
          :disabled="selectedCount === 0 || busy"
          @click="emit('deleteSelected')"
        >
          <span v-if="busy" class="btn-spinner" aria-hidden="true"></span>
          <span v-else class="icon"><AppIcon name="trash" :size="14" /></span>
          <span>{{ busy ? '删除中...' : '批量删除' }}</span>
        </button>
        <button
          type="button"
          class="btn-action primary"
          data-testid="strain-print-selected-btn"
          :disabled="selectedCount === 0 || busy"
          @click="emit('printSelected')"
        >
          <span>打印标签</span>
        </button>

        <div class="export-menu-wrap" @mouseleave="exportMenuOpen = false">
          <button
            type="button"
            class="btn-action primary"
            data-testid="strain-export-menu-btn"
            :disabled="selectedCount === 0 || busy"
            @click="exportMenuOpen = !exportMenuOpen"
          >
            <span class="icon"><AppIcon name="download" :size="14" /></span>
            <span>导出 ▾</span>
          </button>
          <div v-if="exportMenuOpen && selectedCount > 0" class="export-dropdown">
            <button
              type="button"
              class="export-opt"
              data-testid="catalog-export-csv-btn"
              @click="pickExport('csv')"
            >
              导出 CSV
            </button>
            <button
              type="button"
              class="export-opt"
              data-testid="catalog-export-fasta-btn"
              @click="pickExport('fasta')"
            >
              导出 FASTA
            </button>
            <button
              type="button"
              class="export-opt"
              data-testid="catalog-export-json-btn"
              @click="pickExport('json')"
            >
              导出 JSON
            </button>
          </div>
        </div>
      </div>

      <div class="divider"></div>

      <button
        type="button"
        class="btn-action filter-toggle"
        :class="{ active: showAdvancedSearch }"
        @click="emit('toggleSearch')"
      >
        <span class="icon"><AppIcon name="filter" :size="14" /></span>
        <span>列与筛选</span>
        <span v-if="activeFilterCount > 0" class="filter-count">{{ activeFilterCount }}</span>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import AppIcon from '../../common/AppIcon.vue'

defineProps<{
  selectedCount: number
  totalCount: number
  filteredCount: number
  isAllSelected: boolean
  showAdvancedSearch: boolean
  activeFilterCount: number
  busy?: boolean
}>()

const emit = defineEmits([
  'toggleSelectAll',
  'invertSelect',
  'selectUnbound',
  'selectBound',
  'selectSameBox',
  'clearSelection',
  'deleteSelected',
  'exportSelected',
  'exportFormat',
  'printSelected',
  'toggleSearch',
])

const exportMenuOpen = ref(false)

function pickExport(fmt: 'csv' | 'fasta' | 'json'): void {
  exportMenuOpen.value = false
  emit('exportFormat', fmt)
  if (fmt === 'csv') {
    emit('exportSelected')
  }
}
</script>

<style scoped>
.table-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 7px 14px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  gap: 10px;
  flex-wrap: wrap;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.divider {
  width: 1px;
  height: 16px;
  background: #cbd5e1;
}

.btn-spinner {
  width: 12px;
  height: 12px;
  border: 2px solid rgba(239, 68, 68, 0.35);
  border-top-color: #dc2626;
  border-radius: 50%;
  animation: toolbar-spin 0.8s linear infinite;
  flex: 0 0 auto;
}

@keyframes toolbar-spin {
  to { transform: rotate(360deg); }
}

.record-stats {
  font-size: 0.78rem;
  color: #64748b;
  white-space: nowrap;
}

.highlight {
  color: #2563eb;
}

.quick-select-group {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.btn-quick {
  padding: 3px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 5px;
  background: #ffffff;
  color: #334155;
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.btn-quick:hover:not(:disabled) {
  border-color: #2563eb;
  color: #2563eb;
  background: #eff6ff;
}

.btn-quick:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.btn-quick.subtle {
  color: #64748b;
  background: #f1f5f9;
}

.action-group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.btn-action {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 0.76rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.btn-action:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.btn-action.danger {
  color: #b91c1c;
  border-color: #fecaca;
}

.btn-action.danger:hover:not(:disabled) {
  background: #fef2f2;
}

.btn-action.primary:hover:not(:disabled) {
  border-color: #2563eb;
  color: #1d4ed8;
  background: #eff6ff;
}

.btn-action.filter-toggle.active {
  border-color: #2563eb;
  color: #2563eb;
  background: #eff6ff;
}

.filter-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: 999px;
  background: #2563eb;
  color: #ffffff;
  font-size: 0.68rem;
  font-weight: 700;
}

.export-menu-wrap {
  position: relative;
}

.export-dropdown {
  position: absolute;
  top: calc(100% + 4px);
  right: 0;
  min-width: 120px;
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

.export-opt {
  text-align: left;
  border: none;
  background: transparent;
  padding: 6px 10px;
  border-radius: 5px;
  font-size: 0.78rem;
  font-weight: 600;
  color: #334155;
  cursor: pointer;
}

.export-opt:hover {
  background: #eff6ff;
  color: #1d4ed8;
}

.icon {
  display: inline-flex;
  align-items: center;
}
</style>
