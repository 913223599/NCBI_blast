<script setup lang="ts">
/**
 * AnalyticsModule - 在库统计与资产看板工作区
 * 复用 StatisticsPanel 展示库位容量与物种分布，并在顶部真实拉取配型覆盖度与干湿基因组联动概览。
 */
import { computed, onActivated, onMounted, ref } from 'vue'
import { getBridge } from '../../../../bridge'
import type {
  CoverageReportResponse,
  PanelGenomicBridgeResponse,
} from '../../../../bridge/domains/biobankMatching'
import StatisticsPanel from '../../../../components/strain/StatisticsPanel.vue'

const emit = defineEmits<{
  (e: 'open-matching'): void
}>()

const loading = ref(false)
const loadError = ref('')
const coverage = ref<CoverageReportResponse | null>(null)
const genomicBridge = ref<PanelGenomicBridgeResponse | null>(null)

const hasMatchingData = computed(() => {
  const assayCount = coverage.value?.total_assays ?? genomicBridge.value?.summary?.total_assays ?? 0
  return assayCount > 0
})

const sequencedPhages = computed(() => genomicBridge.value?.summary?.sequenced_phages ?? 0)
const totalPhages = computed(
  () => genomicBridge.value?.summary?.total_phages ?? coverage.value?.total_phages ?? 0
)
const sequencedHosts = computed(() => genomicBridge.value?.summary?.sequenced_hosts ?? 0)
const totalHosts = computed(
  () => genomicBridge.value?.summary?.total_hosts ?? coverage.value?.total_hosts ?? 0
)

const positiveAssays = computed(() => coverage.value?.positive_assays ?? 0)
const totalAssays = computed(() => coverage.value?.total_assays ?? 0)
const positiveRatePct = computed(() => {
  if (totalAssays.value <= 0) return 0
  return Math.round((positiveAssays.value / totalAssays.value) * 1000) / 10
})

const coveredHosts = computed(
  () => coverage.value?.covered_hosts_count ?? coverage.value?.total_covered ?? 0
)
const coveragePct = computed(() => coverage.value?.coverage_pct ?? 0)

async function loadMatchingOverview(): Promise<void> {
  if (loading.value) return
  loading.value = true
  loadError.value = ''

  try {
    const bridge = getBridge()
    const coverageCall =
      typeof bridge.getMatchingCoverage === 'function'
        ? bridge.getMatchingCoverage()
        : Promise.resolve(null)
    const genomicCall =
      typeof bridge.getMatchingGenomicBridge === 'function'
        ? bridge.getMatchingGenomicBridge()
        : Promise.resolve(null)

    const [covRes, bridgeRes] = await Promise.allSettled([coverageCall, genomicCall])

    if (covRes.status === 'fulfilled' && covRes.value) {
      coverage.value = covRes.value
    }
    if (bridgeRes.status === 'fulfilled' && bridgeRes.value) {
      genomicBridge.value = bridgeRes.value
    }

    if (covRes.status === 'rejected' && bridgeRes.status === 'rejected') {
      loadError.value = '配型与测序资产概览加载失败，请确认本地后端服务已就绪。'
    }
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadMatchingOverview()
})

onActivated(() => {
  void loadMatchingOverview()
})
</script>

<template>
  <div class="analytics-module">
    <section class="wb-card matching-overview-card" data-testid="analytics-matching-overview">
      <div class="overview-header">
        <div>
          <h3 class="overview-title">配型与测序资产概览</h3>
          <p class="overview-subtitle">
            实时聚合湿实验配型覆盖率与样本基因组测序就绪状态（来自本地样本库实测数据）。
          </p>
        </div>
        <button
          type="button"
          class="wb-btn-outline"
          :disabled="loading"
          data-testid="analytics-refresh-btn"
          @click="loadMatchingOverview"
        >
          {{ loading ? '刷新中...' : '刷新概览' }}
        </button>
      </div>

      <div v-if="loading && !coverage && !genomicBridge" class="overview-state">
        正在加载配型与测序资产统计...
      </div>

      <div v-else-if="loadError" class="overview-state error-state">
        <span>{{ loadError }}</span>
      </div>

      <div
        v-else-if="!hasMatchingData"
        class="wb-surface-muted empty-matching-state"
        data-testid="analytics-matching-empty"
      >
        <div class="empty-copy">
          <strong>暂无实测配型与干湿联动记录</strong>
          <p>
            录入点滴法、EOP 或 OD600 裂解曲线后，此处将自动展示已测序噬菌体/宿主数、阳性配型率与宿主覆盖度。
          </p>
        </div>
        <button
          type="button"
          class="wb-btn-primary"
          data-testid="go-matching-btn"
          @click="emit('open-matching')"
        >
          前往菌株-噬菌体配型谱
        </button>
      </div>

      <div v-else class="wb-kpi-grid">
        <div class="wb-kpi-card primary">
          <div class="kpi-label">已测序噬菌体数</div>
          <div class="kpi-value">{{ sequencedPhages }}</div>
          <div class="kpi-sub">在谱噬菌体共 {{ totalPhages }} 株</div>
        </div>

        <div class="wb-kpi-card success">
          <div class="kpi-label">已测序宿主数</div>
          <div class="kpi-value">{{ sequencedHosts }}</div>
          <div class="kpi-sub">在谱宿主共 {{ totalHosts }} 株</div>
        </div>

        <div class="wb-kpi-card">
          <div class="kpi-label">阳性配型率</div>
          <div class="kpi-value">{{ positiveRatePct }}%</div>
          <div class="kpi-sub">阳性 {{ positiveAssays }} / 共 {{ totalAssays }} 条测定</div>
        </div>

        <div class="wb-kpi-card">
          <div class="kpi-label">覆盖宿主数</div>
          <div class="kpi-value">{{ coveredHosts }}</div>
          <div class="kpi-sub">宿主谱总覆盖率 {{ coveragePct }}%</div>
        </div>
      </div>
    </section>

    <div class="legacy-stats-wrap">
      <StatisticsPanel />
    </div>
  </div>
</template>

<style scoped>
.analytics-module {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  padding: 20px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.matching-overview-card {
  flex-shrink: 0;
}

.overview-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.overview-title {
  margin: 0;
  font-size: 1rem;
  font-weight: 700;
  color: #1e293b;
}

.overview-subtitle {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.overview-state {
  padding: 16px;
  text-align: center;
  color: #64748b;
  font-size: 0.84rem;
}

.error-state {
  color: #b91c1c;
  background: #fef2f2;
  border-radius: 8px;
}

.empty-matching-state {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 14px;
}

.empty-copy strong {
  display: block;
  font-size: 0.88rem;
  color: #1e293b;
  margin-bottom: 4px;
}

.empty-copy p {
  margin: 0;
  font-size: 0.78rem;
  color: #64748b;
}

.kpi-label {
  font-size: 0.76rem;
  color: #64748b;
  font-weight: 600;
  margin-bottom: 6px;
}

.kpi-value {
  font-size: 1.5rem;
  font-weight: 800;
  color: #0f172a;
  line-height: 1.15;
}

.kpi-sub {
  margin-top: 4px;
  font-size: 0.74rem;
  color: #64748b;
}

.legacy-stats-wrap {
  min-width: 0;
}

.legacy-stats-wrap :deep(.statistics-panel) {
  height: auto;
  overflow: visible;
  padding: 0;
}
</style>
