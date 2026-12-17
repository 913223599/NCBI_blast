<script setup lang="ts">
/**
 * PhenotypeSimilarityPanel - 湿实验表型相似度与受体一致性推测子视图
 * 采用「按分组为主、组内配对按需展开」的高密度布局，去除重复提示文案与同种物种名冗余。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  PhenotypeSimilarityCluster,
  PhenotypeSimilarityEntityType,
  PhenotypeSimilarityPair,
  PhenotypeSimilarityResponse,
} from '../../../../../bridge/domains/biobankMatching'
import SendToMenu from '../../../../../components/common/SendToMenu.vue'
import type { ArtifactInput, WorkflowTargetModule } from '../../../../../stores/workflowBus'
import { createLogger } from '../../../../../utils/logger'
import type { NormalizedGenomicSample } from '../composables/useMatchingWorkspace'

const logger = createLogger('PhenotypeSimilarityPanel')

interface Props {
  panelId?: string | null
  hostSpecies?: string
  minLysisScore?: number
  minEop?: number
  scopeRevision?: number
  readinessById?: Record<string, NormalizedGenomicSample>
}

const props = withDefaults(defineProps<Props>(), {
  panelId: null,
  hostSpecies: '',
  minLysisScore: 2,
  minEop: 0.01,
  scopeRevision: 0,
  readinessById: () => ({}),
})

const entityType = ref<PhenotypeSimilarityEntityType>('phage')
const viewMode = ref<'clusters' | 'pairs'>('clusters')
const minSimilarityPct = ref<number>(90)
const minSharedPositives = ref<number>(2)
const pairSearch = ref<string>('')
const pairPage = ref<number>(1)
const PAIR_PAGE_SIZE = 30
const TARGET_PREVIEW_LIMIT = 4

const expandedTargetClusters = ref<string[]>([])
const expandedPairClusters = ref<string[]>([])
const expandedPairKeys = ref<string[]>([])

const loading = ref<boolean>(false)
const errorText = ref<string>('')
const report = ref<PhenotypeSimilarityResponse | null>(null)
let fetchSeq = 0

const VERIFY_TARGETS: WorkflowTargetModule[] = ['pan_genomics', 'phylo']

const scopeHintText = computed(() =>
  entityType.value === 'phage'
    ? '同组噬菌体裂解谱高度一致，提示可能共享尾丝或结合受体'
    : '同组宿主菌敏感谱高度一致，提示可能共享表面受体（跨种标为保守受体）'
)

async function loadSimilarity(): Promise<void> {
  const seq = ++fetchSeq
  const bridge = getBridge()
  loading.value = true
  errorText.value = ''
  try {
    const clampedPct = Math.max(50, Math.min(100, Number(minSimilarityPct.value) || 90))
    const clampedShared = Math.max(1, Math.min(20, Math.round(Number(minSharedPositives.value) || 2)))
    const res = await bridge.getMatchingSimilarity({
      entity_type: entityType.value,
      panel_id: props.panelId,
      host_species: props.hostSpecies?.trim() || undefined,
      min_lysis_score: props.minLysisScore,
      min_eop: props.minEop,
      min_similarity: Number((clampedPct / 100).toFixed(4)),
      min_shared_positives: clampedShared,
    })
    if (seq !== fetchSeq) return
    if (res && res.success !== false) {
      report.value = res
      pairPage.value = 1
      expandedTargetClusters.value = []
      expandedPairClusters.value = []
      expandedPairKeys.value = []
    } else {
      errorText.value = res?.error || '加载表型相似度失败'
    }
  } catch (err) {
    if (seq !== fetchSeq) return
    logger.error('计算表型相似度异常', err)
    errorText.value = '计算表型相似度时发生异常'
  } finally {
    if (seq === fetchSeq) {
      loading.value = false
    }
  }
}

function switchEntityType(next: PhenotypeSimilarityEntityType): void {
  if (entityType.value === next) return
  entityType.value = next
  void loadSimilarity()
}

function getMemberReadiness(id: string): 'full' | 'sequence_only' | 'unsequenced' {
  return props.readinessById[id]?.readinessLevel ?? 'unsequenced'
}

/** 纯同种分组返回唯一物种名，用于组头单次展示，避免每个成员重复印物种 */
function getUniformSpecies(cluster: PhenotypeSimilarityCluster): string {
  if (cluster.cross_species) return ''
  const set = new Set(cluster.members.map((m) => m.species.trim()).filter(Boolean))
  return set.size === 1 ? [...set][0]! : ''
}

function buildClusterArtifact(cluster: PhenotypeSimilarityCluster): ArtifactInput | null {
  const sequencedIds = cluster.members
    .map((m) => m.id)
    .filter((id) => !id.startsWith('ext:') && getMemberReadiness(id) !== 'unsequenced')
  if (sequencedIds.length === 0) return null
  return {
    kind: 'sample_ids',
    label: `表型相似组 (${sequencedIds.length} 株 · ${cluster.avg_similarity_pct}%)`,
    sourceModule: 'biobank_matching',
    sampleIds: sequencedIds,
    metadata: {
      role: entityType.value,
      clusterId: cluster.cluster_id,
    },
  }
}

function getClusterInnerPairs(cluster: PhenotypeSimilarityCluster): PhenotypeSimilarityPair[] {
  const memberIds = new Set(cluster.members.map((m) => m.id))
  return (report.value?.pairs ?? []).filter(
    (p) => memberIds.has(p.entity_a_id) && memberIds.has(p.entity_b_id)
  )
}

function toggleStringKey(list: string[], key: string): string[] {
  return list.includes(key) ? list.filter((item) => item !== key) : [...list, key]
}

function toggleClusterTargets(clusterId: string): void {
  expandedTargetClusters.value = toggleStringKey(expandedTargetClusters.value, clusterId)
}

function toggleClusterPairs(clusterId: string): void {
  expandedPairClusters.value = toggleStringKey(expandedPairClusters.value, clusterId)
}

function togglePairTargets(key: string): void {
  expandedPairKeys.value = toggleStringKey(expandedPairKeys.value, key)
}

function isTargetsExpanded(clusterId: string): boolean {
  return expandedTargetClusters.value.includes(clusterId)
}

function isClusterPairsExpanded(clusterId: string): boolean {
  return expandedPairClusters.value.includes(clusterId)
}

function formatClusterTargets(cluster: PhenotypeSimilarityCluster): string {
  const list = cluster.core_shared_targets
  if (list.length === 0) return ''
  if (list.length <= TARGET_PREVIEW_LIMIT || isTargetsExpanded(cluster.cluster_id)) {
    return list.join('、')
  }
  return list.slice(0, TARGET_PREVIEW_LIMIT).join('、')
}

function pairRowKey(pair: PhenotypeSimilarityPair): string {
  return `${pair.entity_a_id}::${pair.entity_b_id}`
}

const filteredPairs = computed(() => {
  const list = report.value?.pairs ?? []
  const q = pairSearch.value.trim().toLowerCase()
  if (!q) return list
  return list.filter(
    (item) =>
      item.entity_a_name.toLowerCase().includes(q) ||
      item.entity_b_name.toLowerCase().includes(q) ||
      item.entity_a_species.toLowerCase().includes(q) ||
      item.entity_b_species.toLowerCase().includes(q)
  )
})

const hasAnyRbpHomology = computed(() =>
  entityType.value === 'phage' &&
  (report.value?.pairs ?? []).some((p) => p.rbp_homology_pct !== null && p.rbp_homology_pct !== undefined)
)

function formatRbpCell(pair: PhenotypeSimilarityPair): string {
  if (pair.rbp_homology_pct === null || pair.rbp_homology_pct === undefined) return '-'
  if (pair.rbp_n_term_only) return `仅N端 ${pair.rbp_homology_pct}%`
  return `${pair.rbp_homology_pct}%`
}

const pairTotalPages = computed(() =>
  Math.max(1, Math.ceil(filteredPairs.value.length / PAIR_PAGE_SIZE))
)

const pagedPairs = computed(() => {
  const safe = Math.min(Math.max(1, pairPage.value), pairTotalPages.value)
  const start = (safe - 1) * PAIR_PAGE_SIZE
  return filteredPairs.value.slice(start, start + PAIR_PAGE_SIZE)
})

watch(pairSearch, () => {
  pairPage.value = 1
})

watch(
  () => [props.panelId, props.hostSpecies, props.minLysisScore, props.minEop, props.scopeRevision],
  () => {
    void loadSimilarity()
  }
)

onMounted(() => {
  void loadSimilarity()
})
</script>

<template>
  <section class="wb-card similarity-panel" data-testid="phenotype-similarity-panel">
    <!-- 紧凑工具行 -->
    <div class="sim-toolbar">
      <div class="sim-toolbar-left">
        <div class="seg-group" role="group" aria-label="分析视角">
          <button type="button" class="seg-btn" :class="{ active: entityType === 'phage' }"
            data-testid="sim-entity-phage" @click="switchEntityType('phage')">
            噬菌体相似
          </button>
          <button type="button" class="seg-btn" :class="{ active: entityType === 'host' }" data-testid="sim-entity-host"
            @click="switchEntityType('host')">
            宿主菌相似
          </button>
        </div>

        <div class="seg-group" role="tablist" aria-label="展示模式">
          <button type="button" role="tab" class="seg-btn" :class="{ active: viewMode === 'clusters' }"
            :aria-selected="viewMode === 'clusters'" data-testid="sim-view-clusters" @click="viewMode = 'clusters'">
            按分组 ({{ report?.clusters.length ?? 0 }})
          </button>
          <button type="button" role="tab" class="seg-btn" :class="{ active: viewMode === 'pairs' }"
            :aria-selected="viewMode === 'pairs'" data-testid="sim-view-pairs" @click="viewMode = 'pairs'">
            全部配对 ({{ report?.total_pairs ?? 0 }})
          </button>
        </div>
      </div>

      <div class="sim-toolbar-right">
        <label class="sim-field">
          <span>相似度 ≥</span>
          <input
            v-model.number="minSimilarityPct"
            type="number"
            min="50"
            max="100"
            step="5"
            class="wb-input num-xs"
            data-testid="sim-threshold-input"
            @change="loadSimilarity"
          />
          <span>%</span>
        </label>

        <label class="sim-field">
          <span>共阳 ≥</span>
          <input
            v-model.number="minSharedPositives"
            type="number"
            min="1"
            max="20"
            step="1"
            class="wb-input num-xs"
            data-testid="sim-shared-input"
            @change="loadSimilarity"
          />
          <span>株</span>
        </label>

        <button type="button" class="wb-btn-outline compact-btn" data-testid="sim-recalc-btn" :disabled="loading"
          @click="loadSimilarity">
          {{ loading ? '计算中...' : '重新计算' }}
        </button>
      </div>
    </div>

    <!-- 单行摘要 + 说明 -->
    <div v-if="report && !errorText" class="sim-meta-line" data-testid="sim-summary-strip">
      <span class="meta-stat">
        比对 <strong>{{ report.evaluated_entities }}</strong>/{{ report.total_entities }} 株
        <template v-if="report.excluded_low_positive_count > 0">
          （排除低阳性 {{ report.excluded_low_positive_count }} 株）
        </template>
      </span>
      <span class="meta-divider">·</span>
      <span class="meta-note">{{ scopeHintText }}</span>
    </div>

    <div v-if="errorText" class="wb-surface-muted sim-error">{{ errorText }}</div>

    <!-- 主视图 A：紧凑按分组列表（组内配对按需展开） -->
    <template v-else-if="report && viewMode === 'clusters'">
      <div v-if="report.clusters.length === 0" class="wb-surface-muted sim-empty">
        当前阈值（≥ {{ Math.round(report.min_similarity * 100) }}%）下暂无相似分组，可调低阈值重算。
      </div>
      <div v-else class="cluster-list" data-testid="sim-cluster-list">
        <article v-for="(cluster, idx) in report.clusters" :key="cluster.cluster_id" class="cluster-row"
          data-testid="sim-cluster-row">
          <div class="cluster-row-head">
            <div class="cluster-row-title">
              <strong class="cluster-idx">#{{ idx + 1 }}</strong>
              <span class="cluster-count">{{ cluster.member_count }} 株</span>
              <span v-if="getUniformSpecies(cluster)" class="species-tag">
                {{ getUniformSpecies(cluster) }}
              </span>
              <span v-if="cluster.cross_species" class="cross-badge">跨种</span>
              <span class="metric-inline">
                均相似 <strong>{{ cluster.avg_similarity_pct }}%</strong>
                <span class="metric-sub">（重合 {{ cluster.avg_jaccard_pct }}% · 强度 {{ cluster.avg_cosine_pct }}%）</span>
              </span>
            </div>

            <div class="cluster-row-actions">
              <button v-if="getClusterInnerPairs(cluster).length > 0" type="button" class="inline-link-btn"
                :data-testid="`toggle-pairs-${cluster.cluster_id}`" @click="toggleClusterPairs(cluster.cluster_id)">
                {{
                  isClusterPairsExpanded(cluster.cluster_id)
                    ? '收起配对'
                    : `组内配对 (${getClusterInnerPairs(cluster).length})`
                }}
              </button>
              <SendToMenu v-if="buildClusterArtifact(cluster)" :artifact="buildClusterArtifact(cluster)!"
                :targets="VERIFY_TARGETS" compact label="序列验证" />
            </div>
          </div>

          <div class="cluster-members-line">
            <span v-for="member in cluster.members" :key="member.id" class="member-chip"
              :title="member.species ? `${member.name} (${member.species})` : member.name">
              <span class="readiness-dot" :class="getMemberReadiness(member.id)"></span>
              <span>{{ member.name }}</span>
              <span v-if="cluster.cross_species && member.species" class="member-sp">
                {{ member.species }}
              </span>
            </span>
          </div>

          <div v-if="cluster.core_shared_targets.length > 0" class="cluster-targets-line">
            <span class="targets-label">
              共阳{{ entityType === 'phage' ? '宿主' : '噬菌体' }} ({{ cluster.core_shared_count }})：
            </span>
            <span class="targets-text">{{ formatClusterTargets(cluster) }}</span>
            <span v-if="!isTargetsExpanded(cluster.cluster_id) && cluster.core_shared_count > TARGET_PREVIEW_LIMIT"
              class="targets-ellipsis">
              …
            </span>
            <button v-if="cluster.core_shared_targets.length > TARGET_PREVIEW_LIMIT" type="button"
              class="inline-link-btn" :data-testid="`toggle-targets-${cluster.cluster_id}`"
              @click="toggleClusterTargets(cluster.cluster_id)">
              {{ isTargetsExpanded(cluster.cluster_id) ? '收起' : '展开' }}
            </button>
          </div>

          <!-- 按需展开的组内两两配对简表 -->
          <div v-if="isClusterPairsExpanded(cluster.cluster_id)" class="inner-pairs-box">
            <table class="data-table compact-table" data-testid="cluster-inner-pairs-table">
              <thead>
                <tr>
                  <th>样本 A</th>
                  <th>样本 B</th>
                  <th>综合相似</th>
                  <th>谱重合</th>
                  <th>强度一致</th>
                  <th>共阳 / 共测</th>
                  <th>差异 (仅A / 仅B)</th>
                  <th v-if="hasAnyRbpHomology">尾丝同源</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="pair in getClusterInnerPairs(cluster)" :key="pairRowKey(pair)">
                  <td><strong>{{ pair.entity_a_name }}</strong></td>
                  <td><strong>{{ pair.entity_b_name }}</strong></td>
                  <td><strong>{{ pair.similarity_pct }}%</strong></td>
                  <td>{{ pair.jaccard_pct }}%</td>
                  <td>{{ pair.cosine_pct }}%</td>
                  <td>{{ pair.shared_positives }} / {{ pair.shared_tested }}</td>
                  <td>{{ pair.only_a_positives }} / {{ pair.only_b_positives }}</td>
                  <td v-if="hasAnyRbpHomology">{{ formatRbpCell(pair) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </article>
      </div>
    </template>

    <!-- 次视图 B：全部高相似配对检索表（无复读列，靶标按需展开） -->
    <template v-else-if="report && viewMode === 'pairs'">
      <div class="pairs-filter-bar">
        <input v-model="pairSearch" type="text" class="wb-input pair-search" data-testid="sim-pair-search"
          placeholder="按编号或物种筛选配对..." />
        <span class="pairs-count-note">共 {{ filteredPairs.length }} 对</span>
      </div>

      <div v-if="filteredPairs.length === 0" class="wb-surface-muted sim-empty">
        当前筛选下无匹配的高相似配对。
      </div>
      <template v-else>
        <div class="table-wrap">
          <table class="data-table" data-testid="sim-pairs-table">
            <thead>
              <tr>
                <th>样本 A</th>
                <th>样本 B</th>
                <th>综合相似</th>
                <th>谱重合</th>
                <th>强度一致</th>
                <th>共阳 / 共测</th>
                <th>差异 (仅A / 仅B)</th>
                <th v-if="hasAnyRbpHomology">尾丝同源</th>
                <th>共同靶标</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="pair in pagedPairs" :key="pairRowKey(pair)">
                <td>
                  <strong>{{ pair.entity_a_name }}</strong>
                  <span v-if="pair.entity_a_species" class="inline-sp">{{ pair.entity_a_species }}</span>
                </td>
                <td>
                  <strong>{{ pair.entity_b_name }}</strong>
                  <span v-if="pair.entity_b_species" class="inline-sp">{{ pair.entity_b_species }}</span>
                  <span v-if="pair.cross_species" class="cross-badge">跨种</span>
                </td>
                <td><strong>{{ pair.similarity_pct }}%</strong></td>
                <td>{{ pair.jaccard_pct }}%</td>
                <td>{{ pair.cosine_pct }}%</td>
                <td>{{ pair.shared_positives }} / {{ pair.shared_tested }}</td>
                <td>{{ pair.only_a_positives }} / {{ pair.only_b_positives }}</td>
                <td v-if="hasAnyRbpHomology">{{ formatRbpCell(pair) }}</td>
                <td class="targets-cell" :title="pair.shared_targets_preview.join('、')">
                  <template v-if="expandedPairKeys.includes(pairRowKey(pair))">
                    <span>{{ pair.shared_targets_preview.join('、') }}</span>
                    <button type="button" class="inline-link-btn" @click="togglePairTargets(pairRowKey(pair))">
                      收起
                    </button>
                  </template>
                  <template v-else>
                    <span>{{ pair.shared_targets_preview.slice(0, 3).join('、') || '-' }}</span>
                    <button v-if="pair.shared_targets_preview.length > 3" type="button" class="inline-link-btn"
                      @click="togglePairTargets(pairRowKey(pair))">
                      +{{ pair.shared_positives - 3 }}
                    </button>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="pairTotalPages > 1" class="sim-pagination">
          <span>第 {{ pairPage }} / {{ pairTotalPages }} 页</span>
          <div class="sim-page-btns">
            <button type="button" class="wb-btn-outline compact-btn" :disabled="pairPage <= 1" @click="pairPage -= 1">
              上一页
            </button>
            <button type="button" class="wb-btn-outline compact-btn" :disabled="pairPage >= pairTotalPages"
              @click="pairPage += 1">
              下一页
            </button>
          </div>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.similarity-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sim-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}

.sim-toolbar-left,
.sim-toolbar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.seg-group {
  display: inline-flex;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  overflow: hidden;
  background: #ffffff;
}

.seg-btn {
  padding: 4px 10px;
  border: none;
  border-right: 1px solid #e2e8f0;
  background: transparent;
  color: #475569;
  font-size: 0.77rem;
  font-weight: 600;
  cursor: pointer;
}

.seg-btn:last-child {
  border-right: none;
}

.seg-btn.active {
  background: #2563eb;
  color: #ffffff;
}

.sim-field {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.77rem;
  color: #475569;
}

.num-xs {
  width: 56px;
  padding: 3px 6px;
  font-size: 0.77rem;
}

.compact-btn {
  padding: 4px 10px;
  font-size: 0.76rem;
}

.sim-meta-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 0.76rem;
  color: #475569;
  padding-bottom: 6px;
  border-bottom: 1px solid #f1f5f9;
}

.meta-divider {
  color: #cbd5e1;
}

.meta-note {
  color: #64748b;
}

.sim-empty,
.sim-error {
  font-size: 0.8rem;
  color: #64748b;
}

.sim-error {
  color: #b91c1c;
}

.cluster-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cluster-row {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  padding: 9px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.cluster-row:hover {
  border-color: #cbd5e1;
}

.cluster-row-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.cluster-row-title {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  font-size: 0.8rem;
  color: #0f172a;
}

.cluster-idx {
  color: #1d4ed8;
}

.cluster-count {
  padding: 1px 7px;
  border-radius: 999px;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 0.71rem;
  font-weight: 700;
}

.species-tag {
  padding: 1px 7px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #334155;
  font-size: 0.72rem;
  font-style: italic;
}

.cross-badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: #fef3c7;
  color: #b45309;
  font-size: 0.69rem;
  font-weight: 700;
}

.metric-inline {
  font-size: 0.77rem;
  color: #0f766e;
}

.metric-sub {
  color: #64748b;
  font-weight: 400;
}

.cluster-row-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.inline-link-btn {
  border: none;
  background: transparent;
  padding: 0;
  color: #2563eb;
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
}

.inline-link-btn:hover {
  text-decoration: underline;
}

.cluster-members-line {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.member-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 0.74rem;
  color: #0f172a;
  font-weight: 600;
}

.member-sp {
  font-weight: 400;
  color: #64748b;
  font-style: italic;
}

.readiness-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  display: inline-block;
}

.readiness-dot.full {
  background: #16a34a;
}

.readiness-dot.sequence_only {
  background: #2563eb;
}

.readiness-dot.unsequenced {
  background: #94a3b8;
}

.cluster-targets-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  font-size: 0.73rem;
  color: #475569;
}

.targets-label {
  color: #64748b;
}

.targets-ellipsis {
  color: #94a3b8;
}

.inner-pairs-box {
  margin-top: 4px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  overflow-x: auto;
  background: #f8fafc;
}

.pairs-filter-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.pair-search {
  width: 220px;
  padding: 4px 8px;
  font-size: 0.77rem;
}

.pairs-count-note {
  font-size: 0.76rem;
  color: #64748b;
}

.table-wrap {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  overflow-x: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.78rem;
}

.data-table th,
.data-table td {
  padding: 6px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  vertical-align: middle;
}

.data-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.compact-table th,
.compact-table td {
  padding: 5px 8px;
  font-size: 0.74rem;
}

.inline-sp {
  margin-left: 6px;
  font-size: 0.71rem;
  color: #64748b;
  font-style: italic;
}

.targets-cell {
  max-width: 280px;
  color: #475569;
  line-height: 1.4;
}

.targets-cell .inline-link-btn {
  margin-left: 6px;
}

.sim-pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 0.78rem;
  color: #475569;
}

.sim-page-btns {
  display: flex;
  gap: 6px;
}
</style>
