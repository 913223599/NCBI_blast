<script setup lang="ts">
/**
 * StorageModule - 保藏与冰箱拓扑工作区
 * 整合左侧冰箱/样本侧边栏、右侧四级物理拓扑面板与快捷键支持。
 */
import { nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import AddFreezerDialog from '../../../../components/strain/AddFreezerDialog.vue'
import FreezerDetailPanel from '../../../../components/strain/FreezerDetailPanel.vue'
import Freezer3DStage, {
  type LocateSampleTarget,
} from '../../../../components/strain/freezer3d/Freezer3DStage.vue'
import KeyboardShortcutsHelp from '../../../../components/strain/KeyboardShortcutsHelp.vue'
import LegacyClaimModal from '../../../../components/strain/LegacyClaimModal.vue'
import MoveBoxesModal from '../../../../components/strain/MoveBoxesModal.vue'
import StrainSidebar from '../../../../components/strain/StrainSidebar.vue'
import type {
  BoxLocationRef,
  PreservationTourStop,
} from '../../../../bridge/domains/biobankPreservation'
import { useI18n } from '../../../../locales'
import { useStrainStore, type StrainRecord } from '../../../../stores/strain'
import { parseTubeSlotLabels } from '../../../../stores/strain/freezerNaming'

const STORAGE_SIDEBAR_COLLAPSED_KEY = 'storage_sidebar_collapsed'

function readInitialSidebarCollapsed(): boolean {
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem(STORAGE_SIDEBAR_COLLAPSED_KEY) === 'true'
  } catch {
    return false
  }
}

const { t } = useI18n()
const strain = useStrainStore()

const viewMode = ref<'3d' | '2d'>('3d')
const sidebarCollapsed = ref<boolean>(readInitialSidebarCollapsed())
const showAddDialog = ref(false)
const showShortcutsHelp = ref(false)
const showClaimLegacyModal = ref(false)
const showMoveBoxesModal = ref(false)
const moveBoxesInitialSelection = ref<BoxLocationRef[]>([])
const is3DRelocateActive = ref(false)

function openMoveBoxesModal(boxes: BoxLocationRef[] = []): void {
  moveBoxesInitialSelection.value = boxes
  showMoveBoxesModal.value = true
}

function closeMoveBoxesModal(): void {
  showMoveBoxesModal.value = false
  moveBoxesInitialSelection.value = []
}

async function toggleMoveBoxesEntry(): Promise<void> {
  if (viewMode.value === '2d') {
    openMoveBoxesModal([])
    return
  }
  await nextTick()
  if (freezer3dStageRef.value && typeof freezer3dStageRef.value.toggleRelocateMode === 'function') {
    freezer3dStageRef.value.toggleRelocateMode()
    return
  }
  openMoveBoxesModal([])
}
const freezerDetailRef = ref<InstanceType<typeof FreezerDetailPanel> | null>(null)
const freezer3dStageRef = ref<InstanceType<typeof Freezer3DStage> | null>(null)
const pending3DTarget = ref<LocateSampleTarget | null>(null)
const pendingTourRequest = ref<{ stops: PreservationTourStop[]; title?: string } | null>(null)

function setSidebarCollapsed(collapsed: boolean): void {
  sidebarCollapsed.value = collapsed
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(STORAGE_SIDEBAR_COLLAPSED_KEY, String(collapsed))
    }
  } catch {
    // 忽略受限存储环境
  }
}

function handleFreezerAdded(freezerId: string): void {
  strain.setActiveFreezer(freezerId)
}

function handleSampleClick(record: StrainRecord): void {
  strain.setActiveRecord(record)
}

async function activate3DLocateTarget(target: LocateSampleTarget): Promise<void> {
  viewMode.value = '3d'
  await nextTick()
  if (freezer3dStageRef.value) {
    freezer3dStageRef.value.locateSample(target)
  } else {
    pending3DTarget.value = target
  }
}

async function handleLocateSample(record: StrainRecord): Promise<void> {
  if (!record.freezerId || !record.boxId) {
    strain.setActiveRecord(record)
    return
  }

  const target: LocateSampleTarget = {
    freezerId: record.freezerId,
    shelfId: record.shelfId,
    cabinetId: record.cabinetId,
    drawerId: record.drawerId,
    boxId: record.boxId,
    position: record.position,
    positions: parseTubeSlotLabels(record.position, record.metadata),
    sampleCode: record.sampleCode,
    species: record.species,
  }

  await activate3DLocateTarget(target)
}

async function processPendingLocateRequest(): Promise<void> {
  const req = strain.consumePendingLocateRequest()
  if (!req) return
  if (req.mode === 'single') {
    await activate3DLocateTarget(req.target)
    return
  }
  if (req.mode === 'batch_tour') {
    if (!req.stops || req.stops.length === 0) return
    viewMode.value = '3d'
    await nextTick()
    if (freezer3dStageRef.value && typeof freezer3dStageRef.value.startBatchTour === 'function') {
      freezer3dStageRef.value.startBatchTour(req.stops, req.title)
    } else {
      pendingTourRequest.value = { stops: req.stops, title: req.title }
    }
  }
}

function flushPendingTourIfReady(): void {
  const stage = freezer3dStageRef.value
  const pending = pendingTourRequest.value
  if (stage && pending && typeof stage.startBatchTour === 'function') {
    pendingTourRequest.value = null
    stage.startBatchTour(pending.stops, pending.title)
  }
}

watch(
  () => strain.pendingLocateRequest,
  (req) => {
    if (req) {
      void processPendingLocateRequest()
    }
  }
)

watch(
  viewMode,
  (mode) => {
    if (mode === '2d') {
      is3DRelocateActive.value = false
    }
  },
)

watch(freezer3dStageRef, () => {
  flushPendingTourIfReady()
})

async function handleSwitchTo2D(location?: {
  shelfId?: string
  cabinetId?: string
  drawerId?: string
  boxId?: string
}): Promise<void> {
  viewMode.value = '2d'
  await nextTick()
  if (location) {
    freezerDetailRef.value?.focusLocation(location)
  }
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
  if (!e.ctrlKey && !e.metaKey && !e.altKey) {
    if (e.key === '1') {
      viewMode.value = '2d'
      return
    }
    if (e.key === '2') {
      viewMode.value = '3d'
      return
    }
  }
  if (e.key === 'Escape') {
    if (showAddDialog.value || showShortcutsHelp.value || showMoveBoxesModal.value || showClaimLegacyModal.value) {
      showAddDialog.value = false
      showShortcutsHelp.value = false
      showMoveBoxesModal.value = false
      showClaimLegacyModal.value = false
      e.stopImmediatePropagation()
    }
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
  void processPendingLocateRequest()
  flushPendingTourIfReady()
})

onActivated(() => {
  bindKeyboardShortcuts()
  strain.refreshFreezerOccupancy(false)
  void processPendingLocateRequest()
  flushPendingTourIfReady()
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
    <StrainSidebar
      v-show="!sidebarCollapsed"
      :collapsed="sidebarCollapsed"
      @update:collapsed="setSidebarCollapsed"
      @addFreezer="showAddDialog = true"
      @sampleClick="handleSampleClick"
      @locateSample="handleLocateSample"
    />

    <section class="storage-main" :aria-label="t('strain.workspace_aria')">
      <div class="storage-toolbar">
        <div class="toolbar-left">
          <button
            v-if="sidebarCollapsed"
            type="button"
            class="wb-btn-outline toolbar-compact-btn"
            data-testid="storage-sidebar-expand-btn"
            @click="setSidebarCollapsed(false)"
          >
            {{ t('strain.sidebar.expand') }}
          </button>
          <button
            type="button"
            class="wb-btn-outline toolbar-compact-btn"
            data-testid="storage-claim-legacy-btn"
            @click="showClaimLegacyModal = true"
          >
            认领存量菌株
          </button>
          <button
            type="button"
            class="toolbar-compact-btn move-boxes-entry-btn"
            :class="viewMode === '3d' && is3DRelocateActive ? 'wb-btn-primary' : 'wb-btn-outline'"
            data-testid="storage-move-boxes-btn"
            :title="
              strain.pendingUnplacedBoxCount > 0
                ? `有 ${strain.pendingUnplacedBoxCount} 个新增冻存盒待手动分配至冰箱空槽位`
                : '挪盒整理'
            "
            @click="toggleMoveBoxesEntry"
          >
            <span>{{ viewMode === '3d' && is3DRelocateActive ? '退出挪盒' : '挪盒整理' }}</span>
            <span
              v-if="strain.pendingUnplacedBoxCount > 0"
              class="relocate-count-badge"
              data-testid="storage-move-boxes-badge"
            >
              {{ strain.pendingUnplacedBoxCount > 99 ? '99+' : strain.pendingUnplacedBoxCount }}
            </span>
          </button>
          <span class="freezer-summary-chip">
            在库冰箱 {{ strain.freezers.length }} 台 · 当前：{{ strain.activeFreezer?.name || '未选择' }}
          </span>
        </div>

        <div class="toolbar-right">
          <div class="view-mode-switch" role="group" aria-label="视图模式切换">
            <button
              type="button"
              class="view-switch-btn"
              :class="{ active: viewMode === '3d' }"
              data-testid="storage-view-3d-btn"
              :aria-pressed="viewMode === '3d'"
              @click="viewMode = '3d'"
            >
              3D 视图
            </button>
            <button
              type="button"
              class="view-switch-btn"
              :class="{ active: viewMode === '2d' }"
              data-testid="storage-view-2d-btn"
              :aria-pressed="viewMode === '2d'"
              @click="viewMode = '2d'"
            >
              2D 视图
            </button>
          </div>
          <span class="shortcuts-hint">Ctrl+N 添加 | 1 2D / 2 3D | Ctrl+H 快捷键 | Esc 回退</span>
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

      <div class="storage-body" :class="{ 'is-3d': viewMode === '3d' }">
        <KeepAlive>
          <Freezer3DStage
            v-if="viewMode === '3d'"
            ref="freezer3dStageRef"
            :initial-target="pending3DTarget"
            @switch-to-2d="handleSwitchTo2D"
            @request-add-freezer="showAddDialog = true"
            @request-move-boxes="openMoveBoxesModal"
            @relocate-mode-change="(active) => { is3DRelocateActive = active }"
            @clear-initial-target="pending3DTarget = null"
          />
          <FreezerDetailPanel
            v-else
            ref="freezerDetailRef"
            @request-move-boxes="openMoveBoxesModal"
          />
        </KeepAlive>
      </div>
    </section>

    <AddFreezerDialog
      v-if="showAddDialog"
      @close="showAddDialog = false"
      @added="handleFreezerAdded"
    />

    <LegacyClaimModal
      :open="showClaimLegacyModal"
      @close="showClaimLegacyModal = false"
    />

    <MoveBoxesModal
      :open="showMoveBoxesModal"
      :initial-boxes="moveBoxesInitialSelection"
      :initial-freezer-id="strain.activeFreezerId"
      @close="closeMoveBoxesModal"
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

.move-boxes-entry-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.relocate-count-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: #ea580c;
  color: #ffffff;
  font-size: 0.7rem;
  font-weight: 700;
  line-height: 1;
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

.view-mode-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 8px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  gap: 2px;
}

.view-switch-btn {
  min-block-size: 26px;
  min-inline-size: 58px;
  padding: 4px 10px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font-size: 0.76rem;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.view-switch-btn:hover {
  color: #0f172a;
}

.view-switch-btn.active {
  background: #2563eb;
  color: #ffffff;
}

.view-switch-btn:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 2px;
}

.storage-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px 20px;
}

.storage-body.is-3d {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  padding: 12px 16px;
}
</style>
