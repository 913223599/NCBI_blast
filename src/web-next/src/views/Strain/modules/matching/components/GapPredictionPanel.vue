<script setup lang="ts">
/**
 * GapPredictionPanel - 侵染预测与补测建议（按噬菌体/按宿主聚合的高密度分组视图）
 * 直接利用已入库的配型记录（包括刚测完代表株入库的新样本），自动推算每株尚未测定但高度可能裂解的配对，
 * 避免平铺重复文字刷屏，支持按单株或勾选批量推送至实验板补测；基因组任务关联收纳于底部折叠条。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  GapPredictCandidate,
  GapPredictResponse,
  GenomicLinkCandidate,
  GenomicLinkCandidatesResponse,
} from '../../../../../bridge/domains/biobankMatching'
import { useAppStore } from '../../../../../stores/app'
import { createLogger } from '../../../../../utils/logger'
import type { ExperimentDesignSeed } from '../composables/useMatchingWorkspace'

const logger = createLogger('GapPredictionPanel')

interface Props {
  panelId?: string | null
  hostSpecies?: string
  minLysisScore?: number
  minEop?: number
  scopeRevision?: number
}

const props = withDefaults(defineProps<Props>(), {
  panelId: null,
  hostSpecies: '',
  minLysisScore: 2,
  minEop: 0.01,
  scopeRevision: 0,
})

const emit = defineEmits<{
  (e: 'send-to-design', seed: Omit<ExperimentDesignSeed, 'nonce'>): void
  (e: 'bridge-linked'): void
}>()

const appStore = useAppStore()

type GroupByMode = 'phage' | 'host'
const groupBy = ref<GroupByMode>('phage')
const minSimilarityPct = ref<number>(80)
const minSupportNeighbors = ref<number>(2)
const onlyRefractory = ref<boolean>(false)
const searchQuery = ref<string>('')

const loadingGaps = ref<boolean>(false)
const errorGaps = ref<string>('')
const gapReport = ref<GapPredictResponse | null>(null)
const selectedGroupKeys = ref<string[]>([])
const expandedEvidenceKeys = ref<string[]>([])
const expandedPillGroupKeys = ref<string[]>([])
const GROUP_PILL_COLLAPSE_LIMIT = 12

// 底部折叠基因任务关联
const showBridgeLinks = ref<boolean>(false)
const loadingLinks = ref<boolean>(false)
const applyingLinks = ref<boolean>(false)
const linkReport = ref<GenomicLinkCandidatesResponse | null>(null)
const selectedTaskKeys = ref<string[]>([])

interface GroupedPrediction {
  key: string
  primaryName: string
  primarySubtitle: string
  items: GapPredictCandidate[]
  maxProbPct: number
  hasRefractory: boolean
  summaryBasis: string
}

function taskKey(item: GenomicLinkCandidate): string {
  return `${item.sample_id}::${item.module}::${item.task_id}`
}

const filteredCandidates = computed<GapPredictCandidate[]>(() => {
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
    const refPhages = Array.from(new Set(items.flatMap((it) => it.top_supporting_phages))).slice(0, 3)

    if (groupBy.value === 'phage') {
      out.push({
        key,
        primaryName: first.phage_name,
        primarySubtitle: refPhages.length
          ? `与 ${refPhages.join('、')} 等相似株裂解谱高度一致`
          : `预测可裂解 ${items.length} 株未测宿主`,
        items,
        maxProbPct: Math.round(maxProb * 100),
        hasRefractory,
        summaryBasis: `${first.supporting_positives}/${first.supporting_tested} 株相似参考支持`,
      })
    } else {
      out.push({
        key,
        primaryName: first.host_name,
        primarySubtitle: first.host_species || '未标注物种',
        items,
        maxProbPct: Math.round(maxProb * 100),
        hasRefractory,
        summaryBasis: `推算 ${items.length} 株未测噬菌体可能有效`,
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
    const rawPct = Number(minSimilarityPct.value)
    const clampedPct = Number.isFinite(rawPct) ? Math.max(50, Math.min(100, rawPct)) : 80
    minSimilarityPct.value = clampedPct
    const rawSupport = Number(minSupportNeighbors.value)
    const clampedSupport = Number.isFinite(rawSupport) ? Math.max(1, Math.min(20, Math.round(rawSupport))) : 2
    minSupportNeighbors.value = clampedSupport
    const res = await getBridge().predictMatchingGaps({
      panel_id: props.panelId,
      host_species: props.hostSpecies?.trim() || undefined,
      min_lysis_score: props.minLysisScore,
      min_eop: props.minEop,
      min_similarity: Number((clampedPct / 100).toFixed(4)),
      min_support_neighbors: clampedSupport,
      limit: 160,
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

async function scanBridgeCandidates(): Promise<void> {
  loadingLinks.value = true
  try {
    const res = await getBridge().getGenomicLinkCandidates()
    if (res && res.success !== false) {
      linkReport.value = res
      selectedTaskKeys.value = res.candidates.map(taskKey)
    }
  } catch (err) {
    logger.error('查找待关联基因分析任务失败', err)
  } finally {
    loadingLinks.value = false
  }
}

async function applySelectedLinks(): Promise<void> {
  const list = (linkReport.value?.candidates || []).filter((c) => selectedTaskKeys.value.includes(taskKey(c)))
  if (list.length === 0) return
  applyingLinks.value = true
  try {
    const res = await getBridge().applyGenomicLinkCandidates(list)
    if (res && res.success !== false) {
      appStore.showNotification(`已关联 ${res.linked_count ?? list.length} 条基因组分析任务`, 'success')
      await scanBridgeCandidates()
      emit('bridge-linked')
    } else {
      appStore.showNotification(res?.error || '写入任务关联失败', 'error')
    }
  } catch (err) {
    logger.error('写入任务关联异常', err)
    appStore.showNotification('写入任务关联时发生异常', 'error')
  } finally {
    applyingLinks.value = false
  }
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
  if (
    group.items.length <= GROUP_PILL_COLLAPSE_LIMIT ||
    expandedPillGroupKeys.value.includes(group.key)
  ) {
    return group.items
  }
  return group.items.slice(0, GROUP_PILL_COLLAPSE_LIMIT)
}

function toggleTask(key: string): void {
  selectedTaskKeys.value = selectedTaskKeys.value.includes(key)
    ? selectedTaskKeys.value.filter((k) => k !== key)
    : [...selectedTaskKeys.value, key]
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

onMounted(() => {
  void loadGapPredictions()
  void scanBridgeCandidates()
})
</script>

<template>
  <section class="wb-card gap-panel" data-testid="gap-prediction-panel">
    <!-- 紧凑单行工具栏（同「表型相似推测」风格） -->
    <div class="gp-toolbar">
      <div class="gp-toolbar-left">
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
            按噬菌体汇总 ({{ distinctPhageCount }})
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
            按宿主汇总 ({{ distinctHostCount }})
          </button>
        </div>

        <label class="gp-check">
          <input v-model="onlyRefractory" type="checkbox" />
          <span>仅看难治菌潜在突破</span>
        </label>
      </div>

      <div class="gp-toolbar-right">
        <input v-model="searchQuery" class="wb-input search-xs" placeholder="检索编号或物种..." />
        <label class="gp-field">
          <span>相似 ≥</span>
          <input
            v-model.number="minSimilarityPct"
            type="number"
            min="50"
            max="100"
            step="5"
            class="wb-input num-xs"
            data-testid="gap-similarity-input"
            @change="loadGapPredictions"
          />
          <span>%</span>
        </label>
        <label class="gp-field">
          <span>支持 ≥</span>
          <input
            v-model.number="minSupportNeighbors"
            type="number"
            min="1"
            max="20"
            class="wb-input num-xs"
            data-testid="gap-support-input"
            @change="loadGapPredictions"
          />
          <span>株</span>
        </label>
        <button
          type="button"
          class="wb-btn-outline compact-btn"
          :disabled="loadingGaps"
          data-testid="gap-refresh-btn"
          @click="loadGapPredictions"
        >
          {{ loadingGaps ? '计算中...' : '刷新' }}
        </button>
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

    <!-- 单行直白摘要 -->
    <div v-if="gapReport" class="summary-strip">
      <span>
        根据已录入的配型数据（包括代表株初筛刚入库的新样本），在当前范围
        <strong>{{ gapReport.eligible_compatible_gaps }}</strong> 个未测空位中推算出
        <strong>{{ filteredCandidates.length }}</strong> 组高概率可能有效配对（涉及
        {{ distinctPhageCount }} 株噬菌体、{{ distinctHostCount }} 株宿主）。
      </span>
    </div>

    <div v-if="errorGaps" class="error-banner">{{ errorGaps }}</div>

    <!-- 主区域：按噬菌体/按宿主聚合卡片（告别重复流水账表格） -->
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
            <span class="wb-chip success mini-chip">最高 {{ grp.maxProbPct }}%</span>
            <span v-if="grp.hasRefractory" class="wb-chip danger mini-chip">含难治菌候选</span>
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

        <!-- 紧凑预测目标胶囊 -->
        <div class="target-chips">
          <span
            v-for="item in visibleGroupItems(grp)"
            :key="`${item.phage_sample_id}::${item.host_name}`"
            class="target-pill"
            :class="{ refractory: item.host_is_refractory }"
          >
            <strong>{{ groupBy === 'phage' ? item.host_name : item.phage_name }}</strong>
            <span v-if="groupBy === 'phage' && item.host_species" class="pill-sp">{{ item.host_species }}</span>
            <span class="pill-score">{{ Math.round(item.predicted_probability * 100) }}% · 预估 {{ item.estimated_lysis_score.toFixed(1) }} 分</span>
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

        <!-- 按需展开的简明依据 -->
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
      当前筛选条件下暂无符合要求的高概率预测配对，可调低相似度阈值或更改顶部属别范围。
    </div>

    <!-- 底部折叠条：已完成基因分析任务自动关联 -->
    <div class="fold-bar" data-testid="bridge-sniffer-section">
      <div class="fold-head">
        <span>
          <strong>基因注释与结构任务关联</strong>
          <template v-if="linkReport">
            — 已绑定 {{ linkReport.existing_links }} 条
            <span v-if="linkReport.candidates.length > 0" class="wb-chip info mini-chip">
              发现 {{ linkReport.candidates.length }} 个待关联任务
            </span>
            <span v-else class="muted-text">（暂无新的待关联编码任务）</span>
          </template>
        </span>
        <div class="fold-btns">
          <button
            type="button"
            class="inline-link-btn"
            :disabled="loadingLinks"
            data-testid="bridge-scan-btn"
            @click="scanBridgeCandidates"
          >
            {{ loadingLinks ? '检查中...' : '重新检查' }}
          </button>
          <button
            v-if="linkReport && linkReport.candidates.length > 0"
            type="button"
            class="inline-link-btn"
            data-testid="bridge-toggle-btn"
            @click="showBridgeLinks = !showBridgeLinks"
          >
            {{ showBridgeLinks ? '收起' : '查看并关联' }}
          </button>
        </div>
      </div>

      <div v-if="showBridgeLinks && linkReport && linkReport.candidates.length > 0" class="fold-body">
        <div class="link-rows">
          <label v-for="cand in linkReport.candidates" :key="taskKey(cand)" class="link-row">
            <input
              type="checkbox"
              :checked="selectedTaskKeys.includes(taskKey(cand))"
              @change="toggleTask(taskKey(cand))"
            />
            <strong>{{ cand.sample_code }}</strong>
            <span>←</span>
            <span>{{ cand.module === 'phage_structure' ? '结构分析' : '基因注释' }}：{{ cand.task_name }}</span>
          </label>
        </div>
        <div>
          <button
            type="button"
            class="wb-btn-primary compact-btn"
            :disabled="applyingLinks || selectedTaskKeys.length === 0"
            data-testid="bridge-apply-links-btn"
            @click="applySelectedLinks"
          >
            {{ applyingLinks ? '关联中...' : `确认写入关联 (${selectedTaskKeys.length})` }}
          </button>
        </div>
      </div>
    </div>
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

.gp-field,
.gp-check {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.77rem;
  color: #475569;
}

.search-xs {
  width: 140px;
  padding: 4px 8px;
  font-size: 0.77rem;
}

.num-xs {
  width: 54px;
  padding: 4px 6px;
}

.compact-btn {
  padding: 5px 10px;
  font-size: 0.78rem;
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

.fold-bar {
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  font-size: 0.76rem;
  color: #334155;
}

.fold-head,
.fold-btns {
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

.link-rows {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.link-row {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.76rem;
}
</style>
