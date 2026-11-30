<template>
  <div class="strain-workspace-container">
    <!-- 左侧冰箱列表（集成搜索） -->
    <StrainSidebar 
      @addFreezer="showAddDialog = true" 
      @sampleClick="handleSampleClick"
    />

    <!-- 右侧详情区 -->
    <section class="strain-content" :aria-label="t('strain.workspace_aria')">
      <!-- 顶部工具栏 -->
      <div class="top-toolbar">
        <div class="toolbar-left">
          <button
            type="button"
            class="toolbar-btn"
            :class="{ active: currentView === 'freezer' }"
            @click="currentView = 'freezer'"
          >
            {{ t('strain.toolbar.freezer_view') }}
          </button>
          <button
            type="button"
            class="toolbar-btn"
            :class="{ active: currentView === 'stats' }"
            @click="currentView = 'stats'"
          >
            {{ t('strain.toolbar.stats_view') }}
          </button>
          <button
            type="button"
            class="toolbar-btn"
            :class="{ active: currentView === 'list' }"
            @click="currentView = 'list'"
          >
            {{ t('strain.toolbar.list_view') }}
          </button>

          <div class="toolbar-divider"></div>

          <button
            type="button"
            class="toolbar-btn action-btn"
            data-testid="quick-entry-btn"
            @click="showQuickEntry = true"
          >
            + 快速入库
          </button>

          <button
            type="button"
            class="toolbar-btn action-btn"
            @click="showBatchImport = true"
          >
            {{ t('strain.toolbar.batch_import') }}
          </button>

          <button
            type="button"
            class="toolbar-btn action-btn"
            @click="showCodeManager = true"
          >
            {{ t('strain.toolbar.code_manager') }}
          </button>
        </div>
        <div class="toolbar-right">
          <span class="shortcuts-hint">{{ t('strain.toolbar.shortcuts_hint') }}</span>
        </div>
      </div>

      <!-- 内容区域 -->
      <div class="content-area">
        <!-- 冰箱详情 -->
        <FreezerDetailPanel
          v-if="currentView === 'freezer'"
          @showSampleDetail="handleShowSampleDetail"
        />

        <!-- 统计面板 -->
        <StatisticsPanel v-if="currentView === 'stats'" />

        <!-- 列表视图（表格） -->
        <StrainListContainer v-if="currentView === 'list'" />
      </div>
    </section>

    <!-- 添加冰箱对话框 -->
    <AddFreezerDialog 
      v-if="showAddDialog" 
      @close="showAddDialog = false"
      @added="handleFreezerAdded"
    />

    <!-- 批量导入对话框 -->
    <BatchImportDialog
      v-if="showBatchImport"
      @close="showBatchImport = false"
      @imported="handleBatchImported()"
    />

    <!-- 逻辑快速入库对话框（无物理库位，按需懒挂载） -->
    <SampleEntryDialog
      v-if="showQuickEntry"
      :logical-mode="true"
      @close="showQuickEntry = false"
      @saved="handleQuickEntrySaved"
    />

    <!-- 样本详情对话框 -->
    <SampleDetailDialog
      v-if="showSampleDetail && selectedSample"
      :record="selectedSample"
      @close="showSampleDetail = false"
      @deleted="handleSampleDeleted"
    />

    <!-- 快捷键帮助对话框 -->
    <KeyboardShortcutsHelp
      :visible="showShortcutsHelp"
      @close="showShortcutsHelp = false"
    />

    <!-- 编码对照表管理 -->
    <div v-if="showCodeManager" class="code-manager-overlay" @click.self="showCodeManager = false">
      <div class="code-manager-dialog">
        <CodeLookupManager />
        <button type="button" class="code-manager-close" :aria-label="t('strain.code_manager.close_aria')" @click="showCodeManager = false">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { createLogger } from '../utils/logger'
const _log = createLogger('StrainView')
import { ref, onMounted, onUnmounted, onActivated, onDeactivated, computed, watch } from 'vue'
import { useI18n } from '../locales'
import StrainSidebar from '../components/strain/StrainSidebar.vue'
import FreezerDetailPanel from '../components/strain/FreezerDetailPanel.vue'
import StatisticsPanel from '../components/strain/StatisticsPanel.vue'
import StrainListContainer from '../components/strain/list/StrainListContainer.vue'
import AddFreezerDialog from '../components/strain/AddFreezerDialog.vue'
import BatchImportDialog from '../components/strain/BatchImportDialog.vue'
import SampleDetailDialog from '../components/strain/SampleDetailDialog.vue'
import SampleEntryDialog from '../components/strain/SampleEntryDialog.vue'
import KeyboardShortcutsHelp from '../components/strain/KeyboardShortcutsHelp.vue'
import CodeLookupManager from '../components/strain/CodeLookupManager.vue'
import { useStrainStore } from '../stores/strain'
import type { StrainRecord } from '../stores/strain'

const strain = useStrainStore()
const { t } = useI18n()
const showAddDialog = ref(false)
const showBatchImport = ref(false)
const showQuickEntry = ref(false)
const showShortcutsHelp = ref(false)
const showCodeManager = ref(false)
const currentView = ref<'freezer' | 'stats' | 'list'>('freezer')

// 样本详情
const showSampleDetail = ref(false)
const selectedSample = computed(() => strain.activeRecord)

// 自动监听详情打开
watch(() => strain.activeRecord, (newVal) => {
  if (newVal) showSampleDetail.value = true
})

// 关键修复：当记录数量变化（如批量删除）时，如果身处平铺视图，强制刷新物理映射
watch(() => strain.records.length, () => {
  if (currentView.value === 'freezer') {
    _log.debug('[StrainView] 记录数发生变化，同步物理拓扑...')
    strain.refreshFreezerOccupancy(false)
  }
})

// 关键修复：当用户从列表切水平铺视图时，触发强制重绘检查
watch(currentView, (newView) => {
  if (newView === 'freezer') {
    _log.debug('[StrainView] 切换至平铺视图，执行自愈刷新...')
    strain.refreshFreezerOccupancy(false)
  }
})

function handleFreezerAdded(freezerId: string) {
  strain.setActiveFreezer(freezerId)
}

function handleSampleClick(record: StrainRecord) {
  strain.setActiveRecord(record)
}

function handleShowSampleDetail(record: StrainRecord) {
  strain.setActiveRecord(record)
}

function handleSampleDeleted() {
  showSampleDetail.value = false
  strain.setActiveRecord(null)
  // 核心修复：删除请求完成后，立刻刷新物理映射状态
  strain.refreshFreezerOccupancy(false)
}

function handleBatchImported() {
  // 刷新统计
  if (currentView.value === 'freezer') {
    strain.refreshFreezerOccupancy(false)
  }
}

function handleQuickEntrySaved() {
  showQuickEntry.value = false
  if (currentView.value === 'freezer') {
    strain.refreshFreezerOccupancy(false)
  }
}

// 快捷键支持
function handleKeyboard(e: KeyboardEvent) {
  // 忽略输入框中的按键
  if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) {
    return
  }

  // Ctrl+N: 添加冰箱
  if (e.ctrlKey && e.key === 'n') {
    e.preventDefault()
    showAddDialog.value = true
  }
  // Ctrl+I: 批量导入
  if (e.ctrlKey && e.key === 'i') {
    e.preventDefault()
    showBatchImport.value = true
  }
  // Ctrl+H: 显示快捷键帮助
  if (e.ctrlKey && e.key === 'h') {
    e.preventDefault()
    showShortcutsHelp.value = true
  }
  // Ctrl+S: 保存（浏览器默认行为）
  if (e.ctrlKey && e.key === 's') {
    e.preventDefault()
    // 数据已自动保存到 localStorage
  }
  // Esc: 关闭对话框
  if (e.key === 'Escape') {
    showAddDialog.value = false
    showBatchImport.value = false
    showQuickEntry.value = false
    showSampleDetail.value = false
    showShortcutsHelp.value = false
  }
  // 数字键切换视图
  if (e.key === '1') {
    currentView.value = 'freezer'
  }
  if (e.key === '2') {
    currentView.value = 'stats'
  }
}

let isKeyboardBound = false

function bindKeyboardShortcuts() {
  if (isKeyboardBound) return
  document.addEventListener('keydown', handleKeyboard)
  isKeyboardBound = true
}

function unbindKeyboardShortcuts() {
  if (!isKeyboardBound) return
  document.removeEventListener('keydown', handleKeyboard)
  isKeyboardBound = false
}

onMounted(() => {
  bindKeyboardShortcuts()
})

onActivated(() => {
  bindKeyboardShortcuts()
})

onDeactivated(() => {
  unbindKeyboardShortcuts()
})

onUnmounted(() => {
  unbindKeyboardShortcuts()
})
</script>

<style scoped>
.strain-workspace-container {
  display: flex;
  height: 100%;
  background: #f8fafc;
  overflow: hidden;
}

.strain-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
}

/* 顶部工具栏 */
.top-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: white;
  padding: 12px 20px;
  border-bottom: 1px solid #e2e8f0;
  flex-shrink: 0;
  z-index: 10;
}

/* 内容区域 */
.content-area {
  flex: 1;
  overflow: auto;
  background: #f8fafc;
  padding: 20px;
}

.toolbar-left {
  display: flex;
  gap: 12px;
}

.toolbar-btn {
  padding: 8px 16px;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 0.85rem;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
  display: flex;
  align-items: center;
  gap: 6px;
}

.toolbar-btn:hover {
  background: #f1f5f9;
  color: #1e293b;
}

.toolbar-btn.active {
  background: #2563eb;
  border-color: #2563eb;
  color: white;
  
}

.toolbar-divider {
  width: 1px;
  height: 24px;
  background: #e2e8f0;
  margin: 0 4px;
}

.action-btn {
  color: #2563eb;
  border-color: #dbeafe;
  background: #eff6ff;
}

.action-btn:hover {
  background: #dbeafe;
  border-color: #2563eb;
}

.toolbar-right {
  flex: 1;
  display: flex;
  justify-content: flex-end;
}

/* 快捷键提示 */
.shortcuts-hint {
  background: rgba(15, 23, 42, 0.8);
  color: white;
  padding: 6px 12px;
  border-radius: 6px;
  font-size: 0.7rem;
  /* backdrop-filter removed to fix WebEngine flickering */
  white-space: nowrap;
}

.hint-text {
  font-weight: 500;
  letter-spacing: 0.02em;
}

/* 编码管理弹窗 */
.code-manager-overlay {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.5);
  z-index: 1000;
  display: flex;
  align-items: center;
  justify-content: center;
}

.code-manager-dialog {
  background: white;
  border-radius: 14px;
  width: 750px;
  max-width: 90vw;
  max-height: 80vh;
  overflow: hidden;
  
  position: relative;
}

.code-manager-close {
  position: absolute;
  top: 14px;
  right: 14px;
  background: #f1f5f9;
  border: none;
  font-size: 1.1rem;
  color: #64748b;
  cursor: pointer;
  width: 32px;
  height: 32px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 8px;
  z-index: 10;
  transition: transform 0.2s, opacity 0.2s; backface-visibility: hidden; -webkit-backface-visibility: hidden;
}

.code-manager-close:hover {
  background: #f1f5f9;
  color: #1e293b;
}
</style>