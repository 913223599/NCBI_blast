<script setup lang="ts">
/**
 * CustomCoverageSimulator - 独立「自定义组合测算」子工作台
 * 支持手动勾选任意噬菌体组合与目标宿主子集，实时测算组合覆盖率、双重保险覆盖率、
 * 单株独家贡献/可平替性、漏网全阴与未测空白宿主，并支持将空白位点一键导入实验设计补测。
 */
import { computed, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  CoverageReportResponse,
  CustomCoverageHostDetail,
  CustomCoverageResponse,
  PhageCoverageStat,
} from '../../../../../bridge/domains/biobankMatching'
import { createLogger } from '../../../../../utils/logger'
import type { ExperimentDesignSeed } from '../composables/useMatchingWorkspace'

const logger = createLogger('CustomCoverageSimulator')

interface Props {
  panelId?: string | null
  hostSpecies?: string
  minLysisScore?: number
  minEop?: number
  scopeRevision?: number
  coverageReport: CoverageReportResponse | null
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
}>()

const selectedPhageIds = ref<string[]>([])
const hostScopeMode = ref<'all_in_scope' | 'manual'>('all_in_scope')
const selectedHostNames = ref<string[]>([])

const phageSearch = ref<string>('')
const hostSearch = ref<string>('')
const detailStatusFilter = ref<'all' | 'refractory_tested' | 'untested' | 'covered_single' | 'covered_multi'>('all')
const detailSearch = ref<string>('')

const loading = ref<boolean>(false)
const errorText = ref<string>('')
const result = ref<CustomCoverageResponse | null>(null)
let requestSeq = 0

function resolvePhageId(p: PhageCoverageStat): string {
  return (p.phage_sample_id || p.phage_id || '').trim()
}

function resolvePhageCovPct(p: PhageCoverageStat): number {
  if (typeof p.coverage_pct === 'number') return p.coverage_pct
  return Math.round((p.coverage_rate || 0) * 1000) / 10
}

const availablePhages = computed(() => props.coverageReport?.phage_stats ?? [])
const availableHosts = computed(() => props.coverageReport?.host_stats ?? [])

const recommendedPhageIds = computed<string[]>(() => {
  const rec = props.coverageReport?.recommended_set
  if (!rec) return []
  if (Array.isArray(rec)) {
    return rec.map((s) => s.phage_sample_id || s.phage_id || '').filter((id): id is string => Boolean(id))
  }
  if (Array.isArray(rec.phage_ids) && rec.phage_ids.length > 0) {
    return rec.phage_ids.filter((id): id is string => Boolean(id))
  }
  return (rec.steps || []).map((s) => s.phage_sample_id || s.phage_id || '').filter((id): id is string => Boolean(id))
})

const filteredPhageOptions = computed(() => {
  const q = phageSearch.value.trim().toLowerCase()
  if (!q) return availablePhages.value
  return availablePhages.value.filter(
    (p) => p.phage_name.toLowerCase().includes(q) || resolvePhageId(p).toLowerCase().includes(q)
  )
})

const filteredHostOptions = computed(() => {
  const q = hostSearch.value.trim().toLowerCase()
  if (!q) return availableHosts.value
  return availableHosts.value.filter(
    (h) =>
      h.host_name.toLowerCase().includes(q) ||
      (h.host_species || '').toLowerCase().includes(q)
  )
})

const hostSpeciesGroups = computed(() => {
  const counts = new Map<string, number>()
  for (const h of availableHosts.value) {
    const sp = (h.host_species || '').trim() || '未标注物种'
    counts.set(sp, (counts.get(sp) || 0) + 1)
  }
  return Array.from(counts.entries())
    .map(([species, count]) => ({ species, count }))
    .sort((a, b) => b.count - a.count || a.species.localeCompare(b.species))
})

const effectiveTargetHostsCount = computed(() =>
  hostScopeMode.value === 'manual' ? selectedHostNames.value.length : availableHosts.value.length
)

const filteredHostDetails = computed<CustomCoverageHostDetail[]>(() => {
  const list = result.value?.host_details ?? []
  const q = detailSearch.value.trim().toLowerCase()
  return list.filter((item) => {
    if (detailStatusFilter.value !== 'all' && item.status !== detailStatusFilter.value) return false
    if (q) {
      const hit =
        item.host_name.toLowerCase().includes(q) ||
        (item.host_species || '').toLowerCase().includes(q) ||
        item.covering_phages.some((p) => p.phage_name.toLowerCase().includes(q))
      if (!hit) return false
    }
    return true
  })
})

function togglePhage(pid: string): void {
  selectedPhageIds.value = selectedPhageIds.value.includes(pid)
    ? selectedPhageIds.value.filter((id) => id !== pid)
    : [...selectedPhageIds.value, pid]
}

function toggleHost(hostName: string): void {
  selectedHostNames.value = selectedHostNames.value.includes(hostName)
    ? selectedHostNames.value.filter((h) => h !== hostName)
    : [...selectedHostNames.value, hostName]
}

function applyRecommendedCocktail(): void {
  if (recommendedPhageIds.value.length > 0) {
    selectedPhageIds.value = [...recommendedPhageIds.value]
  } else {
    selectedPhageIds.value = availablePhages.value
      .slice(0, 3)
      .map((p) => resolvePhageId(p))
      .filter(Boolean)
  }
}

function clearPhages(): void {
  selectedPhageIds.value = []
}

function selectHostsBySpecies(species: string): void {
  const matches = availableHosts.value
    .filter((h) => ((h.host_species || '').trim() || '未标注物种') === species)
    .map((h) => h.host_name)
  const merged = new Set([...selectedHostNames.value, ...matches])
  selectedHostNames.value = Array.from(merged)
}

function selectAllHosts(): void {
  selectedHostNames.value = availableHosts.value.map((h) => h.host_name)
}

function selectRefractoryHostsOnly(): void {
  selectedHostNames.value = availableHosts.value.filter((h) => h.is_refractory).map((h) => h.host_name)
}

function clearHosts(): void {
  selectedHostNames.value = []
}

async function runSimulation(): Promise<void> {
  const pids = selectedPhageIds.value
  if (pids.length === 0) {
    result.value = null
    errorText.value = ''
    return
  }
  if (hostScopeMode.value === 'manual' && selectedHostNames.value.length === 0) {
    result.value = null
    errorText.value = ''
    return
  }

  const currentSeq = ++requestSeq
  loading.value = true
  errorText.value = ''
  try {
    const res = await getBridge().evaluateCustomCoverage({
      phage_ids: pids,
      host_names: hostScopeMode.value === 'manual' ? selectedHostNames.value : null,
      panel_id: props.panelId,
      host_species: props.hostSpecies?.trim() || undefined,
      min_lysis_score: props.minLysisScore,
      min_eop: props.minEop,
    })
    if (currentSeq !== requestSeq) return
    if (res && res.success !== false) {
      result.value = res
    } else {
      errorText.value = res?.error || '测算自定义组合覆盖率失败'
    }
  } catch (err) {
    if (currentSeq !== requestSeq) return
    logger.error('测算自定义组合覆盖率异常', err)
    errorText.value = '测算自定义组合覆盖率时发生异常'
  } finally {
    if (currentSeq === requestSeq) {
      loading.value = false
    }
  }
}

function sendUntestedToDesign(): void {
  const pairs = result.value?.untested_pairs ?? []
  if (pairs.length === 0) return
  const phageIds = Array.from(new Set(pairs.map((p) => p.phage_sample_id)))
  const phageNames = Array.from(new Set(pairs.map((p) => p.phage_name)))
  const hostIds = Array.from(new Set(pairs.map((p) => p.host_strain_id || '').filter(Boolean)))
  const hostNames = Array.from(new Set(pairs.map((p) => p.host_name)))
  emit('send-to-design', {
    phageIds,
    phageNames,
    hostIds,
    hostNames,
    suggestedTitle: `自定义组合补测 (${phageNames.length}噬菌体 x ${hostNames.length}宿主)`,
  })
}

function formatHostStatusLabel(status: string): string {
  switch (status) {
    case 'covered_multi':
      return '多株协同'
    case 'covered_single':
      return '单株覆盖'
    case 'refractory_tested':
      return '实测全阴'
    default:
      return '尚未测定'
  }
}

// 范围变更时过滤已失效的选中 ID 并自动重算
watch(
  () => [props.panelId, props.hostSpecies, props.minLysisScore, props.minEop, props.scopeRevision, props.coverageReport],
  () => {
    const validPids = new Set(availablePhages.value.map((p) => resolvePhageId(p)).filter(Boolean))
    const nextPids = selectedPhageIds.value.filter((id) => validPids.has(id))
    if (nextPids.length !== selectedPhageIds.value.length) {
      selectedPhageIds.value = nextPids
    }
    const validHosts = new Set(availableHosts.value.map((h) => h.host_name))
    const nextHosts = selectedHostNames.value.filter((h) => validHosts.has(h))
    if (nextHosts.length !== selectedHostNames.value.length) {
      selectedHostNames.value = nextHosts
    }
    if (selectedPhageIds.value.length > 0) {
      void runSimulation()
    }
  }
)

watch(
  [selectedPhageIds, hostScopeMode, selectedHostNames],
  () => {
    void runSimulation()
  },
  { deep: true }
)
</script>

<template>
  <div class="custom-cov-shell" data-testid="custom-coverage-simulator">
    <!-- 1. 组合选择区：左选噬菌体，右选目标宿主 -->
    <section class="wb-card picker-card">
      <div class="picker-head">
        <div>
          <h4 class="section-heading">自定义噬菌体 / 宿主组合覆盖率测算</h4>
          <p class="section-sub">
            自由勾选手头拟复配的噬菌体与目标测试宿主，实时核算真实覆盖率、多株双重保险率与单株不可替代贡献。
          </p>
        </div>
        <div class="picker-quick-actions">
          <button
            type="button"
            class="wb-btn-outline compact-btn"
            :disabled="availablePhages.length === 0"
            data-testid="custom-apply-recommended-btn"
            @click="applyRecommendedCocktail"
          >
            带入推荐鸡尾酒 ({{ recommendedPhageIds.length || Math.min(3, availablePhages.length) }} 株)
          </button>
          <button
            type="button"
            class="wb-btn-outline compact-btn"
            :disabled="selectedPhageIds.length === 0"
            data-testid="custom-clear-phages-btn"
            @click="clearPhages"
          >
            清空已选噬菌体
          </button>
        </div>
      </div>

      <div class="picker-grid">
        <!-- 左列：勾选噬菌体 -->
        <div class="picker-col">
          <div class="col-head">
            <strong>1. 勾选噬菌体组合（已选 {{ selectedPhageIds.length }} / {{ availablePhages.length }} 株）</strong>
            <input
              v-model="phageSearch"
              type="text"
              class="wb-input search-xs"
              placeholder="搜索噬菌体编号..."
              data-testid="custom-phage-search"
            />
          </div>
          <div class="check-scroll-list" data-testid="custom-phage-list">
            <div v-if="filteredPhageOptions.length === 0" class="empty-mini">当前范围无可勾选噬菌体</div>
            <label
              v-for="p in filteredPhageOptions"
              :key="resolvePhageId(p)"
              class="check-item"
              :class="{ checked: selectedPhageIds.includes(resolvePhageId(p)) }"
            >
              <input
                type="checkbox"
                :checked="selectedPhageIds.includes(resolvePhageId(p))"
                :data-testid="`custom-phage-check-${resolvePhageId(p)}`"
                @change="togglePhage(resolvePhageId(p))"
              />
              <span class="item-code">{{ p.phage_name }}</span>
              <span class="item-meta">覆盖 {{ p.covered_hosts_count }} 株 ({{ resolvePhageCovPct(p) }}%)</span>
              <span v-if="p.mean_lysis_score !== null && p.mean_lysis_score !== undefined" class="item-score">
                均分 {{ Number(p.mean_lysis_score).toFixed(1) }}
              </span>
            </label>
          </div>
        </div>

        <!-- 右列：选择目标宿主范围 -->
        <div class="picker-col">
          <div class="col-head">
            <strong>2. 目标宿主范围（当前 {{ effectiveTargetHostsCount }} 株）</strong>
            <div class="seg-group" role="tablist" aria-label="目标宿主选择模式">
              <button
                type="button"
                role="tab"
                class="seg-btn"
                :class="{ active: hostScopeMode === 'all_in_scope' }"
                data-testid="custom-host-mode-all"
                @click="hostScopeMode = 'all_in_scope'"
              >
                当前范围全部 ({{ availableHosts.length }})
              </button>
              <button
                type="button"
                role="tab"
                class="seg-btn"
                :class="{ active: hostScopeMode === 'manual' }"
                data-testid="custom-host-mode-manual"
                @click="hostScopeMode = 'manual'"
              >
                手动挑选宿主 ({{ selectedHostNames.length }})
              </button>
            </div>
          </div>

          <div v-if="hostScopeMode === 'all_in_scope'" class="all-scope-box">
            <p class="scope-tip">
              已自动纳入顶部筛选范围内的全部 <strong>{{ availableHosts.length }}</strong> 株宿主
              （共 {{ hostSpeciesGroups.length }} 个物种）。如需仅针对某几株临床/养殖目标菌株测算，可切至右侧「手动挑选宿主」。
            </p>
            <div class="species-tags">
              <span v-for="sp in hostSpeciesGroups" :key="sp.species" class="wb-chip">
                {{ sp.species }} · {{ sp.count }} 株
              </span>
            </div>
          </div>

          <template v-else>
            <div class="host-manual-tools">
              <input
                v-model="hostSearch"
                type="text"
                class="wb-input search-xs"
                placeholder="搜索宿主编号或物种..."
                data-testid="custom-host-search"
              />
              <button type="button" class="inline-link-btn" @click="selectAllHosts">全选</button>
              <button type="button" class="inline-link-btn" @click="selectRefractoryHostsOnly">仅难治菌</button>
              <button type="button" class="inline-link-btn" @click="clearHosts">清空</button>
            </div>
            <div v-if="hostSpeciesGroups.length > 1" class="species-quick-row">
              <span class="muted-label">按物种快加：</span>
              <button
                v-for="sp in hostSpeciesGroups.slice(0, 8)"
                :key="sp.species"
                type="button"
                class="sp-add-btn"
                @click="selectHostsBySpecies(sp.species)"
              >
                + {{ sp.species }} ({{ sp.count }})
              </button>
            </div>
            <div class="check-scroll-list compact-scroll" data-testid="custom-host-list">
              <div v-if="filteredHostOptions.length === 0" class="empty-mini">无匹配宿主</div>
              <label
                v-for="h in filteredHostOptions"
                :key="h.host_name"
                class="check-item"
                :class="{ checked: selectedHostNames.includes(h.host_name) }"
              >
                <input
                  type="checkbox"
                  :checked="selectedHostNames.includes(h.host_name)"
                  :data-testid="`custom-host-check-${h.host_name}`"
                  @change="toggleHost(h.host_name)"
                />
                <span class="item-code">{{ h.host_name }}</span>
                <span class="item-meta">{{ h.host_species || '未标注物种' }}</span>
                <span v-if="h.is_refractory" class="wb-chip danger mini-chip">全库难治</span>
              </label>
            </div>
          </template>
        </div>
      </div>
    </section>

    <!-- 2. 实时测算报告区 -->
    <div v-if="errorText" class="error-banner">{{ errorText }}</div>

    <section v-if="selectedPhageIds.length === 0" class="wb-card empty-sim-card">
      <p>请在上方左侧勾选至少 1 株噬菌体（或点击「带入推荐鸡尾酒」作为起点），实时测算该组合的覆盖表现。</p>
    </section>

    <section v-else-if="hostScopeMode === 'manual' && selectedHostNames.length === 0" class="wb-card empty-sim-card">
      <p>请在上方右侧勾选目标宿主，或切回「当前范围全部」。</p>
    </section>

    <template v-else-if="result">
      <section class="wb-card result-card" data-testid="custom-coverage-report">
        <div class="wb-kpi-grid">
          <div class="wb-kpi-card success">
            <div class="kpi-label">组合宿主覆盖率</div>
            <div class="kpi-value" data-testid="custom-cov-pct">{{ result.summary.coverage_pct.toFixed(1) }}%</div>
            <div class="kpi-foot">
              已覆盖 {{ result.summary.covered_hosts_count }} / {{ result.summary.target_hosts_count }} 株
              <template v-if="result.summary.untested_hosts_count > 0">
                （已测中 {{ result.summary.tested_coverage_pct.toFixed(1) }}%）
              </template>
            </div>
          </div>
          <div class="wb-kpi-card primary">
            <div class="kpi-label">双重保险覆盖率 (≥2 株有效)</div>
            <div class="kpi-value" data-testid="custom-multi-pct">{{ result.summary.multi_hit_pct.toFixed(1) }}%</div>
            <div class="kpi-foot">
              多株协同 {{ result.summary.multi_hit_hosts_count }} 株 · 单株覆盖 {{ result.summary.single_hit_hosts_count }} 株
            </div>
          </div>
          <div class="wb-kpi-card">
            <div class="kpi-label">已覆盖宿主最高均分</div>
            <div class="kpi-value">
              {{ result.summary.mean_best_lysis_score !== null ? `${result.summary.mean_best_lysis_score.toFixed(1)} 分` : '-' }}
            </div>
            <div class="kpi-foot">按每株宿主取组合内最强裂解分均值</div>
          </div>
          <div class="wb-kpi-card" :class="{ danger: result.summary.refractory_hosts_count > 0 }">
            <div class="kpi-label">未覆盖宿主</div>
            <div class="kpi-value">
              {{ result.summary.refractory_hosts_count + result.summary.untested_hosts_count }}
            </div>
            <div class="kpi-foot">
              实测全阴 {{ result.summary.refractory_hosts_count }} 株 · 尚未测定 {{ result.summary.untested_hosts_count }} 株
            </div>
          </div>
        </div>

        <!-- 入选噬菌体贡献与冗余拆解 -->
        <div class="sub-section">
          <h5 class="sub-title">
            组合内各噬菌体贡献拆解（{{ result.phage_contributions.length }} 株）
            <span v-if="loading" class="loading-tag">更新中...</span>
          </h5>
          <div class="table-wrap">
            <table class="data-table" data-testid="custom-phage-contrib-table">
              <thead>
                <tr>
                  <th>噬菌体</th>
                  <th>单独覆盖</th>
                  <th>组内独家贡献（不可替代）</th>
                  <th>阳性均分</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="pc in result.phage_contributions" :key="pc.phage_sample_id">
                  <td><strong>{{ pc.phage_name }}</strong></td>
                  <td>{{ pc.covered_hosts_count }} 株 ({{ pc.coverage_pct.toFixed(1) }}%)</td>
                  <td>
                    <template v-if="pc.unique_hosts_count > 0">
                      <span class="wb-chip info mini-chip">独家 {{ pc.unique_hosts_count }} 株</span>
                      <span class="unique-names">
                        {{ pc.unique_hosts.slice(0, 5).join('、') }}{{ pc.unique_hosts.length > 5 ? ` 等` : '' }}
                      </span>
                    </template>
                    <span v-else class="replaceable-tag">可被组内其余噬菌体平替</span>
                  </td>
                  <td>{{ pc.mean_positive_score !== null ? `${pc.mean_positive_score.toFixed(1)} 分` : '-' }}</td>
                  <td>
                    <button
                      type="button"
                      class="inline-link-btn danger-link"
                      @click="togglePhage(pc.phage_sample_id)"
                    >
                      移出组合
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- 目标宿主逐株覆盖明细 -->
        <div class="sub-section">
          <div class="detail-bar">
            <div class="detail-bar-left">
              <h5 class="sub-title">目标宿主逐株覆盖明细 ({{ filteredHostDetails.length }} / {{ result.host_details.length }})</h5>
              <div class="seg-group" role="tablist" aria-label="宿主覆盖状态筛选">
                <button
                  type="button"
                  role="tab"
                  class="seg-btn"
                  :class="{ active: detailStatusFilter === 'all' }"
                  @click="detailStatusFilter = 'all'"
                >
                  全部
                </button>
                <button
                  type="button"
                  role="tab"
                  class="seg-btn"
                  :class="{ active: detailStatusFilter === 'refractory_tested' }"
                  @click="detailStatusFilter = 'refractory_tested'"
                >
                  实测全阴 ({{ result.summary.refractory_hosts_count }})
                </button>
                <button
                  type="button"
                  role="tab"
                  class="seg-btn"
                  :class="{ active: detailStatusFilter === 'untested' }"
                  @click="detailStatusFilter = 'untested'"
                >
                  尚未测定 ({{ result.summary.untested_hosts_count }})
                </button>
                <button
                  type="button"
                  role="tab"
                  class="seg-btn"
                  :class="{ active: detailStatusFilter === 'covered_single' }"
                  @click="detailStatusFilter = 'covered_single'"
                >
                  单株覆盖 ({{ result.summary.single_hit_hosts_count }})
                </button>
                <button
                  type="button"
                  role="tab"
                  class="seg-btn"
                  :class="{ active: detailStatusFilter === 'covered_multi' }"
                  @click="detailStatusFilter = 'covered_multi'"
                >
                  多株协同 ({{ result.summary.multi_hit_hosts_count }})
                </button>
              </div>
            </div>

            <div class="detail-bar-right">
              <input
                v-model="detailSearch"
                type="text"
                class="wb-input search-xs"
                placeholder="筛选宿主或命中噬菌体..."
              />
              <button
                v-if="result.untested_pairs.length > 0"
                type="button"
                class="wb-btn-primary compact-btn"
                data-testid="custom-send-untested-btn"
                @click="sendUntestedToDesign"
              >
                导入空白位点补测 ({{ result.untested_pairs.length }} 对)
              </button>
            </div>
          </div>

          <div class="host-detail-grid" data-testid="custom-host-details">
            <div v-if="filteredHostDetails.length === 0" class="empty-mini">当前状态下无宿主记录</div>
            <div
              v-for="h in filteredHostDetails"
              :key="h.host_name"
              class="host-detail-item"
              :class="`st-${h.status}`"
            >
              <div class="hd-top">
                <strong class="hd-code">{{ h.host_name }}</strong>
                <span class="hd-species">{{ h.host_species || '未标注物种' }}</span>
                <span
                  class="wb-chip mini-chip"
                  :class="{
                    success: h.status === 'covered_multi',
                    info: h.status === 'covered_single',
                    danger: h.status === 'refractory_tested',
                    warn: h.status === 'untested',
                  }"
                >
                  {{ formatHostStatusLabel(h.status) }}
                </span>
              </div>
              <div class="hd-hits">
                <template v-if="h.covering_phages.length > 0">
                  <span v-for="hit in h.covering_phages" :key="hit.phage_sample_id" class="hit-pill">
                    {{ hit.phage_name }}
                    <span v-if="hit.spot_grade || hit.lysis_score !== null" class="hit-grade">
                      {{ hit.spot_grade || `${hit.lysis_score}分` }}
                    </span>
                  </span>
                </template>
                <span v-else-if="h.status === 'refractory_tested'" class="muted-label">
                  已测 {{ h.tested_phages_count }} 株均未达到阳性阈值
                </span>
                <span v-else class="muted-label">
                  所选 {{ result.summary.selected_phages_count }} 株均尚未与该宿主点板
                </span>
              </div>
            </div>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.custom-cov-shell {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.picker-card,
.result-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.picker-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.section-heading {
  margin: 0;
  font-size: 0.94rem;
  font-weight: 700;
  color: #0f172a;
}

.section-sub {
  margin: 4px 0 0;
  font-size: 0.77rem;
  color: #64748b;
}

.picker-quick-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.picker-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 12px;
}

.picker-col {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.col-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 0.8rem;
  color: #1e293b;
}

.check-scroll-list {
  max-height: 230px;
  overflow-y: auto;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 5px;
  padding-right: 2px;
}

.compact-scroll {
  max-height: 175px;
}

.check-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
  background: #ffffff;
  font-size: 0.76rem;
  cursor: pointer;
}

.check-item.checked {
  border-color: #93c5fd;
  background: #eff6ff;
}

.item-code {
  font-weight: 700;
  color: #0f172a;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.item-meta {
  color: #64748b;
  font-size: 0.72rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.item-score {
  margin-left: auto;
  font-size: 0.71rem;
  font-weight: 600;
  color: #047857;
  flex-shrink: 0;
}

.all-scope-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 6px 2px;
}

.scope-tip {
  margin: 0;
  font-size: 0.77rem;
  color: #475569;
  line-height: 1.5;
}

.species-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.host-manual-tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.species-quick-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.sp-add-btn {
  padding: 2px 7px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.71rem;
  cursor: pointer;
}

.sp-add-btn:hover {
  border-color: #2563eb;
  color: #1d4ed8;
}

.seg-group {
  display: inline-flex;
  gap: 2px;
  padding: 2px;
  border-radius: 7px;
  background: #e2e8f0;
}

.seg-btn {
  padding: 4px 8px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #475569;
  font-size: 0.73rem;
  font-weight: 600;
  cursor: pointer;
}

.seg-btn.active {
  background: #ffffff;
  color: #2563eb;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.search-xs {
  width: 165px;
  padding: 4px 8px;
  font-size: 0.76rem;
}

.compact-btn {
  padding: 5px 10px;
  font-size: 0.76rem;
}

.sub-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sub-title {
  margin: 0;
  font-size: 0.84rem;
  font-weight: 700;
  color: #0f172a;
}

.loading-tag {
  margin-left: 6px;
  font-size: 0.72rem;
  font-weight: 500;
  color: #2563eb;
}

.table-wrap {
  overflow-x: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.78rem;
}

.data-table th,
.data-table td {
  padding: 7px 10px;
  text-align: left;
  border-bottom: 1px solid #f1f5f9;
}

.data-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.unique-names {
  margin-left: 6px;
  font-size: 0.73rem;
  color: #475569;
}

.replaceable-tag {
  font-size: 0.74rem;
  color: #64748b;
}

.detail-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.detail-bar-left,
.detail-bar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.host-detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(245px, 1fr));
  gap: 8px;
  max-height: 360px;
  overflow-y: auto;
}

.host-detail-item {
  padding: 8px 10px;
  border-radius: 7px;
  border: 1px solid #e2e8f0;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.host-detail-item.st-refractory_tested {
  border-color: #fecaca;
  background: #fffafb;
}

.host-detail-item.st-untested {
  border-color: #fde68a;
  background: #fffdf5;
}

.host-detail-item.st-covered_multi {
  border-color: #bbf7d0;
  background: #f7fef9;
}

.hd-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.hd-code {
  font-size: 0.79rem;
  color: #0f172a;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.hd-species {
  font-size: 0.72rem;
  color: #64748b;
  margin-right: auto;
}

.hd-hits {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.hit-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px;
  border-radius: 999px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1e40af;
  font-size: 0.71rem;
  font-weight: 600;
}

.hit-grade {
  color: #047857;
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
  color: #dc2626;
}

.muted-label {
  font-size: 0.73rem;
  color: #64748b;
}

.mini-chip {
  font-size: 0.69rem;
}

.empty-sim-card {
  padding: 24px;
  text-align: center;
  color: #64748b;
  font-size: 0.82rem;
}

.empty-mini {
  padding: 14px;
  text-align: center;
  color: #94a3b8;
  font-size: 0.76rem;
}

.error-banner {
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  font-size: 0.78rem;
}
</style>
