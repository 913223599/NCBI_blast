<script setup lang="ts">
/**
 * CoverageAndBridgePanel - 宿主覆盖度、鸡尾酒试算与干湿基因组联动面板
 * 展示真实宿主统计、难治菌株预警、贪心集合覆盖推荐步骤、测序就绪矩阵与多模块流转入口。
 */
import { computed, ref } from 'vue'
import type {
  CoverageReportResponse,
  PanelGenomicBridgeResponse,
} from '../../../../../bridge/domains/biobankMatching'
import SendToMenu from '../../../../../components/common/SendToMenu.vue'
import SpeciesGenusFilter from '../../../../../components/strain/SpeciesGenusFilter.vue'
import {
  buildSpeciesGroups,
  decodeSpeciesFilter,
  encodeSpeciesFilter,
} from '../../../../../utils/hostSpeciesGroups'
import type { ArtifactInput, WorkflowTargetModule } from '../../../../../stores/workflowBus'
import type { NormalizedGenomicSample } from '../composables/useMatchingWorkspace'

interface Props {
  coverageReport: CoverageReportResponse | null
  genomicBridge: PanelGenomicBridgeResponse | null
  phages: NormalizedGenomicSample[]
  hosts: NormalizedGenomicSample[]
  selectedPhageIds: string[]
  selectedHostIds: string[]
  selectedPhageArtifact: ArtifactInput | null
  selectedHostArtifact: ArtifactInput | null
  availableSpecies?: string[]
  hasAssayData: boolean
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  loading: false,
  availableSpecies: () => [],
})

const emit = defineEmits<{
  (e: 'refresh-coverage', params: { minLysisScore: number; minEop: number; hostSpecies: string }): void
  (e: 'download-wet-dry', fmt: 'json' | 'tsv' | 'csv'): void
  (e: 'toggle-phage', sampleId: string): void
  (e: 'toggle-host', sampleId: string): void
  (e: 'send-to-studio'): void
  (e: 'go-connectors'): void
}>()

const selectedSpecies = ref<string>('')
const selectedSpeciesList = computed(() => decodeSpeciesFilter(selectedSpecies.value))
const minLysisScore = ref<number>(2)
const minEop = ref<number>(0.01)

const speciesOptions = computed(() => {
  const fromReport = props.coverageReport?.available_species
  if (Array.isArray(fromReport) && fromReport.length > 0) return fromReport
  return props.availableSpecies || []
})

const speciesBreakdown = computed(() => props.coverageReport?.species_breakdown ?? [])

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

function recalculateCoverage(): void {
  emit('refresh-coverage', {
    minLysisScore: Number.isFinite(minLysisScore.value) ? minLysisScore.value : 2,
    minEop: Number.isFinite(minEop.value) ? minEop.value : 0.01,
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
    <!-- 空态提示 -->
    <div v-if="!hasAssayData" class="wb-card empty-bridge-card">
      <h4 class="section-heading">暂无可用于统计的配型测定数据</h4>
      <p class="empty-desc">
        请在二维矩阵录入点滴/EOP/OD600 数据，或前往在线文档与数据插件导入测定表后，再进行覆盖度与测序数据关联分析。
      </p>
      <div>
        <button type="button" class="wb-btn-outline" @click="emit('go-connectors')">
          前往在线文档与数据插件
        </button>
      </div>
    </div>

    <template v-else>
      <!-- 1. 宿主覆盖度与鸡尾酒推荐 -->
      <section class="wb-card">
        <div class="section-header-row">
          <div>
            <h4 class="section-heading">宿主覆盖度与鸡尾酒推荐方案</h4>
            <p class="section-sub">按阳性阈值计算宿主覆盖率，推荐最少噬菌体组合。</p>
          </div>
          <div class="threshold-bar">
            <label class="threshold-field">
              <span>宿主种属</span>
              <SpeciesGenusFilter
                :groups="speciesGroups"
                :model-value="selectedSpeciesList"
                :total="speciesGroups.reduce((sum, group) => sum + group.count, 0)"
                testid="coverage-species-select"
                @update:model-value="onSpeciesMultiChange"
              />
            </label>
            <label class="threshold-field">
              <span>最低裂解分</span>
              <input v-model.number="minLysisScore" type="number" min="0" max="5" step="1" class="wb-input num-sm" />
            </label>
            <label class="threshold-field">
              <span>最低 EOP</span>
              <input v-model.number="minEop" type="number" min="0" step="0.01" class="wb-input num-sm" />
            </label>
            <button type="button" class="wb-btn-outline" :disabled="loading" @click="recalculateCoverage">
              重新试算
            </button>
          </div>
        </div>

        <div class="wb-kpi-grid">
          <div class="wb-kpi-card">
            <div class="kpi-label">宿主总数</div>
            <div class="kpi-value">{{ coverageReport?.total_hosts ?? 0 }}</div>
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
          </div>
        </div>

        <!-- 宿主种属分类速览 -->
        <div v-if="speciesBreakdown.length > 1" class="sub-block" data-testid="coverage-species-chips">
          <h5 class="sub-title">按宿主种属切换试算</h5>
          <div class="refractory-badges">
            <button
              type="button"
              class="species-pill-btn"
              :class="{ active: !selectedSpecies }"
              @click="selectCoverageSpecies('')"
            >
              全部种属
            </button>
            <button
              v-for="item in speciesBreakdown"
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

        <!-- 难治菌株警告徽章列表 -->
        <div class="sub-block">
          <h5 class="sub-title">难治菌株警告清单</h5>
          <div v-if="!coverageReport?.refractory_hosts || coverageReport.refractory_hosts.length === 0"
            class="wb-surface-muted empty-inline">
            当前阈值下暂无难治菌株（所有宿主均至少被 1 株噬菌体覆盖）。
          </div>
          <div v-else class="refractory-badges">
            <span v-for="host in coverageReport.refractory_hosts" :key="host.host_key || host.host_name"
              class="wb-chip warn">
              {{ host.host_name }}
              <span v-if="host.host_species">({{ host.host_species }})</span>
              - 已测 {{ host.tested_phages_count }} 株无有效裂解
            </span>
          </div>
        </div>

        <!-- 贪心集合覆盖步骤表 -->
        <div class="sub-block">
          <h5 class="sub-title">推荐噬菌体组合</h5>
          <div v-if="recommendedSteps.length === 0" class="wb-surface-muted empty-inline">
            暂无可覆盖目标宿主的候选噬菌体组合。
          </div>
          <div v-else class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>步骤</th>
                  <th>推荐噬菌体</th>
                  <th>本步新增覆盖宿主</th>
                  <th>累计覆盖宿主数</th>
                  <th>累计覆盖率</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="step in recommendedSteps" :key="step.step">
                  <td>#{{ step.step }}</td>
                  <td><strong>{{ step.phage_name }}</strong></td>
                  <td>{{ step.newly_covered_hosts.join(', ') }}</td>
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
              已测序宿主 {{ genomicBridge?.summary?.sequenced_hosts ?? 0 }}/{{ genomicBridge?.summary?.total_hosts ?? 0 }} |
              双端已测序配对 {{ genomicBridge?.summary?.both_sequenced_pairs ?? 0 }} 对
            </p>
          </div>
          <div class="export-actions">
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
            <div class="table-wrap">
              <table class="data-table">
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
                  <tr v-for="phage in phages" :key="phage.sampleId">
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
          </div>

          <!-- 宿主测序清单 -->
          <div class="bridge-col">
            <div class="bridge-col-header">
              <h5 class="sub-title">宿主菌测序清单 ({{ hosts.length }})</h5>
              <div data-testid="bridge-host-send-menu">
                <SendToMenu :artifact="selectedHostArtifact || fallbackArtifact" :targets="SAMPLE_WORKFLOW_TARGETS"
                  :disabled="!selectedHostArtifact" compact label="发送选中宿主" />
              </div>
            </div>
            <div class="table-wrap">
              <table class="data-table">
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
                  <tr v-for="host in hosts" :key="host.sampleId">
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
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.coverage-bridge-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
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
</style>
