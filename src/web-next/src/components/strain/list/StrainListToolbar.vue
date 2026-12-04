<template>
  <div class="table-toolbar">
    <div class="toolbar-left">
      <label class="select-all-checkbox">
        <input
          type="checkbox"
          :checked="isAllSelected"
          @change="toggleSelectAll"
        />
        <span>全选当前</span>
      </label>
      <div class="divider"></div>
      <span class="record-stats">
        已选 <strong class="highlight">{{ selectedCount }}</strong> / 共 {{ totalCount }} 条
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
      <span class="selection-tip">支持 Shift 连选 / Ctrl 多选</span>
    </div>

    <div class="toolbar-right">
      <div class="action-group">
        <button type="button" 
          class="btn-action danger" 
          data-testid="strain-batch-delete-btn"
          @click="emit('deleteSelected')" 
          :disabled="selectedCount === 0 || busy"
        >
          <span v-if="busy" class="btn-spinner" aria-hidden="true"></span>
          <span v-else class="icon"><AppIcon name="trash" :size="15" /></span>
          <span>{{ busy ? '删除中...' : '批量删除' }}</span>
        </button>
        <button type="button" 
          class="btn-action primary" 
          data-testid="strain-print-selected-btn"
          @click="emit('printSelected')" 
          :disabled="selectedCount === 0 || busy"
        >
          <span>打印标签</span>
        </button>
        <button type="button" 
          class="btn-action primary" 
          @click="emit('exportSelected')" 
          :disabled="selectedCount === 0 || busy"
        >
          <span class="icon"><AppIcon name="download" :size="15" /></span>
          <span>导出选中</span>
        </button>
      </div>
      
      <div class="divider"></div>
      
      <button type="button" 
        class="btn-action filter-toggle" 
        :class="{ active: showAdvancedSearch }"
        @click="emit('toggleSearch')"
      >
        <span class="icon"><AppIcon name="filter" :size="15" /></span>
        <span>高级筛选</span>
        <span v-if="activeFilterCount > 0" class="filter-count">{{ activeFilterCount }}</span>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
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
  'printSelected',
  'toggleSearch',
])

function toggleSelectAll(event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  emit('toggleSelectAll', checked)
}
</script>

<style scoped>
.table-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 20px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
}

.toolbar-left, .toolbar-right {
  display: flex;
  align-items: center;
  gap: 16px;
}

.divider {
  width: 1px;
  height: 20px;
  background: #e2e8f0;
}

.btn-spinner {
  width: 13px;
  height: 13px;
  border: 2px solid rgba(239, 68, 68, 0.35);
  border-top-color: #dc2626;
  border-radius: 50%;
  animation: toolbar-spin 0.8s linear infinite;
  flex: 0 0 auto;
}

@keyframes toolbar-spin {
  to {
    transform: rotate(360deg);
  }
}

.select-all-checkbox {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  font-size: 0.85rem;
  color: #475569;
  font-weight: 600;
}

.select-all-checkbox input {
  width: 16px;
  height: 16px;
  cursor: pointer;
}

.record-stats {
  font-size: 0.85rem;
  color: #64748b;
}

.highlight {
  color: #2563eb;
}

.quick-select-group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.btn-quick {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.76rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.btn-quick:hover:not(:disabled) {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.btn-quick.subtle {
  color: #64748b;
}

.btn-quick:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.selection-tip {
  font-size: 0.74rem;
  color: #94a3b8;
  white-space: nowrap;
}

.action-group {
  display: flex;
  gap: 8px;
}

.btn-action {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 14px;
  border-radius: 8px;
  font-size: 0.82rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s;
  border: 1px solid transparent;
}

.btn-action .icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.btn-action:disabled {
  opacity: 0.5;
  cursor: not-allowed;
  filter: grayscale(1);
}

.btn-action.danger {
  background: white;
  border-color: #fecaca;
  color: #dc2626;
}

.btn-action.danger:hover:not(:disabled) {
  background: #fef2f2;
  border-color: #dc2626;
}

.btn-action.primary {
  background: white;
  border-color: #dbeafe;
  color: #2563eb;
}

.btn-action.primary:hover:not(:disabled) {
  background: #eff6ff;
  border-color: #2563eb;
}

.filter-toggle {
  background: white;
  border: 1px solid #e2e8f0;
  color: #64748b;
  position: relative;
}

.filter-toggle.active {
  background: #eff6ff;
  border-color: #2563eb;
  color: #2563eb;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.1);
}

.filter-count {
  background: #2563eb;
  color: white;
  font-size: 0.65rem;
  min-width: 16px;
  height: 16px;
  border-radius: 8px;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0 4px;
  margin-left: 2px;
}

.btn-icon-only {
  width: 36px;
  height: 36px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  cursor: pointer;
  font-size: 1rem;
}

.btn-icon-only:hover {
  background: #f1f5f9;
  border-color: #cbd5e1;
}
</style>
