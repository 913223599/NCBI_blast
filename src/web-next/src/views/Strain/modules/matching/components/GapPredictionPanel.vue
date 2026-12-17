<script setup lang="ts">
/**
 * GapPredictionPanel - 侵染预测与补测工作台
 * 支持两视角：
 * 1. 库内空白补测：按噬菌体/宿主汇总，自动融合表型相似、RBP 尾丝蛋白同源与宿主防御/抗防御对抗证据；
 * 2. 新测序噬菌体预测：零点板直接选择已完成注释或结构分析任务预测宿主谱；
 * 底部折叠条统一管理自动嗅探、手动绑定与尾丝/防御特征同步。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  GapPredictCandidate,
  GapPredictResponse,
  GenomicFeatureStatusResponse,
  GenomicLinkCandidatesResponse,
} from '../../../../../bridge/domains/biobankMatching'
import { createLogger } from '../../../../../utils/logger'
import type { ExperimentDesignSeed } from '../composables/useMatchingWorkspace'
import GenomicFeatureBridgeBar from './GenomicFeatureBridgeBar.vue'
import NewPhageHostPredictor from './NewPhageHostPredictor.vue'
import type { IncomingPredictTaskSeed } from './NewPhageHostPredictor.vue'

const logger = createLogger('GapPredictionPanel')

interface Props {
  panelId?: string | null
  hostSpecies?: string
  minLysisScore?: number
  minEop?: number
  scopeRevision?: number
  incomingPredictTask?: IncomingPredictTaskSeed | null
}

const props = withDefaults(defineProps<Props>(), {
  panelId: null,
  hostSpecies: '',
  minLysisScore: 2,
  minEop: 0.01,
  scopeRevision: 0,
  incomingPredictTask: null,
})

const emit = defineEmits<{
  (e: 'send-to-design', seed: Omit<ExperimentDesignSeed, 'nonce'>): void
  (e: 'bridge-linked'): void
}>()

type PredictSubMode = 'matrix_gaps' | 'new_phage'
type GroupByMode = 'phage' | 'host'
type ProbTierFilter = 'all' | 'high' | 'medium_plus'

const subMode = ref<PredictSubMode>('matrix_gaps')
const groupBy = ref<GroupByMode>('phage')
const probTier = ref<ProbTierFilter>('all')
const onlyRefractory = ref<boolean>(false)
const searchQuery = ref<string>('')

const loadingGaps = ref<boolean>(false)
const errorGaps = ref<string>('')
const gapReport = ref<GapPredictResponse | null>(null)
const selectedGroupKeys = ref<string[]>([])
const expandedEvidenceKeys = ref<string[]>([])
const expandedPillGroupKeys = ref<string[]>([])
const GROUP_PILL_COLLAPSE_LIMIT = 12

// 底部关联与基因组特征就绪状态
const loadingLinks = ref<boolean>(false)
const linkReport = ref<GenomicLinkCandidatesResponse | null>(null)
const featureStatus = ref<GenomicFeatureStatusResponse | null>(null)

interface GroupedPrediction {
  key: string
  primaryName: string
  primarySubtitle: string
  items: GapPredictCandidate[]
  maxProbPct: number
  hasRefractory: boolean
  hasGenomicSignal: boolean
}

function resolveProbTier(prob: number): 'high' | 'medium' | 'low' {
  if (prob >= 0.75) return 'high'
  if (prob >= 0.55) return 'medium'
  return 'low'
}

const allBaseCandidates = computed<GapPredictCandidate[]>(() => {
  const list = gapReport.value?.candidates ?? []
  const q = searchQuery.value.trim().toLowerCase()
  return list.filter((c) => {
    if (onlyRefractory.value && !c.host_is_refractory) return false
    if (q) {
      const hit =
        c.phage_name.toLowerCase().includes(q) ||
        c.host_name.toLowerCase().includes(q) ||
        (c.host_species || '').toLowerCase().includes(q)
      if (!hit) return false
    }
    return true
  })
})

const tierCounts = computed(() => {
  let high = 0
  let medium = 0
  let low = 0
  for (const c of allBaseCandidates.value) {
    const t = resolveProbTier(c.predicted_probability)
    if (t === 'high') high += 1
    else if (t === 'medium') medium += 1
    else low += 1
  }
  return { total: allBaseCandidates.value.length, high, medium, low, mediumPlus: high + medium }
})

const filteredCandidates = computed<GapPredictCandidate[]>(() => {
  return allBaseCandidates.value.filter((c) => {
    if (probTier.value === 'high') return c.predicted_probability >= 0.75
    if (probTier.value === 'medium_plus') return c.predicted_probability >= 0.55
    return true
  })
})

const groupedCards = computed<GroupedPrediction[]>(() => {
  const buckets = new Map<string, GapPredictCandidate[]>()
  for (const item of filteredCandidates.value) {
    const key = groupBy.value === 'phage' ? item.phage_sample_id : item.host_name
    const list = buckets.get(key)
    if (list) list.push(item)
    else buckets.set(key, [item])
  }

  const out: GroupedPrediction[] = []
  for (const [key, items] of buckets.entries()) {
    const first = items[0]!
    const maxProb = Math.max(...items.map((it) => it.predicted_probability))
    const hasRefractory = items.some((it) => it.host_is_refractory)
    const hasGenomicSignal = items.some((it) => {
      const ge = it.genomic_evidence
      return Boolean(
        ge && (ge.rbp_similarity_pct !== null || ge.countered_defenses.length > 0 || ge.uncountered_defenses.length > 0)
      )
    })
    const refPhages = Array.from(new Set(items.flatMap((it) => it.top_supporting_phages))).slice(0, 3)

    if (groupBy.value === 'phage') {
      out.push({
        key,
        primaryName: first.phage_name,
        primarySubtitle: refPhages.length
          ? `参考相似株：${refPhages.join('、')}`
          : `预测可裂解 ${items.length} 株未测宿主`,
        items,
        maxProbPct: Math.round(maxProb * 100),
        hasRefractory,
        hasGenomicSignal,
      })
    } else {
      out.push({
        key,
        primaryName: first.host_name,
        primarySubtitle: first.host_species || '未标注物种',
        items,
        maxProbPct: Math.round(maxProb * 100),
        hasRefractory,
        hasGenomicSignal,
      })
    }
  }
  out.sort((a, b) => b.items.length - a.items.length || b.maxProbPct - a.maxProbPct || a.primaryName.localeCompare(b.primaryName))
  return out
})

const distinctPhageCount = computed(() => new Set(filteredCandidates.value.map((c) => c.phage_sample_id)).size)
const distinctHostCount = computed(() => new Set(filteredCandidates.value.map((c) => c.host_name)).size)

async function loadGapPredictions(): Promise<void> {
  loadingGaps.value = true
  errorGaps.value = ''
  try {
    // 自动按最大合理范围推算并给出诚实概率分档，无需手动调参
    const res = await getBridge().predictMatchingGaps({
      panel_id: props.panelId,
      host_species: props.hostSpecies?.trim() || undefined,
      min_lysis_score: props.minLysisScore,
      min_eop: props.minEop,
      min_similarity: 0.50,
      min_support_neighbors: 1,
      min_rbp_similarity: 0.45,
      use_genomic_fusion: true,
      limit: 200,
    })
    if (res && res.success !== false) {
      gapReport.value = res
      expandedEvidenceKeys.value = []
      expandedPillGroupKeys.value = []
      selectedGroupKeys.value = []
    } else {
      errorGaps.value = res?.error || '计算预测配对失败'
    }
  } catch (err) {
    logger.error('计算侵染预测异常', err)
    errorGaps.value = '计算侵染预测时发生异常'
  } finally {
    loadingGaps.value = false
  }
}

async function refreshGenomicContext(): Promise<void> {
  loadingLinks.value = true
  try {
    const bridge = getBridge()
    const [linksRes, statusRes] = await Promise.all([
      bridge.getGenomicLinkCandidates(),
      bridge.getGenomicFeaturesStatus?.().catch(() => null),
    ])
    if (linksRes && linksRes.success !== false) {
      linkReport.value = linksRes
    }
    if (statusRes && statusRes.success !== false) {
      featureStatus.value = statusRes
    }
  } catch (err) {
    logger.error('读取基因组关联与特征状态失败', err)
  } finally {
    loadingLinks.value = false
  }
}

async function handleBridgeRefreshAll(): Promise<void> {
  await refreshGenomicContext()
  await loadGapPredictions()
}

function toggleGroupSelection(key: string): void {
  selectedGroupKeys.value = selectedGroupKeys.value.includes(key)
    ? selectedGroupKeys.value.filter((k) => k !== key)
    : [...selectedGroupKeys.value, key]
}

function toggleEvidence(key: string): void {
  expandedEvidenceKeys.value = expandedEvidenceKeys.value.includes(key)
    ? expandedEvidenceKeys.value.filter((k) => k !== key)
    : [...expandedEvidenceKeys.value, key]
}

function togglePillExpand(key: string): void {
  expandedPillGroupKeys.value = expandedPillGroupKeys.value.includes(key)
    ? expandedPillGroupKeys.value.filter((k) => k !== key)
    : [...expandedPillGroupKeys.value, key]
}

function visibleGroupItems(group: GroupedPrediction): GapPredictCandidate[] {
  if (group.items.length <= GROUP_PILL_COLLAPSE_LIMIT || expandedPillGroupKeys.value.includes(group.key)) {
    return group.items
  }
  return group.items.slice(0, GROUP_PILL_COLLAPSE_LIMIT)
}

function emitPairsToDesign(items: GapPredictCandidate[], titlePrefix: string): void {
  if (items.length === 0) return
  const phageIds = Array.from(new Set(items.map((p) => p.phage_sample_id)))
  const phageNames = Array.from(new Set(items.map((p) => p.phage_name)))
  const hostIds = Array.from(new Set(items.map((p) => p.host_strain_id || '').filter(Boolean)))
  const hostNames = Array.from(new Set(items.map((p) => p.host_name)))
  emit('send-to-design', {
    hostIds,
    hostNames,
    phageIds,
    phageNames,
    suggestedTitle: `${titlePrefix} (${phageNames.length}噬菌体 x ${hostNames.length}宿主)`,
  })
}

function pushSelectedGroupsToDesign(): void {
  const chosenGroups =
    selectedGroupKeys.value.length > 0
      ? groupedCards.value.filter((g) => selectedGroupKeys.value.includes(g.key))
      : groupedCards.value.slice(0, 6)
  const items = chosenGroups.flatMap((g) => g.items)
  emitPairsToDesign(items, '预测验证补测')
}

function pushSingleGroupToDesign(group: GroupedPrediction): void {
  emitPairsToDesign(group.items, `${group.primaryName} 补测`)
}

watch(
  () => [props.panelId, props.hostSpecies, props.minLysisScore, props.minEop, props.scopeRevision],
  () => {
    void loadGapPredictions()
  }
)

watch(groupBy, () => {
  selectedGroupKeys.value = []
  expandedEvidenceKeys.value = []
  expandedPillGroupKeys.value = []
})

watch(
  () => props.incomingPredictTask?.nonce,
  () => {
    if (props.incomingPredictTask && props.incomingPredictTask.taskId) {
      subMode.value = 'new_phage'
    }
  },
  { immediate: true }
)

onMounted(() => {
  void loadGapPredictions()
  void refreshGenomicContext()
})
</script>

<template>
  <section class="wb-card gap-panel" data-testid="gap-prediction-panel">
    <!-- 紧凑单行工具栏 -->
    <div class="gp-toolbar">
      <div class="gp-toolbar-left">
        <div class="seg-group" role="tablist" aria-label="预测模式">
          <button
            type="button"
            role="tab"
            class="seg-btn"
            :class="{ active: subMode === 'matrix_gaps' }"
            :aria-selected="subMode === 'matrix_gaps'"
            data-testid="gap-mode-matrix"
            @click="subMode = 'matrix_gaps'"
          >
            库内空白补测
          </button>
          <button
            type="button"
            role="tab"
            class="seg-btn"
            :class="{ active: subMode === 'new_phage' }"
            :aria-selected="subMode === 'new_phage'"
            data-testid="gap-mode-new-phage"
            @click="subMode = 'new_phage'"
          >
            新测序噬菌体预测
          </button>
        </div>

        <template v-if="subMode === 'matrix_gaps'">
          <div class="seg-group" role="tablist" aria-label="预测汇总视角">
            <button
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: groupBy === 'phage' }"
              :aria-selected="groupBy === 'phage'"
              data-testid="gap-group-phage"
              @click="groupBy = 'phage'"
            >
              按噬菌体 ({{ distinctPhageCount }})
            </button>
            <button
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: groupBy === 'host' }"
              :aria-selected="groupBy === 'host'"
              data-testid="gap-group-host"
              @click="groupBy = 'host'"
            >
              按宿主 ({{ distinctHostCount }})
            </button>
          </div>

          <div class="seg-group" role="tablist" aria-label="概率档位筛选">
            <button
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: probTier === 'all' }"
              data-testid="gap-tier-all"
              @click="probTier = 'all'"
            >
              全部 ({{ tierCounts.total }})
            </button>
            <button
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: probTier === 'high' }"
              data-testid="gap-tier-high"
              @click="probTier = 'high'"
            >
              高可能 ≥75% ({{ tierCounts.high }})
            </button>
            <button
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ active: probTier === 'medium_plus' }"
              data-testid="gap-tier-medium"
              @click="probTier = 'medium_plus'"
            >
              中高 ≥55% ({{ tierCounts.mediumPlus }})
            </button>
          </div>

          <label class="gp-check">
            <input v-model="onlyRefractory" type="checkbox" />
            <span>仅难治菌突破</span>
          </label>
        </template>
      </div>

      <div v-if="subMode === 'matrix_gaps'" class="gp-toolbar-right">
        <input v-model="searchQuery" class="wb-input search-xs" placeholder="检索编号或物种..." />
        <button
          type="button"
          class="wb-btn-primary compact-btn"
          :disabled="groupedCards.length === 0"
          data-testid="gap-send-design-btn"
          @click="pushSelectedGroupsToDesign"
        >
          {{
            selectedGroupKeys.length > 0
              ? `推送已选 ${selectedGroupKeys.length} 组补测`
              : '批量推送前 6 组补测'
          }}
        </button>
      </div>
    </div>

    <!-- 视角 1：库内空白补测（自动算尽最大可能并标出概率） -->
    <template v-if="subMode === 'matrix_gaps'">
      <div v-if="gapReport" class="summary-strip">
        <span>
          在 <strong>{{ gapReport.eligible_compatible_gaps }}</strong> 个未测空位中自动推算出
          <strong>{{ tierCounts.total }}</strong> 组潜在配对
          （高可能 ≥75%：<strong>{{ tierCounts.high }}</strong> · 中等 55~74%：<strong>{{ tierCounts.medium }}</strong> · 较低 &lt;55%：<strong>{{ tierCounts.low }}</strong>）
          <template v-if="gapReport.genomic_fusion_active">
            · 已自动融合尾丝与防御特征（噬菌体 {{ gapReport.phages_with_rbp ?? 0 }} 株、宿主 {{ gapReport.hosts_with_defense ?? 0 }} 株）
          </template>
          <template v-else>
            · 当前按湿实验表型自动推算（关联注释/结构任务后将自动融合尾丝与防御特征）
          </template>
        </span>
      </div>

      <div v-if="errorGaps" class="error-banner">{{ errorGaps }}</div>

      <div v-if="groupedCards.length > 0" class="group-list" data-testid="gap-candidates-list">
        <article v-for="(grp, idx) in groupedCards" :key="grp.key" class="group-card">
          <div class="group-head">
            <div class="group-title-left">
              <input
                type="checkbox"
                :checked="selectedGroupKeys.includes(grp.key)"
                :aria-label="`选择 ${grp.primaryName}`"
                @change="toggleGroupSelection(grp.key)"
              />
              <span class="group-rank">#{{ idx + 1 }}</span>
              <strong class="group-name">{{ grp.primaryName }}</strong>
              <span
                class="wb-chip mini-chip"
                :class="grp.maxProbPct >= 75 ? 'success' : grp.maxProbPct >= 55 ? 'info' : 'warn'"
              >
                最高 {{ grp.maxProbPct }}%
              </span>
              <span v-if="grp.hasRefractory" class="wb-chip danger mini-chip">含难治菌候选</span>
              <span v-if="grp.hasGenomicSignal" class="wb-chip info mini-chip">含尾丝/防御证据</span>
              <span class="group-sub">{{ grp.primarySubtitle }}</span>
            </div>
            <div class="group-actions">
              <button type="button" class="inline-link-btn" @click="toggleEvidence(grp.key)">
                {{ expandedEvidenceKeys.includes(grp.key) ? '收起依据' : `查看依据 (${grp.items.length})` }}
              </button>
              <button type="button" class="mini-action-btn" @click="pushSingleGroupToDesign(grp)">
                安排补测
              </button>
            </div>
          </div>

          <div class="target-chips">
            <span
              v-for="item in visibleGroupItems(grp)"
              :key="`${item.phage_sample_id}::${item.host_name}`"
              class="target-pill"
              :class="[
                `prob-${resolveProbTier(item.predicted_probability)}`,
                { refractory: item.host_is_refractory },
              ]"
            >
              <strong>{{ groupBy === 'phage' ? item.host_name : item.phage_name }}</strong>
              <span v-if="groupBy === 'phage' && item.host_species" class="pill-sp">{{ item.host_species }}</span>
              <span class="pill-score" :class="`score-${resolveProbTier(item.predicted_probability)}`">
                {{ Math.round(item.predicted_probability * 100) }}% · 预估 {{ item.estimated_lysis_score.toFixed(1) }} 分
              </span>
              <span v-if="item.genomic_evidence?.rbp_similarity_pct !== null && item.genomic_evidence?.rbp_similarity_pct !== undefined" class="pill-rbp">
                {{ item.genomic_evidence.rbp_n_term_only ? '仅N端' : '尾丝' }} {{ item.genomic_evidence.rbp_similarity_pct }}%
              </span>
              <span v-if="item.genomic_evidence?.countered_defenses?.length" class="pill-def-ok">
                抵消 {{ item.genomic_evidence.countered_defenses[0] }}
              </span>
              <span v-if="item.genomic_evidence?.uncountered_defenses?.length" class="pill-def-warn">
                含防御 {{ item.genomic_evidence.uncountered_defenses.length }}套
              </span>
            </span>
            <button
              v-if="grp.items.length > GROUP_PILL_COLLAPSE_LIMIT"
              type="button"
              class="inline-link-btn"
              @click="togglePillExpand(grp.key)"
            >
              {{
                expandedPillGroupKeys.includes(grp.key)
                  ? '收起'
                  : `展开其余 ${grp.items.length - GROUP_PILL_COLLAPSE_LIMIT} 株`
              }}
            </button>
          </div>

          <div v-if="expandedEvidenceKeys.includes(grp.key)" class="evidence-detail">
            <div
              v-for="item in grp.items"
              :key="`ev-${item.phage_sample_id}::${item.host_name}`"
              class="ev-row"
            >
              <strong>{{ groupBy === 'phage' ? item.host_name : item.phage_name }}：</strong>
              <span>{{ item.evidence.join('；') }}</span>
              <span v-if="item.top_supporting_phages.length" class="muted-text">
                （参考：{{ item.top_supporting_phages.join('、') }}）
              </span>
            </div>
          </div>
        </article>
      </div>
      <div v-else-if="!loadingGaps" class="empty-msg">
        当前范围内暂无足够相似参考株可推算未测空位，可更改顶部属别范围或切至「新测序噬菌体预测」。
      </div>
    </template>

    <!-- 视角 2：零点板新测序噬菌体宿主谱预测 -->
    <NewPhageHostPredictor
      v-else
      :panel-id="panelId"
      :host-species="hostSpecies"
      :min-lysis-score="minLysisScore"
      :min-eop="minEop"
      :available-tasks="featureStatus?.available_tasks ?? []"
      :incoming-task="incomingPredictTask"
      @send-to-design="(seed) => emit('send-to-design', seed)"
    />

    <!-- 底部折叠条：基因组任务关联（自动 + 手动）与尾丝/防御特征同步 -->
    <GenomicFeatureBridgeBar
      :link-report="linkReport"
      :feature-status="featureStatus"
      :loading-links="loadingLinks"
      @refresh-all="handleBridgeRefreshAll"
      @bridge-linked="emit('bridge-linked')"
    />
  </section>
</template>

<style scoped>
.gap-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gp-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.gp-toolbar-left,
.gp-toolbar-right {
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
  padding: 5px 10px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #475569;
  font-size: 0.77rem;
  font-weight: 600;
  cursor: pointer;
}

.seg-btn.active {
  background: #2563eb;
  color: #ffffff;
}

.gp-field,
.gp-check {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.76rem;
  color: #475569;
}

.search-xs {
  width: 136px;
  padding: 4px 8px;
  font-size: 0.76rem;
}

.num-xs {
  width: 54px;
  padding: 4px 6px;
}

.compact-btn {
  padding: 5px 10px;
  font-size: 0.77rem;
}

.summary-strip {
  padding: 7px 10px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 0.77rem;
  color: #475569;
  line-height: 1.5;
}

.error-banner {
  padding: 7px 10px;
  border-radius: 6px;
  background: #fee2e2;
  color: #991b1b;
  font-size: 0.78rem;
}

.group-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.group-card {
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.group-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.group-title-left,
.group-actions {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}

.group-rank {
  font-size: 0.76rem;
  font-weight: 700;
  color: #2563eb;
}

.group-name {
  font-size: 0.86rem;
  color: #0f172a;
}

.group-sub {
  font-size: 0.75rem;
  color: #64748b;
}

.mini-chip {
  font-size: 0.69rem;
}

.target-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.target-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  font-size: 0.75rem;
  color: #1e293b;
}

.target-pill.refractory {
  border-color: #fca5a5;
  background: #fef2f2;
  color: #991b1b;
}

.pill-sp {
  color: #64748b;
  font-size: 0.72rem;
}

.pill-score {
  color: #15803d;
  font-weight: 600;
  font-size: 0.72rem;
}

.pill-score.score-medium {
  color: #1d4ed8;
}

.pill-score.score-low {
  color: #b45309;
}

.target-pill.prob-high {
  border-color: #bbf7d0;
  background: #f0fdf4;
}

.target-pill.prob-medium {
  border-color: #bfdbfe;
  background: #eff6ff;
}

.target-pill.prob-low {
  border-color: #fde68a;
  background: #fffbeb;
}

.pill-rbp {
  padding: 0 5px;
  border-radius: 4px;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 0.7rem;
  font-weight: 600;
}

.pill-def-ok {
  padding: 0 5px;
  border-radius: 4px;
  background: #dcfce7;
  color: #166534;
  font-size: 0.7rem;
  font-weight: 600;
}

.pill-def-warn {
  padding: 0 5px;
  border-radius: 4px;
  background: #fef3c7;
  color: #92400e;
  font-size: 0.7rem;
  font-weight: 600;
}

.evidence-detail {
  padding-top: 8px;
  border-top: 1px dashed #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.75rem;
  color: #334155;
}

.ev-row {
  line-height: 1.45;
}

.muted-text {
  color: #64748b;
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

.mini-action-btn {
  padding: 3px 8px;
  border-radius: 5px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.73rem;
  cursor: pointer;
}

.mini-action-btn:hover {
  border-color: #2563eb;
  color: #1d4ed8;
}

.empty-msg {
  padding: 20px;
  text-align: center;
  color: #64748b;
  font-size: 0.8rem;
}
</style>
