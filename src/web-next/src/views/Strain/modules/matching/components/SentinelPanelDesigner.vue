<script setup lang="ts">
/**
 * SentinelPanelDesigner - 代表筛选组合（与表型相似推测保持同一高密度单卡片视觉风格）
 * 支持三视角：挑代表宿主筛噬菌体 / 挑代表噬菌体分型宿主 / 未配型新菌群初筛。
 * 进阶选项、难治盲区及临时草稿试算均按需折叠，让代表株方案清单直接位于首屏中心。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  ColdStartPanelResponse,
  PhenotypeSimilarityEntityType,
  SentinelDesignMode,
  SentinelInferResponse,
  SentinelPanelResponse,
  SentinelProbeEntry,
} from '../../../../../bridge/domains/biobankMatching'
import SpeciesGenusFilter from '../../../../../components/strain/SpeciesGenusFilter.vue'
import { useStrainStore } from '../../../../../stores/strain'
import {
  buildRecordSpeciesGroups,
  selectedGenusCodes,
  type RecordSpeciesLike,
} from '../../../../../utils/hostSpeciesGroups'
import { createLogger } from '../../../../../utils/logger'
import type { ExperimentDesignSeed } from '../composables/useMatchingWorkspace'

const logger = createLogger('SentinelPanelDesigner')

interface Props {
  panelId?: string | null
  hostSpecies?: string
  minLysisScore?: number
  minEop?: number
  scopeRevision?: number
  hasAssayData?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  panelId: null,
  hostSpecies: '',
  minLysisScore: 2,
  minEop: 0.01,
  scopeRevision: 0,
  hasAssayData: true,
})

const emit = defineEmits<{
  (e: 'send-to-design', seed: Omit<ExperimentDesignSeed, 'nonce'>): void
}>()

const strainStore = useStrainStore()
type PanelViewMode = 'phage' | 'host' | 'cold_start'
const viewMode = ref<PanelViewMode>(props.hasAssayData ? 'phage' : 'cold_start')

// 矩阵挑选参数（默认由算法自动计算最合适株数）
const strategyMode = ref<SentinelDesignMode>('hybrid')
const useAutoMatrixSize = ref<boolean>(true)
const maxPanelSize = ref<number>(8)
const anchorOnly = ref<boolean>(true)
const redundancy = ref<number>(1)
const preferSequenced = ref<boolean>(false)
const lockedProbeIds = ref<string[]>([])
const showAdvancedOptions = ref<boolean>(false)

const loadingMatrix = ref<boolean>(false)
const errorMatrix = ref<string>('')
const matrixReport = ref<SentinelPanelResponse | null>(null)
const showBlindSpots = ref<boolean>(false)

// 低频折叠工具：不入库临时草稿试算
const showScratchInfer = ref<boolean>(false)
const probeReadings = ref<Record<string, string>>({})
const inferring = ref<boolean>(false)
const inferReport = ref<SentinelInferResponse | null>(null)

// 未配型新菌群参数（默认自动计算最佳覆盖株数）
const coldSelectedSpecies = ref<string[]>([])
const useAutoColdSize = ref<boolean>(true)
const coldPanelSize = ref<number>(10)
const coldPreferSequenced = ref<boolean>(false)
const loadingCold = ref<boolean>(false)
const errorCold = ref<string>('')
const coldReport = ref<ColdStartPanelResponse | null>(null)

let reqSeq = 0

const ROLE_LABEL_MAP: Record<string, string> = {
  enrichment_bait: '广谱初筛',
  diagnostic_indicator: '分型辨别',
  orthogonal_confirmation: '交叉确认',
  backup_redundancy: '备用平替',
  locked_seed: '手动必选',
}

function formatRoleLabel(role: string): string {
  return ROLE_LABEL_MAP[role] || '代表株'
}

const READING_GRADE_OPTIONS = ['', '-', '±', '+', '++', '+++', 'CL']

const isPhageTarget = computed(() => viewMode.value === 'phage')
const probeNoun = computed(() => (isPhageTarget.value ? '宿主' : '噬菌体'))
const targetNoun = computed(() => (isPhageTarget.value ? '噬菌体' : '宿主'))

const allBacteriaRecords = computed(() =>
  (strainStore.records || []).filter((r) => r.sampleType === 'Bacteria')
)

const coldSpeciesGroups = computed(() =>
  buildRecordSpeciesGroups(allBacteriaRecords.value as RecordSpeciesLike[])
)

const coldTotalCount = computed(() =>
  coldSpeciesGroups.value.reduce((sum, g) => sum + g.count, 0)
)

const hasActiveReadingInput = computed(() =>
  Object.values(probeReadings.value).some((v) => String(v || '').trim() !== '')
)

const blindOrUnresponsiveList = computed(() => {
  const rep = matrixReport.value
  if (!rep) return []
  return rep.target_role === 'phage' ? rep.unresponsive_probes : rep.blind_spot_targets
})

const groupedBlindSpots = computed<Array<{ species: string; items: Array<{ entity_id: string; name: string; species: string }> }>>(() => {
  const buckets = new Map<string, Array<{ entity_id: string; name: string; species: string }>>()
  for (const item of blindOrUnresponsiveList.value) {
    const sp = (item.species || '').trim() || '未标注物种'
    const list = buckets.get(sp)
    if (list) list.push(item)
    else buckets.set(sp, [item])
  }
  return Array.from(buckets.entries())
    .map(([species, items]) => ({ species, items }))
    .sort((a, b) => b.items.length - a.items.length || a.species.localeCompare(b.species))
})

async function runMatrixDesign(): Promise<void> {
  if (viewMode.value === 'cold_start') return
  const targetRole: PhenotypeSimilarityEntityType = viewMode.value
  const seq = ++reqSeq
  loadingMatrix.value = true
  errorMatrix.value = ''
  try {
    const manualSize = Number.isFinite(Number(maxPanelSize.value))
      ? Math.max(1, Math.min(30, Math.round(Number(maxPanelSize.value))))
      : 8
    const res = await getBridge().createSentinelPanel({
      target_role: targetRole,
      mode: strategyMode.value,
      panel_id: props.panelId,
      host_species: props.hostSpecies?.trim() || undefined,
      max_panel_size: useAutoMatrixSize.value ? null : manualSize,
      min_lysis_score: props.minLysisScore,
      min_eop: props.minEop,
      anchor_only: anchorOnly.value,
      redundancy: redundancy.value,
      prefer_sequenced: preferSequenced.value,
      locked_probe_ids: lockedProbeIds.value,
      compute_loo: true,
    })
    if (seq !== reqSeq) return
    if (res && res.success !== false) {
      matrixReport.value = res
      if (useAutoMatrixSize.value && res.summary.selected_count > 0) {
        maxPanelSize.value = res.summary.selected_count
      }
      inferReport.value = null
      const nextMap: Record<string, string> = {}
      for (const p of res.panel_probes) {
        nextMap[p.entity_id] = probeReadings.value[p.entity_id] ?? ''
      }
      probeReadings.value = nextMap
    } else {
      errorMatrix.value = res?.error || '计算代表筛选组合失败'
    }
  } catch (err) {
    if (seq !== reqSeq) return
    logger.error('计算代表筛选组合异常', err)
    errorMatrix.value = '计算代表筛选组合时发生异常'
  } finally {
    if (seq === reqSeq) loadingMatrix.value = false
  }
}

function applyManualMatrixSize(nextSize?: number): void {
  if (typeof nextSize === 'number' && Number.isFinite(nextSize)) {
    maxPanelSize.value = Math.max(1, Math.min(30, Math.round(nextSize)))
  }
  useAutoMatrixSize.value = false
  void runMatrixDesign()
}

function restoreAutoMatrixSize(): void {
  useAutoMatrixSize.value = true
  void runMatrixDesign()
}

async function runColdStartDesign(): Promise<void> {
  loadingCold.value = true
  errorCold.value = ''
  try {
    const cleanSpecies = coldSelectedSpecies.value.filter((s) => s !== '未标注物种')
    const fullGenera = selectedGenusCodes(coldSpeciesGroups.value, coldSelectedSpecies.value)
    const isAllSelectedGeneraOnly =
      fullGenera.length > 0 &&
      coldSpeciesGroups.value
        .filter((g) => fullGenera.includes(g.code))
        .every((g) => g.species.every((sp) => coldSelectedSpecies.value.includes(sp.name)))
    const manualColdSize = Number.isFinite(Number(coldPanelSize.value))
      ? Math.max(1, Math.min(40, Math.round(Number(coldPanelSize.value))))
      : 10

    const res = await getBridge().createColdStartPanel({
      genus_filter: isAllSelectedGeneraOnly && fullGenera.length > 0 ? fullGenera.join(',') : undefined,
      species_filter: !isAllSelectedGeneraOnly ? cleanSpecies : undefined,
      max_panel_size: useAutoColdSize.value ? null : manualColdSize,
      prefer_sequenced: coldPreferSequenced.value,
    })
    if (res && res.success !== false) {
      coldReport.value = res
      if (useAutoColdSize.value && res.selected_samples.length > 0) {
        coldPanelSize.value = res.selected_samples.length
      }
    } else {
      errorCold.value = res?.error || '挑选代表菌株失败'
    }
  } catch (err) {
    logger.error('未配型新菌群挑选代表株异常', err)
    errorCold.value = '挑选代表菌株时发生异常'
  } finally {
    loadingCold.value = false
  }
}

function onColdSpeciesChange(values: string[]): void {
  coldSelectedSpecies.value = values
  useAutoColdSize.value = true
  if (values.length > 0) {
    void runColdStartDesign()
  }
}

function applyManualColdSize(): void {
  useAutoColdSize.value = false
  void runColdStartDesign()
}

function restoreAutoColdSize(): void {
  useAutoColdSize.value = true
  void runColdStartDesign()
}

async function runInferFromReadings(): Promise<void> {
  if (viewMode.value === 'cold_start') return
  const payloadReadings: Record<string, string> = {}
  for (const [k, v] of Object.entries(probeReadings.value)) {
    const cleaned = String(v || '').trim()
    if (cleaned) payloadReadings[k] = cleaned
  }
  if (Object.keys(payloadReadings).length === 0) return

  inferring.value = true
  try {
    const res = await getBridge().inferFromSentinelReadings({
      probe_readings: payloadReadings,
      target_role: viewMode.value,
      panel_id: props.panelId,
      host_species: props.hostSpecies?.trim() || undefined,
      min_lysis_score: props.minLysisScore,
      min_eop: props.minEop,
    })
    if (res && res.success !== false) {
      inferReport.value = res
    }
  } catch (err) {
    logger.error('临时试算异常', err)
  } finally {
    inferring.value = false
  }
}

function switchViewMode(next: PanelViewMode): void {
  if (viewMode.value === next) return
  viewMode.value = next
  lockedProbeIds.value = []
  inferReport.value = null
  if (next === 'cold_start') {
    useAutoColdSize.value = true
    if (!strainStore.isInitialized) {
      void strainStore.initFromDatabase?.(true)
    }
  } else if (props.hasAssayData) {
    useAutoMatrixSize.value = true
    void runMatrixDesign()
  }
}

function toggleLockProbe(probe: SentinelProbeEntry): void {
  const id = probe.entity_id
  lockedProbeIds.value = lockedProbeIds.value.includes(id)
    ? lockedProbeIds.value.filter((x) => x !== id)
    : [...lockedProbeIds.value, id]
  void runMatrixDesign()
}

function pushMatrixPanelToDesign(): void {
  const rep = matrixReport.value
  if (!rep || rep.panel_probes.length === 0) return
  const ids = rep.panel_probes.map((p) => p.entity_id)
  const names = rep.panel_probes.map((p) => p.name)
  const isHostProbes = rep.target_role === 'phage'
  emit('send-to-design', {
    hostIds: isHostProbes ? ids : [],
    hostNames: isHostProbes ? names : [],
    phageIds: isHostProbes ? [] : ids,
    phageNames: isHostProbes ? [] : names,
    suggestedTitle: `代表株筛选 (${rep.panel_probes.length}株${isHostProbes ? '宿主' : '噬菌体'})`,
  })
}

function pushPredictedHitsToDesign(): void {
  const inf = inferReport.value
  if (!inf) return
  const posList = inf.predicted_targets.filter((t) => t.predicted_positive).slice(0, 24)
  if (posList.length === 0) return
  const ids = posList.map((t) => t.target_id)
  const names = posList.map((t) => t.target_name)
  const isHostTargets = inf.target_role === 'phage'
  emit('send-to-design', {
    hostIds: isHostTargets ? ids : [],
    hostNames: isHostTargets ? names : [],
    phageIds: isHostTargets ? [] : ids,
    phageNames: isHostTargets ? [] : names,
    suggestedTitle: `推算复核 (${posList.length}株预测可裂解)`,
  })
}

function pushColdStartToDesign(): void {
  const rep = coldReport.value
  if (!rep || rep.selected_samples.length === 0) return
  emit('send-to-design', {
    hostIds: rep.selected_samples.map((s) => s.entity_id),
    hostNames: rep.selected_samples.map((s) => s.sample_code || s.name),
    phageIds: [],
    phageNames: [],
    suggestedTitle: `新菌群初筛 (${rep.selected_samples.length}株宿主)`,
  })
}

watch(
  () => [props.panelId, props.hostSpecies, props.minLysisScore, props.minEop, props.scopeRevision],
  () => {
    if (viewMode.value !== 'cold_start' && props.hasAssayData) {
      useAutoMatrixSize.value = true
      void runMatrixDesign()
    }
  }
)

onMounted(() => {
  if (props.hasAssayData) {
    void runMatrixDesign()
  } else {
    viewMode.value = 'cold_start'
    if (!strainStore.isInitialized) {
      void strainStore.initFromDatabase?.(true)
    }
  }
})
</script>

<template>
  <section class="wb-card sentinel-panel" data-testid="sentinel-panel-designer">
    <!-- 紧凑单行工具栏（与「表型相似推测」对齐） -->
    <div class="sp-toolbar">
      <div class="seg-group" role="tablist" aria-label="筛选组合模式">
        <button
          type="button"
          role="tab"
          class="seg-btn"
          :class="{ active: viewMode === 'phage' }"
          :aria-selected="viewMode === 'phage'"
          data-testid="sentinel-mode-matrix"
          @click="switchViewMode('phage')"
        >
          挑代表宿主 → 筛噬菌体
        </button>
        <button
          type="button"
          role="tab"
          class="seg-btn"
          :class="{ active: viewMode === 'host' }"
          :aria-selected="viewMode === 'host'"
          data-testid="sentinel-mode-host"
          @click="switchViewMode('host')"
        >
          挑代表噬菌体 → 分型宿主
        </button>
        <button
          type="button"
          role="tab"
          class="seg-btn"
          :class="{ active: viewMode === 'cold_start' }"
          :aria-selected="viewMode === 'cold_start'"
          data-testid="sentinel-mode-cold-start"
          @click="switchViewMode('cold_start')"
        >
          未配型新菌群初筛
        </button>
      </div>

      <!-- 矩阵模式右侧操作 -->
      <div v-if="viewMode !== 'cold_start'" class="sp-toolbar-right">
        <label class="sp-field">
          <span>{{ useAutoMatrixSize ? '自动推荐' : '自定义' }}</span>
          <input
            v-model.number="maxPanelSize"
            type="number"
            min="2"
            max="30"
            class="wb-input num-xs"
            data-testid="sentinel-size-input"
            @change="applyManualMatrixSize()"
          />
          <span>株</span>
        </label>
        <button
          v-if="!useAutoMatrixSize"
          type="button"
          class="inline-link-btn"
          data-testid="sentinel-auto-size-btn"
          @click="restoreAutoMatrixSize"
        >
          恢复自动
        </button>
        <select
          v-model="strategyMode"
          class="wb-select select-sm"
          @change="useAutoMatrixSize = true; runMatrixDesign()"
        >
          <option value="hybrid">兼顾覆盖与区分</option>
          <option value="coverage_bait">优先抓全</option>
          <option value="discriminating_typing">优先分型</option>
        </select>
        <button
          type="button"
          class="wb-btn-outline compact-btn"
          @click="showAdvancedOptions = !showAdvancedOptions"
        >
          更多选项 {{ showAdvancedOptions ? '▴' : '▾' }}
        </button>
        <button
          type="button"
          class="wb-btn-outline compact-btn"
          :disabled="loadingMatrix"
          data-testid="sentinel-run-btn"
          @click="runMatrixDesign"
        >
          {{ loadingMatrix ? '计算中...' : '重算' }}
        </button>
        <button
          type="button"
          class="wb-btn-primary compact-btn"
          :disabled="!matrixReport?.panel_probes.length"
          data-testid="sentinel-send-design-btn"
          @click="pushMatrixPanelToDesign"
        >
          导入实验设计 ({{ matrixReport?.panel_probes.length ?? 0 }} 株)
        </button>
      </div>

      <!-- 未配型新菌群右侧操作 -->
      <div v-else class="sp-toolbar-right">
        <SpeciesGenusFilter
          :groups="coldSpeciesGroups"
          :model-value="coldSelectedSpecies"
          :total="coldTotalCount"
          placeholder="选择细菌属别 / 物种"
          testid="cold-start-species-select"
          @update:model-value="onColdSpeciesChange"
        />
        <label class="sp-field">
          <span>{{ useAutoColdSize ? '自动推荐' : '自定义' }}</span>
          <input
            v-model.number="coldPanelSize"
            type="number"
            min="2"
            max="40"
            class="wb-input num-xs"
            data-testid="cold-start-size-input"
            @change="applyManualColdSize"
          />
          <span>株</span>
        </label>
        <button
          v-if="!useAutoColdSize"
          type="button"
          class="inline-link-btn"
          data-testid="cold-start-auto-size-btn"
          @click="restoreAutoColdSize"
        >
          恢复自动
        </button>
        <button
          type="button"
          class="wb-btn-outline compact-btn"
          :disabled="loadingCold"
          data-testid="cold-start-run-btn"
          @click="runColdStartDesign"
        >
          {{ loadingCold ? '筛选中...' : '生成代表株' }}
        </button>
        <button
          type="button"
          class="wb-btn-primary compact-btn"
          :disabled="!coldReport?.selected_samples.length"
          data-testid="cold-start-send-design-btn"
          @click="pushColdStartToDesign"
        >
          导入实验设计 ({{ coldReport?.selected_samples.length ?? 0 }} 株)
        </button>
      </div>
    </div>

    <!-- 折叠进阶选项 -->
    <div v-if="viewMode !== 'cold_start' && showAdvancedOptions" class="advanced-bar">
      <label class="adv-check">
        <input v-model="anchorOnly" type="checkbox" @change="runMatrixDesign" />
        <span>仅从多数{{ targetNoun }}都测过的共用{{ probeNoun }}中挑选</span>
      </label>
      <label class="adv-check">
        <input
          type="checkbox"
          :checked="redundancy >= 2"
          @change="redundancy = ($event.target as HTMLInputElement).checked ? 2 : 1; runMatrixDesign()"
        />
        <span>每类多备 1 株防污染平替</span>
      </label>
      <label class="adv-check">
        <input v-model="preferSequenced" type="checkbox" @change="runMatrixDesign" />
        <span>优先选已测序样本</span>
      </label>
    </div>

    <!-- 模式 A/B：基于配型矩阵的代表方案 -->
    <template v-if="viewMode !== 'cold_start'">
      <div v-if="!hasAssayData" class="empty-msg">
        当前面板暂无配型数据，请切至「未配型新菌群初筛」从台账细菌中直接精选首轮代表株。
      </div>
      <div v-else-if="errorMatrix" class="error-banner">{{ errorMatrix }}</div>

      <template v-else-if="matrixReport && matrixReport.panel_probes.length > 0">
        <!-- 单行简明摘要 + 快捷规模切换 -->
        <div class="summary-strip">
          <div class="summary-text">
            <strong>挑出 {{ matrixReport.summary.selected_count }} 株代表{{ probeNoun }}：</strong>
            可检出 <strong>{{ matrixReport.summary.capture_rate_pct }}%</strong>
            （{{ matrixReport.summary.covered_targets_count }}/{{ matrixReport.summary.capturable_targets_total }} 株已知{{ targetNoun }}），
            区分 <strong>{{ matrixReport.summary.distinct_fingerprint_groups }}</strong> 类裂解谱；
            历史数据反推其余未测位点准确率 <strong>{{ matrixReport.loo_validation.accuracy_pct }}%</strong>
            （精准 {{ matrixReport.loo_validation.precision_pct }}% · 召回 {{ matrixReport.loo_validation.recall_pct }}%）。
            测完通过「板读数录入」入库后，可在「侵染预测与补测」直接查看全库推算结果。
          </div>

          <div v-if="matrixReport.size_curve.length > 1" class="size-pills">
            <span class="size-label">切换株数：</span>
            <button
              v-for="pt in matrixReport.size_curve"
              :key="pt.panel_size"
              type="button"
              class="size-chip"
              :class="{ active: maxPanelSize === pt.panel_size }"
              @click="applyManualMatrixSize(pt.panel_size)"
            >
              {{ pt.panel_size }}株{{
                matrixReport.summary.recommended_panel_size === pt.panel_size ? '(推荐)' : ''
              }} · 检出{{ pt.capture_pct }}% · 准{{ pt.accuracy_pct }}%
            </button>
          </div>
        </div>

        <div v-if="matrixReport.warnings.length" class="warn-line">
          {{ matrixReport.warnings.join('；') }}
        </div>

        <!-- 主体：推荐代表株明细表（直接位于首屏中心） -->
        <div class="table-wrap">
          <table class="clean-table" data-testid="sentinel-probe-table">
            <thead>
              <tr>
                <th>#</th>
                <th>代表{{ probeNoun }}</th>
                <th>物种</th>
                <th>用途</th>
                <th>覆盖贡献 (已知{{ targetNoun }})</th>
                <th>累计区分</th>
                <th>同型平替株 (防染菌)</th>
                <th>必选</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="probe in matrixReport.panel_probes" :key="probe.entity_id">
                <td class="idx-cell">{{ probe.step }}</td>
                <td>
                  <strong>{{ probe.name }}</strong>
                  <span v-if="probe.is_sequenced" class="wb-chip info mini-chip">已测序</span>
                </td>
                <td>{{ probe.species || '-' }}</td>
                <td>
                  <span class="role-badge" :class="probe.role">{{ formatRoleLabel(probe.role) }}</span>
                </td>
                <td>
                  +{{ probe.newly_captured_count }} → {{ probe.cumulative_covered_count }} 株
                  <span class="muted-text">({{ probe.cumulative_capture_pct }}%)</span>
                </td>
                <td>{{ probe.cumulative_group_count }} 类</td>
                <td>
                  <span v-if="probe.backup_alternatives.length" class="alt-text">
                    {{ probe.backup_alternatives.map((a) => `${a.name}(${a.similarity_pct}%)`).join('、') }}
                  </span>
                  <span v-else class="muted-text">-</span>
                </td>
                <td>
                  <button
                    type="button"
                    class="lock-btn"
                    :class="{ locked: lockedProbeIds.includes(probe.entity_id) }"
                    @click="toggleLockProbe(probe)"
                  >
                    {{ lockedProbeIds.includes(probe.entity_id) ? '已锁定' : '锁定' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 底部折叠辅助栏：难治盲区 + 可选临时草稿试算 -->
        <div class="footer-folds">
          <div v-if="blindOrUnresponsiveList.length > 0" class="fold-bar warn">
            <div class="fold-head">
              <span>
                <strong>{{ blindOrUnresponsiveList.length }} 株全阴性难治宿主</strong>
                — 库内暂无已知有效噬菌体配对，无法通过代表株代筛，需直接用本株分离富集
              </span>
              <button type="button" class="inline-link-btn danger-link" @click="showBlindSpots = !showBlindSpots">
                {{ showBlindSpots ? '收起' : '查看名单' }}
              </button>
            </div>
            <div v-if="showBlindSpots" class="fold-body" data-testid="sentinel-blind-spots-grid">
              <div class="blind-species-grid">
                <div v-for="grp in groupedBlindSpots" :key="grp.species" class="blind-species-card">
                  <div class="blind-sp-head">
                    <strong>{{ grp.species }}</strong>
                    <span class="wb-chip danger mini-chip">{{ grp.items.length }} 株</span>
                  </div>
                  <div class="blind-sp-chips">
                    <span v-for="b in grp.items" :key="b.entity_id" class="blind-code-tag">
                      {{ b.name }}
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div class="fold-bar" data-testid="sentinel-infer-section">
            <div class="fold-head">
              <span>
                <strong>临时模拟试算（不入库）</strong>
                — 常规测定请直接去「板读数录入」入库并在「侵染预测与补测」查看结果；如需先按草稿模拟推算可展开此处
              </span>
              <button
                type="button"
                class="inline-link-btn"
                data-testid="toggle-scratch-infer-btn"
                @click="showScratchInfer = !showScratchInfer"
              >
                {{ showScratchInfer ? '收起' : '展开试算' }}
              </button>
            </div>
            <div v-if="showScratchInfer" class="fold-body">
              <div class="reading-grid">
                <label v-for="probe in matrixReport.panel_probes" :key="probe.entity_id" class="reading-item">
                  <span>{{ probe.name }}</span>
                  <select v-model="probeReadings[probe.entity_id]" class="wb-select select-xs">
                    <option v-for="opt in READING_GRADE_OPTIONS" :key="opt" :value="opt">
                      {{ opt === '' ? '未测' : opt }}
                    </option>
                  </select>
                </label>
              </div>
              <div class="scratch-actions">
                <button
                  type="button"
                  class="wb-btn-primary compact-btn"
                  :disabled="!hasActiveReadingInput || inferring"
                  data-testid="sentinel-infer-btn"
                  @click="runInferFromReadings"
                >
                  {{ inferring ? '推算中...' : '按填入草稿推算' }}
                </button>
                <button
                  v-if="inferReport?.predicted_targets.some((t) => t.predicted_positive)"
                  type="button"
                  class="wb-btn-outline compact-btn"
                  @click="pushPredictedHitsToDesign"
                >
                  导出推算阳性株去复核
                </button>
              </div>
              <div v-if="inferReport" class="infer-output">
                <div v-if="inferReport.matched_clusters.length" class="chips-row">
                  <span class="muted-text">最接近类型：</span>
                  <span
                    v-for="cl in inferReport.matched_clusters.slice(0, 3)"
                    :key="cl.cluster_id"
                    class="wb-chip success"
                  >
                    {{ cl.label }} ({{ cl.match_score_pct }}%)
                  </span>
                </div>
                <div class="chips-row">
                  <span class="muted-text">
                    预估可裂解未测株 ({{ inferReport.predicted_targets.filter((t) => t.predicted_positive).length }})：
                  </span>
                  <span
                    v-for="pt in inferReport.predicted_targets.filter((t) => t.predicted_positive).slice(0, 16)"
                    :key="pt.target_id"
                    class="wb-chip"
                    :class="pt.confidence === 'high' ? 'success' : 'info'"
                  >
                    {{ pt.target_name }} ({{ (pt.predicted_probability * 100).toFixed(0) }}%)
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </template>
    </template>

    <!-- 模式 C：未配型新菌群初筛 -->
    <template v-else>
      <div class="summary-strip">
        <div class="summary-text">
          针对尚未做过配型的新属菌群，优先覆盖全部物种并结合菌落形态、地区来源和已知扩增宿主自动精选首轮代表株。
          <template v-if="coldReport">
            当前共 <strong>{{ coldReport.total_candidates }}</strong> 株候选，
            已选 <strong>{{ coldReport.selected_samples.length }}</strong> 株
            （覆盖 <strong>{{ coldReport.coverage_summary.species_covered }}/{{ coldReport.coverage_summary.total_species }}</strong> 个物种、
            {{ coldReport.coverage_summary.regions_covered }} 个地区）。
          </template>
        </div>
        <label class="adv-check">
          <input v-model="coldPreferSequenced" type="checkbox" @change="runColdStartDesign" />
          <span>优先选已测序株</span>
        </label>
      </div>

      <div v-if="errorCold" class="error-banner">{{ errorCold }}</div>

      <div v-if="coldReport && coldReport.selected_samples.length > 0" class="table-wrap">
        <table class="clean-table" data-testid="cold-start-table">
          <thead>
            <tr>
              <th>菌株编号</th>
              <th>物种</th>
              <th>分离来源 / 地区</th>
              <th>菌落形态</th>
              <th>挑选依据</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in coldReport.selected_samples" :key="s.entity_id">
              <td><strong>{{ s.sample_code }}</strong></td>
              <td>{{ s.species || '-' }}</td>
              <td>{{ [s.source, s.country].filter(Boolean).join(' · ') || '-' }}</td>
              <td>{{ s.selective_plate || '-' }}</td>
              <td>{{ s.selection_reason }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else-if="!loadingCold" class="empty-msg">
        请在右上角选择目标细菌属别/物种，系统会自动生成最合适数量的首轮代表株。
      </div>
    </template>
  </section>
</template>

<style scoped>
.sentinel-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sp-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.sp-toolbar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.seg-group {
  display: inline-flex;
  gap: 3px;
  padding: 2px;
  border-radius: 7px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
}

.seg-btn {
  padding: 5px 11px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #475569;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
}

.seg-btn.active {
  background: #2563eb;
  color: #ffffff;
}

.sp-field {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.78rem;
  color: #475569;
}

.num-xs {
  width: 56px;
  padding: 4px 6px;
}

.select-sm {
  padding: 4px 8px;
  font-size: 0.78rem;
}

.select-xs {
  padding: 2px 6px;
  font-size: 0.74rem;
}

.compact-btn {
  padding: 5px 10px;
  font-size: 0.78rem;
}

.advanced-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  padding: 7px 10px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.adv-check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 0.76rem;
  color: #334155;
  cursor: pointer;
}

.summary-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 0.78rem;
  color: #334155;
  line-height: 1.5;
}

.size-pills {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.size-label {
  font-size: 0.74rem;
  color: #64748b;
}

.size-chip {
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.73rem;
  cursor: pointer;
}

.size-chip.active {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
  font-weight: 600;
}

.warn-line {
  padding: 6px 10px;
  border-radius: 6px;
  background: #fef3c7;
  color: #92400e;
  font-size: 0.76rem;
}

.error-banner {
  padding: 7px 10px;
  border-radius: 6px;
  background: #fee2e2;
  color: #991b1b;
  font-size: 0.78rem;
}

.empty-msg {
  padding: 20px;
  text-align: center;
  color: #64748b;
  font-size: 0.8rem;
}

.table-wrap {
  overflow-x: auto;
}

.clean-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.78rem;
}

.clean-table th,
.clean-table td {
  padding: 7px 8px;
  border-bottom: 1px solid #e2e8f0;
  text-align: left;
  vertical-align: middle;
}

.clean-table th {
  color: #475569;
  font-weight: 600;
  background: #f8fafc;
}

.idx-cell {
  color: #64748b;
  font-weight: 600;
}

.role-badge {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 0.71rem;
  font-weight: 600;
  background: #e2e8f0;
  color: #334155;
}

.role-badge.enrichment_bait {
  background: #dbeafe;
  color: #1d4ed8;
}

.role-badge.diagnostic_indicator {
  background: #dcfce7;
  color: #15803d;
}

.role-badge.orthogonal_confirmation {
  background: #fef3c7;
  color: #92400e;
}

.role-badge.locked_seed {
  background: #ede9fe;
  color: #6d28d9;
}

.alt-text {
  color: #475569;
  font-size: 0.75rem;
}

.muted-text {
  color: #64748b;
  font-size: 0.74rem;
}

.mini-chip {
  margin-left: 4px;
  font-size: 0.68rem;
}

.lock-btn {
  padding: 2px 8px;
  border-radius: 5px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.72rem;
  cursor: pointer;
}

.lock-btn.locked {
  border-color: #7c3aed;
  background: #ede9fe;
  color: #5b21b6;
  font-weight: 600;
}

.footer-folds {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 4px;
}

.fold-bar {
  padding: 7px 10px;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  font-size: 0.76rem;
  color: #334155;
}

.fold-bar.warn {
  border-color: #fecaca;
  background: #fffafb;
  color: #7f1d1d;
}

.fold-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.fold-body {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed #cbd5e1;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.inline-link-btn {
  padding: 0;
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
}

.danger-link {
  color: #b91c1c;
}

.reading-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(145px, 1fr));
  gap: 6px;
}

.reading-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 4px 8px;
  border: 1px solid #e2e8f0;
  border-radius: 5px;
  background: #ffffff;
  font-size: 0.75rem;
  font-weight: 600;
}

.scratch-actions,
.chips-row {
  display: flex;
  flex-direction: row;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-start;
  gap: 6px;
}

.blind-species-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 8px;
}

.blind-species-card {
  padding: 8px 10px;
  border-radius: 7px;
  border: 1px solid #fecaca;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.blind-sp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 0.76rem;
  color: #7f1d1d;
}

.blind-sp-chips {
  display: flex;
  flex-direction: row;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: flex-start;
  gap: 4px;
}

.blind-code-tag {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 5px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
  font-size: 0.72rem;
  font-weight: 600;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.infer-output {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
</style>
