/**
 * 菌株-噬菌体配型谱工作台状态与业务编排 Composable
 * 负责配型面板、二维矩阵、OD600 曲线、实体解析、覆盖度试算、干湿联动导出与工作流分发。
 */
import { computed, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { getBridge } from '../../../../../bridge'
import type {
  AutoCreateEntityInput,
  BatchAssayInput,
  CoverageReportResponse,
  MatchingAggregation,
  MatchingAssayItem,
  MatchingMatrixCellMeta,
  MatchingMatrixResponse,
  MatchingMetric,
  MatchingPanel,
  MatchingPanelPayload,
  OdCurvePoint,
  PanelGenomicBridgeResponse,
  ResolveEntitiesResponse,
  SampleGenomicReadiness,
} from '../../../../../bridge/domains/biobankMatching'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { useWorkflowBusStore, type ArtifactInput } from '../../../../../stores/workflowBus'
import { createLogger } from '../../../../../utils/logger'

const logger = createLogger('BiobankMatching')

export type MatchingTabKey = 'design' | 'reading' | 'matrix' | 'assays' | 'bridge'

export interface ExperimentDesignSeed {
  hostIds: string[]
  hostNames: string[]
  phageIds: string[]
  phageNames: string[]
  suggestedTitle: string
  nonce: number
}

export interface EditingCellDraft {
  id?: string
  panel_id: string | null
  phage_sample_id: string
  phage_name: string
  host_strain_id: string | null
  host_name: string
  host_species: string
  assay_type: 'spot' | 'eop' | 'liquid_od' | 'plaque'
  spot_grade: string
  lysis_score: number | null
  eop: number | null
  plaque_diameter_mm: number | null
  halo_diameter_mm: number | null
  moi: number | null
  replicate_index: number
  assay_date: string
  operator: string
  notes: string
  growth_inhibition_pct: number | null
  auc_ratio: number | null
  od_curve: OdCurvePoint[]
}

export interface AssayListRow {
  rowKey: string
  assayId: string
  phageSampleId: string
  phageName: string
  hostStrainId: string | null
  hostName: string
  hostSpecies: string
  spotGrade: string | null
  lysisScore: number | null
  eop: number | null
  plaqueDiameterMm: number | null
  haloDiameterMm: number | null
  growthInhibitionPct: number | null
  aucRatio: number | null
  moi: number | null
  hasOdCurve: boolean
  isVerified: boolean
}

export interface NormalizedGenomicSample {
  sampleId: string
  name: string
  role: 'phage' | 'host'
  species: string
  isLinked: boolean
  sequenceCount: number
  hasWgs: boolean
  seqLen: number | null
  gcContent: number | null
  readinessLevel: 'full' | 'sequence_only' | 'unsequenced'
  phageMorphotype: string | null
  phageLifestyle: string | null
  checkvCompleteness: number | null
  defenseCount: number | null
}

// 等级 ⇄ 评分统一口径见 utils/lysisGrading（与裂解关联登记弹窗共用同一份枚举）
export { SPOT_GRADE_SCORE_MAP, spotGradeToScore as mapSpotGradeToScore } from '../../../../../utils/lysisGrading'

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function pickString(rec: Record<string, unknown>, ...keys: string[]): string {
  for (const key of keys) {
    const val = rec[key]
    if (typeof val === 'string' && val.trim() !== '') {
      return val.trim()
    }
  }
  return ''
}

function pickNumberOrNull(rec: Record<string, unknown>, ...keys: string[]): number | null {
  for (const key of keys) {
    const val = rec[key]
    if (typeof val === 'number' && Number.isFinite(val)) {
      return val
    }
  }
  return null
}

/** 归一化后端返回与 TS 接口字段差异，兼容 sample_id / phage_sample_id / host_strain_id */
export function normalizeGenomicSample(
  rawItem: SampleGenomicReadiness | Record<string, unknown>,
  role: 'phage' | 'host'
): NormalizedGenomicSample {
  const rec = asRecord(rawItem)
  const links = asRecord(rec.analysis_links)
  const anno = asRecord(links.annotation)
  const struct = asRecord(links.phage_structure)

  const sampleId = pickString(rec, 'sample_id', 'phage_sample_id', 'host_strain_id')
  const name = pickString(rec, 'name', 'phage_name', 'host_name') || sampleId
  const species = pickString(rec, 'species', 'host_species')
  const sequenceCount = pickNumberOrNull(rec, 'sequence_count') ?? 0
  const rawLevel = pickString(rec, 'readiness_level')
  const readinessLevel: 'full' | 'sequence_only' | 'unsequenced' =
    rawLevel === 'full' || rawLevel === 'sequence_only' || rawLevel === 'unsequenced'
      ? rawLevel
      : 'unsequenced'

  const isLinkedFlag =
    typeof rec.is_linked === 'boolean'
      ? rec.is_linked
      : Boolean(sampleId) && !sampleId.startsWith('ext:')

  return {
    sampleId: sampleId || `ext:${name}`,
    name,
    role,
    species,
    isLinked: isLinkedFlag,
    sequenceCount,
    hasWgs: Boolean(rec.has_wgs),
    seqLen: pickNumberOrNull(rec, 'seq_len'),
    gcContent: pickNumberOrNull(rec, 'gc_content'),
    readinessLevel,
    phageMorphotype: pickString(rec, 'phage_morphotype') || pickString(struct, 'morphotype') || null,
    phageLifestyle: pickString(rec, 'phage_lifestyle') || pickString(anno, 'lifestyle') || null,
    checkvCompleteness:
      pickNumberOrNull(rec, 'checkv_completeness') ?? pickNumberOrNull(anno, 'checkv_completeness'),
    defenseCount: pickNumberOrNull(rec, 'defense_count') ?? pickNumberOrNull(anno, 'defense_count'),
  }
}

function createDefaultDraft(panelId: string | null): EditingCellDraft {
  return {
    panel_id: panelId,
    phage_sample_id: '',
    phage_name: '',
    host_strain_id: null,
    host_name: '',
    host_species: '',
    assay_type: 'spot',
    spot_grade: '',
    lysis_score: 0,
    eop: null,
    plaque_diameter_mm: null,
    halo_diameter_mm: null,
    moi: null,
    replicate_index: 1,
    assay_date: '',
    operator: '',
    notes: '',
    growth_inhibition_pct: null,
    auc_ratio: null,
    od_curve: [],
  }
}

function triggerBrowserBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => {
    URL.revokeObjectURL(url)
  }, 1000)
}

export function useMatchingWorkspace() {
  const pinia = getActivePinia()
  const appStore = pinia ? useAppStore(pinia) : null
  const workflowBus = pinia ? useWorkflowBusStore(pinia) : null
  const confirmDialog = useConfirmDialog()

  const panels = ref<MatchingPanel[]>([])
  const activePanelId = ref<string | null>(null)
  const matrixData = ref<MatchingMatrixResponse | null>(null)
  const metric = ref<MatchingMetric>('lysis_score')
  const aggregation = ref<MatchingAggregation>('mean')
  const clusterRows = ref<boolean>(false)
  const clusterCols = ref<boolean>(false)
  const transposed = ref<boolean>(false)
  const hostSpeciesFilter = ref<string>('')
  const coverageReport = ref<CoverageReportResponse | null>(null)
  const genomicBridge = ref<PanelGenomicBridgeResponse | null>(null)
  const wetDryRows = ref<Array<Record<string, unknown>>>([])
  const loading = ref<boolean>(false)
  const assaysLoading = ref<boolean>(false)
  const coverageLoading = ref<boolean>(false)
  const assaysLoaded = ref<boolean>(false)
  const saving = ref<boolean>(false)
  const resolving = ref<boolean>(false)
  const loadedTabs = new Set<'matrix' | 'assays' | 'bridge'>()
  let workspaceEpoch = 0
  const selectedPhageIds = ref<string[]>([])
  const selectedHostIds = ref<string[]>([])
  const editingCell = ref<EditingCellDraft | null>(null)
  /** 打开抽屉时的原始读数，用于保存前提示「将覆盖旧值」 */
  const editingBaseline = ref<{ spot_grade: string; lysis_score: number; eop: number | null } | null>(null)
  const activeTab = ref<MatchingTabKey>('matrix')
  const designPrefillSeed = ref<ExperimentDesignSeed | null>(null)
  const resolveModalOpen = ref<boolean>(false)
  const resolveResult = ref<ResolveEntitiesResponse | null>(null)

  const assayDetailCache = new Map<string, MatchingAssayItem>()

  function notify(message: string, type: 'info' | 'success' | 'warning' | 'error' = 'info'): void {
    appStore?.showNotification(message, type)
  }

  const activePanel = computed<MatchingPanel | null>(() => {
    if (!activePanelId.value) return null
    return panels.value.find((p) => p.id === activePanelId.value) ?? null
  })

  const hasAssayData = computed<boolean>(() => {
    const matrix = matrixData.value
    if (!matrix) return false
    return matrix.assay_count > 0 && matrix.row_ids.length > 0 && matrix.col_ids.length > 0
  })

  const availableSpecies = computed<string[]>(() => {
    const groups = matrixData.value?.col_groups ?? []
    const unique = new Set<string>()
    for (const sp of groups) {
      const cleaned = sp.trim()
      if (cleaned) unique.add(cleaned)
    }
    return Array.from(unique).sort((a, b) => a.localeCompare(b))
  })

  const normalizedPhages = computed<NormalizedGenomicSample[]>(() => {
    const list = genomicBridge.value?.phages ?? []
    return list.map((item) => normalizeGenomicSample(item, 'phage'))
  })

  const normalizedHosts = computed<NormalizedGenomicSample[]>(() => {
    const list = genomicBridge.value?.hosts ?? []
    return list.map((item) => normalizeGenomicSample(item, 'host'))
  })

  const readinessById = computed<Record<string, NormalizedGenomicSample>>(() => {
    const map: Record<string, NormalizedGenomicSample> = {}
    for (const item of normalizedPhages.value) {
      map[item.sampleId] = item
    }
    for (const item of normalizedHosts.value) {
      map[item.sampleId] = item
    }
    return map
  })

  const assayListRows = computed<AssayListRow[]>(() => {
    const matrix = matrixData.value
    const cellLookup = new Map<string, { meta: MatchingMatrixCellMeta; hostId: string; hostSpecies: string }>()
    const rowsFromMatrix: AssayListRow[] = []

    if (matrix) {
      for (let r = 0; r < matrix.row_ids.length; r++) {
        const pid = matrix.row_ids[r] ?? ''
        const pName = matrix.row_labels[r] ?? pid
        const rowMetas = matrix.cell_meta[r] ?? []
        for (let c = 0; c < matrix.col_ids.length; c++) {
          const hid = matrix.col_ids[c] ?? ''
          const hName = matrix.col_labels[c] ?? hid
          const hSpecies = matrix.col_groups[c] ?? ''
          const meta = rowMetas[c]
          if (!meta || meta.count === 0) continue

          const pairKey = `${pid}::${hName}`
          cellLookup.set(pairKey, { meta, hostId: hid, hostSpecies: hSpecies })

          rowsFromMatrix.push({
            rowKey: meta.assay_ids[0] || pairKey,
            assayId: meta.assay_ids[0] || '',
            phageSampleId: pid,
            phageName: pName,
            hostStrainId: hid.startsWith('ext:') ? null : hid,
            hostName: hName,
            hostSpecies: hSpecies,
            spotGrade: meta.spot_grade ?? null,
            lysisScore: meta.lysis_score ?? null,
            eop: meta.eop ?? null,
            plaqueDiameterMm: meta.plaque_diameter_mm ?? null,
            haloDiameterMm: meta.halo_diameter_mm ?? null,
            growthInhibitionPct: meta.growth_inhibition_pct ?? null,
            aucRatio: meta.auc_ratio ?? null,
            moi: null,
            hasOdCurve: Boolean(
              meta.has_od_curve || meta.auc_ratio !== null || meta.growth_inhibition_pct !== null
            ),
            isVerified: true,
          })
        }
      }
    }

    if (wetDryRows.value.length === 0) {
      return rowsFromMatrix
    }

    return wetDryRows.value.map((raw, index) => {
      const pid = pickString(raw, 'phage_sample_id')
      const pName = pickString(raw, 'phage_name') || pid
      const hName = pickString(raw, 'host_name')
      const hId = pickString(raw, 'host_strain_id') || null
      const hSpecies = pickString(raw, 'host_species')
      const cellInfo = cellLookup.get(`${pid}::${hName}`)
      const assayId = cellInfo?.meta.assay_ids[0] || pickString(raw, 'assay_id', 'id')
      const cached = assayId ? assayDetailCache.get(assayId) : undefined

      const aucRatio = pickNumberOrNull(raw, 'auc_ratio') ?? cellInfo?.meta.auc_ratio ?? null
      const inhibPct =
        pickNumberOrNull(raw, 'growth_inhibition_pct') ?? cellInfo?.meta.growth_inhibition_pct ?? null
      const hasOd = Boolean(
        cellInfo?.meta.has_od_curve ||
          (cached?.od_curve && cached.od_curve.length > 0) ||
          aucRatio !== null ||
          inhibPct !== null
      )

      return {
        rowKey: assayId || `${pid}::${hName}::${index}`,
        assayId,
        phageSampleId: pid,
        phageName: pName,
        hostStrainId: hId,
        hostName: hName,
        hostSpecies: hSpecies || cellInfo?.hostSpecies || '',
        spotGrade: pickString(raw, 'spot_grade') || cellInfo?.meta.spot_grade || null,
        lysisScore: pickNumberOrNull(raw, 'lysis_score') ?? cellInfo?.meta.lysis_score ?? null,
        eop: pickNumberOrNull(raw, 'eop') ?? cellInfo?.meta.eop ?? null,
        plaqueDiameterMm:
          cached?.plaque_diameter_mm ?? cellInfo?.meta.plaque_diameter_mm ?? null,
        haloDiameterMm:
          cached?.halo_diameter_mm ?? cellInfo?.meta.halo_diameter_mm ?? null,
        growthInhibitionPct: inhibPct,
        aucRatio,
        moi: pickNumberOrNull(raw, 'moi'),
        hasOdCurve: hasOd,
        isVerified: true,
      }
    })
  })

  const assayBadgeCount = computed<number>(() => {
    if (assaysLoaded.value) {
      return assayListRows.value.length
    }
    return matrixData.value?.assay_count ?? activePanel.value?.assay_count ?? assayListRows.value.length
  })

  const selectedPhageArtifact = computed<ArtifactInput | null>(() => {
    if (selectedPhageIds.value.length === 0) return null
    const linked = selectedPhageIds.value.filter((id) => !id.startsWith('ext:'))
    const targetIds = linked.length > 0 ? linked : selectedPhageIds.value
    return {
      kind: 'sample_ids',
      label: `${activePanel.value?.name || '配型谱'} - 选中噬菌体 (${targetIds.length})`,
      sourceModule: 'biobank_matching',
      sampleIds: targetIds,
      metadata: {
        panelId: activePanelId.value,
        role: 'phage',
      },
    }
  })

  const selectedHostArtifact = computed<ArtifactInput | null>(() => {
    if (selectedHostIds.value.length === 0) return null
    const linked = selectedHostIds.value.filter((id) => !id.startsWith('ext:'))
    const targetIds = linked.length > 0 ? linked : selectedHostIds.value
    return {
      kind: 'sample_ids',
      label: `${activePanel.value?.name || '配型谱'} - 选中宿主菌 (${targetIds.length})`,
      sourceModule: 'biobank_matching',
      sampleIds: targetIds,
      metadata: {
        panelId: activePanelId.value,
        role: 'host',
      },
    }
  })

  let matrixReqSeq = 0
  let coverageReqSeq = 0

  async function refreshMatrixOnly(): Promise<void> {
    const bridge = getBridge()
    const epoch = workspaceEpoch
    const seq = ++matrixReqSeq
    try {
      const res = await bridge.getMatchingMatrix({
        panel_id: activePanelId.value,
        metric: metric.value,
        aggregation: aggregation.value,
        host_species: hostSpeciesFilter.value || null,
        cluster_rows: clusterRows.value,
        cluster_cols: clusterCols.value,
      })
      if (epoch !== workspaceEpoch || seq !== matrixReqSeq) return
      if (res && res.success !== false) {
        matrixData.value = res
      } else if (res?.error) {
        notify(`加载配型矩阵失败: ${res.error}`, 'error')
      }
    } catch (err) {
      if (epoch !== workspaceEpoch || seq !== matrixReqSeq) return
      logger.error('刷新配型矩阵异常', err)
      notify('加载配型矩阵时发生异常', 'error')
    }
  }

  async function refreshCoverageOnly(
    minLysisScore = 2,
    minEop = 0.01,
    hostSpecies = ''
  ): Promise<void> {
    const bridge = getBridge()
    const cleanSpecies = hostSpecies.trim()
    const epoch = workspaceEpoch
    const seq = ++coverageReqSeq
    coverageLoading.value = true
    try {
      const res = await bridge.getMatchingCoverage({
        panel_id: activePanelId.value,
        host_species: cleanSpecies || undefined,
        min_lysis_score: minLysisScore,
        min_eop: minEop,
      })
      if (epoch !== workspaceEpoch || seq !== coverageReqSeq) return
      if (res && res.success !== false) {
        coverageReport.value = res
        loadedTabs.add('bridge')
      }
    } catch (err) {
      if (epoch !== workspaceEpoch || seq !== coverageReqSeq) return
      logger.error('刷新覆盖度统计异常', err)
    } finally {
      if (epoch === workspaceEpoch && seq === coverageReqSeq) {
        coverageLoading.value = false
      }
    }
  }

  async function loadMatrixTabData(epoch: number): Promise<void> {
    const bridge = getBridge()
    const [matrixRes, bridgeRes] = await Promise.all([
      bridge.getMatchingMatrix({
        panel_id: activePanelId.value,
        metric: metric.value,
        aggregation: aggregation.value,
        host_species: hostSpeciesFilter.value || null,
        cluster_rows: clusterRows.value,
        cluster_cols: clusterCols.value,
      }),
      bridge.getMatchingGenomicBridge(activePanelId.value),
    ])
    if (epoch !== workspaceEpoch) return
    if (matrixRes && matrixRes.success !== false) {
      matrixData.value = matrixRes
    }
    if (bridgeRes && bridgeRes.success !== false) {
      genomicBridge.value = bridgeRes
    }
    loadedTabs.add('matrix')
  }

  async function loadAssayDetailsOnly(force = false): Promise<void> {
    if (!force && loadedTabs.has('assays')) return
    const bridge = getBridge()
    const epoch = workspaceEpoch
    assaysLoading.value = true
    try {
      const wetDryRes = await bridge.exportWetDryDataset({
        panel_id: activePanelId.value,
        fmt: 'json',
      })
      if (epoch !== workspaceEpoch) return
      if (wetDryRes && wetDryRes.success !== false && Array.isArray(wetDryRes.rows)) {
        wetDryRows.value = wetDryRes.rows
      } else {
        wetDryRows.value = []
      }
      loadedTabs.add('assays')
      assaysLoaded.value = true
    } catch (err) {
      logger.error('加载配型实验明细异常', err)
      notify('加载实验明细失败，请稍后重试', 'error')
    } finally {
      if (epoch === workspaceEpoch) {
        assaysLoading.value = false
      }
    }
  }

  async function loadBridgeTabData(force = false): Promise<void> {
    if (!force && loadedTabs.has('bridge')) return
    const bridge = getBridge()
    const epoch = workspaceEpoch
    coverageLoading.value = true
    try {
      const needsGenomic = !genomicBridge.value
      const [coverageRes, bridgeRes] = await Promise.all([
        bridge.getMatchingCoverage({
          panel_id: activePanelId.value,
        }),
        needsGenomic ? bridge.getMatchingGenomicBridge(activePanelId.value) : Promise.resolve(null),
      ])
      if (epoch !== workspaceEpoch) return
      if (coverageRes && coverageRes.success !== false) {
        coverageReport.value = coverageRes
      }
      if (bridgeRes && bridgeRes.success !== false) {
        genomicBridge.value = bridgeRes
      }
      loadedTabs.add('bridge')
    } catch (err) {
      logger.error('加载覆盖度与基因组关联异常', err)
      notify('加载覆盖度与基因组关联失败', 'error')
    } finally {
      if (epoch === workspaceEpoch) {
        coverageLoading.value = false
      }
    }
  }

  async function ensureTabDataLoaded(tab: MatchingTabKey): Promise<void> {
    const epoch = workspaceEpoch
    if (tab === 'matrix') {
      if (loadedTabs.has('matrix')) return
      loading.value = true
      try {
        await loadMatrixTabData(epoch)
      } catch (err) {
        logger.error('按需加载配型矩阵异常', err)
        notify('加载配型矩阵失败，请检查后端服务状态', 'error')
      } finally {
        if (epoch === workspaceEpoch) {
          loading.value = false
        }
      }
      return
    }
    if (tab === 'assays') {
      await loadAssayDetailsOnly(false)
      return
    }
    if (tab === 'bridge') {
      await loadBridgeTabData(false)
    }
  }

  async function refreshWorkspaceData(): Promise<void> {
    workspaceEpoch += 1
    const epoch = workspaceEpoch
    loadedTabs.clear()
    assaysLoaded.value = false
    wetDryRows.value = []
    coverageReport.value = null
    genomicBridge.value = null

    const tab = activeTab.value
    if (tab === 'design' || tab === 'reading') {
      return
    }

    loading.value = true
    try {
      if (tab === 'matrix') {
        await loadMatrixTabData(epoch)
      } else if (tab === 'assays') {
        await Promise.all([loadMatrixTabData(epoch), loadAssayDetailsOnly(true)])
      } else if (tab === 'bridge') {
        await Promise.all([loadMatrixTabData(epoch), loadBridgeTabData(true)])
      }
    } catch (err) {
      logger.error('加载配型工作台数据异常', err)
      notify('加载配型谱数据失败，请检查后端服务状态', 'error')
    } finally {
      if (epoch === workspaceEpoch) {
        loading.value = false
      }
    }
  }

  watch(activeTab, (tab) => {
    void ensureTabDataLoaded(tab)
  })

  async function reloadPanels(): Promise<void> {
    const bridge = getBridge()
    try {
      const res = await bridge.listMatchingPanels()
      const items = Array.isArray(res?.items) ? res.items : []
      panels.value = items
      if (!items.some((item) => item.id === activePanelId.value)) {
        activePanelId.value = items[0]?.id ?? null
      }
    } catch (err) {
      logger.error('刷新配型面板列表异常', err)
    }
  }

  async function initWorkspace(): Promise<void> {
    const bridge = getBridge()
    loading.value = true
    try {
      const panelsRes = await bridge.listMatchingPanels()
      const items = Array.isArray(panelsRes?.items) ? panelsRes.items : []
      panels.value = items
      if (items.length > 0 && !activePanelId.value) {
        activePanelId.value = items[0]?.id ?? null
      }
      await refreshWorkspaceData()
    } catch (err) {
      logger.error('初始化配型工作台失败', err)
      notify('初始化配型工作台失败', 'error')
    } finally {
      loading.value = false
    }
  }

  async function selectPanel(panelId: string | null): Promise<void> {
    activePanelId.value = panelId
    selectedPhageIds.value = []
    selectedHostIds.value = []
    const targetPanel = panelId ? panels.value.find((p) => p.id === panelId) : null
    if (targetPanel?.default_metric) {
      const m = targetPanel.default_metric as MatchingMetric
      if (
        m === 'lysis_score' ||
        m === 'eop' ||
        m === 'growth_inhibition_pct' ||
        m === 'auc_ratio' ||
        m === 'plaque_diameter_mm' ||
        m === 'halo_diameter_mm'
      ) {
        metric.value = m
      }
    }
    await refreshWorkspaceData()
  }

  async function updateActivePanelDescription(description: string): Promise<MatchingPanel | null> {
    const panel = activePanel.value
    if (!panel) return null
    const bridge = getBridge()
    saving.value = true
    try {
      const cleaned = description.trim()
      const res = await bridge.updateMatchingPanel(panel.id, {
        name: panel.name,
        description: cleaned,
        assay_method: panel.assay_method,
        default_metric: panel.default_metric,
      })
      if (res?.success === false) {
        notify(res.error || '更新面板说明失败', 'error')
        return null
      }
      const updatedItem: MatchingPanel = res?.item
        ? { ...panel, ...res.item }
        : { ...panel, description: cleaned }
      panels.value = panels.value.map((item) => (item.id === panel.id ? updatedItem : item))
      notify('面板说明已更新', 'success')
      return updatedItem
    } catch (err) {
      logger.error('更新面板说明异常', err)
      notify('更新面板说明失败', 'error')
      return null
    } finally {
      saving.value = false
    }
  }

  async function createPanel(payload: MatchingPanelPayload): Promise<MatchingPanel | null> {
    const name = payload.name.trim()
    if (!name) {
      notify('面板名称不能为空', 'warning')
      return null
    }
    const bridge = getBridge()
    saving.value = true
    try {
      const res = await bridge.createMatchingPanel({
        ...payload,
        name,
      })
      if (res?.success !== false && res?.item) {
        const listRes = await bridge.listMatchingPanels()
        panels.value = Array.isArray(listRes?.items) ? listRes.items : [...panels.value, res.item]
        activePanelId.value = res.item.id
        notify(`已创建配型面板「${res.item.name}」`, 'success')
        await refreshWorkspaceData()
        return res.item
      }
      notify(res?.error || '创建面板失败', 'error')
      return null
    } catch (err) {
      logger.error('创建面板异常', err)
      notify('创建面板失败', 'error')
      return null
    } finally {
      saving.value = false
    }
  }

  async function deleteActivePanel(): Promise<boolean> {
    const panel = activePanel.value
    if (!panel) return false
    const confirmed = await confirmDialog.confirm({
      title: '删除配型面板',
      message: `确定要删除配型面板「${panel.name}」吗？关联测定记录将解除面板绑定但保留原始台账。`,
      danger: true,
    })
    if (!confirmed) return false

    const bridge = getBridge()
    try {
      const res = await bridge.deleteMatchingPanel(panel.id, false)
      if (res?.success === false) {
        notify(res.error || '删除面板失败', 'error')
        return false
      }
      const listRes = await bridge.listMatchingPanels()
      panels.value = Array.isArray(listRes?.items) ? listRes.items : []
      activePanelId.value = panels.value[0]?.id ?? null
      notify(`已删除配型面板「${panel.name}」`, 'success')
      await refreshWorkspaceData()
      return true
    } catch (err) {
      logger.error('删除面板异常', err)
      notify('删除面板时发生异常', 'error')
      return false
    }
  }

  async function setMetric(nextMetric: MatchingMetric): Promise<void> {
    metric.value = nextMetric
    await refreshMatrixOnly()
  }

  async function setAggregation(nextAggregation: MatchingAggregation): Promise<void> {
    aggregation.value = nextAggregation
    await refreshMatrixOnly()
  }

  async function setHostSpeciesFilter(species: string): Promise<void> {
    hostSpeciesFilter.value = species
    await refreshMatrixOnly()
  }

  async function setClusterRows(enabled: boolean): Promise<void> {
    clusterRows.value = enabled
    await refreshMatrixOnly()
  }

  async function setClusterCols(enabled: boolean): Promise<void> {
    clusterCols.value = enabled
    await refreshMatrixOnly()
  }

  async function setDualClustering(enabled: boolean): Promise<void> {
    clusterRows.value = enabled
    clusterCols.value = enabled
    await refreshMatrixOnly()
  }

  async function setClusterMode(rows: boolean, cols: boolean): Promise<void> {
    clusterRows.value = rows
    clusterCols.value = cols
    await refreshMatrixOnly()
  }

  function setTransposed(enabled: boolean): void {
    transposed.value = enabled
  }

  function togglePhageSelection(phageId: string): void {
    if (selectedPhageIds.value.includes(phageId)) {
      selectedPhageIds.value = selectedPhageIds.value.filter((id) => id !== phageId)
    } else {
      selectedPhageIds.value = [...selectedPhageIds.value, phageId]
    }
  }

  function setSelectedPhageIds(ids: string[]): void {
    selectedPhageIds.value = Array.from(new Set(ids))
  }

  function toggleSelectAllPhages(checked: boolean): void {
    if (!checked) {
      selectedPhageIds.value = []
      return
    }
    const rowIds = matrixData.value?.row_ids ?? []
    selectedPhageIds.value = [...rowIds]
  }

  function toggleHostSelection(hostId: string): void {
    if (selectedHostIds.value.includes(hostId)) {
      selectedHostIds.value = selectedHostIds.value.filter((id) => id !== hostId)
    } else {
      selectedHostIds.value = [...selectedHostIds.value, hostId]
    }
  }

  function setSelectedHostIds(ids: string[]): void {
    selectedHostIds.value = Array.from(new Set(ids))
  }

  function toggleSelectAllHosts(checked: boolean): void {
    if (!checked) {
      selectedHostIds.value = []
      return
    }
    const colIds = matrixData.value?.col_ids ?? []
    selectedHostIds.value = [...colIds]
  }

  function openNewAssayDrawer(): void {
    editingBaseline.value = null
    editingCell.value = createDefaultDraft(activePanelId.value)
  }

  function openEditCellDrawer(rowIdx: number, colIdx: number): void {
    const matrix = matrixData.value
    if (!matrix) return
    const phageId = matrix.row_ids[rowIdx] ?? ''
    const phageName = matrix.row_labels[rowIdx] ?? phageId
    const hostId = matrix.col_ids[colIdx] ?? ''
    const hostName = matrix.col_labels[colIdx] ?? hostId
    const hostSpecies = matrix.col_groups[colIdx] ?? ''
    const meta = matrix.cell_meta[rowIdx]?.[colIdx]
    const assayId = meta?.assay_ids?.[0]
    const cached = assayId ? assayDetailCache.get(assayId) : undefined

    editingCell.value = {
      id: assayId,
      panel_id: activePanelId.value,
      phage_sample_id: phageId,
      phage_name: phageName,
      host_strain_id: hostId.startsWith('ext:') ? null : hostId,
      host_name: hostName,
      host_species: hostSpecies,
      assay_type: (cached?.assay_type as EditingCellDraft['assay_type']) || 'spot',
      spot_grade: cached?.spot_grade ?? meta?.spot_grade ?? '',
      lysis_score: cached?.lysis_score ?? meta?.lysis_score ?? 0,
      eop: cached?.eop ?? meta?.eop ?? null,
      plaque_diameter_mm: cached?.plaque_diameter_mm ?? meta?.plaque_diameter_mm ?? null,
      halo_diameter_mm: cached?.halo_diameter_mm ?? meta?.halo_diameter_mm ?? null,
      moi: cached?.moi ?? null,
      replicate_index: cached?.replicate_index ?? 1,
      assay_date: cached?.assay_date ?? '',
      operator: cached?.operator ?? '',
      notes: cached?.notes ?? '',
      growth_inhibition_pct: cached?.growth_inhibition_pct ?? meta?.growth_inhibition_pct ?? null,
      auc_ratio: cached?.auc_ratio ?? meta?.auc_ratio ?? null,
      od_curve: cached?.od_curve ? [...cached.od_curve] : [],
    }
    editingBaseline.value = assayId
      ? {
          spot_grade: cached?.spot_grade ?? meta?.spot_grade ?? '',
          lysis_score: cached?.lysis_score ?? meta?.lysis_score ?? 0,
          eop: cached?.eop ?? meta?.eop ?? null,
        }
      : null
  }

  function openAssayRowDrawer(row: AssayListRow): void {
    const cached = row.assayId ? assayDetailCache.get(row.assayId) : undefined
    editingCell.value = {
      id: row.assayId || undefined,
      panel_id: activePanelId.value,
      phage_sample_id: row.phageSampleId,
      phage_name: row.phageName,
      host_strain_id: row.hostStrainId,
      host_name: row.hostName,
      host_species: row.hostSpecies,
      assay_type: (cached?.assay_type as EditingCellDraft['assay_type']) || 'spot',
      spot_grade: cached?.spot_grade ?? row.spotGrade ?? '',
      lysis_score: cached?.lysis_score ?? row.lysisScore ?? 0,
      eop: cached?.eop ?? row.eop ?? null,
      plaque_diameter_mm: cached?.plaque_diameter_mm ?? row.plaqueDiameterMm ?? null,
      halo_diameter_mm: cached?.halo_diameter_mm ?? row.haloDiameterMm ?? null,
      moi: cached?.moi ?? row.moi ?? null,
      replicate_index: cached?.replicate_index ?? 1,
      assay_date: cached?.assay_date ?? '',
      operator: cached?.operator ?? '',
      notes: cached?.notes ?? '',
      growth_inhibition_pct: cached?.growth_inhibition_pct ?? row.growthInhibitionPct ?? null,
      auc_ratio: cached?.auc_ratio ?? row.aucRatio ?? null,
      od_curve: cached?.od_curve ? [...cached.od_curve] : [],
    }
    editingBaseline.value = row.assayId
      ? {
          spot_grade: cached?.spot_grade ?? row.spotGrade ?? '',
          lysis_score: cached?.lysis_score ?? row.lysisScore ?? 0,
          eop: cached?.eop ?? row.eop ?? null,
        }
      : null
  }

  function closeEditingDrawer(): void {
    editingCell.value = null
    editingBaseline.value = null
  }

  function buildBatchInputFromDraft(draft: EditingCellDraft): BatchAssayInput {
    const phageName = draft.phage_name.trim()
    const phageId = draft.phage_sample_id.trim() || (phageName ? `ext:${phageName}` : '')
    return {
      id: draft.id,
      panel_id: draft.panel_id ?? activePanelId.value,
      phage_sample_id: phageId,
      phage_name: phageName || null,
      host_strain_id: draft.host_strain_id || null,
      host_name: draft.host_name.trim(),
      host_species: draft.host_species.trim() || null,
      assay_type: draft.assay_type,
      spot_grade: draft.spot_grade.trim() || null,
      lysis_score: draft.lysis_score,
      eop: draft.eop,
      plaque_diameter_mm: draft.plaque_diameter_mm,
      halo_diameter_mm: draft.halo_diameter_mm,
      moi: draft.moi,
      replicate_index: draft.replicate_index,
      assay_date: draft.assay_date.trim() || null,
      operator: draft.operator.trim() || null,
      notes: draft.notes.trim() || null,
      source_type: 'manual',
    }
  }

  async function saveAssayCell(draft: EditingCellDraft): Promise<MatchingAssayItem | null> {
    if (!draft.phage_name.trim() && !draft.phage_sample_id.trim()) {
      notify('请填写噬菌体名称或样本 ID', 'warning')
      return null
    }
    if (!draft.host_name.trim()) {
      notify('请填写宿主菌名称', 'warning')
      return null
    }

    // 编辑已有记录且读数发生变化时，覆盖前提示用户
    if (draft.id && editingBaseline.value) {
      const base = editingBaseline.value
      const prevGrade = (base.spot_grade || '').trim()
      const nextGrade = (draft.spot_grade || '').trim()
      const prevScore = Number(base.lysis_score ?? 0)
      const nextScore = Number(draft.lysis_score ?? 0)
      const prevEop = base.eop ?? null
      const nextEop = draft.eop ?? null
      if (prevGrade !== nextGrade || prevScore !== nextScore || prevEop !== nextEop) {
        const changedParts = [
          `${prevGrade || '-'} → ${nextGrade || '-'}`,
          prevScore !== nextScore ? `评分 ${prevScore} → ${nextScore}` : '',
          prevEop !== nextEop ? `EOP ${prevEop ?? '空'} → ${nextEop ?? '空'}` : '',
        ].filter(Boolean)
        const confirmed = await confirmDialog.confirm({
          title: '覆盖已有读数',
          message: `${draft.phage_name || '噬菌体'} × ${draft.host_name || '宿主菌'} 已有读数，保存后将用新值覆盖旧值：\n${changedParts.join('；')}`,
          confirmText: '覆盖保存',
          cancelText: '取消',
          danger: true,
        })
        if (!confirmed) return null
      }
    }

    const bridge = getBridge()
    saving.value = true
    try {
      const res = await bridge.batchUpsertMatchingAssays({
        default_panel_id: activePanelId.value,
        items: [buildBatchInputFromDraft(draft)],
      })
      if (res?.success === false) {
        notify(res.error || '保存测定记录失败', 'error')
        return null
      }
      const savedItem = res?.items?.[0] ?? null
      if (savedItem) {
        assayDetailCache.set(savedItem.id, savedItem)
        editingCell.value = {
          ...draft,
          id: savedItem.id,
          phage_sample_id: savedItem.phage_sample_id,
          phage_name: savedItem.phage_name ?? draft.phage_name,
          lysis_score: savedItem.lysis_score,
          spot_grade: savedItem.spot_grade ?? draft.spot_grade,
        }
        editingBaseline.value = {
          spot_grade: savedItem.spot_grade ?? draft.spot_grade,
          lysis_score: savedItem.lysis_score,
          eop: savedItem.eop ?? null,
        }
      }
      notify('测定记录已保存', 'success')
      await refreshWorkspaceData()
      return savedItem
    } catch (err) {
      logger.error('保存测定记录异常', err)
      notify('保存测定记录失败', 'error')
      return null
    } finally {
      saving.value = false
    }
  }

  async function saveOdCurveForEditingCell(
    draft: EditingCellDraft,
    points: OdCurvePoint[]
  ): Promise<MatchingAssayItem | null> {
    if (points.length < 2) {
      notify('OD600 曲线至少需要 2 个有效时间点', 'warning')
      return null
    }

    let assayId = draft.id
    if (!assayId) {
      const saved = await saveAssayCell(draft)
      assayId = saved?.id
    }
    if (!assayId) return null

    const bridge = getBridge()
    saving.value = true
    try {
      const res = await bridge.saveAssayOdCurve({
        assay_id: assayId,
        points,
      })
      if (res?.success === false || !res?.item) {
        notify(res?.error || '保存 OD600 曲线失败', 'error')
        return null
      }

      const updated = res.item
      assayDetailCache.set(updated.id, updated)
      if (editingCell.value && editingCell.value.id === updated.id) {
        editingCell.value = {
          ...editingCell.value,
          auc_ratio: updated.auc_ratio ?? null,
          growth_inhibition_pct: updated.growth_inhibition_pct ?? null,
          od_curve: updated.od_curve ?? points,
        }
      }
      notify('OD600 生长曲线及抑制率计算已保存', 'success')
      await refreshWorkspaceData()
      return updated
    } catch (err) {
      logger.error('保存 OD600 曲线异常', err)
      notify('保存 OD600 曲线时发生异常', 'error')
      return null
    } finally {
      saving.value = false
    }
  }

  async function runResolveEntities(): Promise<void> {
    const bridge = getBridge()
    resolving.value = true
    try {
      const res = await bridge.resolveMatchingEntities(activePanelId.value)
      if (res?.success === false) {
        notify(res.error || '实体自动匹配失败', 'error')
        return
      }
      resolveResult.value = res
      resolveModalOpen.value = true
      if (res.auto_linked_count > 0) {
        notify(`已自动匹配回填 ${res.auto_linked_count} 条实体关联`, 'success')
        await refreshWorkspaceData()
      }
    } catch (err) {
      logger.error('实体解析异常', err)
      notify('实体自动解析失败', 'error')
    } finally {
      resolving.value = false
    }
  }

  async function autoCreateResolvedEntities(entities: AutoCreateEntityInput[]): Promise<void> {
    if (entities.length === 0) {
      notify('请先勾选需要补录档案的实体', 'warning')
      return
    }
    const bridge = getBridge()
    resolving.value = true
    try {
      const res = await bridge.autoCreateMissingEntities(entities)
      if (res?.success === false) {
        notify(res.error || '补录档案失败', 'error')
        return
      }
      notify(
        `已补录 ${res.created_count} 个实体档案，并关联 ${res.linked_assay_count} 条测定记录`,
        'success'
      )
      resolveModalOpen.value = false
      await refreshWorkspaceData()
    } catch (err) {
      logger.error('补录档案异常', err)
      notify('补录档案并关联时发生异常', 'error')
    } finally {
      resolving.value = false
    }
  }

  async function downloadWetDryDataset(fmt: 'json' | 'tsv' | 'csv'): Promise<void> {
    const bridge = getBridge()
    try {
      const res = await bridge.exportWetDryDataset({
        panel_id: activePanelId.value,
        fmt,
      })
      if (res?.success === false) {
        notify(res.error || '导出干湿宽表失败', 'error')
        return
      }

      let content = ''
      let mimeType = 'application/json;charset=utf-8'
      if (fmt === 'json') {
        content = JSON.stringify(res, null, 2)
      } else {
        content = typeof res?.text === 'string' ? res.text : ''
        mimeType =
          fmt === 'tsv'
            ? 'text/tab-separated-values;charset=utf-8'
            : 'text/csv;charset=utf-8'
      }

      if (!content) {
        notify('当前面板暂无可导出的干湿联动数据', 'warning')
        return
      }

      const blob = new Blob([content], { type: mimeType })
      triggerBrowserBlobDownload(blob, `wet_dry_dataset.${fmt}`)
      notify(`已导出 wet_dry_dataset.${fmt}`, 'success')
    } catch (err) {
      logger.error('导出干湿宽表异常', err)
      notify('导出干湿联动宽表失败', 'error')
    }
  }

  function sendToExperimentDesign(seed: Omit<ExperimentDesignSeed, 'nonce'>): void {
    designPrefillSeed.value = {
      ...seed,
      nonce: Date.now() + Math.floor(Math.random() * 1000),
    }
    activeTab.value = 'design'
  }

  function clearDesignPrefillSeed(): void {
    designPrefillSeed.value = null
  }

  function sendMatrixToFigureStudio(): void {
    const matrix = matrixData.value
    if (!matrix || !matrix.matrix_csv) {
      notify('当前暂无矩阵数据，无法发送至 Figure Studio', 'warning')
      return
    }
    if (!workflowBus) {
      notify('工作流总线未初始化', 'error')
      return
    }
    const label = activePanel.value ? `${activePanel.value.name} (${metric.value})` : `配型宿主谱 (${metric.value})`
    workflowBus.dispatchTo('studio_host_matrix', {
      kind: 'host_matrix',
      matrixCsv: matrix.matrix_csv,
      label,
      sourceModule: 'biobank_matching',
      metadata: {
        colGroups: matrix.col_groups,
        metric: metric.value,
        rowNewick: matrix.row_newick,
        colNewick: matrix.col_newick,
        panelDescription: activePanel.value?.description?.trim() || undefined,
      },
    })
    notify(`已将「${label}」发送至 Figure Studio 宿主谱矩阵`, 'success')
  }

  return {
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
    wetDryRows,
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
    refreshMatrixOnly,
    refreshCoverageOnly,
    selectPanel,
    createPanel,
    updateActivePanelDescription,
    deleteActivePanel,
    setMetric,
    setAggregation,
    setHostSpeciesFilter,
    setClusterRows,
    setClusterCols,
    setDualClustering,
    setClusterMode,
    setTransposed,
    togglePhageSelection,
    setSelectedPhageIds,
    toggleSelectAllPhages,
    toggleHostSelection,
    setSelectedHostIds,
    toggleSelectAllHosts,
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
  }
}
