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
import SpeciesGenusFilter from '../../../../components/strain/SpeciesGenusFilter.vue'
import { buildSpeciesGroups, encodeSpeciesFilter } from '../../../../utils/hostSpeciesGroups'

const emit = defineEmits<{
  (e: 'open-matching'): void
}>()

const loading = ref(false)
const loadError = ref('')
const selectedSpecies = ref<string[]>([])
const coverage = ref<CoverageReportResponse | null>(null)
const genomicBridge = ref<PanelGenomicBridgeResponse | null>(null)

const availableSpecies = computed(() => {
  const fromApi = coverage.value?.available_species
  if (Array.isArray(fromApi) && fromApi.length > 0) return fromApi
  const fromBreakdown = (coverage.value?.species_breakdown ?? [])
    .map((item) => item.species)
    .filter((sp) => sp && sp !== '未标注种属')
  return fromBreakdown
})

const speciesBreakdown = computed(() => coverage.value?.species_breakdown ?? [])
const speciesGroups = computed(() =>
  buildSpeciesGroups(
    availableSpecies.value,
    coverage.value?.species_genera,
    undefined,
    speciesBreakdown.value
  )
)
const speciesTotal = computed(() => speciesGroups.value.reduce((sum, group) => sum + group.count, 0))

const hasMatchingData = computed(() => {
  const assayCount = coverage.value?.total_assays ?? genomicBridge.value?.summary?.total_assays ?? 0
  return assayCount > 0 || speciesBreakdown.value.length > 0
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
    const speciesFilter = encodeSpeciesFilter(selectedSpecies.value)
    const coverageCall =
      typeof bridge.getMatchingCoverage === 'function'
        ? (speciesFilter
            ? bridge.getMatchingCoverage({ host_species: speciesFilter })
            : bridge.getMatchingCoverage())
        : Promise.resolve(null)
    const genomicCall =
      typeof bridge.getMatchingGenomicBridge === 'function'
        ? (speciesFilter
            ? bridge.getMatchingGenomicBridge(null, speciesFilter)
            : bridge.getMatchingGenomicBridge())
        : Promise.resolve(null)

    const [covRes, bridgeRes] = await Promise.allSettled([coverageCall, genomicCall])

    if (covRes.status === 'fulfilled' && covRes.value) {
      coverage.value = covRes.value
    }
    if (bridgeRes.status === 'fulfilled' && bridgeRes.value) {
      genomicBridge.value = bridgeRes.value
    }

    if (covRes.status === 'rejected' && bridgeRes.status === 'rejected') {
      loadError.value = '配型与测序概览加载失败，请确认本地服务已就绪。'
    }
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

function onSpeciesMultiChange(values: string[]): void {
  selectedSpecies.value = values
  void loadMatchingOverview()
}

function selectSpeciesOverview(species: string): void {
  const next = new Set(selectedSpecies.value)
  if (next.has(species)) next.delete(species)
  else next.add(species)
  selectedSpecies.value = [...next]
  void loadMatchingOverview()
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
          <h3 class="overview-title">配型与测序概览</h3>
          <p class="overview-subtitle">
            汇总本地样本库的配型覆盖率与测序比例，可按宿主种属分类查看。
          </p>
        </div>
        <div class="overview-actions">
          <label class="species-select-label">
            <span>宿主种属</span>
            <SpeciesGenusFilter
              :groups="speciesGroups"
              :model-value="selectedSpecies"
              :total="speciesTotal"
              testid="analytics-species-select"
              @update:model-value="onSpeciesMultiChange"
            />
          </label>
          <button
            v-if="selectedSpecies.length > 0"
            type="button"
            class="wb-btn-outline"
            data-testid="analytics-species-reset-btn"
            :disabled="loading"
            @click="onSpeciesMultiChange([])"
          >
            返回全部种属
          </button>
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
      </div>

      <div v-if="loading && !coverage && !genomicBridge" class="overview-state">
        正在加载配型与测序统计...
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
          <strong>暂无配型记录</strong>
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

      <div v-else class="overview-content">
        <div class="wb-kpi-grid">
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
            <div class="kpi-sub">
              {{ selectedSpecies.length ? `${selectedSpecies.join('、')} 覆盖率` : '宿主谱总覆盖率' }} {{ coveragePct }}%
            </div>
          </div>
        </div>

        <div
          v-if="speciesBreakdown.length > 0"
          class="species-breakdown-box"
          data-testid="analytics-species-breakdown"
        >
          <div class="species-breakdown-head">
            <span class="species-breakdown-title">按宿主种属分类统计</span>
            <span class="species-breakdown-hint">点击任意种属行可切换上方概览指标与测序进度</span>
          </div>
          <div class="species-table-wrap">
            <table class="species-table">
              <thead>
                <tr>
                  <th>属码</th>
                  <th>宿主种属</th>
                  <th>在谱噬菌体</th>
                  <th>在谱宿主</th>
                  <th>阳性配型率</th>
                  <th>覆盖宿主数</th>
                  <th>宿主谱覆盖率</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="item in speciesBreakdown"
                  :key="item.species"
                  class="species-row"
                  :class="{ active: selectedSpecies.includes(item.species) }"
                  :data-testid="`analytics-species-row-${item.species}`"
                  @click="selectSpeciesOverview(item.species)"
                >
                  <td>
                    <span class="genus-code-pill">{{ item.genus_code || '其他' }}</span>
                  </td>
                  <td>
                    <span class="species-name">{{ item.species }}</span>
                  </td>
                  <td>{{ item.total_phages }} 株</td>
                  <td>{{ item.total_hosts }} 株</td>
                  <td>
                    <strong>{{ item.positive_rate_pct }}%</strong>
                    <span class="species-sub-num">（{{ item.positive_assays }}/{{ item.total_assays }}）</span>
                  </td>
                  <td>{{ item.covered_hosts_count }} 株</td>
                  <td>
                    <span class="coverage-pill">{{ item.coverage_pct }}%</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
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
  flex-wrap: wrap;
  gap: 12px;
}

.overview-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.species-select-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  font-weight: 600;
  color: #475569;
}

.species-select {
  min-width: 150px;
}

.overview-content {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.species-breakdown-box {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #f8fafc;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.species-breakdown-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.species-breakdown-title {
  font-size: 0.84rem;
  font-weight: 700;
  color: #1e293b;
}

.species-breakdown-hint {
  font-size: 0.74rem;
  color: #64748b;
}

.species-table-wrap {
  overflow-x: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
}

.species-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.species-table th,
.species-table td {
  padding: 8px 12px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  white-space: nowrap;
}

.species-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.species-row {
  cursor: pointer;
  transition: background-color 0.14s ease;
}

.species-row:hover {
  background: #f8fafc;
}

.species-row.active {
  background: #eff6ff;
}

.species-name {
  font-weight: 700;
  color: #0f172a;
}

.species-row.active .species-name {
  color: #1d4ed8;
}

.genus-code-pill {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 6px;
  background: #eff6ff;
  color: #1d4ed8;
  font-family: monospace;
  font-size: 0.74rem;
  font-weight: 700;
}

.species-sub-num {
  margin-left: 4px;
  font-size: 0.74rem;
  color: #64748b;
}

.coverage-pill {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  background: #dcfce7;
  color: #166534;
  font-weight: 700;
  font-size: 0.75rem;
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
