<template>
  <div class="freezer-detail">
    <!-- 空状态 -->
    <div v-if="!strain.activeFreezer" class="empty-state">
      <div class="empty-icon"><AppIcon name="freezer" :size="48" /></div>
      <h2>{{ t('strain.freezer.empty_title') }}</h2>
      <p>{{ t('strain.freezer.empty_desc') }}</p>
    </div>

    <!-- 冰箱详情 -->
    <div v-else class="detail-content">
      <!-- 冰箱信息头部 -->
      <div class="freezer-header">
        <div class="header-left">
          <div class="freezer-icon-large"><AppIcon name="freezer" :size="30" /></div>
          <div class="freezer-info">
            <h2 class="freezer-name">{{ strain.activeFreezer?.name }}</h2>
            <div class="freezer-meta">
              <span class="meta-badge">{{ strain.activeFreezer?.model }}</span>
              <span class="meta-text">{{ strain.activeFreezer?.location }}</span>
            </div>
            <div class="freezer-stats">
              {{ t('strain.freezer.stats', { shelves: strain.activeFreezer?.shelves.length ?? 0, cabinets: getTotalCabinets(), drawers: getTotalDrawers(), positions: totalPositions }) }}
            </div>
          </div>
        </div>
        <div class="header-actions">
          <button type="button" class="btn-edit" @click="editFreezer">
            {{ t('strain.freezer.edit_btn') }}
          </button>
          <button type="button" class="btn-add-shelf" @click="addShelf">
            {{ t('strain.freezer.add_shelf_btn') }}
          </button>
        </div>
      </div>

      <!-- 平铺视图内容 -->
      <div class="grid-view">
        <!-- 层级导航 -->
        <div class="level-navigation">
          <button
            type="button"
            class="nav-btn"
            :class="{ active: currentLevel === 'shelf' }"
            @click="navigateToLevel('shelf')"
          >
            {{ selectedShelf ? selectedShelf.name : t('strain.freezer.level_shelf') }}
          </button>
          <button
            type="button"
            v-if="selectedShelf"
            class="nav-btn"
            :class="{ active: currentLevel === 'cabinet' }"
            @click="navigateToLevel('cabinet')"
          >
            {{ selectedCabinet ? selectedCabinet.name : t('strain.freezer.level_cabinet') }}
          </button>
          <button
            type="button"
            v-if="selectedCabinet"
            class="nav-btn"
            :class="{ active: currentLevel === 'drawer' }"
            @click="navigateToLevel('drawer')"
          >
            {{ selectedDrawer ? selectedDrawer.name : t('strain.freezer.level_drawer') }}
          </button>
          <button
            type="button"
            v-if="selectedDrawer"
            class="nav-btn"
            :class="{ active: currentLevel === 'box' }"
            @click="navigateToLevel('box')"
          >
            {{ t('strain.freezer.level_box') }}
          </button>
        </div>

        <!-- 显示当前层级内容 -->
        <div class="level-content">
          <!-- 层级别 -->
          <div v-if="currentLevel === 'shelf'" class="shelves-grid">
            <div
              v-for="shelf in (strain.activeFreezer?.shelves || [])"
              :key="shelf.id"
              class="shelf-card"
              :class="{ selected: selectedShelf?.id === shelf.id }"
              @click="selectShelf(shelf)"
            >
              <!-- 缩略图：展示柜的矩阵（每格显示该柜的抽屉使用填充度） -->
              <div class="thumbnail">
                <div class="thumbnail-grid cabinet-matrix-grid" 
                  :style="{ gridTemplateColumns: `repeat(${Math.min(shelf.cabinets.length, 8)}, 1fr)` }">
                  <div
                    v-for="cabinet in shelf.cabinets.slice(0, 20)"
                    :key="cabinet.id"
                    class="matrix-cell group-cell"
                    :title="`${cabinet.name}: ${getCabinetUsage(shelf.id, cabinet)}% 已用 (${getDrawerCount(cabinet)} 抽屉)`"
                  >
                    <div class="battery-container">
                      <div v-for="drawer in (cabinet.drawers || [])" :key="drawer.id" class="battery-slot">
                        <div 
                          class="battery-fill"
                          :class="getUsageLevel(getDrawerUsage(shelf.id, cabinet.id, drawer))"
                          :style="{ height: `${getSteppedUsage(getDrawerUsage(shelf.id, cabinet.id, drawer))}%` }"
                        ></div>
                      </div>
                    </div>
                  </div>
                </div>
                <div v-if="shelf.cabinets.length > 20" class="thumb-more">
                  +{{ shelf.cabinets.length - 20 }} 柜
                </div>
              </div>
              
              <div class="card-info">
                <div class="card-title">{{ shelf.name }}</div>
                <div class="card-stats">
                  {{ shelf.cabinets.length }} 柜 ·
                  {{ getCabinetStats(shelf) }} ·
                  <span class="usage-badge" :class="getUsageLevel(getShelfUsage(shelf))">
                    {{ Math.round(getShelfUsage(shelf)) }}% 已用
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- 柜级别 -->
          <div v-else-if="currentLevel === 'cabinet' && selectedShelf" class="cabinets-grid">
            <div
              v-for="cabinet in selectedShelf.cabinets"
              :key="cabinet.id"
              class="cabinet-card"
              :class="{ selected: selectedCabinet?.id === cabinet.id }"
              @click="selectCabinet(cabinet)"
            >
              <!-- 缩略图：展示抽屉的矩阵（每格显示该抽屉的使用填充度） -->
              <div class="thumbnail">
                <div class="thumbnail-grid drawer-matrix-grid"
                  :style="{ gridTemplateColumns: `repeat(${Math.min((cabinet.drawers || []).length, 8)}, 1fr)` }">
                  <div
                    v-for="drawer in (cabinet.drawers || []).slice(0, 20)"
                    :key="drawer.id"
                    class="matrix-cell group-cell"
                    :title="`${drawer.name}: ${getDrawerUsage(selectedShelf.id, cabinet.id, drawer)}% 已用 (${(drawer.boxes || []).length} 盒)`"
                  >
                    <div class="battery-container">
                      <div v-for="box in (drawer.boxes || [])" :key="box.id" class="battery-slot">
                        <div 
                          class="battery-fill"
                          :class="getUsageLevel(getBoxUsage(selectedShelf.id, cabinet.id, drawer.id, box))"
                          :style="{ height: `${getSteppedUsage(getBoxUsage(selectedShelf.id, cabinet.id, drawer.id, box))}%` }"
                        ></div>
                      </div>
                    </div>
                  </div>
                </div>
                <div v-if="(cabinet.drawers || []).length > 20" class="thumb-more">
                  +{{ (cabinet.drawers || []).length - 20 }} 抽屉
                </div>
              </div>
              
              <div class="card-info">
                <div v-if="editingCabinetId === cabinet.id" class="inline-rename-row" @click.stop>
                  <input
                    v-model="editingCabinetName"
                    type="text"
                    class="inline-rename-input"
                    maxlength="32"
                    @keydown.enter="saveCabinetRename(cabinet, $event)"
                  />
                  <button
                    type="button"
                    class="inline-rename-btn"
                    @click.stop="saveCabinetRename(cabinet)"
                  >
                    保存
                  </button>
                  <button
                    type="button"
                    class="inline-rename-cancel"
                    @click.stop="cancelCabinetRename"
                  >
                    取消
                  </button>
                </div>
                <div v-else class="card-title inline-title-bar">
                  <span>{{ cabinet.name }}</span>
                  <button
                    type="button"
                    class="inline-edit-trigger"
                    @click.stop="startCabinetRename(cabinet)"
                  >
                    改名
                  </button>
                </div>
                <div class="card-stats">
                  {{ cabinet.drawers.length }} 抽屉 ·
                  <span class="usage-badge" :class="getUsageLevel(getCabinetUsage(selectedShelf.id, cabinet))">
                    {{ Math.round(getCabinetUsage(selectedShelf.id, cabinet)) }}% 已用
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- 抽屉级别 -->
          <div v-else-if="currentLevel === 'drawer' && selectedCabinet && selectedShelf" class="drawers-grid">
            <div
              v-for="drawer in (selectedCabinet.drawers || [])"
              :key="drawer.id"
              class="drawer-card"
              :class="{ selected: selectedDrawer?.id === drawer.id }"
              @click="selectDrawer(drawer)"
            >
              <!-- 缩略图：展示冻存盒的矩阵（每格显示该盒的真实位置点阵） -->
              <div class="thumbnail">
                <div v-if="(drawer.boxes || []).length > 0" 
                  class="thumbnail-grid box-matrix-grid"
                  :style="{ gridTemplateColumns: `repeat(${Math.min((drawer.boxes || []).length, 8)}, 1fr)` }">
                  <div
                    v-for="box in (drawer.boxes || []).slice(0, 20)"
                    :key="box.id"
                    class="matrix-cell box-cell"
                    :class="{ 'has-data': getBoxUsage(selectedShelf?.id || '', selectedCabinet?.id || '', drawer.id, box) > 0 }"
                    :title="`${box.name}: ${getBoxUsage(selectedShelf?.id || '', selectedCabinet?.id || '', drawer.id, box)}% 已用 (${box.rows}×${box.cols})`"
                  >
                    <div 
                      class="cell-position-grid" 
                      :style="{ 
                        gridTemplateColumns: `repeat(${box.cols}, 1fr)`,
                        gridTemplateRows: `repeat(${box.rows}, 1fr)`
                      }"
                    >
                      <div
                        v-for="pos in box.positions"
                        :key="pos.label"
                        class="pos-dot"
                        :class="{ 'pos-occupied': pos.occupied }"
                      ></div>
                    </div>
                  </div>
                </div>
                <div v-if="(drawer.boxes || []).length > 20" class="thumb-more">
                  +{{ (drawer.boxes || []).length - 20 }} 盒
                </div>
                <div v-if="(drawer.boxes || []).length === 0" class="thumb-empty">
                  无冻存盒
                </div>
              </div>
              
              <div class="card-info">
                <div class="card-title">{{ drawer.name }}</div>
                <div class="card-stats">
                  {{ (drawer.boxes || []).length }} 冻存盒 ·
                  <span class="usage-badge" :class="getUsageLevel(getDrawerUsage(selectedShelf?.id || '', selectedCabinet?.id || '', drawer))">
                    {{ Math.round(getDrawerUsage(selectedShelf?.id || '', selectedCabinet?.id || '', drawer)) }}% 已用
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- 冻存盒级别：标签页式布局 -->
          <div v-else-if="currentLevel === 'box' && selectedDrawer && selectedCabinet && selectedShelf" class="boxes-view">
            <!-- 冻存盒标签页 -->
            <div class="box-tabs">
              <button
                type="button"
                v-for="box in (selectedDrawer.boxes || [])"
                :key="box.id"
                class="box-tab"
                :class="{ active: activeBoxId === box.id }"
                @click="activeBoxId = box.id"
              >
                <!-- 缩略图：展示位置网格映射 -->
                <div 
                  class="box-thumb-preview" 
                  :style="{ 
                    gridTemplateColumns: `repeat(${box.cols}, 1fr)`,
                    gridTemplateRows: `repeat(${box.rows}, 1fr)`
                  }"
                >
                  <div
                    v-for="pos in box.positions"
                    :key="pos.label"
                    class="pos-thumb-pixel"
                    :class="{ 'pos-thumb-occupied': pos.occupied }"
                  ></div>
                </div>
                <span class="box-tab-name">{{ box.name }}</span>
                <span class="box-tab-spec">{{ box.rows }}×{{ box.cols }}</span>
              </button>
            </div>
            
            <!-- 当前选中的冻存盒详情 -->
            <div v-if="activeBox" class="active-box-container">
              <div class="box-header">
                <div v-if="editingBoxId === activeBox.id" class="inline-rename-row">
                  <input
                    v-model="editingBoxName"
                    type="text"
                    class="inline-rename-input"
                    maxlength="32"
                    @keydown.enter="saveBoxRename(activeBox, $event)"
                  />
                  <button
                    type="button"
                    class="inline-rename-btn"
                    @click="saveBoxRename(activeBox)"
                  >
                    保存
                  </button>
                  <button
                    type="button"
                    class="inline-rename-cancel"
                    @click="cancelBoxRename"
                  >
                    取消
                  </button>
                </div>
                <div v-else class="inline-title-bar">
                  <h3 class="box-name">{{ activeBox.name }}</h3>
                  <button
                    type="button"
                    class="inline-edit-trigger"
                    @click="startBoxRename(activeBox)"
                  >
                    修改盒号
                  </button>
                  <button
                    type="button"
                    class="inline-edit-trigger"
                    data-testid="freezer2d-move-box-btn"
                    @click="requestMoveSingleBox(activeBox)"
                  >
                    挪走此盒
                  </button>
                </div>
                <div class="box-header-stats">
                  <span class="box-spec">{{ activeBox.rows }} × {{ activeBox.cols }} ({{ activeBox.rows * activeBox.cols }}位)</span>
                  <span class="usage-badge" :class="getUsageLevel(getBoxUsage(selectedShelf?.id, selectedCabinet?.id, selectedDrawer?.id, activeBox))">
                    {{ Math.round(getBoxUsage(selectedShelf?.id, selectedCabinet?.id, selectedDrawer?.id, activeBox)) }}% 已用 ({{ activeBox ? getBoxUsedCount(activeBox) : 0 }}/{{ activeBox?.rows ? activeBox.rows * activeBox.cols : 0 }})
                  </span>
                </div>
              </div>
              
              <div class="box-main-content">
                <!-- 左侧：实时预览面板 -->
                <div class="sample-quick-preview">
                  <div v-if="hoveredSample" :key="hoveredSample.id" class="preview-card">
                    <div class="preview-header">
                      <span class="preview-type-tag" :class="hoveredSample.sampleType.toLowerCase()">{{ hoveredSample.sampleType }}</span>
                      <span class="preview-seq-tag" :class="hoveredSample.sequenceType.toLowerCase()">{{ hoveredSample.sequenceType }}</span>
                    </div>
                    <h4 class="preview-name">{{ hoveredSample.name }}</h4>
                    
                    <div class="preview-main-scroll">
                      <div class="preview-details">
                        <div class="p-detail-item">
                          <span class="p-label">{{ t('strain.freezer.preview_accession') }}</span>
                          <span class="p-value">{{ hoveredSample.accession || 'N/A' }}</span>
                        </div>
                        <div class="p-detail-item">
                          <span class="p-label">{{ t('strain.freezer.preview_species') }}</span>
                          <span class="p-value">{{ hoveredSample.species || t('strain.freezer.preview_unknown') }}</span>
                        </div>
                        <div class="p-detail-item">
                          <span class="p-label">{{ t('strain.freezer.preview_position') }}</span>
                          <span class="p-value-pos">{{ hoveredSample.position }}</span>
                        </div>
                      </div>

                      <!-- 动态元数据展示 -->
                      <div class="preview-metadata-section">
                        <h5 class="section-title">{{ t('strain.freezer.preview_metadata') }}</h5>
                        <div class="p-meta-grid">
                          <div v-for="(val, key) in getFilteredMetadata(hoveredSample.metadata)" :key="key" class="p-meta-item">
                            <span class="p-meta-label">{{ translateMetadataKey(String(key)) }}</span>
                            <span class="p-meta-value">{{ val }}</span>
                          </div>
                        </div>
                      </div>
                    </div>

                    <div class="preview-hint">{{ t('strain.freezer.preview_click_hint') }}</div>
                  </div>
                  <div v-else class="preview-placeholder">
                    <div class="ph-icon"><AppIcon name="hover-preview" :size="36" /></div>
                    <p>{{ t('strain.freezer.preview_hover_hint') }}</p>
                  </div>
                </div>

                <!-- 右侧：冻存网格 -->
                <div class="box-grid-area" @mousedown.self="clearSelection" @mouseleave="handleGlobalMouseUp">
                  <div 
                    class="box-grid" 
                    :style="{
                      gridTemplateColumns: `repeat(${activeBox.cols}, 1fr)`
                    }"
                    @mouseup="handleGlobalMouseUp"
                  >
                    <div
                      v-for="(pos, idx) in activeBox.positions"
                      :key="pos.label"
                      class="position-cell"
                      :class="{ 
                        occupied: pos.occupied,
                        selected: selectedIndices.has(Number(idx))
                      }"
                      @mousedown="handlePositionMouseDown(Number(idx), pos)"
                      @mouseenter="handlePositionMouseEnter(Number(idx), pos)"
                      @click="handlePositionLeftClick(pos, activeBox)"
                    >
                      <div class="pos-label">{{ pos.label }}</div>
                      <div v-if="pos.occupied" class="pos-indicator"></div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 样本录入对话框 -->
    <SampleEntryDialog
      v-if="showEntryDialog && entryPosition"
      :key="`${entryPosition.boxId}_${entryPosition.position}`"
      :freezer-id="entryPosition.freezerId"
      :shelf-id="entryPosition.shelfId"
      :cabinet-id="entryPosition.cabinetId"
      :drawer-id="entryPosition.drawerId"
      :box-id="entryPosition.boxId"
      :position="entryPosition.position"
      :selected-positions="entryPosition.selectedPositions"
      @close="showEntryDialog = false"
      @saved="handleSampleSaved"
    />

    <!-- 编辑冰箱对话框 -->
    <EditFreezerDialog
      v-if="showEditDialog && strain.activeFreezer"
      :freezer="strain.activeFreezer"
      @close="showEditDialog = false"
      @updated="handleFreezerUpdated"
    />
  </div>
</template>


<script setup lang="ts">
import type { BoxLocationRef } from '../../bridge/domains/biobankPreservation'
import type { FreezerBox } from '../../stores/strain/types'
import AppIcon from '../common/AppIcon.vue'
import SampleEntryDialog from './SampleEntryDialog.vue'
import EditFreezerDialog from './EditFreezerDialog.vue'
import { useFreezerDetail } from './freezer/useFreezerDetail'

const emit = defineEmits<{
  (e: 'requestMoveBoxes', boxes: BoxLocationRef[]): void
}>()

const {
  t, strain, currentLevel, selectedShelf, selectedCabinet, selectedDrawer, activeBoxId,
  showEntryDialog, showEditDialog, hoveredSample, entryPosition,
  selectedIndices, totalPositions, activeBox,
  getTotalCabinets, getTotalDrawers, getCabinetStats, getDrawerCount,
  getShelfUsage, getCabinetUsage, getDrawerUsage, getBoxUsage, getBoxUsedCount,
  getSteppedUsage, getUsageLevel, selectShelf, selectCabinet, selectDrawer,
  getFilteredMetadata, translateMetadataKey, navigateToLevel,
  handlePositionLeftClick, handlePositionMouseDown, handlePositionMouseEnter,
  handleGlobalMouseUp, clearSelection, handleSampleSaved,
  editFreezer, handleFreezerUpdated, addShelf, focusLocation,
  editingCabinetId, editingCabinetName, startCabinetRename, saveCabinetRename, cancelCabinetRename,
  editingBoxId, editingBoxName, startBoxRename, saveBoxRename, cancelBoxRename,
} = useFreezerDetail()

function requestMoveSingleBox(box: FreezerBox): void {
  if (!strain.activeFreezer || !selectedShelf.value || !selectedCabinet.value || !selectedDrawer.value) {
    return
  }
  emit('requestMoveBoxes', [
    {
      freezer_id: strain.activeFreezer.id,
      shelf_id: selectedShelf.value.id,
      cabinet_id: selectedCabinet.value.id,
      drawer_id: selectedDrawer.value.id,
      box_id: box.id,
    },
  ])
}

defineExpose({ focusLocation })
</script>

<style scoped src="./freezer/freezerDetail.css"></style>

<style scoped>
.empty-icon,
.freezer-icon-large,
.ph-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.empty-icon,
.ph-icon {
  color: #64748b;
}

.freezer-icon-large {
  width: 52px;
  height: 52px;
  border-radius: 14px;
  background: #eff6ff;
  color: #2563eb;
}

.inline-title-bar,
.inline-rename-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.inline-edit-trigger,
.inline-rename-btn,
.inline-rename-cancel {
  padding: 2px 8px;
  border-radius: 6px;
  font-size: 0.72rem;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
}

.inline-rename-btn {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
}

.inline-rename-input {
  height: 26px;
  padding: 0 8px;
  border: 1px solid #93c5fd;
  border-radius: 6px;
  font-size: 0.8rem;
  min-width: 110px;
}
</style>
