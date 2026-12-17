<script setup lang="ts">
/**
 * MatchingExperimentDesign - 配型实验设计（紧凑双栏）
 * 左栏：宿主 / 噬菌体范围（支持编号区间、拖拽框选）；右栏：实验信息、板型与排布、规模预演与生成。
 * 布局几何由 utils/plateLayout 统一生成（方皿与圆皿都用行列网格），后端仅校验。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import MatchingPlateOrderDialog from './PlateOrderDialog.vue'
import StrainPhageRangePicker from './StrainPhageRangePicker.vue'
import { getBridge } from '../../../../../bridge'
import type { MatchingPanel } from '../../../../../bridge/domains/biobankMatching'
import type { ExperimentDesignSeed } from '../composables/useMatchingWorkspace'
import { useAppStore } from '../../../../../stores/app'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useStrainStore } from '../../../../../stores/strain'
import { createLogger } from '../../../../../utils/logger'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import { compareRecordCode, recordLabel } from '../utils/rangePicker'
import type { RangePickerRecord } from '../utils/rangePicker'
import {
  buildRowCounts,
  estimatePlates,
  generateRowLayout,
  orderPointsForFill,
  PLATE_PRESETS,
  type DishShape,
  type FillOrder,
  type PlateLayout,
  type PlatePoint,
} from '../../../../../utils/plateLayout'

const logger = createLogger('MatchingExperimentDesign')

interface Props {
  panelId: string | null
  panel: MatchingPanel | null
  prefillSeed?: ExperimentDesignSeed | null
}
const props = withDefaults(defineProps<Props>(), {
  prefillSeed: null,
})

const emit = defineEmits<{
  (e: 'generated', plateCount: number): void
  (e: 'go-reading'): void
  (e: 'select-panel', panelId: string): void
  (e: 'consumed-seed'): void
}>()

const appStore = useAppStore()
const confirmDialog = useConfirmDialog()
const strainStore = useStrainStore()

const experimentCode = ref('')
const assayDate = ref('')
const operator = ref('')
const newExperimentName = ref('')
const creating = ref(false)
const selectedHostIds = ref<string[]>([])
const selectedPhageIds = ref<string[]>([])
const dishShape = ref<DishShape>('square')
const rowCounts = ref<number[]>(buildRowCounts(36))
const rowCount = ref(rowCounts.value.length)
const fillOrder = ref<FillOrder>('row')
const pointOrder = ref<string[] | null>(null)
/** 板图编辑器返回的点位几何（自由摆放/占位孔）；为空时按行列规则生成 */
const layoutOverride = ref<PlatePoint[] | null>(null)
/** 正在从已保存实验回填时，抑制行数 watch 清空自定义顺序 */
let restoringRows = false
const orderDialogOpen = ref(false)
const replicateCount = ref(1)
const generating = ref(false)
const generatedSummary = ref('')
const activePendingSeed = ref<ExperimentDesignSeed | null>(null)
let preserveSeedAcrossCreate = false

const allHosts = computed(() =>
  strainStore.records.filter((r) => r.sampleType === 'Bacteria').sort(compareRecordCode)
)
const allPhages = computed(() =>
  strainStore.records.filter((r) => r.sampleType === 'Phage').sort(compareRecordCode)
)
const hostPickerRecords = computed<RangePickerRecord[]>(() => allHosts.value as RangePickerRecord[])
const phagePickerRecords = computed<RangePickerRecord[]>(() => allPhages.value as RangePickerRecord[])

const layout = computed<PlateLayout>(() => {
  const base = generateRowLayout(dishShape.value, rowCounts.value)
  const override = layoutOverride.value
  let result: PlateLayout =
    override && override.length
      ? {
          ...base,
          capacity: override.length,
          points: override.map((point) => ({ ...point })),
        }
      : base
  const custom = pointOrder.value
  if (custom) {
    const labels = new Set(result.points.map((point) => point.label))
    const filtered = custom.filter((label) => labels.has(label))
    if (filtered.length) result = { ...result, point_order: filtered }
  }
  return result
})
const layoutWarnings = computed(() => layout.value.warnings)
const gridSummary = computed(() => {
  const counts = rowCounts.value.filter((count) => count > 0)
  if (counts.length === 0) return '0 行'
  const min = Math.min(...counts)
  const max = Math.max(...counts)
  return min === max ? `${counts.length} 行 × ${min} 列` : `${counts.length} 行（每行 ${min}~${max} 点）`
})

const usableCapacity = computed(() => {
  const placeholders = layout.value.points.filter((point) => point.placeholder).length
  return Math.max(1, layout.value.capacity - placeholders)
})

const preview = computed(() =>
  estimatePlates(
    selectedHostIds.value.length,
    selectedPhageIds.value.length,
    usableCapacity.value,
    replicateCount.value
  )
)

const canGenerate = computed(
  () =>
    Boolean(props.panelId) &&
    selectedHostIds.value.length > 0 &&
    selectedPhageIds.value.length > 0 &&
    layout.value.capacity > 0 &&
    !generating.value
)

const presets = computed(() => PLATE_PRESETS[dishShape.value])

const presetSelectValue = computed<number>({
  get: () => {
    const total = layout.value.capacity
    const matched = presets.value.find((preset) => preset.capacity === total)
    return matched ? matched.capacity : -1
  },
  set: (value: number) => {
    if (value > 0) applyRowCounts(buildRowCounts(value))
  },
})

function applyRowCounts(next: number[]): void {
  rowCounts.value = next.length ? next : [6]
  rowCount.value = rowCounts.value.length
}

/** 从已保存的布局回算逐行点数，支持不等长行。 */
function rowCountsFromLayout(points: Array<{ row: number | null }> | undefined): number[] | null {
  if (!points || points.length === 0) return null
  const buckets = new Map<number, number>()
  for (const point of points) {
    const row = point.row ?? 0
    buckets.set(row, (buckets.get(row) ?? 0) + 1)
  }
  return [...buckets.entries()].sort((a, b) => a[0] - b[0]).map(([, count]) => count)
}

function onRowCountChange(value: number): void {
  const target = Math.max(1, Math.min(26, Math.round(Number(value) || 1)))
  const next = [...rowCounts.value]
  while (next.length < target) next.push(next[next.length - 1] ?? 6)
  rowCounts.value = next.slice(0, target)
  rowCount.value = rowCounts.value.length
}

function onRowPointsChange(index: number, value: number): void {
  const target = Math.max(1, Math.min(26, Math.round(Number(value) || 1)))
  const next = [...rowCounts.value]
  next[index] = target
  rowCounts.value = next
}

function toggleOrderEditor(): void {
  orderDialogOpen.value = true
}

/** 板图编辑器给出的标签顺序与点位几何（含自由摆放/占位孔） */
async function applyPointOrder(payload: { order: string[]; points: PlatePoint[] }): Promise<void> {
  pointOrder.value = payload.order
  layoutOverride.value = payload.points.map((point) => ({ ...point }))
  orderDialogOpen.value = false
  if (!props.panelId) {
    appStore.showNotification('点位顺序已应用', 'success')
    return
  }
  let hasPlates = false
  try {
    const res = await getBridge().listMatchingPlates(props.panelId)
    hasPlates = Array.isArray(res?.items) && res.items.length > 0
  } catch (err) {
    logger.warn('检查当前实验是否已生成实验板失败', err)
    hasPlates = false
  }
  if (!hasPlates) {
    appStore.showNotification('点位顺序已应用，生成实验板后生效', 'success')
    return
  }
  if (!canGenerate.value) {
    appStore.showNotification('顺序已应用；补齐宿主/噬菌体范围后重新生成实验板即可生效', 'info')
    return
  }
  const confirmed = await confirmDialog.confirm({
    title: '让新点位顺序生效',
    message:
      '检测到该实验已经生成过实验板。是否立即按新顺序重新生成？已录入读数的板会保留原顺序，避免读数错位。',
    confirmText: '重新生成',
    cancelText: '稍后手动生成',
  })
  if (!confirmed) {
    appStore.showNotification('顺序已应用；请点击「生成实验板」使其生效', 'info')
    return
  }
  await handleGenerate()
}

const defaultOrder = computed(() =>
  orderPointsForFill(layout.value, fillOrder.value)
    .map((idx) => layout.value.points[idx]?.label ?? '')
    .filter(Boolean)
)

/** 已选噬菌体编号（按选择顺序），板图编辑器里按「第几位」显示 */
const selectedPhageCodes = computed(() =>
  allPhages.value
    .filter((record) => selectedPhageIds.value.includes(record.id))
    .map((record) => recordLabel(record))
)

function resetOrder(): void {
  pointOrder.value = null
  layoutOverride.value = null
}

watch(
  () => rowCounts.value.join(','),
  () => {
    if (restoringRows) return
    pointOrder.value = null
    layoutOverride.value = null
    orderDialogOpen.value = false
  }
)

function defaultCode(): string {
  const now = new Date()
  const mmdd = `${String(now.getMonth() + 1).padStart(2, '0')}${String(now.getDate()).padStart(2, '0')}`
  return `E${mmdd}`
}

function resetFromPanel(): void {
  const panel = props.panel
  restoringRows = true
  experimentCode.value = panel?.experiment_code || defaultCode()
  assayDate.value = panel?.assay_date || new Date().toISOString().slice(0, 10)
  operator.value = panel?.operator || ''
  const scope = (panel?.layout as { scope?: { hosts?: Array<{ id?: string; sample_id?: string }>; phages?: Array<{ id?: string; sample_id?: string }> } } | null)?.scope
  const scopeHostIds = (scope?.hosts || [])
    .map((h) => h.id || h.sample_id || '')
    .filter(Boolean)
  const scopePhageIds = (scope?.phages || [])
    .map((p) => p.id || p.sample_id || '')
    .filter(Boolean)
  if (!preserveSeedAcrossCreate || scopeHostIds.length > 0 || scopePhageIds.length > 0) {
    selectedHostIds.value = scopeHostIds
    selectedPhageIds.value = scopePhageIds
  }
  preserveSeedAcrossCreate = false
  if (panel?.dish_shape === 'round' || panel?.dish_shape === 'square') {
    dishShape.value = panel.dish_shape
  }
  const savedRows = rowCountsFromLayout(
    (panel?.layout as { points?: Array<{ row: number | null }> } | null)?.points
  )
  if (savedRows) applyRowCounts(savedRows)
  else if (panel?.plate_capacity) applyRowCounts(buildRowCounts(panel.plate_capacity))
  const savedPoints = (panel?.layout as { points?: PlatePoint[] } | null)?.points
  if (savedPoints && savedPoints.length) {
    layoutOverride.value = savedPoints.map((point) => ({ ...point }))
  } else {
    layoutOverride.value = null
  }
  const savedOrder = (panel?.layout as { point_order?: string[] } | null)?.point_order
  pointOrder.value = savedOrder && savedOrder.length ? [...savedOrder] : null
  orderDialogOpen.value = false
  if (panel?.fill_order === 'row' || panel?.fill_order === 'col' || panel?.fill_order === 'serpentine') {
    fillOrder.value = panel.fill_order
  }
  if (panel?.replicate_count) replicateCount.value = panel.replicate_count
  generatedSummary.value = ''
  void nextTick(() => {
    restoringRows = false
  })
}

function onShapeChange(shape: DishShape): void {
  dishShape.value = shape
  pointOrder.value = null
  layoutOverride.value = null
  applyRowCounts(buildRowCounts(PLATE_PRESETS[shape][0]?.capacity ?? 24))
}

function onEnterCreateExperiment(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  void createExperiment()
}

async function createExperiment(): Promise<void> {
  const name = newExperimentName.value.trim()
  if (!name) return
  creating.value = true
  try {
    const res = await getBridge().createMatchingPanel({ name, assay_method: 'spot' })
    if (res?.success === false || !res?.item) {
      appStore.showNotification(res?.error || '创建实验失败', 'error')
      return
    }
    appStore.showNotification(`已创建配型实验「${res.item.name}」`, 'success')
    newExperimentName.value = ''
    if (selectedHostIds.value.length > 0 || selectedPhageIds.value.length > 0) {
      preserveSeedAcrossCreate = true
    }
    emit('select-panel', res.item.id)
  } catch (err) {
    logger.error('创建实验异常', err)
    appStore.showNotification('创建实验失败', 'error')
  } finally {
    creating.value = false
  }
}

async function handleGenerate(): Promise<void> {
  if (!props.panelId || !canGenerate.value) return
  // 其他设备可能只加载了部分台账：先核对已选 ID 是否都能在本地记录中找到，避免静默少生成板
  const missingHosts = selectedHostIds.value.filter((id) => !allHosts.value.some((record) => record.id === id))
  const missingPhages = selectedPhageIds.value.filter((id) => !allPhages.value.some((record) => record.id === id))
  if (missingHosts.length > 0 || missingPhages.length > 0) {
    appStore.showNotification(
      `有 ${missingHosts.length} 个宿主、${missingPhages.length} 个噬菌体尚未加载，正在重新拉取台账…`,
      'warning'
    )
    await strainStore.initFromDatabase?.(true)
    await nextTick()
    const stillMissingHosts = selectedHostIds.value.filter((id) => !allHosts.value.some((record) => record.id === id))
    const stillMissingPhages = selectedPhageIds.value.filter((id) => !allPhages.value.some((record) => record.id === id))
    if (stillMissingHosts.length > 0 || stillMissingPhages.length > 0) {
      appStore.showNotification(
        `已选样本仍有 ${stillMissingHosts.length} 个宿主、${stillMissingPhages.length} 个噬菌体未找到，已取消生成；请刷新台账后重试`,
        'error'
      )
      return
    }
  }
  const hostRecords = allHosts.value.filter((r) => selectedHostIds.value.includes(r.id))
  const phageRecords = allPhages.value.filter((r) => selectedPhageIds.value.includes(r.id))
  generating.value = true
  try {
    const res = await getBridge().generateMatchingPlates(props.panelId, {
      hosts: hostRecords.map((r) => ({
        sample_id: r.id,
        name: recordLabel(r),
        species: r.species,
      })),
      phages: phageRecords.map((r) => ({
        sample_id: r.id,
        name: recordLabel(r),
        species: r.species,
      })),
      layout: layout.value,
      fill_order: fillOrder.value,
      replicate_count: replicateCount.value,
      experiment_code: experimentCode.value.trim() || undefined,
      operator: operator.value.trim() || undefined,
      assay_date: assayDate.value || undefined,
    })
    if (res?.success === false) {
      appStore.showNotification(res.error || '生成实验板失败', 'error')
      return
    }
    if (res?.warning) {
      appStore.showNotification(res.warning, 'warning')
    }
    const plateCount = Number(res?.generated_plates || res?.plates?.length || 0)
    generatedSummary.value = `已生成 ${plateCount} 块板 · 实验短码 ${res?.experiment_code || experimentCode.value}`
    appStore.showNotification(`实验设计已保存，共 ${plateCount} 块板`, 'success')
    emit('generated', plateCount)
  } catch (err) {
    logger.error('生成实验板异常', err)
    appStore.showNotification('生成实验板失败', 'error')
  } finally {
    generating.value = false
  }
}

function matchRecordIdsFromSeed(
  pool: RangePickerRecord[],
  ids: string[],
  names: string[]
): string[] {
  const idSet = new Set(ids.filter((x) => x && !x.startsWith('ext:')))
  const nameSet = new Set(names.map((n) => n.trim().toUpperCase()).filter(Boolean))
  return pool
    .filter((rec) => {
      if (idSet.has(rec.id)) return true
      const lbl = recordLabel(rec).toUpperCase()
      const sc = String(rec.sampleCode || '').trim().toUpperCase()
      const nm = String(rec.name || '').trim().toUpperCase()
      return nameSet.has(lbl) || nameSet.has(sc) || nameSet.has(nm)
    })
    .map((r) => r.id)
}

function tryApplyPrefillSeed(): void {
  const seed = activePendingSeed.value
  if (!seed) return
  if (allHosts.value.length === 0 && allPhages.value.length === 0) return

  const matchedHosts = matchRecordIdsFromSeed(hostPickerRecords.value, seed.hostIds, seed.hostNames)
  const matchedPhages = matchRecordIdsFromSeed(phagePickerRecords.value, seed.phageIds, seed.phageNames)
  if (matchedHosts.length > 0) {
    selectedHostIds.value = matchedHosts
  }
  if (matchedPhages.length > 0) {
    selectedPhageIds.value = matchedPhages
  }
  if (!props.panelId && seed.suggestedTitle && !newExperimentName.value.trim()) {
    newExperimentName.value = seed.suggestedTitle
  }
  if (matchedHosts.length > 0 || matchedPhages.length > 0) {
    appStore.showNotification(
      `已预填 ${matchedHosts.length} 株宿主与 ${matchedPhages.length} 株噬菌体至实验范围`,
      'success'
    )
    activePendingSeed.value = null
    emit('consumed-seed')
  }
}

onMounted(() => {
  resetFromPanel()
  if (props.prefillSeed) {
    activePendingSeed.value = props.prefillSeed
  }
  if (!strainStore.isInitialized) {
    void strainStore.initFromDatabase?.(true)
  }
  tryApplyPrefillSeed()
})

watch(
  () => props.prefillSeed?.nonce,
  () => {
    if (props.prefillSeed) {
      activePendingSeed.value = props.prefillSeed
      tryApplyPrefillSeed()
    }
  }
)

watch(
  () => allHosts.value.length + allPhages.value.length,
  () => {
    if (activePendingSeed.value) {
      tryApplyPrefillSeed()
    }
  }
)

watch(
  () => props.panel?.id,
  () => resetFromPanel()
)
</script>

<template>
  <div class="experiment-design">
    <section v-if="!panelId" class="wb-card create-card" data-testid="create-experiment-card">
      <span class="step-badge">Step 0</span>
      <input
        v-model="newExperimentName"
        class="wb-input create-name-input"
        data-testid="new-experiment-name-input"
        placeholder="命名本次配型实验，例如 2026-12 肺炎克雷伯菌宿主谱"
        @keydown.enter="onEnterCreateExperiment"
      />
      <button
        type="button"
        class="wb-btn-primary"
        data-testid="create-experiment-btn"
        :disabled="creating || !newExperimentName.trim()"
        @click="createExperiment"
      >
        {{ creating ? '创建中...' : '创建实验' }}
      </button>
    </section>

    <div class="design-grid">
      <!-- 左栏：范围选择 -->
      <section class="wb-card step-card scope-card">
        <header class="step-header">
          <span class="step-badge">Step 2</span>
          <h3>菌株 / 噬菌体范围</h3>
          <span class="step-hint">一板一宿主；支持编号区间与拖拽框选</span>
        </header>

        <StrainPhageRangePicker
          v-model:selected-host-ids="selectedHostIds"
          v-model:selected-phage-ids="selectedPhageIds"
          :hosts="hostPickerRecords"
          :phages="phagePickerRecords"
          :auto-sort="false"
        />
      </section>

      <!-- 右栏：实验信息 / 板型 / 预演 -->
      <div class="meta-column">
        <section class="wb-card step-card">
          <header class="step-header">
            <span class="step-badge">Step 1</span>
            <h3>实验信息</h3>
          </header>
          <div class="form-grid compact-3">
            <label class="field">
              <span>实验短码</span>
              <input v-model="experimentCode" class="wb-input" data-testid="experiment-code-input" />
            </label>
            <label class="field">
              <span>实验日期</span>
              <input v-model="assayDate" type="date" class="wb-input" data-testid="experiment-date-input" />
            </label>
            <label class="field">
              <span>操作员</span>
              <input v-model="operator" class="wb-input" data-testid="experiment-operator-input" />
            </label>
          </div>
        </section>

        <section class="wb-card step-card">
          <header class="step-header">
            <span class="step-badge">Step 3</span>
            <h3>板型与排布</h3>
            <span class="step-hint">圆皿同样按行列布点</span>
          </header>
          <div class="form-grid compact-2">
            <label class="field">
              <span>平板类型</span>
              <select
                class="wb-select"
                data-testid="dish-shape-select"
                :value="dishShape"
                @change="onShapeChange(($event.target as HTMLSelectElement).value as DishShape)"
              >
                <option value="square">方皿</option>
                <option value="round">圆皿</option>
              </select>
            </label>
            <label class="field">
              <span>每板点样数（预设）</span>
              <select v-model="presetSelectValue" class="wb-select" data-testid="plate-capacity-select">
                <option v-for="preset in presets" :key="preset.capacity" :value="preset.capacity">
                  {{ preset.label }}
                </option>
                <option :value="-1">自定义点数 / 逐行调整</option>
              </select>
            </label>
            <label class="field">
              <span>行数</span>
              <input
                :value="rowCount"
                type="number"
                min="1"
                max="26"
                step="1"
                class="wb-input"
                data-testid="row-count-input"
                @input="onRowCountChange(($event.target as HTMLInputElement).valueAsNumber)"
              />
            </label>
            <label class="field">
              <span>填充顺序</span>
              <select v-model="fillOrder" class="wb-select" data-testid="fill-order-select">
                <option value="row">行优先</option>
                <option value="col">列优先</option>
                <option value="serpentine">蛇形（往返）</option>
              </select>
            </label>
            <label class="field">
              <span>复孔数</span>
              <select v-model.number="replicateCount" class="wb-select" data-testid="replicate-select">
                <option :value="1">1（默认）</option>
                <option :value="2">2（复孔）</option>
                <option :value="3">3（三复孔）</option>
              </select>
            </label>
          </div>

          <div class="row-points-box">
            <span class="row-points-label">每行点数</span>
            <div class="row-points-grid" data-testid="row-points-grid">
              <label v-for="(count, index) in rowCounts" :key="index" class="row-point-item">
                <span>行{{ index + 1 }}</span>
                <input
                  :value="count"
                  type="number"
                  min="1"
                  max="26"
                  step="1"
                  class="wb-input row-point-input"
                  :data-testid="`row-points-input-${index}`"
                  @input="onRowPointsChange(index, ($event.target as HTMLInputElement).valueAsNumber)"
                />
              </label>
            </div>
          </div>

          <div class="order-box">
            <button
              type="button"
              class="mini-btn"
              data-testid="open-order-dialog"
              @click="toggleOrderEditor"
            >
              在板图上拖拽调整点位顺序
            </button>
            <button
              v-if="pointOrder"
              type="button"
              class="mini-btn"
              data-testid="reset-order-btn"
              @click="resetOrder"
            >
              恢复默认顺序
            </button>
            <span v-if="pointOrder" class="hint-text">已自定义 {{ pointOrder.length }} 个点位顺序</span>
          </div>

          <div class="layout-preview-row">
            <div class="layout-preview" :class="`shape-${dishShape}`">
              <span
                v-for="point in layout.points"
                :key="point.label"
                class="preview-dot"
                :style="{ left: `${point.x * 100}%`, top: `${point.y * 100}%` }"
                :title="point.label"
              />
              <span class="preview-notch">方位锚</span>
            </div>
            <div class="preview-meta">
              <p class="preview-strong">
                每板 {{ layout.capacity }} 点 · {{ gridSummary }}
              </p>
              <p v-if="layoutWarnings.length" class="warning-text">{{ layoutWarnings.join('；') }}</p>
              <p class="hint-text">视图旋转/镜像只影响显示，不改变落库坐标。</p>
            </div>
          </div>
        </section>

        <section class="wb-card step-card">
          <header class="step-header">
            <span class="step-badge">Step 4</span>
            <h3>规模预演</h3>
          </header>
          <div class="summary-strip" data-testid="experiment-summary">
            <div class="summary-item">
              <span class="summary-label">平板总数</span>
              <strong>{{ preview.totalPlates }}</strong>
            </div>
            <div class="summary-item">
              <span class="summary-label">点位总数</span>
              <strong>{{ preview.totalWells }}</strong>
            </div>
            <div class="summary-item">
              <span class="summary-label">每宿主分段</span>
              <strong>{{ preview.blocks }}</strong>
            </div>
            <div class="summary-item">
              <span class="summary-label">末板点样数</span>
              <strong>{{ preview.lastFill }}</strong>
            </div>
          </div>
          <p class="hint-text">
            {{ selectedHostIds.length }} 宿主 × {{ selectedPhageIds.length }} 噬菌体 ÷ 每板
            {{ layout.capacity }} 点<span v-if="replicateCount > 1"> × {{ replicateCount }} 复孔</span>
          </p>
          <div class="generate-row">
            <button
              type="button"
              class="wb-btn-primary"
              data-testid="generate-plates-btn"
              :disabled="!canGenerate"
              @click="handleGenerate"
            >
              {{ generating ? '生成中...' : '生成实验板' }}
            </button>
            <button
              v-if="generatedSummary"
              type="button"
              class="wb-btn-outline"
              data-testid="goto-reading-btn"
              @click="emit('go-reading')"
            >
              去录入读数
            </button>
            <span v-if="!panelId" class="warning-text">请先创建或选择配型实验面板</span>
          </div>
          <p v-if="generatedSummary" class="generated-summary" data-testid="generate-result">
            {{ generatedSummary }}
          </p>
        </section>
      </div>
    </div>

    <MatchingPlateOrderDialog
      :open="orderDialogOpen"
      :layout="layout"
      :default-order="defaultOrder"
      :current-order="pointOrder"
      :phage-sequence="selectedPhageCodes"
      :allow-layout-editing="true"
      title="板布局与点位顺序"
      @close="orderDialogOpen = false"
      @apply="applyPointOrder"
    />
  </div>
</template>

<style scoped src="./ExperimentDesignPanel.css"></style>
