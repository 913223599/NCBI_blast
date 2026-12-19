<script setup lang="ts">
/**
 * MoveBoxesModal - 物理冻存盒挪盒与互换位置弹窗
 * 支持单盒/多盒从原架层抽屉取出，迁移或互换至同冰箱/跨冰箱指定空槽位，严格保留逻辑编号。
 */
import { nextTick, onActivated, onMounted, ref, watch } from 'vue'
import type { BoxLocationRef } from '../../bridge/domains/biobankPreservation'
import { safeCloseDialog, safeShowModal } from '../../utils/dialogHelper'
import { useMoveBoxesModal } from './freezer/useMoveBoxesModal'

const props = withDefaults(
  defineProps<{
    open: boolean
    initialBoxes?: BoxLocationRef[]
    initialFreezerId?: string | null
  }>(),
  {
    initialBoxes: () => [],
    initialFreezerId: null,
  },
)

const emit = defineEmits<{
  (e: 'close'): void
}>()

const dialogRef = ref<HTMLDialogElement | null>(null)

const {
  strain,
  filterFreezerId,
  filterCabinetId,
  filterKeyword,
  onlyOccupiedSource,
  selectedSourceKeys,
  batchTargetFreezerId,
  batchTargetShelfId,
  batchTargetCabinetId,
  batchTargetDrawerId,
  targetBySourceKey,
  moveMode,
  loadingPreview,
  committing,
  previewResult,
  commitResult,
  previewError,
  sourceCabinetOptions,
  pendingUnplacedCount,
  hasUnplacedInSelection,
  filteredSourceBoxes,
  selectedSourceEntries,
  batchTargetShelves,
  batchTargetCabinets,
  batchTargetDrawers,
  previewItemBySourceKey,
  canConfirmMove,
  getFreezerShelves,
  getShelfCabinets,
  getCabinetDrawers,
  getDrawerBoxes,
  isSameBoxRef,
  toggleSourceSelection,
  selectAllFilteredSources,
  selectAllPendingUnplacedSources,
  invertFilteredSources,
  clearSelectedSources,
  handleBatchFreezerChange,
  handleBatchShelfChange,
  handleBatchCabinetChange,
  autoAssignTargets,
  updateRowTargetFreezer,
  updateRowTargetShelf,
  updateRowTargetCabinet,
  updateRowTargetDrawer,
  updateRowTargetBox,
  switchToSwapMode,
  runPreview,
  handleConfirmMove,
  launchTourToMovedBoxes,
} = useMoveBoxesModal({
  getOpen: () => props.open,
  getInitialBoxes: () => props.initialBoxes,
  getInitialFreezerId: () => props.initialFreezerId,
  onClose: () => emit('close'),
})

function syncDialogVisibility(isOpen: boolean): void {
  const dlg = dialogRef.value
  if (!dlg) return
  if (isOpen) {
    safeShowModal(dlg)
  } else {
    safeCloseDialog(dlg)
  }
}

function handleBackdropFallbackClick(event: MouseEvent): void {
  const dlg = dialogRef.value
  if (!dlg || event.target !== dlg) return
  if (!('closedBy' in HTMLDialogElement.prototype)) {
    emit('close')
  }
}

function handleDialogCancel(event: Event): void {
  event.preventDefault()
  emit('close')
}

watch(
  () => props.open,
  (isOpen) => {
    void nextTick(() => {
      syncDialogVisibility(isOpen)
    })
  },
)

onMounted(() => {
  if (props.open) {
    syncDialogVisibility(true)
  }
})

onActivated(() => {
  if (props.open) {
    syncDialogVisibility(true)
  }
})
</script>

<template>
  <dialog
    ref="dialogRef"
    class="move-boxes-dialog"
    closedby="any"
    aria-labelledby="move-boxes-title"
    data-testid="move-boxes-modal"
    @cancel="handleDialogCancel"
    @click="handleBackdropFallbackClick"
  >
    <div class="move-dialog-card">
      <header class="move-dialog-header">
        <div>
          <h3 id="move-boxes-title" class="move-dialog-title">冻存盒挪盒整理</h3>
          <p class="move-dialog-subtitle">
            支持单盒或批量多盒取出换位（可跨层/跨架/跨冰箱）；仅迁移物理槽位，保留菌株逻辑编号与孔位坐标。
          </p>
        </div>
        <button
          type="button"
          class="move-close-btn"
          aria-label="关闭窗口"
          data-testid="move-boxes-close-btn"
          @click="emit('close')"
        >
          关闭
        </button>
      </header>

      <div class="move-dialog-body">
        <div v-if="strain.freezers.length === 0" class="move-empty-banner">
          暂无物理冰箱拓扑，请先在保藏模块添加冰箱后再执行挪盒操作。
        </div>

        <template v-else>
          <!-- 步骤 1：选择待挪出的源冻存盒 -->
          <section class="move-section" aria-label="选择要取出的冻存盒">
            <div class="section-head">
              <div class="section-title-group">
                <span class="step-badge">1</span>
                <h4>选择待挪出冻存盒</h4>
                <span class="picked-badge" data-testid="move-selected-count-badge">
                  已选 {{ selectedSourceKeys.length }} 盒
                </span>
              </div>
              <div class="quick-actions-row">
                <button
                  type="button"
                  class="btn-mini"
                  data-testid="move-select-all-source-btn"
                  :disabled="filteredSourceBoxes.length === 0"
                  @click="selectAllFilteredSources"
                >
                  全选筛选 ({{ filteredSourceBoxes.length }})
                </button>
                <button
                  type="button"
                  class="btn-mini"
                  data-testid="move-invert-source-btn"
                  :disabled="filteredSourceBoxes.length === 0"
                  @click="invertFilteredSources"
                >
                  反选
                </button>
                <button
                  v-if="selectedSourceKeys.length > 0"
                  type="button"
                  class="btn-mini subtle"
                  data-testid="move-clear-source-btn"
                  @click="clearSelectedSources"
                >
                  清空已选
                </button>
              </div>
            </div>

            <div class="filter-bar">
              <select
                v-model="filterFreezerId"
                class="wb-select"
                aria-label="按冰箱筛选源盒"
                data-testid="move-filter-freezer"
                @change="filterCabinetId = ''"
              >
                <option value="">全部冰箱</option>
                <option v-for="f in strain.freezers" :key="f.id" :value="f.id">
                  {{ f.name }}
                </option>
              </select>

              <select
                v-model="filterCabinetId"
                class="wb-select"
                aria-label="按冻存架筛选源盒"
                data-testid="move-filter-cabinet"
              >
                <option value="">全部冻存架</option>
                <option v-for="cab in sourceCabinetOptions" :key="cab.id" :value="cab.id">
                  {{ cab.label }}
                </option>
              </select>

              <input
                v-model="filterKeyword"
                type="text"
                class="wb-input keyword-input"
                placeholder="搜索盒号/架名/抽屉名（支持 Shift 连选）"
                data-testid="move-filter-keyword"
              />

              <label class="inline-check">
                <input
                  v-model="onlyOccupiedSource"
                  type="checkbox"
                  data-testid="move-only-occupied-checkbox"
                />
                <span>仅显示有样本实体盒</span>
              </label>
            </div>

            <div v-if="pendingUnplacedCount > 0" class="pending-unplaced-banner" data-testid="move-pending-unplaced-banner">
              <span>检测到 <strong>{{ pendingUnplacedCount }}</strong> 个已申领属新增冻存盒待手动放入冰箱空槽位。</span>
              <button
                type="button"
                class="btn-mini is-accent"
                data-testid="move-select-pending-unplaced-btn"
                @click="selectAllPendingUnplacedSources"
              >
                一键勾选待放新盒 ({{ pendingUnplacedCount }})
              </button>
            </div>

            <div class="source-list-wrap" data-testid="move-source-list">
              <div
                v-for="item in filteredSourceBoxes"
                :key="item.key"
                class="source-box-row"
                :class="{
                  'is-selected': selectedSourceKeys.includes(item.key),
                  'is-empty': item.kind === 'physical' && item.occupiedCount === 0 && item.sampleCount === 0,
                  'is-unplaced-new': item.kind === 'unplaced_new',
                }"
                :data-testid="
                  item.kind === 'unplaced_new'
                    ? `move-source-row-unplaced-${item.boxName}`
                    : `move-source-row-${item.ref.box_id}`
                "
                @click="toggleSourceSelection(item.key, $event)"
              >
                <input
                  type="checkbox"
                  :checked="selectedSourceKeys.includes(item.key)"
                  :data-testid="
                    item.kind === 'unplaced_new'
                      ? `move-source-check-unplaced-${item.boxName}`
                      : `move-source-check-${item.ref.box_id}`
                  "
                  @click.stop="toggleSourceSelection(item.key, $event)"
                />
                <span class="box-code-pill">{{ item.boxName }}</span>
                <span v-if="item.kind === 'unplaced_new'" class="unplaced-new-pill">新增待放</span>
                <span class="box-path-text">
                  {{
                    item.kind === 'unplaced_new'
                      ? item.pathDisplay
                      : `${item.freezerName} / ${item.shelfName} / ${item.cabinetName} / ${item.drawerName}`
                  }}
                </span>
                <span class="box-stats-pill">
                  {{
                    item.kind === 'unplaced_new'
                      ? `${item.sampleCount} 株 · ${item.occupiedCount} 管`
                      : `${item.sampleCount} 株 · ${item.occupiedCount}/${item.totalCount} 孔`
                  }}
                </span>
              </div>

              <div v-if="filteredSourceBoxes.length === 0" class="empty-tip">
                当前筛选条件下暂无符合要求的冻存盒；可取消“仅显示有样本实体盒”查看空盒位。
              </div>
            </div>
          </section>

          <!-- 步骤 2：目标位置分配与预检确认 -->
          <section class="move-section" aria-label="配置目标位置与冲突预检">
            <div class="section-head">
              <div class="section-title-group">
                <span class="step-badge">2</span>
                <h4>目标新位置与分配方式</h4>
                <span v-if="moveMode === 'swap'" class="mode-swap-tag">互换位置模式</span>
              </div>
              <div class="quick-actions-row">
                <button
                  v-if="selectedSourceKeys.length === 1 && !hasUnplacedInSelection && (previewResult?.can_swap || moveMode === 'swap')"
                  type="button"
                  class="btn-mini"
                  :class="{ 'is-active': moveMode === 'swap' }"
                  data-testid="move-toggle-swap-btn"
                  @click="switchToSwapMode"
                >
                  {{ moveMode === 'swap' ? '切回普通挪入' : '改为互换两盒位置' }}
                </button>
                <button
                  type="button"
                  class="btn-mini"
                  :disabled="selectedSourceKeys.length === 0 || loadingPreview"
                  data-testid="move-refresh-preview-btn"
                  @click="runPreview"
                >
                  {{ loadingPreview ? '校验中...' : '重新校验' }}
                </button>
              </div>
            </div>

            <!-- 批量目标级联快选 -->
            <div class="batch-target-bar">
              <span class="bar-label">目标区域快选：</span>
              <select
                class="wb-select"
                :value="batchTargetFreezerId"
                aria-label="目标冰箱"
                data-testid="move-target-batch-freezer"
                @change="handleBatchFreezerChange(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="f in strain.freezers" :key="f.id" :value="f.id">
                  {{ f.name }}
                </option>
              </select>
              <select
                class="wb-select"
                :value="batchTargetShelfId"
                aria-label="目标层"
                data-testid="move-target-batch-shelf"
                @change="handleBatchShelfChange(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="s in batchTargetShelves" :key="s.id" :value="s.id">
                  {{ s.name }}
                </option>
              </select>
              <select
                class="wb-select"
                :value="batchTargetCabinetId"
                aria-label="目标冻存架"
                data-testid="move-target-batch-cabinet"
                @change="handleBatchCabinetChange(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="c in batchTargetCabinets" :key="c.id" :value="c.id">
                  {{ c.name }}
                </option>
              </select>
              <select
                v-model="batchTargetDrawerId"
                class="wb-select"
                aria-label="目标起始抽屉"
                data-testid="move-target-batch-drawer"
              >
                <option value="">整架顺延</option>
                <option v-for="d in batchTargetDrawers" :key="d.id" :value="d.id">
                  {{ d.name }}
                </option>
              </select>
              <button
                type="button"
                class="btn-auto-assign"
                data-testid="move-auto-assign-btn"
                :disabled="selectedSourceKeys.length === 0"
                @click="autoAssignTargets(true)"
              >
                顺序分配至空槽位
              </button>
            </div>

            <!-- 逐盒映射表 -->
            <div v-if="selectedSourceEntries.length > 0" class="target-mapping-wrap">
              <table class="mapping-table" data-testid="move-mapping-table">
                <thead>
                  <tr>
                    <th>待取出源盒</th>
                    <th>目标冰箱 / 层</th>
                    <th>目标冻存架</th>
                    <th>目标抽屉 / 盒槽</th>
                    <th>状态校验</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="src in selectedSourceEntries"
                    :key="src.key"
                    :class="{
                      'conflict-row': Boolean(
                        previewItemBySourceKey[src.key]?.conflict ||
                        (targetBySourceKey[src.key] && isSameBoxRef(src.ref, targetBySourceKey[src.key]!)),
                      ),
                    }"
                  >
                    <td>
                      <div class="src-cell-main">
                        <strong class="mono">{{ src.boxName }}</strong>
                        <span v-if="src.kind === 'unplaced_new'" class="unplaced-new-pill">新增待放</span>
                        <span class="src-cell-meta">{{ src.sampleCount }} 株 · {{ src.occupiedCount }} 管</span>
                      </div>
                      <div class="src-cell-sub">
                        {{
                          src.kind === 'unplaced_new'
                            ? src.pathDisplay
                            : `${src.freezerName} · ${src.cabinetName} · ${src.drawerName}`
                        }}
                      </div>
                    </td>

                    <template v-if="targetBySourceKey[src.key]">
                      <td>
                        <div class="pair-select-col">
                          <select
                            class="wb-select-sm"
                            :value="targetBySourceKey[src.key]!.freezer_id"
                            @change="updateRowTargetFreezer(src.key, ($event.target as HTMLSelectElement).value)"
                          >
                            <option v-for="f in strain.freezers" :key="f.id" :value="f.id">
                              {{ f.name }}
                            </option>
                          </select>
                          <select
                            class="wb-select-sm"
                            :value="targetBySourceKey[src.key]!.shelf_id"
                            @change="updateRowTargetShelf(src.key, ($event.target as HTMLSelectElement).value)"
                          >
                            <option
                              v-for="s in getFreezerShelves(targetBySourceKey[src.key]!.freezer_id)"
                              :key="s.id"
                              :value="s.id"
                            >
                              {{ s.name }}
                            </option>
                          </select>
                        </div>
                      </td>

                      <td>
                        <select
                          class="wb-select-sm"
                          :value="targetBySourceKey[src.key]!.cabinet_id"
                          @change="updateRowTargetCabinet(src.key, ($event.target as HTMLSelectElement).value)"
                        >
                          <option
                            v-for="c in getShelfCabinets(targetBySourceKey[src.key]!.freezer_id, targetBySourceKey[src.key]!.shelf_id)"
                            :key="c.id"
                            :value="c.id"
                          >
                            {{ c.name }}
                          </option>
                        </select>
                      </td>

                      <td>
                        <div class="pair-select-col">
                          <select
                            class="wb-select-sm"
                            :value="targetBySourceKey[src.key]!.drawer_id"
                            @change="updateRowTargetDrawer(src.key, ($event.target as HTMLSelectElement).value)"
                          >
                            <option
                              v-for="d in getCabinetDrawers(targetBySourceKey[src.key]!.freezer_id, targetBySourceKey[src.key]!.shelf_id, targetBySourceKey[src.key]!.cabinet_id)"
                              :key="d.id"
                              :value="d.id"
                            >
                              {{ d.name }}
                            </option>
                          </select>
                          <select
                            class="wb-select-sm"
                            :data-testid="`move-row-target-box-${src.ref.box_id}`"
                            :value="targetBySourceKey[src.key]!.box_id"
                            @change="updateRowTargetBox(src.key, ($event.target as HTMLSelectElement).value)"
                          >
                            <option
                              v-for="bx in getDrawerBoxes(targetBySourceKey[src.key]!.freezer_id, targetBySourceKey[src.key]!.shelf_id, targetBySourceKey[src.key]!.cabinet_id, targetBySourceKey[src.key]!.drawer_id)"
                              :key="bx.id"
                              :value="bx.id"
                            >
                              {{ bx.name }} ({{ bx.occupiedCount > 0 ? `已占${bx.occupiedCount}孔` : '空槽位' }})
                            </option>
                          </select>
                        </div>
                      </td>
                    </template>
                    <template v-else>
                      <td colspan="3" class="empty-cell">请点击“顺序分配至空槽位”分配目标</td>
                    </template>

                    <td>
                      <template v-if="previewItemBySourceKey[src.key]">
                        <span
                          v-if="previewItemBySourceKey[src.key]!.conflict"
                          class="status-tag err"
                          :title="previewItemBySourceKey[src.key]!.conflict_reason || ''"
                        >
                          {{ previewItemBySourceKey[src.key]!.conflict_reason || '位置冲突' }}
                        </span>
                        <span v-else-if="moveMode === 'swap'" class="status-tag swap">
                          与 {{ previewItemBySourceKey[src.key]!.target_box_name }} 互换
                        </span>
                        <span v-else-if="src.kind === 'unplaced_new'" class="status-tag ok">
                          就绪（写入目标空槽）
                        </span>
                        <span v-else class="status-tag ok">
                          就绪（原槽复原为 {{ previewItemBySourceKey[src.key]!.source_reset_name || '空槽' }}）
                        </span>
                      </template>
                      <span v-else class="status-tag info">待校验</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-else class="empty-tip">
              请先在上方勾选 1 个或多个需要挪出的冻存盒。
            </div>

            <div v-if="previewError" class="warn-box" data-testid="move-error-banner">
              {{ previewError }}
            </div>

            <div
              v-else-if="previewResult && previewResult.warnings && previewResult.warnings.length > 0"
              class="warn-box"
              data-testid="move-warning-banner"
            >
              <div v-for="(warn, idx) in previewResult.warnings" :key="idx">{{ warn }}</div>
            </div>

            <div v-else-if="previewResult && previewResult.can_commit" class="ok-summary-bar" data-testid="move-ready-summary">
              预检通过：将{{ moveMode === 'swap' ? '互换' : '迁移' }} {{ previewResult.total_moved_boxes }} 盒（共 {{ previewResult.total_affected_records }} 株 / {{ previewResult.total_affected_tubes }} 管）。
            </div>

            <!-- 提交完成结果卡 -->
            <div v-if="commitResult" class="commit-success-card" data-testid="move-commit-success">
              <div>
                <strong>挪盒成功：已更新 {{ commitResult.moved_box_count }} 个冻存盒 / {{ commitResult.updated_record_count }} 条菌株记录</strong>
                <p class="success-sub">本地菌株台账与冰箱物理拓扑已即时同步。</p>
              </div>
              <button
                v-if="commitResult.physical_tour_stops && commitResult.physical_tour_stops.length > 0"
                type="button"
                class="wb-btn-primary"
                data-testid="move-launch-3d-tour-btn"
                @click="launchTourToMovedBoxes"
              >
                在 3D 冰箱中定位新位置
              </button>
            </div>
          </section>
        </template>
      </div>

      <footer class="move-dialog-footer">
        <button type="button" class="wb-btn-outline" @click="emit('close')">取消 / 关闭</button>
        <button
          v-if="!commitResult && strain.freezers.length > 0"
          type="button"
          class="wb-btn-primary"
          data-testid="move-confirm-btn"
          :disabled="!canConfirmMove"
          @click="handleConfirmMove"
        >
          {{ committing ? '正在执行挪盒...' : moveMode === 'swap' ? '确认互换位置' : `确认挪盒 (${selectedSourceKeys.length})` }}
        </button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.move-boxes-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  width: min(980px, 95vw);
  max-height: 90vh;
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 24px 48px rgba(15, 23, 42, 0.22);
}

.move-boxes-dialog[open] {
  display: flex;
  flex-direction: column;
}

.move-boxes-dialog::backdrop {
  background: rgba(15, 23, 42, 0.5);
  backdrop-filter: blur(2px);
}

.move-dialog-card {
  display: flex;
  flex-direction: column;
  max-height: 90vh;
  overflow: hidden;
}

.move-dialog-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding: 16px 20px;
  border-bottom: 1px solid #e2e8f0;
  background: #f8fafc;
}

.move-dialog-title {
  margin: 0;
  font-size: 1.05rem;
  font-weight: 700;
}

.move-dialog-subtitle {
  margin: 4px 0 0;
  font-size: 0.8rem;
  color: #64748b;
}

.move-close-btn {
  padding: 6px 12px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #475569;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
}

.move-dialog-body {
  flex: 1;
  overflow-y: auto;
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.move-empty-banner {
  padding: 20px;
  border-radius: 8px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
  font-size: 0.85rem;
}

.move-section {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 14px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.section-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-title-group h4 {
  margin: 0;
  font-size: 0.9rem;
  font-weight: 700;
}

.step-badge {
  width: 20px;
  height: 20px;
  border-radius: 999px;
  background: #2563eb;
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.72rem;
  font-weight: 700;
}

.picked-badge,
.mode-swap-tag {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.74rem;
  font-weight: 700;
}

.picked-badge {
  background: #dbeafe;
  color: #1d4ed8;
}

.mode-swap-tag {
  background: #fef3c7;
  color: #b45309;
}

.quick-actions-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.btn-mini,
.btn-auto-assign {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.76rem;
  font-weight: 600;
  cursor: pointer;
}

.btn-mini:hover:not(:disabled) {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.btn-mini.is-active {
  background: #d97706;
  border-color: #d97706;
  color: #ffffff;
}

.btn-mini.is-accent {
  background: #ea580c;
  border-color: #ea580c;
  color: #ffffff;
}

.btn-mini.is-accent:hover:not(:disabled) {
  background: #c2410c;
  border-color: #c2410c;
  color: #ffffff;
}

.pending-unplaced-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 12px;
  border-radius: 8px;
  border: 1px solid #fdba74;
  background: #fff7ed;
  color: #9a3412;
  font-size: 0.78rem;
}

.unplaced-new-pill {
  padding: 1px 6px;
  border-radius: 999px;
  background: #ea580c;
  color: #ffffff;
  font-size: 0.68rem;
  font-weight: 700;
  white-space: nowrap;
}

.source-box-row.is-unplaced-new {
  background: #fffaf5;
}

.btn-auto-assign {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.btn-auto-assign:hover:not(:disabled) {
  background: #dbeafe;
}

.btn-mini:disabled,
.btn-auto-assign:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.filter-bar,
.batch-target-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.bar-label {
  font-size: 0.78rem;
  font-weight: 600;
  color: #475569;
}

.wb-select,
.wb-input {
  height: 32px;
  padding: 0 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  font-size: 0.8rem;
  color: #0f172a;
}

.keyword-input {
  flex: 1;
  min-width: 180px;
}

.wb-select-sm {
  height: 28px;
  padding: 0 6px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  font-size: 0.75rem;
  max-width: 170px;
}

.inline-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  color: #475569;
  cursor: pointer;
}

.source-list-wrap {
  max-height: 190px;
  overflow-y: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.source-box-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 12px;
  border-bottom: 1px solid #e2e8f0;
  background: #ffffff;
  cursor: pointer;
  font-size: 0.8rem;
}

.source-box-row:last-child {
  border-bottom: none;
}

.source-box-row:hover {
  background: #f1f5f9;
}

.source-box-row.is-selected {
  background: #eff6ff;
}

.source-box-row.is-empty {
  color: #64748b;
}

.box-code-pill {
  padding: 2px 8px;
  border-radius: 6px;
  background: #e2e8f0;
  color: #0f172a;
  font-family: monospace;
  font-weight: 700;
  font-size: 0.76rem;
}

.source-box-row.is-selected .box-code-pill {
  background: #2563eb;
  color: #ffffff;
}

.box-path-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.box-stats-pill {
  font-size: 0.74rem;
  color: #475569;
  white-space: nowrap;
}

.target-mapping-wrap {
  max-height: 240px;
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.mapping-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.78rem;
}

.mapping-table th {
  position: sticky;
  top: 0;
  background: #f8fafc;
  color: #475569;
  text-align: left;
  padding: 8px 10px;
  border-bottom: 1px solid #e2e8f0;
  font-weight: 700;
}

.mapping-table td {
  padding: 8px 10px;
  border-bottom: 1px solid #f1f5f9;
  vertical-align: top;
}

.conflict-row {
  background: #fef2f2;
}

.pair-select-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.src-cell-main {
  display: flex;
  align-items: center;
  gap: 6px;
}

.src-cell-meta {
  font-size: 0.72rem;
  color: #64748b;
}

.src-cell-sub {
  margin-top: 2px;
  font-size: 0.72rem;
  color: #64748b;
}

.mono {
  font-family: monospace;
}

.status-tag {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.72rem;
  font-weight: 600;
}

.status-tag.ok {
  background: #dcfce7;
  color: #166534;
}

.status-tag.swap {
  background: #fef3c7;
  color: #92400e;
}

.status-tag.err {
  background: #fee2e2;
  color: #991b1b;
}

.status-tag.info {
  background: #f1f5f9;
  color: #475569;
}

.empty-tip,
.empty-cell {
  padding: 16px;
  text-align: center;
  font-size: 0.8rem;
  color: #64748b;
}

.warn-box {
  padding: 10px 12px;
  border-radius: 8px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
  font-size: 0.8rem;
}

.ok-summary-bar {
  padding: 10px 12px;
  border-radius: 8px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
  font-size: 0.8rem;
  font-weight: 600;
}

.commit-success-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
}

.success-sub {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #475569;
}

.move-dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 12px 20px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
}

.wb-btn-outline,
.wb-btn-primary {
  padding: 8px 16px;
  border-radius: 8px;
  font-size: 0.84rem;
  font-weight: 600;
  cursor: pointer;
}

.wb-btn-outline {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
}

.wb-btn-primary {
  border: 1px solid #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.wb-btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
