<script setup lang="ts">
/**
 * CoverageAndBridgePanel - 宿主覆盖度、鸡尾酒试算与干湿基因组联动面板
 * 展示真实宿主统计、难治菌株预警、贪心集合覆盖推荐步骤、测序就绪矩阵与多模块流转入口。
 */
import { computed, ref, watch } from 'vue'
import type {
  BestEffectStep,
  CoverageReportResponse,
  PanelGenomicBridgeResponse,
} from '../../../../../bridge/domains/biobankMatching'
import { copyTextToClipboard } from '../../../../../utils/clipboard'

type RefractoryHostEntry = CoverageReportResponse['refractory_hosts'][number]
import SendToMenu from '../../../../../components/common/SendToMenu.vue'
import BatchLinkTasksModal from '../../../../../components/strain/BatchLinkTasksModal.vue'
import SpeciesGenusFilter from '../../../../../components/strain/SpeciesGenusFilter.vue'
import CustomCoverageSimulator from './CustomCoverageSimulator.vue'
import GapPredictionPanel from './GapPredictionPanel.vue'
import type { IncomingPredictTaskSeed } from './NewPhageHostPredictor.vue'
import PhenotypeSimilarityPanel from './PhenotypeSimilarityPanel.vue'
import SentinelPanelDesigner from './SentinelPanelDesigner.vue'
import {
  buildSpeciesGroups,
  decodeSpeciesFilter,
  encodeSpeciesFilter,
} from '../../../../../utils/hostSpeciesGroups'
import type { ArtifactInput, WorkflowTargetModule } from '../../../../../stores/workflowBus'
import type { ExperimentDesignSeed, NormalizedGenomicSample } from '../composables/useMatchingWorkspace'

interface Props {
  panelId?: string | null
  coverageReport: CoverageReportResponse | null
  genomicBridge: PanelGenomicBridgeResponse | null
  phages: NormalizedGenomicSample[]
  hosts: NormalizedGenomicSample[]
  selectedPhageIds: string[]
  selectedHostIds: string[]
  selectedPhageArtifact: ArtifactInput | null
  selectedHostArtifact: ArtifactInput | null
  readinessById?: Record<string, NormalizedGenomicSample>
  availableSpecies?: string[]
  hasAssayData: boolean
  loading?: boolean
  incomingPredictTask?: IncomingPredictTaskSeed | null
}

const props = withDefaults(defineProps<Props>(), {
  panelId: null,
  readinessById: () => ({}),
  loading: false,
  availableSpecies: () => [],
  incomingPredictTask: null,
})

const activeSubView = ref<'coverage' | 'custom_coverage' | 'similarity' | 'sentinel' | 'gaps'>('coverage')
const showBatchLinkModal = ref<boolean>(false)

watch(
  () => props.incomingPredictTask?.nonce,
  () => {
    if (props.incomingPredictTask && props.incomingPredictTask.taskId) {
      activeSubView.value = 'gaps'
    }
  },
  { immediate: true }
)

const emit = defineEmits<{
  (e: 'refresh-coverage', params: { minLysisScore: number; minEop: number; hostSpecies: string }): void
  (e: 'download-wet-dry', fmt: 'json' | 'tsv' | 'csv'): void
  (e: 'toggle-phage', sampleId: string): void
  (e: 'toggle-host', sampleId: string): void
  (e: 'send-to-studio'): void
  (e: 'go-connectors'): void
  (e: 'send-to-design', seed: Omit<ExperimentDesignSeed, 'nonce'>): void
  (e: 'bridge-linked'): void
}>()

const selectedSpecies = ref<string>('')
const selectedSpeciesList = computed(() => decodeSpeciesFilter(selectedSpecies.value))
const minLysisScore = ref<number>(2)
const minEop = ref<number>(0.01)
const appliedMinLysisScore = ref<number>(2)
const appliedMinEop = ref<number>(0.01)
const scopeRevision = ref<number>(0)

const speciesOptions = computed(() => {
  const fromReport = props.coverageReport?.available_species
  if (Array.isArray(fromReport) && fromReport.length > 0) return fromReport
  return props.availableSpecies || []
})

const speciesBreakdown = computed(() => props.coverageReport?.species_breakdown ?? [])

const SPECIES_PILL_COLLAPSE_LIMIT = 8
const showAllSpeciesPills = ref(false)

/** 已选属/种时仅展示筛选范围内的种属，不混入无关资源 */
const scopedSpeciesBreakdown = computed(() => {
  const list = speciesBreakdown.value
  if (selectedSpeciesList.value.length === 0) {
    return list
  }
  const selectedSet = new Set(selectedSpeciesList.value)
  return list.filter((item) => selectedSet.has(item.species))
})

const visibleSpeciesBreakdown = computed(() => {
  const list = scopedSpeciesBreakdown.value
  if (showAllSpeciesPills.value || list.length <= SPECIES_PILL_COLLAPSE_LIMIT) {
    return list
  }
  return list.slice(0, SPECIES_PILL_COLLAPSE_LIMIT)
})

const hiddenSpeciesPillCount = computed(() =>
  Math.max(0, scopedSpeciesBreakdown.value.length - visibleSpeciesBreakdown.value.length)
)

const REFRACTORY_AUTO_EXPAND_MAX = 6
const refractorySearchQuery = ref('')
const expandedRefractorySpecies = ref<string[]>([])

interface RefractorySpeciesGroup {
  species: string
  hosts: RefractoryHostEntry[]
  previewText: string
}

const allRefractoryHosts = computed(() => props.coverageReport?.refractory_hosts ?? [])

const filteredRefractoryGroups = computed<RefractorySpeciesGroup[]>(() => {
  const query = refractorySearchQuery.value.trim().toLowerCase()
  const grouped = new Map<string, RefractoryHostEntry[]>()
  for (const host of allRefractoryHosts.value) {
    const speciesLabel = (host.host_species || '').trim() || '未标注物种'
    if (query) {
      const nameHit = (host.host_name || '').toLowerCase().includes(query)
      const speciesHit = speciesLabel.toLowerCase().includes(query)
      if (!nameHit && !speciesHit) continue
    }
    const bucket = grouped.get(speciesLabel)
    if (bucket) {
      bucket.push(host)
    } else {
      grouped.set(speciesLabel, [host])
    }
  }
  const groups: RefractorySpeciesGroup[] = []
  for (const [species, hosts] of grouped.entries()) {
    const previewNames = hosts.slice(0, 3).map((item) => item.host_name)
    const previewText =
      hosts.length > 3
        ? `${previewNames.join('、')} 等 ${hosts.length} 株`
        : previewNames.join('、')
    groups.push({ species, hosts, previewText })
  }
  groups.sort((a, b) => b.hosts.length - a.hosts.length || a.species.localeCompare(b.species))
  return groups
})

const filteredRefractoryCount = computed(() =>
  filteredRefractoryGroups.value.reduce((sum, group) => sum + group.hosts.length, 0)
)

const isRefractoryFiltering = computed(() => refractorySearchQuery.value.trim().length > 0)

function isRefractoryGroupExpanded(species: string): boolean {
  if (isRefractoryFiltering.value) return true
  if (allRefractoryHosts.value.length <= REFRACTORY_AUTO_EXPAND_MAX) return true
  return expandedRefractorySpecies.value.includes(species)
}

function toggleRefractoryGroup(species: string): void {
  if (expandedRefractorySpecies.value.includes(species)) {
    expandedRefractorySpecies.value = expandedRefractorySpecies.value.filter((s) => s !== species)
  } else {
    expandedRefractorySpecies.value = [...expandedRefractorySpecies.value, species]
  }
}

const allRefractoryGroupsExpanded = computed(() => {
  const groups = filteredRefractoryGroups.value
  if (groups.length === 0) return false
  return groups.every((group) => expandedRefractorySpecies.value.includes(group.species))
})

function toggleAllRefractoryGroups(): void {
  if (allRefractoryGroupsExpanded.value) {
    expandedRefractorySpecies.value = []
  } else {
    expandedRefractorySpecies.value = filteredRefractoryGroups.value.map((group) => group.species)
  }
}

const STEP_HOST_PREVIEW_LIMIT = 8
const BEST_EFFECT_FLOOR_OPTIONS: ReadonlyArray<{ value: 2 | 3 | 4; label: string }> = [
  { value: 2, label: '≥2分 (+)' },
  { value: 3, label: '≥3分 (++)' },
  { value: 4, label: '≥4分 (+++)' },
]
const SCORE_TIER_META: ReadonlyArray<{ tier: string; label: string }> = [
  { tier: '5', label: 'CL(5分)' },
  { tier: '4', label: '+++(4分)' },
  { tier: '3', label: '++(3分)' },
  { tier: '2', label: '+(2分)' },
]
const recommendFloor = ref<2 | 3 | 4>(2)
const expandedStepNumbers = ref<number[]>([])
const copiedBestEffect = ref(false)
let copyHintTimer: ReturnType<typeof setTimeout> | null = null

const bestEffectSet = computed(() => {
  const byFloor = props.coverageReport?.best_effect_sets?.[String(recommendFloor.value)]
  if (byFloor) return byFloor
  return props.coverageReport?.best_effect_set ?? null
})

const activeRecommendSteps = computed<BestEffectStep[]>(() => {
  if (bestEffectSet.value) {
    return bestEffectSet.value.steps
  }
  return recommendedSteps.value as BestEffectStep[]
})

const bestEffectTierSummary = computed(() => {
  const counts = bestEffectSet.value?.score_tier_counts ?? {}
  return SCORE_TIER_META
    .filter((item) => Number(item.tier) >= recommendFloor.value)
    .map((item) => ({
      ...item,
      count: counts[item.tier] ?? 0,
    }))
})

function switchBestEffectFloor(floor: 2 | 3 | 4): void {
  if (recommendFloor.value === floor) return
  recommendFloor.value = floor
  expandedStepNumbers.value = []
}

function formatScoreValue(score: number): string {
  const rounded = Math.round(score)
  return Math.abs(score - rounded) < 1e-6 ? `${rounded}分` : `${score.toFixed(1)}分`
}

function formatStepScoreBreakdown(
  breakdown?: Record<string, number>,
): Array<{ tier: string; label: string; count: number }> {
  if (!breakdown) return []
  return SCORE_TIER_META.map((item) => ({
    ...item,
    count: breakdown[item.tier] ?? 0,
  })).filter((item) => item.count > 0)
}

function isStepHostsExpanded(stepNumber: number): boolean {
  return expandedStepNumbers.value.includes(stepNumber)
}

function toggleStepHosts(stepNumber: number): void {
  if (expandedStepNumbers.value.includes(stepNumber)) {
    expandedStepNumbers.value = expandedStepNumbers.value.filter((n) => n !== stepNumber)
  } else {
    expandedStepNumbers.value = [...expandedStepNumbers.value, stepNumber]
  }
}

function formatStepHostsText(hosts: string[], stepNumber: number): string {
  if (hosts.length <= STEP_HOST_PREVIEW_LIMIT || isStepHostsExpanded(stepNumber)) {
    return hosts.join(', ')
  }
  return `${hosts.slice(0, STEP_HOST_PREVIEW_LIMIT).join(', ')} ...（共 ${hosts.length} 株）`
}

function formatBestStepHostsText(step: BestEffectStep): string {
  const scored = step.newly_covered_host_scores ?? []
  if (scored.length === 0) {
    return formatStepHostsText(step.newly_covered_hosts, step.step)
  }
  const labels = scored.map((entry) => `${entry.host_name}(${formatScoreValue(entry.best_score)})`)
  if (labels.length <= STEP_HOST_PREVIEW_LIMIT || isStepHostsExpanded(step.step)) {
    return labels.join(', ')
  }
  return `${labels.slice(0, STEP_HOST_PREVIEW_LIMIT).join(', ')} ...（共 ${labels.length} 株）`
}

async function copyBestEffectChecklist(): Promise<void> {
  const steps = bestEffectSet.value?.steps ?? []
  if (steps.length === 0) return
  const header = '步骤\t推荐噬菌体\t本步新增数\t本步均分\t累计覆盖数\t累计覆盖率\t本步最佳命中宿主(分值)'
  const lines = steps.map((step) => {
    const scored = step.newly_covered_host_scores ?? []
    const hostText =
      scored.length > 0
        ? scored.map((entry) => `${entry.host_name}(${formatScoreValue(entry.best_score)})`).join(', ')
        : step.newly_covered_hosts.join(', ')
    const meanText =
      step.gain_mean_lysis_score !== null && step.gain_mean_lysis_score !== undefined
        ? step.gain_mean_lysis_score.toFixed(2)
        : '-'
    return [
      `#${step.step}`,
      step.phage_name,
      String(step.newly_covered_count ?? step.newly_covered_hosts.length),
      meanText,
      String(step.cumulative_covered),
      `${step.cumulative_coverage_pct.toFixed(1)}%`,
      hostText,
    ].join('\t')
  })
  const ok = await copyTextToClipboard([header, ...lines].join('\n'))
  if (ok) {
    copiedBestEffect.value = true
    if (copyHintTimer !== null) clearTimeout(copyHintTimer)
    copyHintTimer = setTimeout(() => {
      copiedBestEffect.value = false
      copyHintTimer = null
    }, 2000)
  }
}

const BRIDGE_TABLE_COLLAPSE_LIMIT = 30
const showAllBridgePhages = ref(false)
const showAllBridgeHosts = ref(false)

/** 宿主菌测序清单随上方已选种属同步过滤 */
const scopedBridgeHosts = computed(() => {
  if (selectedSpeciesList.value.length === 0) {
    return props.hosts
  }
  const selectedSet = new Set(selectedSpeciesList.value)
  return props.hosts.filter((host) => selectedSet.has((host.species || '').trim()))
})

const sequencedHostSummary = computed(() => {
  if (selectedSpeciesList.value.length === 0 && props.genomicBridge?.summary) {
    return {
      sequenced: props.genomicBridge.summary.sequenced_hosts ?? 0,
      total: props.genomicBridge.summary.total_hosts ?? props.hosts.length,
    }
  }
  const list = scopedBridgeHosts.value
  const sequenced = list.filter((item) => item.readinessLevel !== 'unsequenced').length
  return { sequenced, total: list.length }
})

const visibleBridgePhages = computed(() =>
  showAllBridgePhages.value || props.phages.length <= BRIDGE_TABLE_COLLAPSE_LIMIT
    ? props.phages
    : props.phages.slice(0, BRIDGE_TABLE_COLLAPSE_LIMIT)
)

const visibleBridgeHosts = computed(() =>
  showAllBridgeHosts.value || scopedBridgeHosts.value.length <= BRIDGE_TABLE_COLLAPSE_LIMIT
    ? scopedBridgeHosts.value
    : scopedBridgeHosts.value.slice(0, BRIDGE_TABLE_COLLAPSE_LIMIT)
)

watch(
  () => props.coverageReport,
  () => {
    expandedRefractorySpecies.value = []
    expandedStepNumbers.value = []
  }
)

const speciesGroups = computed(() =>
  buildSpeciesGroups(
    speciesOptions.value,
    props.coverageReport?.species_genera,
    undefined,
    speciesBreakdown.value
  )
)

function onSpeciesMultiChange(values: string[]): void {
  selectedSpecies.value = encodeSpeciesFilter(values)
  recalculateCoverage()
}

const SAMPLE_WORKFLOW_TARGETS: WorkflowTargetModule[] = [
  'pan_genomics',
  'phylo',
  'studio_host_matrix',
]

const positiveRateText = computed(() => {
  const report = props.coverageReport
  if (!report) return '0.0%'
  const total = report.total_assays ?? 0
  const pos = report.positive_assays ?? 0
  if (total <= 0) return '0.0%'
  return `${((pos / total) * 100).toFixed(1)}%`
})

const refractoryRateText = computed(() => {
  const totalHosts = props.coverageReport?.total_hosts ?? 0
  const count = allRefractoryHosts.value.length
  if (totalHosts <= 0) return '占当前宿主 0.0%'
  return `占当前宿主 ${((count / totalHosts) * 100).toFixed(1)}%`
})

const hostScopeFootText = computed(() => {
  if (selectedSpeciesList.value.length > 0) {
    return `已选 ${selectedSpeciesList.value.length} 个种属`
  }
  const speciesCount = speciesBreakdown.value.length || speciesOptions.value.length
  return speciesCount > 0 ? `涵盖 ${speciesCount} 个种属` : '全部配型宿主'
})

const recommendedSteps = computed(() => {
  const rec = props.coverageReport?.recommended_set
  if (!rec) return []
  return Array.isArray(rec) ? rec : rec.steps || []
})

const coveredHostsCount = computed(() => {
  const report = props.coverageReport
  if (!report) return 0
  if (typeof report.covered_hosts_count === 'number') return report.covered_hosts_count
  if (typeof report.total_covered === 'number') return report.total_covered
  if (!Array.isArray(report.recommended_set) && typeof report.recommended_set?.total_covered === 'number') {
    return report.recommended_set.total_covered
  }
  return 0
})

const fallbackArtifact: ArtifactInput = {
  kind: 'sample_ids',
  label: '未选择样本',
  sourceModule: 'biobank_matching',
  sampleIds: [],
}

function formatReadinessLabel(level: 'full' | 'sequence_only' | 'unsequenced'): string {
  if (level === 'full') return 'WGS+注释'
  if (level === 'sequence_only') return '仅序列'
  return '未测序'
}

function normalizeMinLysisScore(raw: unknown): number {
  const num = Number(raw)
  if (!Number.isFinite(num)) return 2
  return Math.max(0, Math.min(5, Math.round(num)))
}

function normalizeMinEop(raw: unknown): number {
  const num = Number(raw)
  if (!Number.isFinite(num) || num < 0) return 0.01
  return num
}

function recalculateCoverage(): void {
  const cleanScore = normalizeMinLysisScore(minLysisScore.value)
  const cleanEop = normalizeMinEop(minEop.value)
  minLysisScore.value = cleanScore
  minEop.value = cleanEop
  appliedMinLysisScore.value = cleanScore
  appliedMinEop.value = cleanEop
  const alignedFloor = Math.min(4, Math.max(2, cleanScore)) as 2 | 3 | 4
  recommendFloor.value = alignedFloor
  scopeRevision.value += 1
  emit('refresh-coverage', {
    minLysisScore: cleanScore,
    minEop: cleanEop,
    hostSpecies: selectedSpecies.value,
  })
}

function selectCoverageSpecies(species: string): void {
  if (!species) {
    selectedSpecies.value = ''
    recalculateCoverage()
    return
  }
  const next = new Set(selectedSpeciesList.value)
  if (next.has(species)) next.delete(species)
  else next.add(species)
  selectedSpecies.value = encodeSpeciesFilter([...next])
  recalculateCoverage()
}
</script>

<template>
  <div class="coverage-bridge-panel" data-testid="coverage-bridge-panel">
    <!-- 顶部子页签 + 4 页签共用属别与判定标准条 -->
    <div class="bridge-top-bar">
      <div class="bridge-subview-bar" role="tablist" data-testid="bridge-subview-tabs">
        <button
          type="button"
          role="tab"
          class="subview-tab-btn"
          :class="{ active: activeSubView === 'coverage' }"
          :aria-selected="activeSubView === 'coverage'"
          data-testid="subview-tab-coverage"
          @click="activeSubView = 'coverage'"
        >
          覆盖度与鸡尾酒
        </button>
        <button
          type="button"
          role="tab"
          class="subview-tab-btn"
          :class="{ active: activeSubView === 'custom_coverage' }"
          :aria-selected="activeSubView === 'custom_coverage'"
          data-testid="subview-tab-custom"
          @click="activeSubView = 'custom_coverage'"
        >
          自定义组合测算
        </button>
        <button
          type="button"
          role="tab"
          class="subview-tab-btn"
          :class="{ active: activeSubView === 'similarity' }"
          :aria-selected="activeSubView === 'similarity'"
          data-testid="subview-tab-similarity"
          @click="activeSubView = 'similarity'"
        >
          表型相似推测
        </button>
        <button
          type="button"
          role="tab"
          class="subview-tab-btn"
          :class="{ active: activeSubView === 'sentinel' }"
          :aria-selected="activeSubView === 'sentinel'"
          data-testid="subview-tab-sentinel"
          @click="activeSubView = 'sentinel'"
        >
          代表筛选组合
        </button>
        <button
          type="button"
          role="tab"
          class="subview-tab-btn"
          :class="{ active: activeSubView === 'gaps' }"
          :aria-selected="activeSubView === 'gaps'"
          data-testid="subview-tab-gaps"
          @click="activeSubView = 'gaps'"
        >
          侵染预测与补测
        </button>
      </div>

      <div v-if="hasAssayData" class="threshold-bar shared-scope-bar">
        <label class="threshold-field">
          <span>筛选属别 / 物种</span>
          <SpeciesGenusFilter
            :groups="speciesGroups"
            :model-value="selectedSpeciesList"
            :total="speciesGroups.reduce((sum, group) => sum + group.count, 0)"
            align="right"
            testid="coverage-species-select"
            @update:model-value="onSpeciesMultiChange"
          />
        </label>
        <label class="threshold-field">
          <span>最低裂解分</span>
          <input
            v-model.number="minLysisScore"
            type="number"
            min="0"
            max="5"
            step="1"
            class="wb-input num-sm"
            data-testid="shared-min-lysis-input"
            @change="recalculateCoverage"
          />
        </label>
        <label class="threshold-field">
          <span>最低 EOP</span>
          <input
            v-model.number="minEop"
            type="number"
            min="0"
            step="0.01"
            class="wb-input num-sm"
            data-testid="shared-min-eop-input"
            @change="recalculateCoverage"
          />
        </label>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="apply-shared-scope-btn"
          :disabled="loading"
          @click="recalculateCoverage"
        >
          应用范围
        </button>
      </div>
    </div>

    <SentinelPanelDesigner
      v-if="activeSubView === 'sentinel'"
      :panel-id="panelId"
      :host-species="selectedSpecies"
      :min-lysis-score="appliedMinLysisScore"
      :min-eop="appliedMinEop"
      :scope-revision="scopeRevision"
      :has-assay-data="hasAssayData"
      @send-to-design="(seed) => emit('send-to-design', seed)"
    />

    <div v-else-if="!hasAssayData" class="wb-card empty-bridge-card">
      <h4 class="section-heading">暂无可用于统计的配型测定数据</h4>
      <p class="empty-desc">
        请在二维矩阵录入点滴/EOP/OD600 数据，或前往在线文档与数据插件导入测定表；对未测新菌群可直接切至「代表筛选组合」从未配型菌株中挑选首轮代表株。
      </p>
      <div>
        <button type="button" class="wb-btn-outline" @click="emit('go-connectors')">
          前往在线文档与数据插件
        </button>
      </div>
    </div>

    <template v-else>
      <CustomCoverageSimulator
        v-if="activeSubView === 'custom_coverage'"
        :panel-id="panelId"
        :host-species="selectedSpecies"
        :min-lysis-score="appliedMinLysisScore"
        :min-eop="appliedMinEop"
        :scope-revision="scopeRevision"
        :coverage-report="coverageReport"
        @send-to-design="(seed) => emit('send-to-design', seed)"
      />

      <PhenotypeSimilarityPanel
        v-else-if="activeSubView === 'similarity'"
        :panel-id="panelId"
        :host-species="selectedSpecies"
        :min-lysis-score="appliedMinLysisScore"
        :min-eop="appliedMinEop"
        :scope-revision="scopeRevision"
        :readiness-by-id="readinessById"
      />

      <GapPredictionPanel
        v-else-if="activeSubView === 'gaps'"
        :panel-id="panelId"
        :host-species="selectedSpecies"
        :min-lysis-score="appliedMinLysisScore"
        :min-eop="appliedMinEop"
        :scope-revision="scopeRevision"
        :incoming-predict-task="incomingPredictTask"
        @send-to-design="(seed) => emit('send-to-design', seed)"
        @bridge-linked="emit('bridge-linked')"
      />

      <template v-else>
      <!-- 1. 宿主覆盖度与鸡尾酒推荐 -->
      <section class="wb-card">
        <div class="section-header-row">
          <div>
            <h4 class="section-heading">宿主覆盖度与鸡尾酒推荐方案</h4>
            <p class="section-sub">按顶部设定的属别与阳性阈值统计宿主覆盖率，始终按最优效果算法推荐最大覆盖噬菌体组合（每株达标宿主均命中全库最高分）。</p>
          </div>
        </div>

        <div class="wb-kpi-grid">
          <div class="wb-kpi-card">
            <div class="kpi-label">宿主总数</div>
            <div class="kpi-value">{{ coverageReport?.total_hosts ?? 0 }}</div>
            <div class="kpi-foot">{{ hostScopeFootText }}</div>
          </div>
          <div class="wb-kpi-card primary">
            <div class="kpi-label">阳性配型率</div>
            <div class="kpi-value">{{ positiveRateText }}</div>
            <div class="kpi-foot">
              {{ coverageReport?.positive_assays ?? 0 }} / {{ coverageReport?.total_assays ?? 0 }} 测定
            </div>
          </div>
          <div class="wb-kpi-card success">
            <div class="kpi-label">集合覆盖宿主率</div>
            <div class="kpi-value">{{ (coverageReport?.coverage_pct ?? 0).toFixed(1) }}%</div>
            <div class="kpi-foot">
              {{ coveredHostsCount }} / {{ coverageReport?.total_hosts ?? 0 }} 株宿主
            </div>
          </div>
          <div class="wb-kpi-card">
            <div class="kpi-label">难治菌株数</div>
            <div class="kpi-value warn-text">{{ coverageReport?.refractory_hosts?.length ?? 0 }}</div>
            <div class="kpi-foot">{{ refractoryRateText }}</div>
          </div>
        </div>

        <!-- 宿主种属分类速览 -->
        <div v-if="speciesBreakdown.length > 1" class="sub-block" data-testid="coverage-species-chips">
          <div class="sub-header-row">
            <h5 class="sub-title">
              按宿主种属切换试算
              <span class="sub-title-meta">
                {{
                  selectedSpeciesList.length > 0
                    ? `(当前范围 ${scopedSpeciesBreakdown.length} / 共 ${speciesBreakdown.length} 种)`
                    : `(${speciesBreakdown.length})`
                }}
              </span>
            </h5>
            <button
              v-if="hiddenSpeciesPillCount > 0 || (showAllSpeciesPills && scopedSpeciesBreakdown.length > SPECIES_PILL_COLLAPSE_LIMIT)"
              type="button"
              class="inline-link-btn"
              data-testid="toggle-species-pills-btn"
              @click="showAllSpeciesPills = !showAllSpeciesPills"
            >
              {{ showAllSpeciesPills ? '收起种属列表' : `展开其余 ${hiddenSpeciesPillCount} 个种属` }}
            </button>
          </div>
          <div class="refractory-badges">
            <button
              type="button"
              class="species-pill-btn"
              :class="{ active: !selectedSpecies }"
              @click="selectCoverageSpecies('')"
            >
              {{ selectedSpeciesList.length > 0 ? '重置为全部种属' : '全部种属' }}
            </button>
            <button
              v-for="item in visibleSpeciesBreakdown"
              :key="item.species"
              type="button"
              class="species-pill-btn"
              :class="{ active: selectedSpeciesList.includes(item.species) }"
              @click="selectCoverageSpecies(item.species)"
            >
              {{ item.species }} · 覆盖 {{ item.coverage_pct }}% · 阳性 {{ item.positive_rate_pct }}%
            </button>
          </div>
        </div>

        <!-- 难治菌株警告清单（按物种分组折叠收纳） -->
        <div class="sub-block" data-testid="refractory-section">
          <div class="sub-header-row">
            <h5 class="sub-title">
              难治菌株警告清单
              <span v-if="allRefractoryHosts.length > 0" class="sub-title-meta">
                ({{ filteredRefractoryCount }} / {{ allRefractoryHosts.length }} 株 ·
                {{ filteredRefractoryGroups.length }} 个种属)
              </span>
            </h5>
            <div v-if="allRefractoryHosts.length > 0" class="refractory-tools">
              <input
                v-model="refractorySearchQuery"
                type="text"
                class="wb-input refractory-search-input"
                data-testid="refractory-search-input"
                placeholder="筛选菌株编号或物种..."
              />
              <button
                v-if="allRefractoryHosts.length > REFRACTORY_AUTO_EXPAND_MAX && !isRefractoryFiltering"
                type="button"
                class="wb-btn-outline compact-tool-btn"
                data-testid="refractory-toggle-all-btn"
                @click="toggleAllRefractoryGroups"
              >
                {{ allRefractoryGroupsExpanded ? '全部收起' : '全部展开' }}
              </button>
            </div>
          </div>

          <div
            v-if="allRefractoryHosts.length === 0"
            class="wb-surface-muted empty-inline"
          >
            当前阈值下暂无难治菌株（所有宿主均至少被 1 株噬菌体覆盖）。
          </div>
          <div
            v-else-if="filteredRefractoryGroups.length === 0"
            class="wb-surface-muted empty-inline"
          >
            未检索到匹配的难治菌株。
          </div>
          <div v-else class="refractory-group-grid">
            <div
              v-for="group in filteredRefractoryGroups"
              :key="group.species"
              class="refractory-group-card"
              :class="{ expanded: isRefractoryGroupExpanded(group.species) }"
            >
              <button
                type="button"
                class="refractory-group-header"
                :data-testid="`refractory-group-${group.species}`"
                :aria-expanded="isRefractoryGroupExpanded(group.species)"
                @click="toggleRefractoryGroup(group.species)"
              >
                <div class="group-top-row">
                  <span class="group-title-wrap">
                    <span class="group-species-name">{{ group.species }}</span>
                    <span class="group-count-badge">{{ group.hosts.length }} 株</span>
                  </span>
                  <span class="group-toggle-hint">
                    {{ isRefractoryGroupExpanded(group.species) ? '收起' : '展开' }}
                  </span>
                </div>
                <div
                  v-if="!isRefractoryGroupExpanded(group.species)"
                  class="group-preview-text"
                  :title="group.previewText"
                >
                  {{ group.previewText }}
                </div>
              </button>
              <div
                v-if="isRefractoryGroupExpanded(group.species)"
                class="refractory-group-body"
              >
                <span
                  v-for="host in group.hosts"
                  :key="host.host_key || host.host_name"
                  class="wb-chip warn refractory-host-chip"
                  data-testid="refractory-host-chip"
                  :title="`${host.host_name} (${group.species}) - 已测 ${host.tested_phages_count} 株无有效裂解`"
                >
                  <strong>{{ host.host_name }}</strong>
                  <span class="chip-meta">· 已测 {{ host.tested_phages_count }} 株</span>
                </span>
              </div>
            </div>
          </div>
        </div>

        <!-- 推荐噬菌体组合（始终采用最优效果最大覆盖算法，支持 ≥2/≥3/≥4 分底线切换） -->
        <div class="sub-block">
          <div class="sub-header-row recommend-header-row">
            <div class="recommend-title-group">
              <h5 class="sub-title">推荐噬菌体组合（最优最大覆盖）</h5>
              <div class="best-floor-switch" role="group" aria-label="最优推荐最低分底线">
                <button
                  v-for="opt in BEST_EFFECT_FLOOR_OPTIONS"
                  :key="opt.value"
                  type="button"
                  class="floor-switch-btn"
                  :class="{ active: recommendFloor === opt.value }"
                  :data-testid="`best-floor-btn-${opt.value}`"
                  @click="switchBestEffectFloor(opt.value)"
                >
                  {{ opt.label }}
                </button>
              </div>
            </div>
            <span
              v-if="coverageReport?.cross_genus_warning && selectedSpeciesList.length === 0"
              class="cross-genus-hint"
              data-testid="cross-genus-warning"
            >
              当前为跨属合并试算，设计单病原鸡尾酒请先筛选目标种属
            </span>
          </div>

          <div
            v-if="bestEffectSet"
            class="best-effect-summary-bar"
            data-testid="best-effect-summary-bar"
          >
            <div class="best-summary-main">
              <div class="best-summary-stats">
                <span>
                  覆盖 <strong>{{ bestEffectSet.total_covered }} / {{ bestEffectSet.total_hosts }}</strong> 株
                  （{{ bestEffectSet.coverage_pct.toFixed(1) }}%）
                </span>
                <span>·</span>
                <span>全量 <strong>{{ bestEffectSet.steps.length }}</strong> 株噬菌体</span>
                <span>·</span>
                <span>
                  均分 <strong>{{ bestEffectSet.mean_best_lysis_score !== null && bestEffectSet.mean_best_lysis_score !== undefined ? bestEffectSet.mean_best_lysis_score.toFixed(2) : '-' }}</strong>
                </span>
                <span>·</span>
                <span>难治(最高&lt;{{ recommendFloor }}分) <strong>{{ bestEffectSet.refractory_hosts_count }}</strong> 株</span>
              </div>
              <div class="best-tier-row">
                <span
                  v-for="tierItem in bestEffectTierSummary"
                  :key="tierItem.tier"
                  class="best-tier-chip"
                  :class="`tier-${tierItem.tier}`"
                >
                  {{ tierItem.label }} {{ tierItem.count }} 株
                </span>
                <span class="best-rule-note">
                  仅按点滴裂解分计算（舍弃 &lt;{{ recommendFloor }} 分，不设株数上限），每株可覆盖宿主均命中全库最高分
                </span>
              </div>
            </div>
            <button
              type="button"
              class="wb-btn-outline compact-tool-btn"
              data-testid="copy-best-effect-list-btn"
              :disabled="bestEffectSet.steps.length === 0"
              @click="copyBestEffectChecklist"
            >
              {{ copiedBestEffect ? '已复制清单' : '复制全量清单' }}
            </button>
          </div>

          <div v-if="activeRecommendSteps.length === 0" class="wb-surface-muted empty-inline">
            {{
              bestEffectSet
                ? `当前范围内暂无点滴裂解分 ≥ ${recommendFloor} 分的可覆盖宿主。`
                : '暂无可覆盖目标宿主的候选噬菌体组合。'
            }}
          </div>
          <div v-else class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>步骤</th>
                  <th>推荐噬菌体</th>
                  <th>本步最佳命中宿主（全库最高分）</th>
                  <th>本步均分</th>
                  <th>累计覆盖宿主数</th>
                  <th>累计覆盖率</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="step in activeRecommendSteps" :key="step.step">
                  <td>#{{ step.step }}</td>
                  <td>
                    <div class="step-phage-cell">
                      <strong>{{ step.phage_name }}</strong>
                      <div
                        v-if="step.alternatives && step.alternatives.length > 0"
                        class="step-sub-meta"
                        data-testid="step-alternatives"
                      >
                        可平替：{{ step.alternatives.map((a) => `${a.phage_name}(${a.overlap_pct}%)`).join('、') }}
                      </div>
                      <div
                        v-if="step.similar_to_steps && step.similar_to_steps.length > 0"
                        class="step-sim-hint"
                        data-testid="step-similar-hint"
                      >
                        与 {{ step.similar_to_steps.map((s) => `#${s.step}`).join('、') }} 谱型相近
                      </div>
                    </div>
                  </td>
                  <td class="step-hosts-cell">
                    <div
                      v-if="formatStepScoreBreakdown(step.score_breakdown).length > 0"
                      class="step-tier-badges"
                    >
                      <span
                        v-for="seg in formatStepScoreBreakdown(step.score_breakdown)"
                        :key="seg.tier"
                        class="best-tier-chip is-compact"
                        :class="`tier-${seg.tier}`"
                      >
                        {{ seg.label }} ×{{ seg.count }}
                      </span>
                    </div>
                    <span>
                      {{ formatBestStepHostsText(step) }}
                    </span>
                    <button
                      v-if="step.newly_covered_hosts.length > STEP_HOST_PREVIEW_LIMIT"
                      type="button"
                      class="inline-link-btn step-toggle-btn"
                      :data-testid="`toggle-step-hosts-${step.step}`"
                      @click="toggleStepHosts(step.step)"
                    >
                      {{
                        isStepHostsExpanded(step.step)
                          ? '收起'
                          : `展开全部 (${step.newly_covered_hosts.length})`
                      }}
                    </button>
                  </td>
                  <td>
                    {{
                      step.gain_mean_lysis_score !== null && step.gain_mean_lysis_score !== undefined
                        ? step.gain_mean_lysis_score.toFixed(1)
                        : '-'
                    }}
                  </td>
                  <td>{{ step.cumulative_covered }}</td>
                  <td>{{ step.cumulative_coverage_pct.toFixed(1) }}%</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- 2. 干湿基因组联动与流转 -->
      <section class="wb-card">
        <div class="section-header-row">
          <div>
            <h4 class="section-heading">测序状态与下游分析</h4>
            <p class="section-sub">
              已测序噬菌体 {{ genomicBridge?.summary?.sequenced_phages ?? 0 }}/{{ genomicBridge?.summary?.total_phages ?? 0 }}
              |
              已测序宿主 {{ sequencedHostSummary.sequenced }}/{{ sequencedHostSummary.total }}
              <template v-if="selectedSpeciesList.length > 0">（当前种属范围）</template> |
              双端已测序配对 {{ genomicBridge?.summary?.both_sequenced_pairs ?? 0 }} 对
            </p>
          </div>
          <div class="export-actions">
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="bridge-open-link-modal-btn"
              @click="showBatchLinkModal = true"
            >
              关联生信任务
            </button>
            <button type="button" class="wb-btn-outline" data-testid="export-json-btn"
              @click="emit('download-wet-dry', 'json')">
              下载 JSON 宽表
            </button>
            <button type="button" class="wb-btn-outline" data-testid="export-tsv-btn"
              @click="emit('download-wet-dry', 'tsv')">
              下载 TSV 宽表
            </button>
            <button type="button" class="wb-btn-outline" data-testid="export-csv-btn"
              @click="emit('download-wet-dry', 'csv')">
              下载 CSV 宽表
            </button>
            <button type="button" class="wb-btn-outline" @click="emit('send-to-studio')">
              绘制宿主谱矩阵
            </button>
          </div>
        </div>

        <div class="bridge-columns">
          <!-- 噬菌体测序清单 -->
          <div class="bridge-col">
            <div class="bridge-col-header">
              <h5 class="sub-title">噬菌体测序清单 ({{ phages.length }})</h5>
              <div data-testid="bridge-phage-send-menu">
                <SendToMenu :artifact="selectedPhageArtifact || fallbackArtifact" :targets="SAMPLE_WORKFLOW_TARGETS"
                  :disabled="!selectedPhageArtifact" compact label="发送选中噬菌体" />
              </div>
            </div>
            <div class="table-wrap bridge-table-scroll">
              <table class="data-table" data-testid="bridge-phages-table">
                <thead>
                  <tr>
                    <th>选</th>
                    <th>噬菌体</th>
                    <th>就绪态</th>
                    <th>长度 (bp)</th>
                    <th>形态/生活方式</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="phage in visibleBridgePhages" :key="phage.sampleId">
                    <td>
                      <input type="checkbox" :data-testid="`bridge-phage-check-${phage.sampleId}`"
                        :checked="selectedPhageIds.includes(phage.sampleId)"
                        :disabled="phage.readinessLevel === 'unsequenced'" :aria-label="`勾选噬菌体 ${phage.name}`"
                        @change="emit('toggle-phage', phage.sampleId)" />
                    </td>
                    <td><strong>{{ phage.name }}</strong></td>
                    <td>
                      <span class="wb-chip" :class="{
                        ok: phage.readinessLevel === 'full',
                        info: phage.readinessLevel === 'sequence_only',
                      }">
                        {{ formatReadinessLabel(phage.readinessLevel) }}
                      </span>
                    </td>
                    <td>{{ phage.seqLen ? phage.seqLen.toLocaleString() : '-' }}</td>
                    <td>
                      {{ [phage.phageMorphotype, phage.phageLifestyle].filter(Boolean).join(' / ') || '-' }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="phages.length > BRIDGE_TABLE_COLLAPSE_LIMIT" class="bridge-table-foot">
              <span>当前显示 {{ visibleBridgePhages.length }} / {{ phages.length }} 株</span>
              <button
                type="button"
                class="inline-link-btn"
                data-testid="toggle-bridge-phages-btn"
                @click="showAllBridgePhages = !showAllBridgePhages"
              >
                {{ showAllBridgePhages ? '收起至前 30 株' : `展开全部 ${phages.length} 株` }}
              </button>
            </div>
          </div>

          <!-- 宿主测序清单 -->
          <div class="bridge-col">
            <div class="bridge-col-header">
              <div class="bridge-col-title-group">
                <h5 class="sub-title">宿主菌测序清单 ({{ scopedBridgeHosts.length }})</h5>
                <span
                  v-if="selectedSpeciesList.length > 0"
                  class="scope-filter-badge"
                  data-testid="bridge-hosts-scope-tag"
                >
                  已按所选 {{ selectedSpeciesList.length }} 个种属筛选
                </span>
              </div>
              <div data-testid="bridge-host-send-menu">
                <SendToMenu :artifact="selectedHostArtifact || fallbackArtifact" :targets="SAMPLE_WORKFLOW_TARGETS"
                  :disabled="!selectedHostArtifact" compact label="发送选中宿主" />
              </div>
            </div>
            <div class="table-wrap bridge-table-scroll">
              <table class="data-table" data-testid="bridge-hosts-table">
                <thead>
                  <tr>
                    <th>选</th>
                    <th>宿主菌</th>
                    <th>就绪态</th>
                    <th>长度 (bp)</th>
                    <th>防御系统</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-if="visibleBridgeHosts.length === 0">
                    <td colspan="5" class="empty-table-cell">当前所选种属下暂无宿主测序记录</td>
                  </tr>
                  <tr v-for="host in visibleBridgeHosts" :key="host.sampleId">
                    <td>
                      <input type="checkbox" :data-testid="`bridge-host-check-${host.sampleId}`"
                        :checked="selectedHostIds.includes(host.sampleId)"
                        :disabled="host.readinessLevel === 'unsequenced'" :aria-label="`勾选宿主菌 ${host.name}`"
                        @change="emit('toggle-host', host.sampleId)" />
                    </td>
                    <td>
                      <strong>{{ host.name }}</strong>
                      <div v-if="host.species" class="sub-species">{{ host.species }}</div>
                    </td>
                    <td>
                      <span class="wb-chip" :class="{
                        ok: host.readinessLevel === 'full',
                        info: host.readinessLevel === 'sequence_only',
                      }">
                        {{ formatReadinessLabel(host.readinessLevel) }}
                      </span>
                    </td>
                    <td>{{ host.seqLen ? host.seqLen.toLocaleString() : '-' }}</td>
                    <td>{{ host.defenseCount !== null ? `${host.defenseCount} 个` : '-' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="scopedBridgeHosts.length > BRIDGE_TABLE_COLLAPSE_LIMIT" class="bridge-table-foot">
              <span>当前显示 {{ visibleBridgeHosts.length }} / {{ scopedBridgeHosts.length }} 株</span>
              <button
                type="button"
                class="inline-link-btn"
                data-testid="toggle-bridge-hosts-btn"
                @click="showAllBridgeHosts = !showAllBridgeHosts"
              >
                {{ showAllBridgeHosts ? '收起至前 30 株' : `展开全部 ${scopedBridgeHosts.length} 株` }}
              </button>
            </div>
          </div>
        </div>
      </section>
      </template>
    </template>

    <BatchLinkTasksModal
      v-if="showBatchLinkModal"
      :open="showBatchLinkModal"
      @close="showBatchLinkModal = false"
      @linked="emit('bridge-linked')"
    />
  </div>
</template>

<style scoped>
.coverage-bridge-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.bridge-top-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.shared-scope-bar {
  padding: 4px 10px;
  border-radius: 8px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
}

.bridge-subview-bar {
  display: inline-flex;
  align-self: flex-start;
  gap: 4px;
  padding: 3px;
  border-radius: 8px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
}

.subview-tab-btn {
  padding: 5px 14px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
}

.subview-tab-btn.active {
  background: #ffffff;
  color: #1d4ed8;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.empty-bridge-card {
  text-align: center;
  padding: 28px 20px;
}

.empty-desc {
  margin: 0;
  font-size: 0.84rem;
  color: #64748b;
}

.section-header-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.section-heading {
  margin: 0;
  font-size: 0.96rem;
  color: #0f172a;
}

.section-sub {
  margin: 3px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.threshold-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.threshold-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  color: #475569;
}

.num-sm {
  width: 72px;
  padding: 4px 8px;
}

.kpi-label {
  font-size: 0.75rem;
  color: #64748b;
  font-weight: 600;
}

.kpi-value {
  font-size: 1.4rem;
  font-weight: 700;
  color: #0f172a;
  margin-top: 4px;
}

.kpi-value.warn-text {
  color: #b91c1c;
}

.kpi-foot {
  margin-top: 2px;
  font-size: 0.72rem;
  color: #64748b;
}

.sub-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sub-title {
  margin: 0;
  font-size: 0.84rem;
  color: #334155;
}

.empty-inline {
  font-size: 0.8rem;
  color: #64748b;
}

.refractory-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.export-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.bridge-columns {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
  gap: 14px;
}

.bridge-col {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.bridge-col-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.table-wrap {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  overflow-x: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.data-table th,
.data-table td {
  padding: 8px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  vertical-align: middle;
}

.data-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.sub-species {
  font-size: 0.72rem;
  color: #64748b;
  font-style: italic;
}

.species-pill-btn {
  padding: 4px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  background: #ffffff;
  color: #334155;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.14s ease;
}

.species-pill-btn:hover {
  border-color: #60a5fa;
  color: #1d4ed8;
}

.species-pill-btn.active {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.sub-header-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}

.sub-title-meta {
  font-weight: 500;
  color: #64748b;
  font-size: 0.76rem;
}

.inline-link-btn {
  padding: 0;
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 0.76rem;
  font-weight: 600;
  cursor: pointer;
}

.inline-link-btn:hover {
  text-decoration: underline;
}

.refractory-tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.refractory-search-input {
  width: 190px;
  padding: 4px 8px;
  font-size: 0.76rem;
}

.compact-tool-btn {
  padding: 4px 10px;
  font-size: 0.75rem;
}

.refractory-group-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 8px;
  align-items: start;
}

.refractory-group-card {
  border: 1px solid #fecaca;
  border-radius: 8px;
  background: #fffafb;
  overflow: hidden;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
}

.refractory-group-card.expanded {
  grid-column: 1 / -1;
  border-color: #fca5a5;
  box-shadow: 0 2px 8px rgba(185, 28, 28, 0.06);
}

.refractory-group-header {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 7px 10px;
  border: none;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.refractory-group-header:hover {
  background: #fef2f2;
}

.group-top-row {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.group-title-wrap {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.group-species-name {
  font-size: 0.79rem;
  font-weight: 700;
  color: #991b1b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.group-count-badge {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 999px;
  background: #fee2e2;
  color: #b91c1c;
  font-size: 0.7rem;
  font-weight: 700;
}

.group-preview-text {
  width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 0.72rem;
  color: #64748b;
}

.group-toggle-hint {
  flex-shrink: 0;
  font-size: 0.72rem;
  font-weight: 600;
  color: #b91c1c;
}

.refractory-group-body {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 12px 10px;
  border-top: 1px solid #fee2e2;
  background: #ffffff;
}

.refractory-host-chip {
  font-size: 0.74rem;
}

.chip-meta {
  font-weight: 500;
  opacity: 0.85;
}

.step-hosts-cell {
  line-height: 1.5;
}

.step-toggle-btn {
  margin-left: 8px;
  white-space: nowrap;
}

.cross-genus-hint {
  font-size: 0.74rem;
  color: #b45309;
  background: #fffbeb;
  border: 1px solid #fde68a;
  padding: 2px 8px;
  border-radius: 6px;
}

.step-phage-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.step-sub-meta {
  font-size: 0.71rem;
  color: #64748b;
}

.step-sim-hint {
  font-size: 0.71rem;
  color: #b45309;
}

.recommend-header-row {
  gap: 10px;
  flex-wrap: wrap;
}

.recommend-title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.best-effect-summary-bar {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid #bfdbfe;
  background: #f8fbff;
}

.best-summary-main {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  flex: 1;
}

.best-summary-stats {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 0.8rem;
  color: #1e293b;
}

.best-tier-row,
.step-tier-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.step-tier-badges {
  margin-bottom: 4px;
}

.best-tier-chip {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 0.7rem;
  font-weight: 600;
  border: 1px solid transparent;
}

.best-tier-chip.is-compact {
  padding: 0 6px;
  font-size: 0.68rem;
}

.best-tier-chip.tier-5 {
  background: #dcfce7;
  border-color: #86efac;
  color: #166534;
}

.best-tier-chip.tier-4 {
  background: #dbeafe;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.best-tier-chip.tier-3 {
  background: #fef3c7;
  border-color: #fcd34d;
  color: #92400e;
}

.best-tier-chip.tier-2 {
  background: #f1f5f9;
  border-color: #cbd5e1;
  color: #475569;
}

.best-rule-note {
  font-size: 0.72rem;
  color: #64748b;
}

.best-floor-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 7px;
  background: #e2e8f0;
  gap: 2px;
  margin-right: 4px;
}

.floor-switch-btn {
  padding: 2px 8px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #475569;
  font-size: 0.72rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.floor-switch-btn:hover {
  color: #0f172a;
}

.floor-switch-btn.active {
  background: #1d4ed8;
  color: #ffffff;
}

.bridge-table-scroll {
  max-height: 360px;
  overflow-y: auto;
}

.bridge-table-scroll thead th {
  position: sticky;
  top: 0;
  z-index: 1;
}

.bridge-table-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 0.76rem;
  color: #64748b;
}

.bridge-col-title-group {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.scope-filter-badge {
  padding: 1px 7px;
  border-radius: 999px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1d4ed8;
  font-size: 0.7rem;
  font-weight: 600;
}

.empty-table-cell {
  text-align: center !important;
  color: #64748b;
  padding: 16px 10px !important;
}
</style>
