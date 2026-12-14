<script setup lang="ts">
/**
 * PhenotypeSimilarityPanel - 湿实验表型相似度与受体/尾丝一致性推测子视图
 * 默认相似度阈值 90%（可调），支持噬菌体/宿主菌双视角分组与高相似配对检索。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  PhenotypeSimilarityCluster,
  PhenotypeSimilarityEntityType,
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
  readinessById?: Record<string, NormalizedGenomicSample>
}

const props = withDefaults(defineProps<Props>(), {
  panelId: null,
  hostSpecies: '',
  minLysisScore: 2,
  minEop: 0.01,
  readinessById: () => ({}),
})

const entityType = ref<PhenotypeSimilarityEntityType>('phage')
const minSimilarityPct = ref<number>(90)
const minSharedPositives = ref<number>(2)
const pairSearch = ref<string>('')
const pairPage = ref<number>(1)
const PAIR_PAGE_SIZE = 30

const loading = ref<boolean>(false)
const errorText = ref<string>('')
const report = ref<PhenotypeSimilarityResponse | null>(null)
let fetchSeq = 0

const VERIFY_TARGETS: WorkflowTargetModule[] = ['pan_genomics', 'phylo']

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
  () => [props.panelId, props.hostSpecies, props.minLysisScore, props.minEop],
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
    <div class="sim-header-row">
      <div>
        <h4 class="sim-heading">湿实验表型相似度与受体一致性推测</h4>
        <p class="sim-sub">
          基于共同测试靶标的谱重合率（Jaccard）与裂解强度一致率（余弦）分组；表型一致供尾丝/受体验证参考。
        </p>
      </div>

      <div class="sim-controls">
        <div class="entity-switcher" role="group" aria-label="分析视角">
          <button
            type="button"
            class="switch-btn"
            :class="{ active: entityType === 'phage' }"
            data-testid="sim-entity-phage"
            @click="switchEntityType('phage')"
          >
            噬菌体相似
          </button>
          <button
            type="button"
            class="switch-btn"
            :class="{ active: entityType === 'host' }"
            data-testid="sim-entity-host"
            @click="switchEntityType('host')"
          >
            宿主菌相似
          </button>
        </div>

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
          />
          <span>株</span>
        </label>

        <button
          type="button"
          class="wb-btn-outline"
          data-testid="sim-recalc-btn"
          :disabled="loading"
          @click="loadSimilarity"
        >
          {{ loading ? '计算中...' : '重新计算' }}
        </button>
      </div>
    </div>

    <div v-if="errorText" class="wb-surface-muted sim-error">{{ errorText }}</div>

    <template v-else-if="report">
      <div class="sim-summary-strip" data-testid="sim-summary-strip">
        <span>已参与比对：<strong>{{ report.evaluated_entities }}</strong> / {{ report.total_entities }} 株</span>
        <span>相似分组：<strong>{{ report.clusters.length }}</strong> 组</span>
        <span>高相似配对：<strong>{{ report.total_pairs }}</strong> 对</span>
        <span v-if="report.excluded_low_positive_count > 0" class="muted-note">
          已排除全阴性或阳性不足 {{ report.min_shared_positives }} 株样本 {{ report.excluded_low_positive_count }} 株
        </span>
      </div>

      <!-- 1. 相似分组多列卡片 -->
      <div class="sim-block">
        <h5 class="sim-sub-title">
          {{ entityType === 'phage' ? '噬菌体相似分组（尾丝/受体推测）' : '宿主菌相似分组（表面受体推测）' }}
        </h5>
        <div v-if="report.clusters.length === 0" class="wb-surface-muted sim-empty">
          当前阈值（≥ {{ Math.round(report.min_similarity * 100) }}%）下暂无成组样本，可适当下调阈值查看。
        </div>
        <div v-else class="cluster-grid" data-testid="sim-cluster-grid">
          <article
            v-for="(cluster, idx) in report.clusters"
            :key="cluster.cluster_id"
            class="cluster-card"
            data-testid="sim-cluster-card"
          >
            <div class="cluster-head">
              <div class="cluster-title">
                <strong>分组 #{{ idx + 1 }}</strong>
                <span class="cluster-badge">{{ cluster.member_count }} 株</span>
                <span class="cluster-score">均相似 {{ cluster.avg_similarity_pct }}%</span>
                <span v-if="cluster.cross_species" class="cross-badge">跨种</span>
              </div>
              <SendToMenu
                v-if="buildClusterArtifact(cluster)"
                :artifact="buildClusterArtifact(cluster)!"
                :targets="VERIFY_TARGETS"
                compact
                label="序列验证"
              />
            </div>

            <div class="cluster-hint">
              {{ cluster.hint }}（谱重合 {{ cluster.avg_jaccard_pct }}% · 强度一致 {{ cluster.avg_cosine_pct }}%）
            </div>

            <div class="member-chips">
              <span
                v-for="member in cluster.members"
                :key="member.id"
                class="member-chip"
                :title="member.species ? `${member.name} (${member.species})` : member.name"
              >
                <span class="readiness-dot" :class="getMemberReadiness(member.id)"></span>
                <span>{{ member.name }}</span>
                <span v-if="member.species" class="member-sp">{{ member.species }}</span>
              </span>
            </div>

            <div v-if="cluster.core_shared_targets.length > 0" class="shared-targets">
              共同阳性{{ entityType === 'phage' ? '宿主' : '噬菌体' }}：
              {{ cluster.core_shared_targets.join('、') }}
              <template v-if="cluster.core_shared_count > cluster.core_shared_targets.length">
                等 {{ cluster.core_shared_count }} 株
              </template>
            </div>
          </article>
        </div>
      </div>

      <!-- 2. 高相似配对简表 -->
      <div class="sim-block">
        <div class="sim-table-head">
          <h5 class="sim-sub-title">高相似配对明细（{{ filteredPairs.length }} 对）</h5>
          <input
            v-model="pairSearch"
            type="text"
            class="wb-input pair-search"
            data-testid="sim-pair-search"
            placeholder="搜索编号或物种..."
          />
        </div>

        <div v-if="filteredPairs.length === 0" class="wb-surface-muted sim-empty">
          当前阈值下无满足条件的配对记录。
        </div>
        <template v-else>
          <div class="table-wrap">
            <table class="data-table" data-testid="sim-pairs-table">
              <thead>
                <tr>
                  <th>样本 A</th>
                  <th>样本 B</th>
                  <th>综合相似</th>
                  <th>谱重合 (Jaccard)</th>
                  <th>强度一致 (余弦)</th>
                  <th>共阳 / 共测</th>
                  <th>共同阳性靶标</th>
                  <th>推测提示</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="pair in pagedPairs" :key="`${pair.entity_a_id}::${pair.entity_b_id}`">
                  <td>
                    <strong>{{ pair.entity_a_name }}</strong>
                    <div v-if="pair.entity_a_species" class="sub-sp">{{ pair.entity_a_species }}</div>
                  </td>
                  <td>
                    <strong>{{ pair.entity_b_name }}</strong>
                    <div v-if="pair.entity_b_species" class="sub-sp">{{ pair.entity_b_species }}</div>
                  </td>
                  <td><strong>{{ pair.similarity_pct }}%</strong></td>
                  <td>{{ pair.jaccard_pct }}%</td>
                  <td>{{ pair.cosine_pct }}%</td>
                  <td>{{ pair.shared_positives }} / {{ pair.shared_tested }}</td>
                  <td class="targets-cell">{{ pair.shared_targets_preview.join('、') || '-' }}</td>
                  <td>
                    <span v-if="pair.cross_species" class="cross-badge">跨种</span>
                    <span>{{ pair.hint }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-if="pairTotalPages > 1" class="sim-pagination">
            <span>第 {{ pairPage }} / {{ pairTotalPages }} 页</span>
            <div class="sim-page-btns">
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="pairPage <= 1"
                @click="pairPage -= 1"
              >
                上一页
              </button>
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="pairPage >= pairTotalPages"
                @click="pairPage += 1"
              >
                下一页
              </button>
            </div>
          </div>
        </template>
      </div>
    </template>
  </section>
</template>

<style scoped>
.similarity-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.sim-header-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.sim-heading {
  margin: 0;
  font-size: 0.96rem;
  color: #0f172a;
}

.sim-sub {
  margin: 3px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.sim-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.entity-switcher {
  display: inline-flex;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  overflow: hidden;
  background: #ffffff;
}

.switch-btn {
  padding: 5px 10px;
  border: none;
  background: transparent;
  color: #475569;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
}

.switch-btn.active {
  background: #2563eb;
  color: #ffffff;
}

.sim-field {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.78rem;
  color: #475569;
}

.num-xs {
  width: 60px;
  padding: 4px 6px;
}

.sim-summary-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px 18px;
  padding: 8px 12px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 0.79rem;
  color: #334155;
}

.muted-note {
  color: #64748b;
  font-size: 0.75rem;
}

.sim-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sim-sub-title {
  margin: 0;
  font-size: 0.84rem;
  color: #334155;
}

.sim-empty,
.sim-error {
  font-size: 0.8rem;
  color: #64748b;
}

.sim-error {
  color: #b91c1c;
}

.cluster-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 10px;
}

.cluster-card {
  border: 1px solid #dbeafe;
  border-radius: 8px;
  background: #f8fbff;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.cluster-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.cluster-title {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 0.82rem;
  color: #0f172a;
}

.cluster-badge {
  padding: 1px 7px;
  border-radius: 999px;
  background: #dbeafe;
  color: #1d4ed8;
  font-size: 0.71rem;
  font-weight: 700;
}

.cluster-score {
  font-size: 0.74rem;
  font-weight: 600;
  color: #0f766e;
}

.cross-badge {
  display: inline-block;
  margin-right: 4px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #fef3c7;
  color: #b45309;
  font-size: 0.68rem;
  font-weight: 700;
}

.cluster-hint {
  font-size: 0.75rem;
  color: #475569;
}

.member-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.member-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  font-size: 0.73rem;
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

.shared-targets {
  font-size: 0.73rem;
  color: #475569;
  line-height: 1.45;
}

.sim-table-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.pair-search {
  width: 200px;
  padding: 4px 8px;
  font-size: 0.76rem;
}

.table-wrap {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  overflow-x: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.79rem;
}

.data-table th,
.data-table td {
  padding: 7px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  vertical-align: middle;
}

.data-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.sub-sp {
  font-size: 0.71rem;
  color: #64748b;
  font-style: italic;
}

.targets-cell {
  max-width: 260px;
  color: #475569;
  line-height: 1.4;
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
