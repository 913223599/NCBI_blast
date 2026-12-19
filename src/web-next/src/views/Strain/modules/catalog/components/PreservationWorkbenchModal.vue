<script setup lang="ts">
/**
 * PreservationWorkbenchModal - 新规则菌毒种批量保藏与算号工作台
 */
import { computed, nextTick, onActivated, onMounted, ref, watch } from 'vue'
import { PRESERVATION_BATCH_HISTORY_LIMIT } from '../../../../../bridge/domains/biobankPreservation'
import type {
  FreezerBindingBoxOption,
  FreezerBindingCabinetOption,
  FreezerBindingDrawerOption,
  FreezerBindingShelfOption,
  ManualPhysicalBindingSpec,
  PhysicalBindingMode,
  PhysicalBoxBinding,
} from '../../../../../bridge/domains/biobankPreservation'
import OperationOverlay from '../../../../../components/common/OperationOverlay.vue'
import { safeCloseDialog, safeShowModal } from '../../../../../utils/dialogHelper'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import { handleTableCellArrowNavigation } from '../../../../../utils/tableKeyboardNav'
import { usePreservationWorkbench } from '../composables/usePreservationWorkbench'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  (e: 'close'): void
}>()

const dialogRef = ref<HTMLDialogElement | null>(null)
const planTableBodyRef = ref<HTMLElement | null>(null)

function handlePlanTableKeydown(event: KeyboardEvent): void {
  handleTableCellArrowNavigation(event, planTableBodyRef.value, { enableEnterDown: true })
}

const {
  activeTab,
  loadingPlan,
  committing,
  loadingBatches,
  retryingBatchId,
  creatingRemoteSheetKey,
  reloggingIn,
  strainConnectors,
  selectedConnectorId,
  isPhageMode,
  switchEntityType,
  syncToRemote,
  writeMode,
  refreshRemoteBeforePlan,
  remoteWarning,
  scopedRules,
  plannedItems,
  missingRemoteSheets,
  formatValidation,
  remoteCommitError,
  hasMissingGenusMatch,
  hasMissingRemoteSheet,
  hasFormatErrors,
  requiredFieldErrors,
  hasMissingRequiredFields,
  isFieldMissing,
  isPassageMissing,
  freezerOptions,
  boxBindings,
  manualPhysicalBindings,
  hasPhysicalConflict,
  lastCommitResult,
  batches,
  historyBackfillPassage,
  historyBackfillDate,
  backfillingPassageKey,
  batchInfoEditor,
  batchDefaults,
  manualForm,
  newGenusForm,
  runPlan,
  updateBoxBinding,
  updatePlannedOptimalHost,
  updatePlannedInitialHost,
  applyBatchDefaults,
  addManualDraft,
  removePlannedItem,
  handleTubeCountChange,
  clearAllPlannedItems,
  handleGenusCodeChange,
  openNewGenusCreator,
  refreshSuggestedGenusCode,
  saveNewGenusAndReplan,
  createMissingRemoteSheet,
  createMissingRemoteSheetByName,
  replanAfterConflict,
  reloginTencentDocs,
  commitPreservation,
  launchCommitTour,
  loadBatches,
  retryRemoteSync,
  copySheetTsv,
  downloadPrintPayloadJson,
  exportBatchPrintPayload,
  openLabelPrintForPayload,
  printPreservationBatch,
  backfillAllLegacyPassage,
  openBatchInfoEditor,
  closeBatchInfoEditor,
  applyBatchInfoEditorBulk,
  saveBatchInfoEditor,
} = usePreservationWorkbench(() => props.open)

function syncDialogVisibility(isOpen: boolean): void {
  if (isOpen) {
    safeShowModal(dialogRef.value)
  } else {
    safeCloseDialog(dialogRef.value, 'cancel')
  }
}

watch(
  () => props.open,
  async (val) => {
    await nextTick()
    syncDialogVisibility(val)
  },
  { immediate: true }
)

onMounted(() => {
  void nextTick(() => {
    if (props.open && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

onActivated(() => {
  void nextTick(() => {
    if (props.open && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

function handleManualEnter(ev: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(ev)) return
  ev.preventDefault()
  void addManualDraft()
}

/** 属码是否已存在于当前模式的规则列表（用于回显后端已匹配但本地规则未同步的属码） */
function isGenusRuleListed(code?: string | null): boolean {
  const target = String(code || '').trim().toUpperCase()
  if (!target) return false
  return scopedRules.value.some((r) => String(r.genus_code || '').trim().toUpperCase() === target)
}

// 生活史候选项：空值代表「未录入」，不默认猜测为烈性
const PLAN_LIFESTYLE_OPTIONS = ['烈性', '温和', '不确定', '未知'] as const

function isKnownLifestyle(val?: string | null): boolean {
  const target = String(val || '').trim()
  return PLAN_LIFESTYLE_OPTIONS.some((opt) => opt === target)
}

function formatBatchStatus(status: string): string {
  if (status === 'remote_synced') return '远端已校验同步'
  if (status === 'remote_failed') return '远端写回失败（待重试/TSV）'
  if (status === 'local_only') return '仅本地保藏'
  return '待写回远端'
}

function batchChipClass(status: string): string {
  if (status === 'remote_synced') return 'ok'
  if (status === 'remote_failed') return 'warn'
  return 'info'
}

function resolveBindingSpec(binding: PhysicalBoxBinding): ManualPhysicalBindingSpec {
  const existing = manualPhysicalBindings.value[binding.logical_box_code]
  if (existing) {
    return existing
  }
  const rawMode = String(binding.match_mode || 'auto').toLowerCase()
  let mode: PhysicalBindingMode = 'auto'
  if (rawMode === 'rack' || rawMode === 'box' || rawMode === 'logical_only') {
    mode = rawMode
  }
  return {
    mode,
    freezer_id: binding.freezer_id,
    shelf_id: binding.shelf_id,
    cabinet_id: binding.cabinet_id,
    drawer_id: binding.drawer_id,
    physical_box_id: binding.physical_box_id,
    rename_cabinet_to_genus: binding.will_rename_cabinet,
  }
}

function formatBindingModeLabel(matchMode: string): string {
  const normalized = String(matchMode || '').toLowerCase()
  if (normalized === 'logical_only') return '仅逻辑入库'
  if (normalized === 'pending_placement') return '新增待挪盒分配'
  if (normalized === 'rack' || normalized === 'auto_rack' || normalized === 'manual_rack') return '绑定冻存架'
  if (normalized === 'box' || normalized === 'auto_box' || normalized === 'manual_box') return '指定冻存盒'
  if (normalized === 'unmatched' || normalized === 'unassigned') return '未匹配物理位'
  return '自动匹配'
}

const pendingPlacementBoxCodes = computed<string[]>(() => {
  const codes = new Set<string>()
  for (const item of lastCommitResult.value?.items ?? []) {
    if (String(item.physical_binding?.match_mode || '').toLowerCase() === 'pending_placement') {
      const boxCode = String(item.physical_binding?.logical_box_code || item.box_id || '').trim().toUpperCase()
      if (boxCode) codes.add(boxCode)
    }
  }
  return Array.from(codes)
})

function getFreezerShelves(freezerId?: string | null): FreezerBindingShelfOption[] {
  if (!freezerId) return []
  return freezerOptions.value.find((f) => f.id === freezerId)?.shelves ?? []
}

function getShelfCabinets(
  freezerId?: string | null,
  shelfId?: string | null
): FreezerBindingCabinetOption[] {
  if (!shelfId) return []
  return getFreezerShelves(freezerId).find((s) => s.id === shelfId)?.cabinets ?? []
}

function getCabinetDrawers(
  freezerId?: string | null,
  shelfId?: string | null,
  cabinetId?: string | null
): FreezerBindingDrawerOption[] {
  if (!cabinetId) return []
  return getShelfCabinets(freezerId, shelfId).find((c) => c.id === cabinetId)?.drawers ?? []
}

function getDrawerBoxes(
  freezerId?: string | null,
  shelfId?: string | null,
  cabinetId?: string | null,
  drawerId?: string | null
): FreezerBindingBoxOption[] {
  if (!drawerId) return []
  return getCabinetDrawers(freezerId, shelfId, cabinetId).find((d) => d.id === drawerId)?.boxes ?? []
}

function handleBindingModeChange(binding: PhysicalBoxBinding, modeRaw: string): void {
  const mode = (['auto', 'rack', 'box', 'logical_only'].includes(modeRaw)
    ? modeRaw
    : 'auto') as PhysicalBindingMode
  const current = resolveBindingSpec(binding)
  if (mode === 'auto' || mode === 'logical_only') {
    void updateBoxBinding(binding.logical_box_code, { mode })
    return
  }
  const firstFreezer = freezerOptions.value[0]
  const freezerId = current.freezer_id || binding.freezer_id || firstFreezer?.id || null
  const shelves = getFreezerShelves(freezerId)
  const shelfId = current.shelf_id || binding.shelf_id || shelves[0]?.id || null
  const cabinets = getShelfCabinets(freezerId, shelfId)
  const cabinetId = current.cabinet_id || binding.cabinet_id || cabinets[0]?.id || null
  const drawers = getCabinetDrawers(freezerId, shelfId, cabinetId)
  const drawerId = current.drawer_id || binding.drawer_id || drawers[0]?.id || null
  const boxes = getDrawerBoxes(freezerId, shelfId, cabinetId, drawerId)
  const boxId = current.physical_box_id || binding.physical_box_id || boxes[0]?.id || null
  void updateBoxBinding(binding.logical_box_code, {
    mode,
    freezer_id: freezerId,
    shelf_id: shelfId,
    cabinet_id: cabinetId,
    drawer_id: mode === 'box' ? drawerId : null,
    physical_box_id: mode === 'box' ? boxId : null,
    rename_cabinet_to_genus: mode === 'rack' ? Boolean(current.rename_cabinet_to_genus) : false,
  })
}

function handleBindingFreezerChange(binding: PhysicalBoxBinding, freezerId: string): void {
  const current = resolveBindingSpec(binding)
  const shelves = getFreezerShelves(freezerId)
  const shelfId = shelves[0]?.id || null
  const cabinets = getShelfCabinets(freezerId, shelfId)
  const cabinetId = cabinets[0]?.id || null
  const drawers = getCabinetDrawers(freezerId, shelfId, cabinetId)
  const drawerId = drawers[0]?.id || null
  const boxes = getDrawerBoxes(freezerId, shelfId, cabinetId, drawerId)
  const boxId = boxes[0]?.id || null
  void updateBoxBinding(binding.logical_box_code, {
    ...current,
    freezer_id: freezerId || null,
    shelf_id: shelfId,
    cabinet_id: cabinetId,
    drawer_id: current.mode === 'box' ? drawerId : null,
    physical_box_id: current.mode === 'box' ? boxId : null,
  })
}

function handleBindingShelfChange(binding: PhysicalBoxBinding, shelfId: string): void {
  const current = resolveBindingSpec(binding)
  const cabinets = getShelfCabinets(current.freezer_id, shelfId)
  const cabinetId = cabinets[0]?.id || null
  const drawers = getCabinetDrawers(current.freezer_id, shelfId, cabinetId)
  const drawerId = drawers[0]?.id || null
  const boxes = getDrawerBoxes(current.freezer_id, shelfId, cabinetId, drawerId)
  const boxId = boxes[0]?.id || null
  void updateBoxBinding(binding.logical_box_code, {
    ...current,
    shelf_id: shelfId || null,
    cabinet_id: cabinetId,
    drawer_id: current.mode === 'box' ? drawerId : null,
    physical_box_id: current.mode === 'box' ? boxId : null,
  })
}

function handleBindingCabinetChange(binding: PhysicalBoxBinding, cabinetId: string): void {
  const current = resolveBindingSpec(binding)
  const drawers = getCabinetDrawers(current.freezer_id, current.shelf_id, cabinetId)
  const drawerId = drawers[0]?.id || null
  const boxes = getDrawerBoxes(current.freezer_id, current.shelf_id, cabinetId, drawerId)
  const boxId = boxes[0]?.id || null
  void updateBoxBinding(binding.logical_box_code, {
    ...current,
    cabinet_id: cabinetId || null,
    drawer_id: current.mode === 'box' ? drawerId : null,
    physical_box_id: current.mode === 'box' ? boxId : null,
  })
}

function handleBindingDrawerChange(binding: PhysicalBoxBinding, drawerId: string): void {
  const current = resolveBindingSpec(binding)
  const boxes = getDrawerBoxes(current.freezer_id, current.shelf_id, current.cabinet_id, drawerId)
  const boxId = boxes[0]?.id || null
  void updateBoxBinding(binding.logical_box_code, {
    ...current,
    drawer_id: drawerId || null,
    physical_box_id: boxId,
  })
}

const lastCommitTotalTubes = computed(() => {
  const jobs = lastCommitResult.value?.label_print_payload?.jobs
  if (!Array.isArray(jobs)) return 0
  return jobs.reduce((sum, job) => sum + Number(job.tube_count ?? job.tube_slots?.length ?? 3), 0)
})

function handleBindingBoxChange(binding: PhysicalBoxBinding, boxId: string): void {
  const current = resolveBindingSpec(binding)
  void updateBoxBinding(binding.logical_box_code, {
    ...current,
    physical_box_id: boxId || null,
  })
}

function handleBindingRenameCabinetChange(binding: PhysicalBoxBinding, checked: boolean): void {
  const current = resolveBindingSpec(binding)
  void updateBoxBinding(binding.logical_box_code, {
    ...current,
    rename_cabinet_to_genus: checked,
  })
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="preservation-dialog"
    closedby="any"
    aria-labelledby="preservation-modal-title"
    @close="emit('close')"
  >
    <div v-if="open" class="modal-shell">
      <OperationOverlay
        :visible="committing || loadingPlan"
        :title="committing ? '正在提交保藏' : '正在预检算号'"
        :detail="
          committing
            ? '正在写入本地库并等待远端在线表格返回校验结果，请稍候…'
            : '正在拉取远端最新在线表并计算编号与冻存孔位，请稍候…'
        "
      />
      <header class="wb-dialog-header">
        <div>
          <h3 id="preservation-modal-title" class="modal-title">
            菌毒种批量保藏（支持按株自定义管数 · 空位优先）
          </h3>
          <p class="modal-sub">
            汇总待保藏菌株，自动分配编号与冻存盒位，支持导出标签数据并写回共享表。
          </p>
        </div>
        <button type="button" class="wb-btn-outline" @click="emit('close')">关闭</button>
      </header>

      <div class="tabs-bar">
        <button
          type="button"
          class="wb-tab-btn"
          :class="{ active: activeTab === 'plan' }"
          data-testid="preservation-tab-plan"
          @click="activeTab = 'plan'"
        >
          待保藏编号与提交 ({{ plannedItems.length }})
        </button>
        <button
          type="button"
          class="wb-tab-btn"
          :class="{ active: activeTab === 'batches' }"
          data-testid="preservation-tab-batches"
          @click="activeTab = 'batches'; loadBatches()"
        >
          历史保藏批次与打印任务 ({{ batches.length }})
        </button>
      </div>

      <div class="wb-dialog-body modal-body">
        <!-- Tab 1: 算号与提交 -->
        <section v-if="activeTab === 'plan'" class="tab-content">
          <div class="top-controls wb-surface-muted">
            <div class="entity-switch-group" data-testid="preservation-entity-type-tabs" role="tablist" aria-label="保藏样本类别">
              <button
                type="button"
                class="entity-switch-btn"
                :class="{ active: !isPhageMode }"
                data-testid="preservation-entity-bacteria-btn"
                @click="switchEntityType('Bacteria')"
              >
                细菌入库 (B)
              </button>
              <button
                type="button"
                class="entity-switch-btn phage"
                :class="{ active: isPhageMode }"
                data-testid="preservation-entity-phage-btn"
                @click="switchEntityType('Phage')"
              >
                噬菌体入库 (P)
              </button>
            </div>

            <div class="ctrl-group">
              <label for="pres-connector-select" class="ctrl-label">目标共享表连接器</label>
              <select
                id="pres-connector-select"
                v-model="selectedConnectorId"
                class="wb-select"
                data-testid="preservation-connector-select"
              >
                <option value="">不绑定远端（仅本地分配编号入库）</option>
                <option v-for="c in strainConnectors" :key="c.id" :value="c.id">
                  {{ c.name }}
                </option>
              </select>
            </div>

            <div class="ctrl-actions">
              <label class="inline-check">
                <input v-model="refreshRemoteBeforePlan" type="checkbox" />
                <span>编号前自动拉取远端</span>
              </label>
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="loadingPlan || plannedItems.length === 0"
                data-testid="preservation-replan-btn"
                @click="runPlan(undefined, true)"
              >
                {{ loadingPlan ? '正在分配编号...' : '刷新远端表并重算编号' }}
              </button>
              <button
                type="button"
                class="wb-btn-outline danger"
                :disabled="loadingPlan || committing || plannedItems.length === 0"
                data-testid="preservation-clear-queue-btn"
                @click="clearAllPlannedItems"
              >
                一键清空
              </button>
            </div>
          </div>

          <div v-if="remoteWarning" class="warn-banner">
            远端实时拉取未完成（{{ remoteWarning }}），当前按本地缓存分配编号，请确认编号或提交时重试。
          </div>

          <div
            v-if="hasMissingGenusMatch || hasMissingRemoteSheet"
            class="missing-sheet-banner"
            data-testid="missing-remote-sheets-banner"
          >
            <div v-if="hasMissingGenusMatch" class="missing-sheet-line">
              <strong>存在未匹配既有属码的菌株：</strong>
              <span>建议先点击下方对应行的「按公式登记新属」新建属码并同步到远程建表，再提交保藏。</span>
            </div>
            <div
              v-for="ms in missingRemoteSheets"
              :key="ms.sheet_name"
              class="missing-sheet-line"
            >
              <span>
                远程在线表格缺失分表「<strong>{{ ms.sheet_name }}</strong>」（{{ ms.genus_cn }} · {{ ms.item_count }} 株），请先新建属表并同步到远程。
              </span>
              <button
                type="button"
                class="wb-btn-primary"
                :disabled="creatingRemoteSheetKey === ms.sheet_name"
                :data-testid="`create-remote-sheet-btn-${ms.sheet_name}`"
                @click="createMissingRemoteSheet(ms)"
              >
                {{ creatingRemoteSheetKey === ms.sheet_name ? '正在远程建表...' : '立即在远程新建属表' }}
              </button>
            </div>
          </div>

          <div
            v-if="hasFormatErrors"
            class="format-error-banner"
            data-testid="format-validation-error-banner"
          >
            <strong>格式规范校验未通过：</strong>
            <span>{{ formatValidation.errors.slice(0, 3).join('；') }}</span>
          </div>

          <div
            v-if="hasMissingRequiredFields"
            class="required-error-banner"
            data-testid="required-fields-error-banner"
          >
            <strong>
              {{
                isPhageMode
                  ? '必填项未完善（噬菌体原编号、传代代数、地址/毒株来源、宿主菌编号均为必填）：'
                  : '必填项未完善（原编号、传代代数、采集地区、分离来源、宿主样本均为必填）：'
              }}
            </strong>
            <span>{{ requiredFieldErrors.slice(0, 3).join('；') }}</span>
          </div>

          <!-- 批量默认值设置条 -->
          <div class="batch-defaults-bar">
            <span class="bar-title">批量公共字段：</span>
            <select v-model="batchDefaults.source_flag" class="wb-select compact-sel" aria-label="默认来源标识">
              <option value="-">- (自采常规)</option>
              <option value="B">B (购买/标准)</option>
              <option value="G">G (外部赠送)</option>
              <option value="P">P (产品分离)</option>
              <option value="T">T (特殊来源)</option>
            </select>
            <input v-model="batchDefaults.storage_date" type="date" class="wb-input compact-in" />
            <input
              v-model="batchDefaults.country"
              class="wb-input compact-in field-wide-in"
              :placeholder="isPhageMode ? '地址来源/地区（如 湖北省武汉市）' : '采集地区（必填，如 山东青岛）'"
              data-testid="batch-default-country"
            />
            <input
              v-model="batchDefaults.source"
              class="wb-input compact-in field-wide-in"
              :placeholder="isPhageMode ? '毒株来源/基质（如 养殖海水）' : '分离来源（必填，如 对虾肝胰腺）'"
              data-testid="batch-default-source"
            />
            <input
              v-model="batchDefaults.host"
              class="wb-input compact-in field-wide-in"
              :placeholder="isPhageMode ? '最适宿主菌编号（必填，如 HJBV0008）' : '宿主样本（必填，如 凡纳滨对虾）'"
              data-testid="batch-default-host"
            />
            <input
              v-if="isPhageMode"
              v-model="batchDefaults.initial_host_code"
              class="wb-input compact-in small-in"
              placeholder="初始宿主菌"
              data-testid="batch-default-initial-host"
            />
            <input
              v-model="batchDefaults.growth_temp"
              class="wb-input compact-in small-in"
              :placeholder="isPhageMode ? '最适扩增温度' : '最适温度'"
            />
            <input
              v-if="isPhageMode"
              v-model="batchDefaults.optimal_medium"
              class="wb-input compact-in small-in"
              placeholder="最适培养基"
            />
            <select
              v-if="isPhageMode"
              v-model="batchDefaults.lifestyle"
              class="wb-select mini-sel"
              aria-label="默认生活史"
              data-testid="batch-default-lifestyle"
            >
              <option value="">生活史（留空）</option>
              <option v-for="opt in PLAN_LIFESTYLE_OPTIONS" :key="opt" :value="opt">{{ opt }}</option>
            </select>
            <select
              v-model="batchDefaults.is_sequenced"
              class="wb-select mini-sel"
              aria-label="默认是否测序"
              data-testid="batch-default-is-sequenced"
            >
              <option value="">是否测序（留空）</option>
              <option value="是">是</option>
              <option value="否">否</option>
              <option value="-">-</option>
            </select>
            <input
              v-model="batchDefaults.passage"
              class="wb-input compact-in passage-in"
              placeholder="传代代数（必填，如 P1）"
              aria-label="统一传代代数"
              data-testid="batch-default-passage"
            />
            <label class="tube-count-batch">
              <span>保种管数</span>
              <input
                v-model.number="batchDefaults.tube_count"
                type="number"
                min="1"
                max="12"
                class="wb-input tube-count-in"
                aria-label="统一保种管数"
                data-testid="batch-default-tube-count"
              />
              <span>管</span>
            </label>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="apply-batch-defaults-missing-btn"
              @click="applyBatchDefaults(true)"
            >
              仅补填缺失项
            </button>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="apply-batch-defaults-btn"
              @click="applyBatchDefaults(false)"
            >
              应用至全表
            </button>
          </div>

          <!-- 手工快速追加一行 -->
          <div class="manual-add-bar wb-surface-muted">
            <span class="bar-title">{{ isPhageMode ? '手工追加噬菌体：' : '手工追加菌株：' }}</span>
            <input
              v-model="manualForm.original_code"
              class="wb-input compact-in small-in"
              :placeholder="isPhageMode ? '噬菌体原编号（必填）' : '原编号（必填）'"
              data-testid="manual-original-code"
              @keydown.enter="handleManualEnter"
            />
            <input
              v-model="manualForm.species_cn"
              class="wb-input compact-in"
              :placeholder="isPhageMode ? '噬菌体中文名（如 副溶血弧菌噬菌体）' : '中文物种名（如 维氏气单胞菌）'"
              data-testid="manual-species-cn"
              @keydown.enter="handleManualEnter"
            />
            <input
              v-model="manualForm.species_latin"
              class="wb-input compact-in"
              :placeholder="isPhageMode ? '宿主/英文名（如 Vibrio phage）' : '拉丁名（如 Aeromonas veronii）'"
              data-testid="manual-species-latin"
              @keydown.enter="handleManualEnter"
            />
            <input
              v-model="manualForm.country"
              class="wb-input compact-in small-in"
              :placeholder="isPhageMode ? '地址来源/地区' : '采集地区（必填）'"
              data-testid="manual-country"
              @keydown.enter="handleManualEnter"
            />
            <input
              v-model="manualForm.source"
              class="wb-input compact-in small-in"
              :placeholder="isPhageMode ? '毒株来源（与地区至少填一项）' : '分离来源（必填）'"
              data-testid="manual-source"
              @keydown.enter="handleManualEnter"
            />
            <input
              v-if="!isPhageMode"
              v-model="manualForm.host"
              class="wb-input compact-in small-in"
              placeholder="宿主样本（必填）"
              data-testid="manual-host"
              @keydown.enter="handleManualEnter"
            />
            <template v-else>
              <input
                v-model="manualForm.optimal_host_code"
                class="wb-input compact-in small-in"
                placeholder="最适宿主菌（必填）"
                data-testid="manual-optimal-host"
                @keydown.enter="handleManualEnter"
              />
              <input
                v-model="manualForm.initial_host_code"
                class="wb-input compact-in small-in"
                placeholder="初始宿主菌"
                data-testid="manual-initial-host"
                @keydown.enter="handleManualEnter"
              />
              <input
                v-model="manualForm.growth_temp"
                class="wb-input compact-in small-in"
                placeholder="最适扩增温度"
                data-testid="manual-growth-temp"
                @keydown.enter="handleManualEnter"
              />
              <input
                v-model="manualForm.optimal_medium"
                class="wb-input compact-in small-in"
                placeholder="最适培养基"
                data-testid="manual-optimal-medium"
                @keydown.enter="handleManualEnter"
              />
              <input
                v-model="manualForm.max_titer"
                class="wb-input compact-in small-in"
                placeholder="最高效价 (如 2e10)"
                data-testid="manual-max-titer"
                @keydown.enter="handleManualEnter"
              />
              <input
                v-model="manualForm.storage_titer"
                class="wb-input compact-in small-in"
                placeholder="入库效价 (如 1e10)"
                data-testid="manual-storage-titer"
                @keydown.enter="handleManualEnter"
              />
            </template>
            <select
              v-model="manualForm.is_sequenced"
              class="wb-select mini-sel"
              aria-label="手工追加是否测序"
              data-testid="manual-is-sequenced"
            >
              <option value="">是否测序（留空）</option>
              <option value="是">是</option>
              <option value="否">否</option>
              <option value="-">-</option>
            </select>
            <input
              v-model="manualForm.passage"
              class="wb-input compact-in passage-in"
              placeholder="传代代数（必填，如 P1）"
              aria-label="手工追加传代代数"
              data-testid="manual-passage"
              @keydown.enter="handleManualEnter"
            />
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="manual-add-draft-btn"
              @click="addManualDraft"
            >
              + 加入并编号
            </button>
          </div>

          <!-- 新属码快速登记面板 -->
          <div v-if="newGenusForm.visible" class="new-genus-panel" data-testid="new-genus-panel">
            <div class="new-genus-head">
              <strong>
                按公式登记新属码（<code>[中文前2字首字母] + {{ isPhageMode ? 'P' : 'B' }} + [拉丁首字母]</code>）
              </strong>
              <span v-if="newGenusForm.species_cn || newGenusForm.species_latin" class="genus-context-note">
                参考种名：{{ newGenusForm.species_cn || '-' }} / {{ newGenusForm.species_latin || '-' }}
              </span>
            </div>
            <div v-if="newGenusForm.needs_manual_genus" class="genus-manual-guide" data-testid="needs-manual-genus-hint">
              未能从种名自动解析出标准中文属名，请手动补全「中文属名」（如：弧菌属）后点击按公式生成。
            </div>
            <div v-if="newGenusForm.formula_note || newGenusForm.conflict" class="genus-formula-preview">
              <span v-if="newGenusForm.formula_note">公式预览：{{ newGenusForm.formula_note }}</span>
              <span v-if="newGenusForm.conflict" class="conflict-warn">（提示：该属码已存在，请调整避免冲突）</span>
            </div>
            <div class="new-genus-grid">
              <input v-model="newGenusForm.genus_code" class="wb-input" placeholder="4位大写属码" data-testid="new-genus-code-input" />
              <input v-model="newGenusForm.genus_cn" class="wb-input" placeholder="中文属名（如 柠檬酸杆菌属）" data-testid="new-genus-cn-input" />
              <input v-model="newGenusForm.genus_latin" class="wb-input" placeholder="拉丁属名（如 Citrobacter）" data-testid="new-genus-latin-input" />
              <input v-model="newGenusForm.sheet_name" class="wb-input" placeholder="对应分表名" />
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="newGenusForm.suggesting"
                data-testid="new-genus-suggest-btn"
                @click="refreshSuggestedGenusCode"
              >
                {{ newGenusForm.suggesting ? '生成中...' : '按公式生成属码' }}
              </button>
              <button
                type="button"
                class="wb-btn-primary"
                :disabled="newGenusForm.saving"
                data-testid="new-genus-save-btn"
                @click="saveNewGenusAndReplan"
              >
                {{ newGenusForm.saving ? '保存并同步中...' : '保存属码并同步到远程' }}
              </button>
              <button type="button" class="wb-btn-outline" @click="newGenusForm.visible = false">取消</button>
            </div>
            <label v-if="syncToRemote && selectedConnectorId" class="inline-check">
              <input
                v-model="newGenusForm.sync_to_remote"
                type="checkbox"
                data-testid="new-genus-sync-remote-checkbox"
              />
              <span>同时在远程共享表格按标准 {{ isPhageMode ? '18 列噬菌体' : '20 列细菌' }} 模板新建该属分表</span>
            </label>
          </div>

          <!-- 物理冰箱位置映射卡片区 -->
          <div
            v-if="plannedItems.length > 0 && boxBindings.length > 0"
            class="physical-bindings-panel"
            data-testid="physical-box-bindings-panel"
          >
            <div class="bindings-panel-head">
              <strong>物理冰箱位置映射（按逻辑冻存盒关联物理位）</strong>
              <span class="bindings-panel-hint">
                已配置冰箱 {{ freezerOptions.length }} 台；支持自动匹配、指定冻存架、指定冻存盒或仅逻辑入库
              </span>
            </div>
            <div class="bindings-grid">
              <div
                v-for="binding in boxBindings"
                :key="binding.logical_box_code"
                class="binding-card"
                :class="{ 'is-conflict': binding.physical_conflict }"
                :data-testid="`box-binding-card-${binding.logical_box_code}`"
              >
                <div class="binding-card-top">
                  <div class="binding-title-group">
                    <span class="mono-bold">{{ binding.logical_box_code }}</span>
                    <span class="wb-chip info">{{ binding.item_count }} 株 / {{ binding.tube_count }} 管</span>
                    <span
                      class="wb-chip"
                      :class="binding.physical_conflict ? 'warn' : (binding.match_mode === 'pending_placement' ? 'warn' : (binding.match_mode === 'logical_only' || binding.match_mode === 'unmatched' || binding.match_mode === 'unassigned' ? 'info' : 'ok'))"
                    >
                      {{ formatBindingModeLabel(binding.match_mode) }}
                    </span>
                  </div>
                  <select
                    class="wb-select compact-sel"
                    :value="resolveBindingSpec(binding).mode"
                    :data-testid="`box-binding-mode-${binding.logical_box_code}`"
                    aria-label="物理绑定模式"
                    @change="handleBindingModeChange(binding, ($event.target as HTMLSelectElement).value)"
                  >
                    <option value="auto">自动匹配</option>
                    <option value="rack">指定冻存架</option>
                    <option value="box">指定冻存盒</option>
                    <option value="logical_only">仅逻辑入库</option>
                  </select>
                </div>

                <div class="binding-path-line">
                  <span>位置路径：{{ binding.path_display || '仅逻辑记录（不占用物理冰箱位置）' }}</span>
                  <span v-if="binding.will_rename_box" class="rename-tag">
                    将盒号重命名为 {{ binding.target_box_name }}
                  </span>
                </div>

                <div
                  v-if="resolveBindingSpec(binding).mode === 'rack' || resolveBindingSpec(binding).mode === 'box'"
                  class="binding-cascade-row"
                >
                  <select
                    class="wb-select compact-sel"
                    :value="resolveBindingSpec(binding).freezer_id || ''"
                    :data-testid="`box-binding-freezer-${binding.logical_box_code}`"
                    aria-label="选择冰箱"
                    @change="handleBindingFreezerChange(binding, ($event.target as HTMLSelectElement).value)"
                  >
                    <option value="">选择冰箱</option>
                    <option v-for="f in freezerOptions" :key="f.id" :value="f.id">
                      {{ f.name }}
                    </option>
                  </select>

                  <select
                    class="wb-select compact-sel"
                    :value="resolveBindingSpec(binding).shelf_id || ''"
                    :data-testid="`box-binding-shelf-${binding.logical_box_code}`"
                    aria-label="选择层"
                    @change="handleBindingShelfChange(binding, ($event.target as HTMLSelectElement).value)"
                  >
                    <option value="">选择层</option>
                    <option
                      v-for="s in getFreezerShelves(resolveBindingSpec(binding).freezer_id)"
                      :key="s.id"
                      :value="s.id"
                    >
                      {{ s.name }}
                    </option>
                  </select>

                  <select
                    class="wb-select compact-sel"
                    :value="resolveBindingSpec(binding).cabinet_id || ''"
                    :data-testid="`box-binding-cabinet-${binding.logical_box_code}`"
                    aria-label="选择冻存架"
                    @change="handleBindingCabinetChange(binding, ($event.target as HTMLSelectElement).value)"
                  >
                    <option value="">选择冻存架</option>
                    <option
                      v-for="c in getShelfCabinets(resolveBindingSpec(binding).freezer_id, resolveBindingSpec(binding).shelf_id)"
                      :key="c.id"
                      :value="c.id"
                    >
                      {{ c.name }}
                    </option>
                  </select>

                  <template v-if="resolveBindingSpec(binding).mode === 'box'">
                    <select
                      class="wb-select compact-sel"
                      :value="resolveBindingSpec(binding).drawer_id || ''"
                      :data-testid="`box-binding-drawer-${binding.logical_box_code}`"
                      aria-label="选择抽屉"
                      @change="handleBindingDrawerChange(binding, ($event.target as HTMLSelectElement).value)"
                    >
                      <option value="">选择抽屉</option>
                      <option
                        v-for="d in getCabinetDrawers(resolveBindingSpec(binding).freezer_id, resolveBindingSpec(binding).shelf_id, resolveBindingSpec(binding).cabinet_id)"
                        :key="d.id"
                        :value="d.id"
                      >
                        {{ d.name }}
                      </option>
                    </select>

                    <select
                      class="wb-select compact-sel"
                      :value="resolveBindingSpec(binding).physical_box_id || ''"
                      :data-testid="`box-binding-box-${binding.logical_box_code}`"
                      aria-label="选择冻存盒"
                      @change="handleBindingBoxChange(binding, ($event.target as HTMLSelectElement).value)"
                    >
                      <option value="">选择冻存盒</option>
                      <option
                        v-for="bx in getDrawerBoxes(resolveBindingSpec(binding).freezer_id, resolveBindingSpec(binding).shelf_id, resolveBindingSpec(binding).cabinet_id, resolveBindingSpec(binding).drawer_id)"
                        :key="bx.id"
                        :value="bx.id"
                      >
                        {{ bx.name }}
                      </option>
                    </select>
                  </template>

                  <label v-if="resolveBindingSpec(binding).mode === 'rack'" class="inline-check">
                    <input
                      type="checkbox"
                      :checked="Boolean(resolveBindingSpec(binding).rename_cabinet_to_genus)"
                      :data-testid="`box-binding-rename-cab-${binding.logical_box_code}`"
                      @change="handleBindingRenameCabinetChange(binding, ($event.target as HTMLInputElement).checked)"
                    />
                    <span>将架重命名为属码 ({{ binding.genus_code }})</span>
                  </label>
                </div>

                <div
                  v-if="binding.physical_conflict"
                  class="binding-conflict-alert"
                  :data-testid="`box-binding-conflict-${binding.logical_box_code}`"
                >
                  孔位冲突：目标盒内孔位 {{ binding.conflict_slots.join(', ') || '部分孔位' }} 已被占用，请更换物理盒位或切换为「仅逻辑入库」。
                </div>
              </div>
            </div>
          </div>

          <!-- 算号结果明细表 -->
          <div v-if="plannedItems.length === 0 && !lastCommitResult" class="empty-queue">
            待保藏队列为空。请在 BLAST 结果页或生工 16S 鉴定结果中勾选菌株送入，或在上方手工追加菌株。
          </div>

          <div v-if="plannedItems.length > 0" class="plan-table-wrap">
            <table class="plan-table" data-testid="preservation-plan-table">
              <thead>
                <tr>
                  <th>来源模块</th>
                  <th>{{ isPhageMode ? '噬菌体原编号' : '原编号' }} <span class="req-star" aria-hidden="true">*</span></th>
                  <th>{{ isPhageMode ? '噬菌体 / 宿主物种名' : '物种名称' }}</th>
                  <th>{{ isPhageMode ? '归属分表（自动匹配 P 码，可改）' : '归属分表（属码）' }}</th>
                  <th>分配编号</th>
                  <th>标识</th>
                  <th>保种管数</th>
                  <th>传代代数 <span class="req-star" aria-hidden="true">*</span></th>
                  <th>分配盒号与孔位</th>
                  <th>远端行号</th>
                  <template v-if="isPhageMode">
                    <th>地址来源（地区） <span class="req-star" aria-hidden="true">*</span></th>
                    <th>毒株来源（基质）</th>
                    <th>最适宿主菌 <span class="req-star" aria-hidden="true">*</span></th>
                    <th>初始宿主菌</th>
                    <th>扩增温度</th>
                    <th>最适培养基</th>
                    <th>最高效价</th>
                    <th>入库效价</th>
                    <th>生活史 / 性状</th>
                  </template>
                  <template v-else>
                    <th>采集地区 <span class="req-star" aria-hidden="true">*</span></th>
                    <th>分离来源 <span class="req-star" aria-hidden="true">*</span></th>
                    <th>宿主样本 <span class="req-star" aria-hidden="true">*</span></th>
                  </template>
                  <th>是否测序</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody ref="planTableBodyRef" @keydown="handlePlanTableKeydown">
                <tr v-for="(item, idx) in plannedItems" :key="`${item.sample_code}-${idx}`">
                  <td><span class="wb-chip">{{ item.source_module }}</span></td>
                  <td>
                    <input
                      v-if="isPhageMode"
                      :value="item.phage_original_code || item.original_code || ''"
                      required
                      class="wb-input mini-in"
                      :class="{ 'input-required-missing': isFieldMissing(item.phage_original_code) && isFieldMissing(item.original_code) }"
                      placeholder="噬菌体原编号（必填）"
                      :data-testid="`plan-original-code-${idx}`"
                      @input="item.phage_original_code = ($event.target as HTMLInputElement).value; item.original_code = item.phage_original_code"
                    />
                    <input
                      v-else
                      v-model="item.original_code"
                      required
                      class="wb-input mini-in"
                      :class="{ 'input-required-missing': isFieldMissing(item.original_code) }"
                      placeholder="原编号（必填）"
                      :data-testid="`plan-original-code-${idx}`"
                    />
                  </td>
                  <td>
                    <div class="sp-cell">
                      <strong>{{ item.species_cn || item.species_latin || item.species }}</strong>
                      <span v-if="item.species_latin" class="latin-sub">{{ item.species_latin }}</span>
                      <span v-if="item.sequence" class="wb-chip ok">{{ isPhageMode ? '含 WGS 序列' : '含 16S 序列' }}</span>
                    </div>
                  </td>
                  <td>
                    <div class="genus-cell">
                      <!-- 噬菌体模式仅列噬菌体 P 码分表：既不复用细菌属表候选，又允许纠正自动匹配结果 -->
                      <select
                        class="wb-select compact-sel"
                        :value="item.genus_code"
                        :data-testid="`plan-genus-select-${idx}`"
                        @change="handleGenusCodeChange(idx, ($event.target as HTMLSelectElement).value)"
                      >
                        <option value="" disabled>{{ isPhageMode ? '待匹配噬菌体分表（可手动选择）' : '请选择属码...' }}</option>
                        <option
                          v-if="item.genus_code && !isGenusRuleListed(item.genus_code)"
                          :value="item.genus_code"
                        >
                          {{ item.genus_code }} · 当前分表（规则待同步）
                        </option>
                        <option v-for="r in scopedRules" :key="r.genus_code" :value="r.genus_code">
                          {{ r.genus_code }} · {{ r.genus_cn }}{{ isPhageMode ? '（噬菌体分表）' : '' }}
                        </option>
                      </select>
                      <span
                        v-if="isPhageMode && !item.genus_code"
                        class="genus-pending"
                        :data-testid="`plan-genus-pending-${idx}`"
                      >待匹配噬菌体分表</span>
                      <span v-if="item.sheet_name && item.sheet_name !== item.genus_code" class="latin-sub">分表：{{ item.sheet_name }}</span>
                      <button
                        v-if="!item.matched"
                        type="button"
                        class="wb-btn-link warn-link"
                        :data-testid="`open-new-genus-btn-${idx}`"
                        @click="openNewGenusCreator(idx)"
                      >
                        按公式登记新属
                      </button>
                    </div>
                  </td>
                  <td class="mono-bold">
                    {{ item.sample_code || (isPhageMode ? '待分配' : '-') }}
                    <span v-if="item.is_gap_fill" class="wb-chip info" data-testid="gap-fill-badge">补空位</span>
                  </td>
                  <td>
                    <select
                      v-model="item.source_flag"
                      class="wb-select mini-sel"
                      aria-label="来源标识"
                      :data-testid="`plan-source-flag-${idx}`"
                    >
                      <option value="-">-</option>
                      <option value="B">B</option>
                      <option value="G">G</option>
                      <option value="P">P</option>
                      <option value="T">T</option>
                    </select>
                  </td>
                  <td>
                    <input
                      type="number"
                      min="1"
                      max="12"
                      class="wb-input tube-count-in"
                      :value="item.tube_count ?? (item.tube_slots?.length || 3)"
                      aria-label="单株保种管数"
                      :data-testid="`plan-tube-count-${idx}`"
                      @change="handleTubeCountChange(idx, Number(($event.target as HTMLInputElement).value))"
                    />
                  </td>
                  <td>
                    <input
                      v-model="item.passage"
                      required
                      class="wb-input passage-in"
                      :class="{ 'input-required-missing': isPassageMissing(item.passage) }"
                      placeholder="如 P1（必填）"
                      aria-label="单株传代代数"
                      :data-testid="`plan-passage-${idx}`"
                    />
                  </td>
                  <td class="mono">{{ item.position || '-' }}</td>
                  <td>{{ item.target_excel_row ? `第 ${item.target_excel_row} 行` : '-' }}</td>
                  <template v-if="isPhageMode">
                    <td>
                      <input
                        v-model="item.country"
                        class="wb-input mini-in"
                        :class="{ 'input-required-missing': isFieldMissing(item.country) && isFieldMissing(item.source) }"
                        placeholder="地址来源/地区"
                        :data-testid="`plan-country-${idx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="item.source"
                        class="wb-input mini-in"
                        :class="{ 'input-required-missing': isFieldMissing(item.country) && isFieldMissing(item.source) }"
                        placeholder="毒株来源/基质"
                        :data-testid="`plan-source-${idx}`"
                      />
                    </td>
                    <td>
                      <input
                        :value="item.optimal_host_code ?? item.host ?? ''"
                        required
                        class="wb-input mini-in"
                        :class="{ 'input-required-missing': isFieldMissing(item.optimal_host_code) && isFieldMissing(item.initial_host_code) && isFieldMissing(item.host) }"
                        placeholder="最适宿主菌（必填）"
                        :data-testid="`plan-host-${idx}`"
                        @input="updatePlannedOptimalHost(idx, ($event.target as HTMLInputElement).value)"
                      />
                    </td>
                    <td>
                      <input
                        :value="item.initial_host_code ?? ''"
                        class="wb-input mini-in"
                        placeholder="初始宿主菌"
                        :data-testid="`plan-initial-host-${idx}`"
                        @input="updatePlannedInitialHost(idx, ($event.target as HTMLInputElement).value)"
                      />
                    </td>
                    <td>
                      <input
                        v-model="item.growth_temp"
                        class="wb-input mini-in"
                        placeholder="如 36"
                        :data-testid="`plan-growth-temp-${idx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="item.optimal_medium"
                        class="wb-input mini-in"
                        placeholder="如 2XLBS"
                        :data-testid="`plan-optimal-medium-${idx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="item.max_titer"
                        class="wb-input mini-in"
                        placeholder="如 2e10"
                        :data-testid="`plan-max-titer-${idx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="item.storage_titer"
                        class="wb-input mini-in"
                        placeholder="如 1e10"
                        :data-testid="`plan-storage-titer-${idx}`"
                      />
                    </td>
                    <td>
                      <!-- 默认留空=不录入生活史/性状；需要时手动选择，禁止推测式默认 -->
                      <div class="phage-traits-cell">
                        <select
                          v-model="item.lifestyle"
                          class="wb-select mini-sel"
                          aria-label="生活史类型"
                          :data-testid="`plan-lifestyle-${idx}`"
                        >
                          <option value="">未录入</option>
                          <option v-for="opt in PLAN_LIFESTYLE_OPTIONS" :key="opt" :value="opt">{{ opt }}</option>
                          <option v-if="item.lifestyle && !isKnownLifestyle(item.lifestyle)" :value="item.lifestyle">
                            {{ item.lifestyle }}
                          </option>
                        </select>
                        <select
                          v-model="item.has_depolymerase_halo"
                          class="wb-select mini-sel"
                          aria-label="是否有解聚环"
                          :data-testid="`plan-depolymerase-${idx}`"
                        >
                          <option value="">解聚环: 未录入</option>
                          <option value="是">解聚环: 是</option>
                          <option value="否">解聚环: 否</option>
                          <option value="-">解聚环: -</option>
                        </select>
                        <select
                          v-model="item.is_base_formula"
                          class="wb-select mini-sel"
                          aria-label="是否为基础方"
                          :data-testid="`plan-base-formula-${idx}`"
                        >
                          <option value="">基础方: 未录入</option>
                          <option value="是">基础方: 是</option>
                          <option value="否">基础方: 否</option>
                          <option value="-">基础方: -</option>
                        </select>
                      </div>
                    </td>
                  </template>
                  <template v-else>
                    <td>
                      <input
                        v-model="item.country"
                        required
                        class="wb-input mini-in"
                        :class="{ 'input-required-missing': isFieldMissing(item.country) }"
                        placeholder="采集地区（必填）"
                        :data-testid="`plan-country-${idx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="item.source"
                        required
                        class="wb-input mini-in"
                        :class="{ 'input-required-missing': isFieldMissing(item.source) }"
                        placeholder="分离来源（必填）"
                        :data-testid="`plan-source-${idx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="item.host"
                        required
                        class="wb-input mini-in"
                        :class="{ 'input-required-missing': isFieldMissing(item.host) }"
                        placeholder="宿主样本（必填）"
                        :data-testid="`plan-host-${idx}`"
                      />
                    </td>
                  </template>
                  <td>
                    <select
                      v-model="item.is_sequenced"
                      class="wb-select mini-sel"
                      aria-label="是否测序"
                      :data-testid="`plan-is-sequenced-${idx}`"
                    >
                      <option value="">未录入</option>
                      <option value="是">是</option>
                      <option value="否">否</option>
                      <option value="-">-</option>
                    </select>
                  </td>
                  <td>
                    <button
                      type="button"
                      class="wb-btn-outline danger"
                      @click="removePlannedItem(idx)"
                    >
                      移除
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div
            v-if="remoteCommitError"
            class="remote-error-card"
            data-testid="remote-commit-error-card"
          >
            <div class="remote-error-head">
              <div>
                <strong>
                  {{
                    remoteCommitError.partial_committed
                      ? '部分条目已入库本地，剩余未提交条目已保留在队列等待重试'
                      : '远程提交已拦截（未写入本地库，当前表单已保留）'
                  }}
                </strong>
                <p class="remote-error-msg">{{ remoteCommitError.message }}</p>
              </div>
              <div class="result-btns">
                <template
                  v-if="
                    remoteCommitError.error_code === 'missing_sheets' &&
                    remoteCommitError.missing_sheets.length > 0
                  "
                >
                  <button
                    v-for="msName in remoteCommitError.missing_sheets"
                    :key="msName"
                    type="button"
                    class="wb-btn-primary"
                    :disabled="creatingRemoteSheetKey === msName"
                    :data-testid="`error-create-remote-sheet-btn-${msName}`"
                    @click="createMissingRemoteSheetByName(msName)"
                  >
                    {{ creatingRemoteSheetKey === msName ? '正在建表...' : `立即新建远程属表 ${msName}` }}
                  </button>
                </template>
                <button
                  v-if="remoteCommitError.error_code === 'timeout'"
                  type="button"
                  class="wb-btn-primary"
                  :disabled="loadingPlan"
                  data-testid="replan-after-timeout-btn"
                  @click="replanAfterConflict"
                >
                  {{ loadingPlan ? '核对中...' : '刷新远端核对状态' }}
                </button>
                <button
                  v-if="remoteCommitError.error_code === 'code_conflict'"
                  type="button"
                  class="wb-btn-primary"
                  :disabled="loadingPlan"
                  data-testid="replan-after-conflict-btn"
                  @click="replanAfterConflict"
                >
                  {{ loadingPlan ? '刷新中...' : '刷新远端并重算编号' }}
                </button>
                <button
                  v-if="remoteCommitError.error_code === 'login_required'"
                  type="button"
                  class="wb-btn-primary"
                  :disabled="reloggingIn"
                  data-testid="relogin-tencent-docs-btn"
                  @click="reloginTencentDocs"
                >
                  {{ reloggingIn ? '等待扫码中...' : '重新扫码登录腾讯文档' }}
                </button>
              </div>
            </div>
          </div>

          <!-- 提交完成与降级兜底结果区 -->
          <div v-if="lastCommitResult?.batch" class="commit-result-card wb-surface-muted" data-testid="preservation-commit-result">
            <div class="result-head">
              <div>
                <strong>保藏批次 {{ lastCommitResult.batch.id }} 已保存到本地</strong>
                <span class="wb-chip" :class="batchChipClass(lastCommitResult.batch.status)">
                  {{ formatBatchStatus(lastCommitResult.batch.status) }}
                </span>
              </div>
              <div class="result-btns">
                <button
                  v-if="lastCommitResult.label_print_payload"
                  type="button"
                  class="wb-btn-primary"
                  data-testid="direct-print-batch-btn"
                  @click="openLabelPrintForPayload(lastCommitResult.label_print_payload)"
                >
                  直接打印标签 ({{ lastCommitResult.label_print_payload.jobs.length }} 株 · 共 {{ lastCommitTotalTubes }} 管)
                </button>
                <button
                  v-if="lastCommitResult.label_print_payload"
                  type="button"
                  class="wb-btn-outline"
                  data-testid="export-print-payload-btn"
                  @click="downloadPrintPayloadJson(lastCommitResult.label_print_payload)"
                >
                  导出标签打印数据 JSON ({{ lastCommitResult.label_print_payload.jobs.length }} 株 · 共 {{ lastCommitTotalTubes }} 管)
                </button>
                <button
                  v-if="lastCommitResult.batch.status === 'remote_failed'"
                  type="button"
                  class="wb-btn-primary"
                  :disabled="retryingBatchId === lastCommitResult.batch.id"
                  data-testid="retry-remote-sync-btn"
                  @click="retryRemoteSync(lastCommitResult.batch.id)"
                >
                  {{ retryingBatchId === lastCommitResult.batch.id ? '重试写回中...' : '重试写回远端' }}
                </button>
              </div>
            </div>

            <p v-if="lastCommitResult.remote_result?.message" class="remote-msg">
              远端回执：{{ lastCommitResult.remote_result.message }}
            </p>

            <div
              v-if="pendingPlacementBoxCodes.length > 0"
              class="pending-placement-result-hint"
              data-testid="pending-placement-result-hint"
            >
              新增冻存盒 <strong>{{ pendingPlacementBoxCodes.join('、') }}</strong> 已入库并加入「挪盒整理」待分配队列，请前往「冰箱与冻存盒位」手动放入空槽位。
            </div>

            <div
              v-if="lastCommitResult.physical_tour_stops && lastCommitResult.physical_tour_stops.length > 0"
              class="physical-tour-summary"
              data-testid="physical-tour-summary"
            >
              <div class="tour-summary-head">
                <div>
                  <strong>物理入库摘要：已定位至 {{ lastCommitResult.physical_tour_stops.length }} 个物理冻存盒</strong>
                  <div class="tour-stops-list">
                    <span
                      v-for="stop in lastCommitResult.physical_tour_stops"
                      :key="`${stop.freezer_id}-${stop.box_id}`"
                      class="tour-stop-chip"
                    >
                      {{ stop.freezer_name }} / {{ stop.cabinet_name }} / {{ stop.box_name }}（{{ stop.items.length }} 株）
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  class="wb-btn-primary"
                  data-testid="launch-3d-tour-btn"
                  @click="launchCommitTour"
                >
                  在 3D 冰箱中查看入库动画
                </button>
              </div>
            </div>

            <div v-if="lastCommitResult.tsv_by_sheet && Object.keys(lastCommitResult.tsv_by_sheet).length > 0" class="tsv-fallback-box">
              <div class="tsv-head">按分表标准 19 列 TSV（写回失败时可直接粘贴到腾讯文档）：</div>
              <div
                v-for="(tsvText, sheetName) in lastCommitResult.tsv_by_sheet"
                :key="sheetName"
                class="tsv-sheet-block"
              >
                <div class="tsv-sheet-title">
                  <span>分表：<strong>{{ sheetName }}</strong></span>
                  <button
                    type="button"
                    class="wb-btn-outline"
                    :data-testid="`copy-tsv-${sheetName}`"
                    @click="copySheetTsv(String(sheetName), tsvText)"
                  >
                    复制 TSV
                  </button>
                </div>
                <pre class="tsv-pre">{{ tsvText }}</pre>
              </div>
            </div>
          </div>

          <footer v-if="plannedItems.length > 0" class="commit-footer">
            <div class="footer-mode-group">
              <template v-if="Boolean(selectedConnectorId)">
                <label class="inline-check">
                  <input v-model="syncToRemote" type="checkbox" data-testid="sync-to-remote-checkbox" />
                  <span>保藏后自动写回在线表格并核验</span>
                </label>
                <select
                  v-if="syncToRemote"
                  v-model="writeMode"
                  class="wb-select compact-sel"
                  aria-label="保藏写入策略"
                  data-testid="write-mode-select"
                >
                  <option value="remote_first">远程优先（先写远端核验，失败不落本地）</option>
                  <option value="local_fallback">本地先行（远程失败保留待重试与 TSV）</option>
                </select>
              </template>
              <span v-else class="local-only-hint" data-testid="local-only-mode-hint">
                当前仅本地分配编号入库
              </span>
            </div>
            <div class="footer-submit-group">
              <span
                v-if="hasPhysicalConflict"
                class="conflict-footer-warn"
                data-testid="physical-conflict-footer-warn"
              >
                存在物理冰箱孔位冲突，请先调整映射后再确认保藏
              </span>
              <span
                v-else-if="hasMissingRequiredFields"
                class="conflict-footer-warn"
                data-testid="required-fields-footer-warn"
              >
                {{
                  isPhageMode
                    ? '请先完善表格中标红的必填项（噬菌体原编号、传代代数、地址/毒株来源、宿主菌编号）'
                    : '请先完善表格中标红的必填项（原编号、传代代数、采集地区、分离来源、宿主样本）'
                }}
              </span>
              <span
                v-else-if="Boolean(selectedConnectorId) && syncToRemote && writeMode === 'remote_first' && hasMissingRemoteSheet"
                class="conflict-footer-warn"
              >
                请先在上方点击新建缺失的远程属表后再提交
              </span>
              <button
                type="button"
                class="wb-btn-primary"
                :disabled="committing || loadingPlan || hasPhysicalConflict || hasMissingRequiredFields || (Boolean(selectedConnectorId) && syncToRemote && writeMode === 'remote_first' && (hasMissingRemoteSheet || hasFormatErrors))"
                data-testid="preservation-commit-btn"
                @click="commitPreservation"
              >
                {{ committing ? (Boolean(selectedConnectorId) && syncToRemote ? '正在校验并写入远程表格...' : '正在本地入库...') : `确认保藏 (${plannedItems.length} 株)` }}
              </button>
            </div>
          </footer>
        </section>

        <!-- Tab 2: 历史批次与预留打印载荷 -->
        <section v-else class="tab-content">
          <div class="batch-history-hint" data-testid="preservation-batch-history-hint">
            历史保藏批次仅保留最近 {{ PRESERVATION_BATCH_HISTORY_LIMIT }} 条，新批次提交后会自动覆盖删除更早的批次；需要留档的标签数据请及时打印或导出 JSON。
          </div>
          <div class="history-backfill-bar wb-surface-muted" data-testid="history-passage-backfill-bar">
            <span class="bar-title">过往项目信息补填：</span>
            <input
              v-model="historyBackfillPassage"
              class="wb-input compact-in small-in"
              placeholder="补填代数（如 P1）"
              aria-label="历史补填传代代数"
              data-testid="history-backfill-passage-input"
            />
            <input
              v-model="historyBackfillDate"
              type="date"
              class="wb-input compact-in small-in"
              aria-label="补填冻存日期"
              data-testid="history-backfill-date-input"
            />
            <button
              type="button"
              class="wb-btn-outline"
              :disabled="Boolean(backfillingPassageKey) || batches.length === 0"
              data-testid="history-backfill-batches-btn"
              @click="backfillAllLegacyPassage('all_batches')"
            >
              {{ backfillingPassageKey === 'all_batches' ? '正在补填历史批次...' : '补填全部历史批次缺失项' }}
            </button>
            <button
              type="button"
              class="wb-btn-outline"
              :disabled="Boolean(backfillingPassageKey)"
              data-testid="history-backfill-all-records-btn"
              @click="backfillAllLegacyPassage('all_missing')"
            >
              {{ backfillingPassageKey === 'all_missing' ? '正在补填全库...' : '补填全部过往库存缺失项' }}
            </button>
          </div>
          <div v-if="loadingBatches" class="empty-queue">正在加载保藏批次历史...</div>
          <div v-else-if="batches.length === 0" class="empty-queue">暂无历史保藏批次记录</div>
          <div v-else class="plan-table-wrap">
            <table class="plan-table">
              <thead>
                <tr>
                  <th>批次 ID</th>
                  <th>来源模块</th>
                  <th>状态</th>
                  <th>总株数 / 已同步 / 失败</th>
                  <th>标签打印</th>
                  <th>创建时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody ref="planTableBodyRef" @keydown="handlePlanTableKeydown">
                <tr v-for="b in batches" :key="b.id">
                  <td class="mono">{{ b.id }}</td>
                  <td>{{ b.source_module }}</td>
                  <td>
                    <span class="wb-chip" :class="batchChipClass(b.status)">{{ formatBatchStatus(b.status) }}</span>
                  </td>
                  <td>{{ b.total_items }} / {{ b.synced_items }} / {{ b.failed_items }}</td>
                  <td>
                    <span class="wb-chip" :class="b.print_status === 'printed' ? 'ok' : 'info'">
                      {{ b.print_status === 'printed' ? '已打印' : '待打印' }}
                    </span>
                    <span
                      v-if="(b.missing_info_count ?? b.missing_passage_count ?? 0) > 0"
                      class="wb-chip warn"
                      :title="`缺失字段：${(b.missing_fields_summary && b.missing_fields_summary.length > 0 ? b.missing_fields_summary : ['代数']).join('、')}`"
                      :data-testid="`batch-missing-info-${b.id}`"
                    >
                      缺信息 {{ b.missing_info_count ?? b.missing_passage_count }} 株
                    </span>
                  </td>
                  <td>{{ (b.created_at || '').replace('T', ' ').slice(0, 19) }}</td>
                  <td class="result-btns">
                    <button
                      type="button"
                      class="wb-btn-primary"
                      :data-testid="`batch-print-btn-${b.id}`"
                      @click="printPreservationBatch(b.id)"
                    >
                      打印标签
                    </button>
                    <button
                      type="button"
                      class="wb-btn-outline"
                      :disabled="batchInfoEditor.loading || batchInfoEditor.saving"
                      :data-testid="`batch-backfill-info-btn-${b.id}`"
                      @click="openBatchInfoEditor(b.id)"
                    >
                      补填信息
                    </button>
                    <button
                      type="button"
                      class="wb-btn-outline"
                      @click="exportBatchPrintPayload(b.id)"
                    >
                      导出打印 JSON
                    </button>
                    <button
                      v-if="b.status === 'remote_failed' || b.status === 'pending_remote'"
                      type="button"
                      class="wb-btn-primary"
                      :disabled="retryingBatchId === b.id"
                      @click="retryRemoteSync(b.id)"
                    >
                      重试写回
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-if="batchInfoEditor.visible" class="batch-info-editor-panel" data-testid="batch-info-editor-panel">
            <div class="batch-info-editor-head">
              <strong>补填批次 {{ batchInfoEditor.batchId }} 标签遗漏信息</strong>
              <button type="button" class="wb-btn-outline" @click="closeBatchInfoEditor">收起</button>
            </div>
            <div class="batch-info-bulk-row">
              <input
                v-model="batchInfoEditor.bulk.passage"
                class="wb-input compact-in small-in"
                placeholder="传代代数（如 P1）"
                aria-label="批次批量代数"
                data-testid="batch-info-bulk-passage"
              />
              <input
                v-model="batchInfoEditor.bulk.storage_date"
                type="date"
                class="wb-input compact-in small-in"
                aria-label="批次批量日期"
                data-testid="batch-info-bulk-date"
              />
              <input
                v-model="batchInfoEditor.bulk.species_latin"
                class="wb-input compact-in"
                placeholder="拉丁学名"
                aria-label="批次批量拉丁学名"
                data-testid="batch-info-bulk-latin"
              />
              <template v-if="batchInfoEditor.hasPhage">
                <input
                  v-model="batchInfoEditor.bulk.host"
                  class="wb-input compact-in small-in"
                  placeholder="最适宿主菌"
                  aria-label="批次批量最适宿主菌"
                  data-testid="batch-info-bulk-host"
                />
                <input
                  v-model="batchInfoEditor.bulk.initial_host_code"
                  class="wb-input compact-in small-in"
                  placeholder="初始宿主菌"
                  aria-label="批次批量初始宿主菌"
                  data-testid="batch-info-bulk-initial-host"
                />
                <input
                  v-model="batchInfoEditor.bulk.max_titer"
                  class="wb-input compact-in small-in"
                  placeholder="最高效价（如 2e10）"
                  aria-label="批次批量最高效价"
                  data-testid="batch-info-bulk-titer"
                />
                <input
                  v-model="batchInfoEditor.bulk.storage_titer"
                  class="wb-input compact-in small-in"
                  placeholder="入库效价（如 1e10）"
                  aria-label="批次批量入库效价"
                  data-testid="batch-info-bulk-storage-titer"
                />
              </template>
              <button
                type="button"
                class="wb-btn-outline"
                data-testid="batch-info-bulk-missing-btn"
                @click="applyBatchInfoEditorBulk(true)"
              >
                仅补填缺失项
              </button>
              <button
                type="button"
                class="wb-btn-outline"
                data-testid="batch-info-bulk-all-btn"
                @click="applyBatchInfoEditorBulk(false)"
              >
                应用至全部行
              </button>
            </div>
            <div v-if="batchInfoEditor.loading" class="empty-queue">正在加载批次样本明细...</div>
            <div v-else class="plan-table-wrap">
              <table class="plan-table" data-testid="batch-info-editor-table">
                <thead>
                  <tr>
                    <th>分配编号</th>
                    <th>冻存孔位</th>
                    <th>中文种名</th>
                    <th>拉丁学名</th>
                    <th>传代代数</th>
                    <th>冻存日期</th>
                    <th>原始编号</th>
                    <template v-if="batchInfoEditor.hasPhage">
                      <th>最适宿主菌</th>
                      <th>初始宿主菌</th>
                      <th>最高效价</th>
                      <th>入库效价</th>
                    </template>
                  </tr>
                </thead>
                <tbody ref="planTableBodyRef" @keydown="handlePlanTableKeydown">
                  <tr v-for="(row, rIdx) in batchInfoEditor.rows" :key="row.sample_code || rIdx">
                    <td class="mono-bold">{{ row.sample_code }}</td>
                    <td class="mono">{{ row.position || '-' }}</td>
                    <td>
                      <input
                        v-model="row.species_cn"
                        class="wb-input mini-in"
                        :class="{ 'input-info-missing': !row.species_cn.trim() }"
                        placeholder="中文种名"
                        :data-testid="`batch-info-row-cn-${rIdx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="row.species_latin"
                        class="wb-input mini-in"
                        :class="{ 'input-info-missing': row.sample_type !== 'Phage' && !row.species_latin.trim() }"
                        placeholder="拉丁学名"
                        :data-testid="`batch-info-row-latin-${rIdx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="row.passage"
                        class="wb-input passage-in"
                        :class="{ 'input-info-missing': isPassageMissing(row.passage) }"
                        placeholder="如 P1"
                        :data-testid="`batch-info-row-passage-${rIdx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="row.storage_date"
                        class="wb-input mini-in"
                        :class="{ 'input-info-missing': !row.storage_date.trim() }"
                        placeholder="YYYY-MM-DD"
                        :data-testid="`batch-info-row-date-${rIdx}`"
                      />
                    </td>
                    <td>
                      <input
                        v-model="row.original_code"
                        class="wb-input mini-in"
                        :class="{ 'input-info-missing': row.sample_type === 'Phage' && !row.original_code.trim() }"
                        placeholder="原编号"
                        :data-testid="`batch-info-row-orig-${rIdx}`"
                      />
                    </td>
                    <template v-if="batchInfoEditor.hasPhage">
                      <td>
                        <input
                          v-model="row.host"
                          class="wb-input mini-in"
                          :class="{ 'input-info-missing': row.sample_type === 'Phage' && !row.host.trim() }"
                          placeholder="最适宿主菌"
                          :data-testid="`batch-info-row-host-${rIdx}`"
                        />
                      </td>
                      <td>
                        <input
                          v-model="row.initial_host_code"
                          class="wb-input mini-in"
                          placeholder="初始宿主菌"
                          :data-testid="`batch-info-row-initial-host-${rIdx}`"
                        />
                      </td>
                      <td>
                        <input
                          v-model="row.max_titer"
                          class="wb-input mini-in"
                          :class="{ 'input-info-missing': row.sample_type === 'Phage' && !row.max_titer.trim() && !row.storage_titer.trim() }"
                          placeholder="最高效价"
                          :data-testid="`batch-info-row-titer-${rIdx}`"
                        />
                      </td>
                      <td>
                        <input
                          v-model="row.storage_titer"
                          class="wb-input mini-in"
                          :class="{ 'input-info-missing': row.sample_type === 'Phage' && !row.storage_titer.trim() && !row.max_titer.trim() }"
                          placeholder="入库效价"
                          :data-testid="`batch-info-row-storage-titer-${rIdx}`"
                        />
                      </td>
                    </template>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="batch-info-editor-foot">
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="batchInfoEditor.saving || batchInfoEditor.rows.length === 0"
                data-testid="batch-info-save-btn"
                @click="saveBatchInfoEditor(false)"
              >
                {{ batchInfoEditor.saving ? '保存中...' : '保存补填信息' }}
              </button>
              <button
                type="button"
                class="wb-btn-primary"
                :disabled="batchInfoEditor.saving || batchInfoEditor.rows.length === 0"
                data-testid="batch-info-save-and-print-btn"
                @click="saveBatchInfoEditor(true)"
              >
                保存并打印标签
              </button>
            </div>
          </div>
        </section>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.preservation-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  width: min(1160px, 95vw);
  max-height: 90vh;
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 24px 48px rgba(15, 23, 42, 0.22);
}

.preservation-dialog::backdrop {
  background: rgba(15, 23, 42, 0.5);
}

.modal-shell {
  display: flex;
  flex-direction: column;
  max-height: 90vh;
}

.modal-title {
  margin: 0;
  font-size: 1.04rem;
  font-weight: 700;
}

.modal-sub {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.tabs-bar {
  display: flex;
  gap: 8px;
  padding: 8px 20px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
}

.modal-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  overflow-y: auto;
}

.tab-content {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.top-controls,
.batch-defaults-bar,
.manual-add-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
}

.batch-defaults-bar {
  border: 1px solid #e2e8f0;
  background: #ffffff;
}

.entity-switch-group {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  background: #e2e8f0;
  border-radius: 7px;
}

.entity-switch-btn {
  padding: 5px 11px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #475569;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.entity-switch-btn.active {
  background: #ffffff;
  color: #2563eb;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.entity-switch-btn.phage.active {
  color: #6d28d9;
}

.ctrl-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 240px;
}

.ctrl-label,
.bar-title {
  font-size: 0.78rem;
  font-weight: 600;
  color: #334155;
  white-space: nowrap;
}

.ctrl-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.inline-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.8rem;
  color: #334155;
  cursor: pointer;
}

.compact-in {
  min-width: 140px;
  flex: 1;
}

.field-wide-in {
  min-width: 196px;
  flex: 1 1 210px;
}

.passage-in {
  min-width: 162px;
  flex: 0 1 172px;
}

.small-in {
  min-width: 112px;
  max-width: 136px;
}

.compact-sel {
  min-width: 150px;
}

.mini-sel {
  min-width: 58px;
}

.mini-in {
  min-width: 100px;
}

.warn-banner {
  padding: 8px 12px;
  border-radius: 8px;
  background: #fef3c7;
  color: #92400e;
  font-size: 0.8rem;
}

.new-genus-panel {
  border: 1px solid #93c5fd;
  background: #eff6ff;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 0.8rem;
}

.new-genus-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.genus-context-note,
.genus-formula-preview {
  font-size: 0.75rem;
  color: #475569;
}

.genus-manual-guide {
  padding: 6px 10px;
  border-radius: 6px;
  background: #fef3c7;
  color: #92400e;
  font-size: 0.75rem;
  font-weight: 600;
}

.conflict-warn {
  color: #b91c1c;
  font-weight: 600;
}

.new-genus-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 8px;
  align-items: center;
}

.plan-table-wrap {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  overflow: auto;
  max-height: 320px;
}

.plan-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.78rem;
}

.plan-table th,
.plan-table td {
  padding: 8px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  white-space: nowrap;
}

.plan-table th {
  position: sticky;
  top: 0;
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
  z-index: 2;
}

.sp-cell,
.genus-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.latin-sub {
  font-size: 0.72rem;
  color: #64748b;
  font-style: italic;
}

.mono,
.mono-bold {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.mono-bold {
  font-weight: 700;
  color: #0f172a;
}

.warn-link {
  color: #d97706;
  font-size: 0.72rem;
  padding: 0;
  text-align: left;
}

.genus-pending {
  font-size: 0.74rem;
  color: #b45309;
}

.empty-queue {
  text-align: center;
  padding: 28px;
  color: #64748b;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  font-size: 0.84rem;
}

.batch-history-hint {
  padding: 8px 12px;
  border: 1px solid #bfdbfe;
  border-radius: 8px;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 0.76rem;
  line-height: 1.5;
}

.commit-footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding-top: 10px;
  border-top: 1px solid #e2e8f0;
}

.commit-result-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border-radius: 8px;
}

.result-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}

.result-btns {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.remote-msg {
  margin: 0;
  font-size: 0.8rem;
  color: #475569;
}

.pending-placement-result-hint {
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid #fdba74;
  background: #fff7ed;
  color: #9a3412;
  font-size: 0.8rem;
  line-height: 1.5;
}

.tsv-fallback-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.tsv-head {
  font-size: 0.78rem;
  color: #334155;
  font-weight: 600;
}

.tsv-sheet-block {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #ffffff;
  padding: 8px 10px;
}

.tsv-sheet-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
  font-size: 0.78rem;
}

.tsv-pre {
  margin: 0;
  font-size: 0.73rem;
  overflow-x: auto;
  color: #1e293b;
}

.physical-bindings-panel {
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.bindings-panel-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 0.8rem;
}

.bindings-panel-hint {
  font-size: 0.74rem;
  color: #64748b;
}

.bindings-grid {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.binding-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.binding-card.is-conflict {
  border-color: #fca5a5;
  background: #fef2f2;
}

.binding-card-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.binding-title-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.binding-path-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 0.76rem;
  color: #475569;
}

.rename-tag {
  font-size: 0.72rem;
  color: #1d4ed8;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  padding: 1px 6px;
  border-radius: 4px;
}

.binding-cascade-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.binding-conflict-alert {
  font-size: 0.75rem;
  font-weight: 600;
  color: #b91c1c;
}

.footer-submit-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.conflict-footer-warn {
  font-size: 0.76rem;
  font-weight: 600;
  color: #b91c1c;
}

.physical-tour-summary {
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  border-radius: 8px;
  padding: 10px 12px;
}

.tour-summary-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  font-size: 0.8rem;
}

.tour-stops-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}

.tour-stop-chip {
  font-size: 0.74rem;
  color: #1e40af;
  background: #ffffff;
  border: 1px solid #93c5fd;
  padding: 2px 8px;
  border-radius: 999px;
}

.missing-sheet-banner {
  border: 1px solid #fcd34d;
  background: #fffbeb;
  color: #92400e;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 0.8rem;
}

.missing-sheet-line {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.format-error-banner,
.required-error-banner,
.remote-error-card {
  border: 1px solid #fca5a5;
  background: #fef2f2;
  color: #991b1b;
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 0.8rem;
}

.req-star {
  color: #dc2626;
  margin-left: 2px;
  font-weight: 700;
}

.input-required-missing {
  border-color: #ef4444;
  background: #fff5f5;
}

.remote-error-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}

.remote-error-msg {
  margin: 4px 0 0;
  color: #b91c1c;
}

.footer-mode-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.local-only-hint {
  font-size: 0.78rem;
  color: #475569;
  font-weight: 500;
}

.tube-count-batch {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.78rem;
  font-weight: 600;
  color: #334155;
  white-space: nowrap;
}

.tube-count-in {
  width: 56px;
  min-width: 56px;
  text-align: center;
}

.passage-in {
  width: 82px;
  min-width: 78px;
  text-align: center;
}

.history-backfill-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 8px;
}

.batch-info-editor-panel {
  border: 1px solid #93c5fd;
  background: #f8fafc;
  border-radius: 8px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.batch-info-editor-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 0.85rem;
}

.batch-info-bulk-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.batch-info-editor-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.input-info-missing {
  border-color: #f59e0b;
  background: #fffbeb;
}

.wb-btn-outline.danger {
  color: #dc2626;
  border-color: #fca5a5;
}

.wb-btn-outline.danger:hover:not(:disabled) {
  background: #fef2f2;
  border-color: #ef4444;
}

.phage-traits-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 112px;
}
</style>
