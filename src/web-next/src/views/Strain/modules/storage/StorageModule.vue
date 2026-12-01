<script setup lang="ts">
/**
 * StorageModule - 保藏与冰箱拓扑工作区
 * 整合左侧冰箱/样本侧边栏、右侧四级物理拓扑面板与快捷键支持。
 */
import { onActivated, onDeactivated, onMounted, onUnmounted, ref } from 'vue'
import AddFreezerDialog from '../../../../components/strain/AddFreezerDialog.vue'
import FreezerDetailPanel from '../../../../components/strain/FreezerDetailPanel.vue'
import KeyboardShortcutsHelp from '../../../../components/strain/KeyboardShortcutsHelp.vue'
import StrainSidebar from '../../../../components/strain/StrainSidebar.vue'
import { useI18n } from '../../../../locales'
import { useStrainStore, type StrainRecord } from '../../../../stores/strain'

const { t } = useI18n()
const strain = useStrainStore()

const showAddDialog = ref(false)
const showShortcutsHelp = ref(false)

function handleFreezerAdded(freezerId: string): void {
  strain.setActiveFreezer(freezerId)
}

function handleSampleClick(record: StrainRecord): void {
  strain.setActiveRecord(record)
}

function handleKeyboard(e: KeyboardEvent): void {
  if (
    e.target instanceof HTMLInputElement ||
    e.target instanceof HTMLTextAreaElement ||
    e.target instanceof HTMLSelectElement
  ) {
    return
  }

  const keyLower = e.key.toLowerCase()
  if (e.ctrlKey && keyLower === 'n') {
    e.preventDefault()
    showAddDialog.value = true
    return
  }
  if (e.ctrlKey && keyLower === 'h') {
    e.preventDefault()
    showShortcutsHelp.value = true
    return
  }
  if (e.key === 'Escape') {
    showAddDialog.value = false
    showShortcutsHelp.value = false
  }
}

let isKeyboardBound = false

function bindKeyboardShortcuts(): void {
  if (isKeyboardBound) return
  document.addEventListener('keydown', handleKeyboard)
  isKeyboardBound = true
}

function unbindKeyboardShortcuts(): void {
  if (!isKeyboardBound) return
  document.removeEventListener('keydown', handleKeyboard)
  isKeyboardBound = false
}

onMounted(() => {
  bindKeyboardShortcuts()
  strain.refreshFreezerOccupancy(false)
})

onActivated(() => {
  bindKeyboardShortcuts()
  strain.refreshFreezerOccupancy(false)
})

onDeactivated(() => {
  unbindKeyboardShortcuts()
})

onUnmounted(() => {
  unbindKeyboardShortcuts()
})
</script>

<template>
  <div class="storage-module">
    <StrainSidebar @addFreezer="showAddDialog = true" @sampleClick="handleSampleClick" />

    <section class="storage-main" :aria-label="t('strain.workspace_aria')">
      <div class="storage-toolbar">
        <div class="toolbar-left">
          <button
            type="button"
            class="wb-btn-primary toolbar-compact-btn"
            data-testid="storage-add-freezer-btn"
            @click="showAddDialog = true"
          >
            + {{ t('strain.sidebar.add_freezer') }}
          </button>
          <span class="freezer-summary-chip">
            在库冰箱 {{ strain.freezers.length }} 台 · 当前：{{ strain.activeFreezer?.name || '未选择' }}
          </span>
        </div>

        <div class="toolbar-right">
          <span class="shortcuts-hint">Ctrl+N 添加冰箱 | Ctrl+H 快捷键 | Esc 关闭弹窗</span>
          <button
            type="button"
            class="wb-btn-outline"
            data-testid="storage-shortcuts-btn"
            @click="showShortcutsHelp = true"
          >
            快捷键帮助
          </button>
        </div>
      </div>

      <div class="storage-body">
        <FreezerDetailPanel />
      </div>
    </section>

    <AddFreezerDialog
      v-if="showAddDialog"
      @close="showAddDialog = false"
      @added="handleFreezerAdded"
    />

    <KeyboardShortcutsHelp :visible="showShortcutsHelp" @close="showShortcutsHelp = false" />
  </div>
</template>

<style scoped>
.storage-module {
  display: flex;
  height: 100%;
  min-height: 0;
  background: #f8fafc;
  overflow: hidden;
}

.storage-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
}

.storage-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 20px;
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
  flex-shrink: 0;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.toolbar-compact-btn {
  padding: 6px 12px;
  font-size: 0.8rem;
}

.freezer-summary-chip {
  font-size: 0.78rem;
  color: #475569;
  background: #f1f5f9;
  padding: 4px 10px;
  border-radius: 999px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.shortcuts-hint {
  font-size: 0.74rem;
  color: #64748b;
  white-space: nowrap;
}

.storage-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px 20px;
}
</style>
