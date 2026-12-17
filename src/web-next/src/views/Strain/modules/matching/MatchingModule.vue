<script setup lang="ts">
/**
 * MatchingModule - 菌株-噬菌体配型谱子工作台主入口
 * 集成配型面板管理、二维配型矩阵、实验明细与 OD600 曲线编辑、覆盖度试算、
 * 干湿基因组联动与 Figure Studio / Pan-Genomics 跨模块流转。
 */
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { useRouter } from 'vue-router'
import type { MatchingMetric } from '../../../../bridge/domains/biobankMatching'
import SendToMenu from '../../../../components/common/SendToMenu.vue'
import { useI18n } from '../../../../locales'
import { useWorkflowBusStore, type WorkflowTargetModule } from '../../../../stores/workflowBus'
import { shouldSubmitOnEnter } from '../../../../utils/ime'
import AssayCellDrawer from './components/AssayCellDrawer.vue'
import CoverageAndBridgePanel from './components/CoverageAndBridgePanel.vue'
import EntityResolveModal from './components/EntityResolveModal.vue'
import ExperimentDesignPanel from './components/ExperimentDesignPanel.vue'
import MatchingMatrixGrid from './components/MatchingMatrixGrid.vue'
import MatchingOnlineSyncBar from './components/MatchingOnlineSyncBar.vue'
import type { IncomingPredictTaskSeed } from './components/NewPhageHostPredictor.vue'
import PlateReadingBoard from './components/PlateReadingBoard.vue'
import { useMatchingWorkspace } from './composables/useMatchingWorkspace'

const { t } = useI18n()
const router = useRouter() as ReturnType<typeof useRouter> | undefined

const {
  panels,
  activePanelId,
  activePanel,
  matrixData,
  metric,
  aggregation,
  clusterRows,
  clusterCols,
  transposed,
  hostSpeciesFilter,
  availableSpecies,
  coverageReport,
  genomicBridge,
  normalizedPhages,
  normalizedHosts,
  readinessById,
  assayListRows,
  assayBadgeCount,
  loading,
  assaysLoading,
  coverageLoading,
  saving,
  resolving,
  selectedPhageIds,
  selectedHostIds,
  selectedPhageArtifact,
  selectedHostArtifact,
  editingCell,
  activeTab,
  designPrefillSeed,
  resolveModalOpen,
  resolveResult,
  hasAssayData,
  initWorkspace,
  reloadPanels,
  refreshWorkspaceData,
  refreshCoverageOnly,
  selectPanel,
  createPanel,
  updateActivePanelDescription,
  deleteActivePanel,
  setMetric,
  setAggregation,
  setHostSpeciesFilter,
  setClusterMode,
  setTransposed,
  togglePhageSelection,
  toggleSelectAllPhages,
  toggleHostSelection,
  openNewAssayDrawer,
  openEditCellDrawer,
  openAssayRowDrawer,
  closeEditingDrawer,
  saveAssayCell,
  saveOdCurveForEditingCell,
  runResolveEntities,
  autoCreateResolvedEntities,
  downloadWetDryDataset,
  sendToExperimentDesign,
  clearDesignPrefillSeed,
  sendMatrixToFigureStudio,
} = useMatchingWorkspace()

const showCreatePanelBox = ref(false)
const showOnlineSyncBar = ref(false)
const newPanelName = ref('')
const newPanelDesc = ref('')
const newPanelMethod = ref('spot')
const newPanelMetric = ref<MatchingMetric>('lysis_score')
const editingPanelDesc = ref(false)
const panelDescDraft = ref('')

const ASSAY_METHOD_LABEL: Record<string, string> = {
  spot: '点滴法',
  eop: 'EOP 滴度',
  liquid_od: '液体 OD600',
  plaque: '噬斑形态',
}

const METRIC_LABEL: Record<string, string> = {
  lysis_score: '裂解评分',
  eop: '相对成斑率 (EOP)',
  growth_inhibition_pct: '液体生长抑制率',
  auc_ratio: 'OD600 AUC 比值',
  plaque_diameter_mm: '噬斑直径',
  halo_diameter_mm: '晕环直径',
}

function startEditPanelDesc(): void {
  panelDescDraft.value = activePanel.value?.description ?? ''
  editingPanelDesc.value = true
}

function cancelEditPanelDesc(): void {
  editingPanelDesc.value = false
  panelDescDraft.value = ''
}

async function savePanelDesc(): Promise<void> {
  const updated = await updateActivePanelDescription(panelDescDraft.value)
  if (updated) {
    editingPanelDesc.value = false
  }
}

function onPanelDescKeydown(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  void savePanelDesc()
}

watch(activePanelId, () => {
  editingPanelDesc.value = false
  panelDescDraft.value = ''
})

const assaySearchQuery = ref('')
const assayOutcomeFilter = ref<'all' | 'positive' | 'negative'>('all')
const assayPage = ref(1)
const assayPageSize = ref(50)
const ASSAY_PAGE_SIZE_OPTIONS = [50, 100, 200]

const MATRIX_PHAGE_TARGETS: WorkflowTargetModule[] = ['pan_genomics', 'phylo']

const filteredAssayRows = computed(() => {
  const query = assaySearchQuery.value.trim().toLowerCase()
  return assayListRows.value.filter((row) => {
    if (assayOutcomeFilter.value === 'positive' && (row.lysisScore ?? 0) < 2 && (row.eop ?? 0) < 0.01) {
      return false
    }
    if (assayOutcomeFilter.value === 'negative' && ((row.lysisScore ?? 0) >= 2 || (row.eop ?? 0) >= 0.01)) {
      return false
    }
    if (!query) return true
    return (
      row.phageName.toLowerCase().includes(query) ||
      row.hostName.toLowerCase().includes(query) ||
      row.hostSpecies.toLowerCase().includes(query)
    )
  })
})

const assayTotalPages = computed(() =>
  Math.max(1, Math.ceil(filteredAssayRows.value.length / assayPageSize.value))
)

const pagedAssayRows = computed(() => {
  const safePage = Math.min(Math.max(1, assayPage.value), assayTotalPages.value)
  const start = (safePage - 1) * assayPageSize.value
  return filteredAssayRows.value.slice(start, start + assayPageSize.value)
})

const assayRangeText = computed(() => {
  const total = filteredAssayRows.value.length
  if (total === 0) return '0 / 0'
  const safePage = Math.min(Math.max(1, assayPage.value), assayTotalPages.value)
  const start = (safePage - 1) * assayPageSize.value + 1
  const end = Math.min(total, start + assayPageSize.value - 1)
  return `${start} - ${end} / 共 ${total} 条`
})

watch([assaySearchQuery, assayOutcomeFilter, assayPageSize, activePanelId], () => {
  assayPage.value = 1
})

watch(assayTotalPages, (maxPage) => {
  if (assayPage.value > maxPage) {
    assayPage.value = maxPage
  }
})

function prevAssayPage(): void {
  if (assayPage.value > 1) {
    assayPage.value -= 1
  }
}

function nextAssayPage(): void {
  if (assayPage.value < assayTotalPages.value) {
    assayPage.value += 1
  }
}

function onPanelSelectChange(event: Event): void {
  const target = event.target as HTMLSelectElement
  const nextId = target.value.trim() || null
  void selectPanel(nextId)
}

async function handleCreatePanelSubmit(): Promise<void> {
  const created = await createPanel({
    name: newPanelName.value,
    description: newPanelDesc.value.trim() || undefined,
    assay_method: newPanelMethod.value,
    default_metric: newPanelMetric.value,
  })
  if (created) {
    showCreatePanelBox.value = false
    newPanelName.value = ''
    newPanelDesc.value = ''
  }
}

function onNewPanelKeydown(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  void handleCreatePanelSubmit()
}

function goToConnectors(): void {
  if (router && typeof router.push === 'function') {
    void router.push('/strain/connectors')
  }
}

function goToCreateMatchingConnector(): void {
  if (router && typeof router.push === 'function') {
    void router.push({
      path: '/strain/connectors',
      query: { create: 'matching_assays', plugin: 'tencent_docs_browser' },
    })
  }
}

function onExperimentGenerated(): void {
  // 生成后回读面板（layout/顺序/范围已落库），否则再次进入实验设计时拿到的还是旧对象
  void reloadPanels().then(() => refreshWorkspaceData())
}

const incomingPredictTask = ref<IncomingPredictTaskSeed | null>(null)
let predictHandoffSeq = 0

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null
}

function consumeMatchingPredictHandoff(): void {
  const bus = getWorkflowBusSafe()
  if (!bus) return
  const artifact = bus.consume('matching_predict')
  if (!artifact) return
  const rawMod =
    (typeof artifact.metadata?.taskModule === 'string' && artifact.metadata.taskModule) ||
    artifact.sourceModule ||
    'annotation'
  const mod: 'annotation' | 'phage_structure' =
    rawMod === 'phage_structure' ? 'phage_structure' : 'annotation'
  const tid =
    (typeof artifact.metadata?.taskId === 'string' && artifact.metadata.taskId) ||
    artifact.sourceTaskId ||
    ''
  if (!tid) return
  const tname =
    (typeof artifact.metadata?.taskName === 'string' && artifact.metadata.taskName) ||
    artifact.label ||
    tid
  predictHandoffSeq += 1
  activeTab.value = 'bridge'
  incomingPredictTask.value = {
    module: mod,
    taskId: tid,
    taskName: tname,
    nonce: predictHandoffSeq,
  }
}

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.matching_predict,
  (pending) => {
    if (pending) {
      consumeMatchingPredictHandoff()
    }
  },
  { immediate: true }
)

onMounted(() => {
  void initWorkspace()
  consumeMatchingPredictHandoff()
})

onActivated(() => {
  consumeMatchingPredictHandoff()
})
</script>

<template>
  <div class="matching-workspace">
    <!-- 顶栏 -->
    <header class="wb-card matching-topbar">
      <div class="topbar-row">
        <div class="panel-selector-group">
          <label class="panel-select-label">
            <span>配型谱面板</span>
            <select
              class="wb-select"
              data-testid="panel-selector"
              :value="activePanelId ?? ''"
              @change="onPanelSelectChange"
            >
              <option value="">全部配型记录</option>
              <option
                v-for="p in panels"
                :key="p.id"
                :value="p.id"
                :title="p.description || undefined"
              >
                {{ p.name }} ({{ p.assay_count ?? 0 }})
              </option>
            </select>
          </label>

          <button
            type="button"
            class="wb-btn-outline"
            data-testid="toggle-create-panel-btn"
            @click="showCreatePanelBox = !showCreatePanelBox"
          >
            + 新建面板
          </button>

          <button
            v-if="activePanel"
            type="button"
            class="wb-btn-outline danger"
            data-testid="delete-panel-btn"
            @click="deleteActivePanel"
          >
            删除面板
          </button>
        </div>

        <div class="topbar-actions">
          <SendToMenu
            v-if="selectedPhageArtifact"
            :artifact="selectedPhageArtifact"
            :targets="MATRIX_PHAGE_TARGETS"
            compact
            label="发送选中噬菌体"
          />

          <button
            type="button"
            class="wb-btn-outline"
            data-testid="toggle-online-sync-btn"
            @click="showOnlineSyncBar = !showOnlineSyncBar"
          >
            {{ showOnlineSyncBar ? '收起在线同步' : '在线表格同步' }}
          </button>

          <button
            type="button"
            class="wb-btn-outline"
            data-testid="resolve-entities-btn"
            :disabled="resolving"
            @click="runResolveEntities"
          >
            {{ resolving ? '解析中...' : '自动解析实体' }}
          </button>

          <button
            type="button"
            class="wb-btn-outline"
            data-testid="new-assay-btn"
            @click="openNewAssayDrawer"
          >
            + 新增测定
          </button>

          <button
            type="button"
            class="wb-btn-primary"
            data-testid="send-to-studio-btn"
            :disabled="!hasAssayData"
            @click="sendMatrixToFigureStudio"
          >
            绘制宿主谱热图 (Figure Studio)
          </button>
        </div>
      </div>

      <!-- 当前面板方法、指标与说明条 -->
      <div v-if="activePanel" class="panel-meta-bar" data-testid="active-panel-meta-bar">
        <div class="panel-meta-tags">
          <span class="panel-meta-chip">
            {{ ASSAY_METHOD_LABEL[activePanel.assay_method] || activePanel.assay_method || '点滴法' }}
          </span>
          <span class="panel-meta-chip">
            默认指标：{{ METRIC_LABEL[activePanel.default_metric] || activePanel.default_metric || '裂解评分' }}
          </span>
        </div>

        <div v-if="!editingPanelDesc" class="panel-desc-display">
          <span
            class="panel-desc-text"
            :class="{ muted: !activePanel.description }"
            data-testid="active-panel-description"
          >
            {{ activePanel.description ? `说明：${activePanel.description}` : '暂无面板说明' }}
          </span>
          <button
            type="button"
            class="panel-desc-edit-btn"
            data-testid="edit-panel-desc-btn"
            @click="startEditPanelDesc"
          >
            {{ activePanel.description ? '编辑说明' : '添加说明' }}
          </button>
        </div>

        <div v-else class="panel-desc-editor">
          <input
            v-model="panelDescDraft"
            type="text"
            class="wb-input panel-desc-input"
            data-testid="edit-panel-desc-input"
            placeholder="输入该配型面板的实验目的、菌株来源或批次说明..."
            @keydown="onPanelDescKeydown"
          />
          <button
            type="button"
            class="wb-btn-primary compact-desc-btn"
            data-testid="save-panel-desc-btn"
            :disabled="saving"
            @click="savePanelDesc"
          >
            保存
          </button>
          <button
            type="button"
            class="wb-btn-outline compact-desc-btn"
            @click="cancelEditPanelDesc"
          >
            取消
          </button>
        </div>
      </div>

      <!-- 内联新建面板弹框 -->
      <div v-if="showCreatePanelBox" class="wb-surface-muted create-panel-inline">
        <input
          v-model="newPanelName"
          type="text"
          class="wb-input"
          data-testid="new-panel-name-input"
          placeholder="输入面板名称（例如：耐药鲍曼不动杆菌宿主谱）"
          @keydown="onNewPanelKeydown"
        />
        <input
          v-model="newPanelDesc"
          type="text"
          class="wb-input"
          placeholder="面板说明（可选）"
          @keydown="onNewPanelKeydown"
        />
        <select v-model="newPanelMethod" class="wb-select">
          <option value="spot">点滴法</option>
          <option value="eop">EOP 法</option>
          <option value="liquid_od">液体 OD600</option>
        </select>
        <select v-model="newPanelMetric" class="wb-select">
          <option value="lysis_score">默认指标：裂解分</option>
          <option value="eop">默认指标：EOP</option>
          <option value="growth_inhibition_pct">默认指标：抑制率 %</option>
        </select>
        <button
          type="button"
          class="wb-btn-primary"
          data-testid="confirm-create-panel-btn"
          :disabled="saving || !newPanelName.trim()"
          @click="handleCreatePanelSubmit"
        >
          创建
        </button>
        <button type="button" class="wb-btn-outline" @click="showCreatePanelBox = false">
          取消
        </button>
      </div>

      <!-- 在线表格双工作表同步条 -->
      <MatchingOnlineSyncBar
        v-if="showOnlineSyncBar"
        :panel-id="activePanelId"
        @synced="refreshWorkspaceData"
        @create-connector="goToCreateMatchingConnector"
      />
    </header>

    <!-- 功能 Tab -->
    <div class="wb-tabs-bar" role="tablist">
      <button
        type="button"
        role="tab"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'design' }"
        data-testid="tab-btn-design"
        :aria-selected="activeTab === 'design'"
        @click="activeTab = 'design'"
      >
        实验设计
      </button>
      <button
        type="button"
        role="tab"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'reading' }"
        data-testid="tab-btn-reading"
        :aria-selected="activeTab === 'reading'"
        @click="activeTab = 'reading'"
      >
        板读数录入
      </button>
      <button
        type="button"
        role="tab"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'matrix' }"
        data-testid="tab-btn-matrix"
        :aria-selected="activeTab === 'matrix'"
        @click="activeTab = 'matrix'"
      >
        {{ t('strain.matching.tab_matrix') }}
      </button>
      <button
        type="button"
        role="tab"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'assays' }"
        data-testid="tab-btn-assays"
        :aria-selected="activeTab === 'assays'"
        @click="activeTab = 'assays'"
      >
        {{ t('strain.matching.tab_assays') }} ({{ assayBadgeCount }})
      </button>
      <button
        type="button"
        role="tab"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'bridge' }"
        data-testid="tab-btn-bridge"
        :aria-selected="activeTab === 'bridge'"
        @click="activeTab = 'bridge'"
      >
        {{ t('strain.matching.tab_bridge') }}
      </button>
    </div>

    <!-- Tab 1：实验设计（命名 → 范围 → 板型 → 生成板与点位） -->
    <section v-if="activeTab === 'design'">
      <ExperimentDesignPanel
        :panel-id="activePanelId"
        :panel="activePanel"
        :prefill-seed="designPrefillSeed"
        @generated="onExperimentGenerated"
        @go-reading="activeTab = 'reading'"
        @select-panel="(id) => selectPanel(id)"
        @consumed-seed="clearDesignPrefillSeed"
      />
    </section>

    <!-- Tab 2：板读数录入 -->
    <section v-else-if="activeTab === 'reading'">
      <PlateReadingBoard
        :panel-id="activePanelId"
        :panel="activePanel"
        :panels="panels"
        @refresh="onExperimentGenerated"
        @select-panel="(id) => selectPanel(id)"
        @go-design="activeTab = 'design'"
        @create-panel="showCreatePanelBox = true"
      />
    </section>

    <!-- Tab 3：二维配型矩阵 -->
    <section v-else-if="activeTab === 'matrix'">
      <div v-if="!hasAssayData && !loading" class="wb-card empty-state-card">
        <h3 class="empty-title">{{ t('strain.matching.empty_title') }}</h3>
        <p class="empty-desc">{{ t('strain.matching.empty_desc') }}</p>
        <div class="starter-steps-grid">
          <div class="starter-step-card">
            <span class="step-index">方式 1</span>
            <h4>按实验设计板并录入</h4>
            <p>
              命名本次实验、勾选宿主与噬菌体范围、选择板型与每板点样数，生成实验板后按点位整板读数。
            </p>
            <button
              type="button"
              class="wb-btn-primary"
              data-testid="start-design-btn"
              @click="activeTab = 'design'"
            >
              新建实验并生成板
            </button>
            <button type="button" class="wb-btn-outline" @click="openNewAssayDrawer">
              单条手工录入
            </button>
          </div>
          <div class="starter-step-card">
            <span class="step-index">方式 2</span>
            <h4>同步在线文档或本地表格</h4>
            <p>支持腾讯文档企业/个人版扫码直连、剪贴板粘贴或本地 Excel 矩阵导入。</p>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="goto-connectors-btn"
              @click="goToConnectors"
            >
              前往在线文档与数据插件
            </button>
          </div>
          <div class="starter-step-card">
            <span class="step-index">方式 3</span>
            <h4>自动解析并关联菌株库</h4>
            <p>导入前后可自动匹配台账中已有的菌株与噬菌体，关联测序数据。</p>
            <button
              type="button"
              class="wb-btn-outline"
              :disabled="resolving"
              @click="runResolveEntities"
            >
              {{ resolving ? '解析中...' : '自动解析实体' }}
            </button>
          </div>
        </div>
      </div>

      <MatchingMatrixGrid
        v-else
        :matrix-data="matrixData"
        :metric="metric"
        :aggregation="aggregation"
        :cluster-rows="clusterRows"
        :cluster-cols="clusterCols"
        :transposed="transposed"
        :host-species-filter="hostSpeciesFilter"
        :available-species="availableSpecies"
        :selected-phage-ids="selectedPhageIds"
        :readiness-by-id="readinessById"
        :loading="loading"
        @update:metric="setMetric"
        @update:aggregation="setAggregation"
        @update:host-species-filter="setHostSpeciesFilter"
        @set-cluster-mode="({ rows, cols }) => setClusterMode(rows, cols)"
        @update:transposed="setTransposed"
        @toggle-phage="togglePhageSelection"
        @toggle-all-phages="toggleSelectAllPhages"
        @edit-cell="openEditCellDrawer"
      />
    </section>

    <!-- Tab 2：实验明细与曲线 -->
    <section v-else-if="activeTab === 'assays'" class="wb-card">
      <div class="assays-toolbar">
        <input
          v-model="assaySearchQuery"
          type="text"
          class="wb-input search-input"
          placeholder="按噬菌体、宿主菌或物种筛选..."
        />
        <select v-model="assayOutcomeFilter" class="wb-select">
          <option value="all">全部测定结果</option>
          <option value="positive">仅阳性裂解 (评分>=2 或 EOP>=0.01)</option>
          <option value="negative">仅阴性/弱裂解</option>
        </select>
      </div>

      <div v-if="assaysLoading" class="wb-surface-muted empty-inline-box">
        <p>正在按需加载实验明细...</p>
      </div>

      <div v-else-if="filteredAssayRows.length === 0" class="wb-surface-muted empty-inline-box">
        <template v-if="assayListRows.length > 0">
          <p>当前筛选条件下没有匹配的测定记录</p>
          <button
            type="button"
            class="wb-btn-outline"
            @click="
              assaySearchQuery = '';
              assayOutcomeFilter = 'all'
            "
          >
            重置筛选条件
          </button>
        </template>
        <template v-else>
          <p>{{ t('strain.matching.empty_title') }}</p>
          <button type="button" class="wb-btn-outline" @click="openNewAssayDrawer">
            + 录入首条测定记录
          </button>
        </template>
      </div>

      <template v-else>
        <div class="assays-table-wrap">
          <table class="assays-table" data-testid="assays-detail-table">
            <thead>
              <tr>
                <th>噬菌体</th>
                <th>宿主菌</th>
                <th>宿主物种</th>
                <th>点滴等级</th>
                <th>裂解分</th>
                <th>EOP</th>
                <th>噬斑 / 晕环 (mm)</th>
                <th>OD600 抑制率 / AUC</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in pagedAssayRows" :key="row.rowKey">
                <td><strong>{{ row.phageName }}</strong></td>
                <td>{{ row.hostName }}</td>
                <td class="species-cell">{{ row.hostSpecies || '-' }}</td>
                <td>{{ row.spotGrade || '-' }}</td>
                <td>{{ row.lysisScore !== null ? row.lysisScore : '-' }}</td>
                <td>{{ row.eop !== null ? row.eop : '-' }}</td>
                <td>
                  {{ row.plaqueDiameterMm ?? '-' }} / {{ row.haloDiameterMm ?? '-' }}
                </td>
                <td>
                  <span v-if="row.hasOdCurve" class="wb-chip info">
                    {{
                      row.growthInhibitionPct !== null
                        ? `${row.growthInhibitionPct.toFixed(1)}%`
                        : '有曲线'
                    }}
                    <template v-if="row.aucRatio !== null">
                      (AUC {{ row.aucRatio.toFixed(2) }})
                    </template>
                  </span>
                  <span v-else>-</span>
                </td>
                <td>
                  <button
                    type="button"
                    class="wb-btn-outline"
                    @click="openAssayRowDrawer(row)"
                  >
                    编辑 / OD曲线
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="assays-pagination" data-testid="assays-pagination">
          <span class="pagination-summary">显示 {{ assayRangeText }}</span>
          <div class="pagination-controls">
            <label class="page-size-label">
              每页
              <select v-model.number="assayPageSize" class="wb-select page-size-select">
                <option v-for="size in ASSAY_PAGE_SIZE_OPTIONS" :key="size" :value="size">
                  {{ size }} 条
                </option>
              </select>
            </label>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="assays-page-prev"
              :disabled="assayPage <= 1"
              @click="prevAssayPage"
            >
              上一页
            </button>
            <span class="page-indicator">第 {{ assayPage }} / {{ assayTotalPages }} 页</span>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="assays-page-next"
              :disabled="assayPage >= assayTotalPages"
              @click="nextAssayPage"
            >
              下一页
            </button>
          </div>
        </div>
      </template>
    </section>

    <!-- Tab 5：覆盖度与干湿联动 -->
    <section v-else-if="activeTab === 'bridge'">
      <CoverageAndBridgePanel
        :panel-id="activePanelId"
        :coverage-report="coverageReport"
        :genomic-bridge="genomicBridge"
        :phages="normalizedPhages"
        :hosts="normalizedHosts"
        :selected-phage-ids="selectedPhageIds"
        :selected-host-ids="selectedHostIds"
        :selected-phage-artifact="selectedPhageArtifact"
        :selected-host-artifact="selectedHostArtifact"
        :readiness-by-id="readinessById"
        :available-species="availableSpecies"
        :has-assay-data="hasAssayData"
        :loading="loading || coverageLoading"
        :incoming-predict-task="incomingPredictTask"
        @refresh-coverage="(p) => refreshCoverageOnly(p.minLysisScore, p.minEop, p.hostSpecies)"
        @download-wet-dry="downloadWetDryDataset"
        @toggle-phage="togglePhageSelection"
        @toggle-host="toggleHostSelection"
        @send-to-studio="sendMatrixToFigureStudio"
        @go-connectors="goToConnectors"
        @send-to-design="sendToExperimentDesign"
        @bridge-linked="refreshWorkspaceData"
      />
    </section>

    <!-- 测定单元格侧滑抽屉 -->
    <AssayCellDrawer
      :model-value="editingCell"
      :saving="saving"
      @close="closeEditingDrawer"
      @save="saveAssayCell"
      @save-od-curve="(payload) => saveOdCurveForEditingCell(payload.draft, payload.points)"
    />

    <!-- 自动实体解析与一键逻辑建档弹窗 -->
    <EntityResolveModal
      :open="resolveModalOpen"
      :resolve-result="resolveResult"
      :resolving="resolving"
      @close="resolveModalOpen = false"
      @auto-create="autoCreateResolvedEntities"
    />
  </div>
</template>

<style scoped>
.matching-workspace {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 20px 24px;
  box-sizing: border-box;
}

.matching-topbar {
  gap: 10px;
}

.topbar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.panel-selector-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.panel-select-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 0.84rem;
  font-weight: 600;
  color: #334155;
}

.topbar-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.create-panel-inline {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.empty-state-card {
  text-align: center;
  padding: 22px 20px;
  align-items: center;
  gap: 10px;
}

.empty-title {
  margin: 0;
  font-size: 1rem;
  color: #0f172a;
}

.empty-desc {
  margin: 0;
  max-width: 620px;
  font-size: 0.83rem;
  color: #64748b;
}

.starter-steps-grid {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
  margin-top: 6px;
  text-align: left;
}

.starter-step-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #f8fafc;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.step-index {
  display: inline-block;
  width: fit-content;
  font-size: 0.72rem;
  font-weight: 700;
  color: #2563eb;
  background: #dbeafe;
  border-radius: 999px;
  padding: 2px 8px;
}

.starter-step-card h4 {
  margin: 0;
  font-size: 0.88rem;
  color: #0f172a;
}

.starter-step-card p {
  margin: 0;
  font-size: 0.79rem;
  color: #475569;
  line-height: 1.45;
  flex: 1;
}

.assays-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.search-input {
  flex: 1;
  min-width: 220px;
}

.empty-inline-box {
  text-align: center;
  color: #64748b;
  font-size: 0.84rem;
}

.assays-table-wrap {
  overflow-x: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.assays-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.assays-table th,
.assays-table td {
  padding: 8px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  vertical-align: middle;
}

.assays-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.species-cell {
  font-style: italic;
  color: #475569;
}

.assays-table tbody tr {
  contain: layout style;
}

.assays-pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 10px;
  font-size: 0.8rem;
  color: #475569;
}

.pagination-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.page-size-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.page-size-select {
  min-width: 82px;
  padding: 4px 8px;
}

.page-indicator {
  font-weight: 600;
  color: #0f172a;
}

.panel-meta-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding-top: 8px;
  border-top: 1px solid #f1f5f9;
  font-size: 0.78rem;
}

.panel-meta-tags {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.panel-meta-chip {
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #334155;
  font-size: 0.72rem;
  font-weight: 600;
}

.panel-desc-display {
  flex: 1;
  min-width: 200px;
  display: flex;
  align-items: center;
  gap: 10px;
}

.panel-desc-text {
  color: #334155;
  line-height: 1.4;
}

.panel-desc-text.muted {
  color: #94a3b8;
}

.panel-desc-edit-btn {
  border: none;
  background: transparent;
  padding: 0;
  color: #2563eb;
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
}

.panel-desc-edit-btn:hover {
  text-decoration: underline;
}

.panel-desc-editor {
  flex: 1;
  min-width: 240px;
  display: flex;
  align-items: center;
  gap: 6px;
}

.panel-desc-input {
  flex: 1;
  padding: 4px 8px;
  font-size: 0.78rem;
}

.compact-desc-btn {
  padding: 4px 10px;
  font-size: 0.74rem;
}
</style>
