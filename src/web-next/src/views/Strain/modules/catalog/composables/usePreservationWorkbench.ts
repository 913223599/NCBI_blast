/**
 * usePreservationWorkbench - 新规则菌株批量保藏工作台核心状态与交互协调
 */
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { getBridge } from '../../../../../bridge'
import type { BiobankConnectorRecord } from '../../../../../bridge/domains/biobankConnectors'
import type {
  FreezerBindingOption,
  GenusRuleItem,
  LabelPrintPayload,
  ManualPhysicalBindingSpec,
  PhysicalBoxBinding,
  PreservationBatchRecord,
  PreservationCommitResponse,
  PreservationDraftInput,
  PreservationPlanItem,
} from '../../../../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../../../../stores/app'
import { useStrainStore, type PreservationDraftItem } from '../../../../../stores/strain'
import { recordSampleAnalysisLink } from '../../../../../utils/analysisLinkRecorder'
import { createLogger } from '../../../../../utils/logger'

const log = createLogger('PreservationWorkbench')

export type WorkbenchTab = 'plan' | 'batches'
type PreservationQueueDraft = PreservationDraftItem & { country?: string; notes?: string }

export function usePreservationWorkbench(openGetter: () => boolean) {
  const strainStore = useStrainStore()
  const appStore = useAppStore()
  let router: ReturnType<typeof useRouter> | undefined
  try {
    router = useRouter()
  } catch {
    router = undefined
  }

  const activeTab = ref<WorkbenchTab>('plan')
  const loadingPlan = ref(false)
  const committing = ref(false)
  const loadingBatches = ref(false)
  const retryingBatchId = ref('')

  const connectors = ref<BiobankConnectorRecord[]>([])
  const selectedConnectorId = ref<string>('')
  const syncToRemote = ref(true)
  const refreshRemoteBeforePlan = ref(false)
  const remoteRefreshed = ref(false)
  const remoteWarning = ref<string | null>(null)

  const rules = ref<GenusRuleItem[]>([])
  const plannedItems = ref<PreservationPlanItem[]>([])
  const freezerOptions = ref<FreezerBindingOption[]>([])
  const boxBindings = ref<PhysicalBoxBinding[]>([])
  const manualPhysicalBindings = ref<Record<string, ManualPhysicalBindingSpec>>({})
  const lastCommitResult = ref<PreservationCommitResponse | null>(null)
  const batches = ref<PreservationBatchRecord[]>([])

  const hasPhysicalConflict = computed(() =>
    boxBindings.value.some((binding) => Boolean(binding.physical_conflict))
  )

  // 批量公共填充参数
  const batchDefaults = reactive({
    source_flag: '-',
    storage_date: new Date().toISOString().slice(0, 10),
    country: '',
    source: '',
    host: '',
    growth_temp: '',
  })

  // 手工新增条目的输入状态
  const manualForm = reactive({
    original_code: '',
    species_cn: '',
    species_latin: '',
    source_flag: '-',
    country: '',
    source: '',
    host: '',
  })

  // 新属码登记表单状态
  const newGenusForm = reactive({
    visible: false,
    targetIndex: -1,
    genus_code: '',
    genus_cn: '',
    genus_latin: '',
    species_cn: '',
    species_latin: '',
    sheet_name: '',
    formula_note: '',
    conflict: false,
    needs_manual_genus: false,
    suggesting: false,
    saving: false,
  })

  const strainConnectors = computed(() =>
    connectors.value.filter((c) => c.enabled && c.target_type === 'strain_records')
  )

  function _toDraftInputsFromPlanned(): PreservationDraftInput[] {
    return plannedItems.value.map((item) => ({
      source_module: item.source_module,
      original_code: item.original_code,
      species_cn: item.species_cn,
      species_latin: item.species_latin,
      species: item.species,
      genus_code: item.genus_code,
      source_flag: item.source_flag,
      storage_date: item.storage_date,
      country: item.country,
      source: item.source,
      host: item.host,
      notes: item.notes,
      virulence_genes: item.virulence_genes,
      growth_temp: item.growth_temp,
      selective_plate1: item.selective_plate1,
      selective_plate2: item.selective_plate2,
      oxidase_test: item.oxidase_test,
      catalase_test: item.catalase_test,
      is_verified: item.is_verified,
      is_sequenced: item.is_sequenced,
      is_amplification_host: item.is_amplification_host,
      can_be_lysed: item.can_be_lysed,
      lytic_phage_ids: item.lytic_phage_ids,
      commercial_product_lysis_test: item.commercial_product_lysis_test,
      accession: item.accession,
      sequence: item.sequence,
    }))
  }

  async function loadConnectorsAndRules(): Promise<void> {
    try {
      const [connRes, ruleRes] = await Promise.all([
        getBridge().listBiobankConnectors(),
        getBridge().listGenusRules(),
      ])
      connectors.value = Array.isArray(connRes?.connectors) ? connRes.connectors : []
      if (!selectedConnectorId.value && strainConnectors.value.length > 0) {
        selectedConnectorId.value = strainConnectors.value[0]!.id
      }
      rules.value = Array.isArray(ruleRes?.rules) ? ruleRes.rules : []
    } catch (err) {
      log.warn('加载菌株库连接器或属码规则失败:', err)
    }
  }

  async function runPlan(
    explicitInputs?: PreservationDraftInput[],
    forceRemoteRefresh?: boolean
  ): Promise<void> {
    const inputs = explicitInputs ?? _toDraftInputsFromPlanned()
    if (inputs.length === 0) {
      plannedItems.value = []
      boxBindings.value = []
      manualPhysicalBindings.value = {}
      return
    }
    loadingPlan.value = true
    remoteWarning.value = null
    try {
      const res = await getBridge().planBiobankPreservation({
        connector_id: selectedConnectorId.value || null,
        refresh_remote: forceRemoteRefresh ?? refreshRemoteBeforePlan.value,
        items: inputs,
        physical_bindings: manualPhysicalBindings.value,
      })
      if (res?.error) {
        appStore.showNotification(`编号预检失败: ${res.error}`, 'error')
        return
      }
      if (res.connector_id && !selectedConnectorId.value) {
        selectedConnectorId.value = res.connector_id
      }
      remoteRefreshed.value = Boolean(res.remote_refreshed)
      remoteWarning.value = res.remote_warning ?? null
      rules.value = Array.isArray(res.rules) ? res.rules : rules.value
      plannedItems.value = Array.isArray(res.items) ? res.items : []
      if (Array.isArray(res.freezer_options)) {
        freezerOptions.value = res.freezer_options
      }
      const nextBindings = Array.isArray(res.box_bindings) ? res.box_bindings : []
      boxBindings.value = nextBindings
      if (nextBindings.length > 0) {
        const activeCodes = new Set(nextBindings.map((b) => b.logical_box_code))
        const pruned: Record<string, ManualPhysicalBindingSpec> = {}
        for (const [code, spec] of Object.entries(manualPhysicalBindings.value)) {
          if (activeCodes.has(code)) {
            pruned[code] = spec
          }
        }
        manualPhysicalBindings.value = pruned
      }
    } catch (err) {
      appStore.showNotification(`编号预检异常: ${String(err)}`, 'error')
    } finally {
      loadingPlan.value = false
    }
  }

  async function updateBoxBinding(
    logicalBoxCode: string,
    spec: ManualPhysicalBindingSpec
  ): Promise<void> {
    const cleanCode = String(logicalBoxCode || '').trim()
    if (!cleanCode) return
    manualPhysicalBindings.value = {
      ...manualPhysicalBindings.value,
      [cleanCode]: { ...spec },
    }
    await runPlan(undefined, false)
  }

  async function syncQueueAndInitPlan(): Promise<void> {
    await loadConnectorsAndRules()
    if (strainStore.preservationQueue.length > 0) {
      const inputs: PreservationDraftInput[] = strainStore.preservationQueue.map((q) => {
        const qExtra = q as PreservationQueueDraft
        return {
          source_module: q.source_module,
          original_code: q.original_code,
          species_cn: q.species_cn,
          species_latin: q.species_latin,
          species: q.species,
          genus_code: q.genus_code,
          source_flag: q.source_flag || batchDefaults.source_flag,
          storage_date: q.storage_date || batchDefaults.storage_date,
          country: qExtra.country || batchDefaults.country,
          source: q.source || batchDefaults.source,
          host: q.host || batchDefaults.host,
          notes: qExtra.notes || '',
          growth_temp: q.growth_temp || batchDefaults.growth_temp,
          accession: q.accession,
          sequence: q.sequence,
        }
      })
      await runPlan(inputs, refreshRemoteBeforePlan.value)
    }
  }

  function applyBatchDefaults(): void {
    plannedItems.value = plannedItems.value.map((item) => ({
      ...item,
      source_flag: batchDefaults.source_flag || item.source_flag,
      storage_date: batchDefaults.storage_date || item.storage_date,
      country: batchDefaults.country.trim() ? batchDefaults.country.trim() : item.country,
      source: batchDefaults.source.trim() ? batchDefaults.source.trim() : item.source,
      host: batchDefaults.host.trim() ? batchDefaults.host.trim() : item.host,
      growth_temp: batchDefaults.growth_temp.trim() ? batchDefaults.growth_temp.trim() : item.growth_temp,
    }))
    appStore.showNotification('已将公共保藏参数应用到全部待保藏行', 'info')
  }

  async function addManualDraft(): Promise<void> {
    const cn = manualForm.species_cn.trim()
    const latin = manualForm.species_latin.trim()
    const orig = manualForm.original_code.trim()
    if (!cn && !latin) {
      appStore.showNotification('请至少填写中文物种名或拉丁物种名', 'warning')
      return
    }
    const draft: PreservationDraftInput = {
      source_module: 'manual',
      original_code: orig,
      species_cn: cn,
      species_latin: latin,
      species: cn || latin,
      source_flag: manualForm.source_flag || batchDefaults.source_flag,
      storage_date: batchDefaults.storage_date,
      country: manualForm.country.trim() || batchDefaults.country,
      source: manualForm.source.trim() || batchDefaults.source,
      host: manualForm.host.trim() || batchDefaults.host,
      growth_temp: batchDefaults.growth_temp,
    }
    strainStore.enqueuePreservationDrafts([draft])
    manualForm.original_code = ''
    manualForm.species_cn = ''
    manualForm.species_latin = ''
    const nextInputs = [..._toDraftInputsFromPlanned(), draft]
    await runPlan(nextInputs, false)
  }

  async function removePlannedItem(idx: number): Promise<void> {
    const nextInputs = _toDraftInputsFromPlanned().filter((_, i) => i !== idx)
    strainStore.removePreservationDraft(idx)
    await runPlan(nextInputs, false)
  }

  async function handleGenusCodeChange(idx: number, nextCode: string): Promise<void> {
    const inputs = _toDraftInputsFromPlanned()
    if (inputs[idx]) {
      inputs[idx]!.genus_code = nextCode
    }
    await runPlan(inputs, false)
  }

  async function refreshSuggestedGenusCode(): Promise<void> {
    const bridge = getBridge()
    if (typeof bridge.suggestGenusCode !== 'function') return
    newGenusForm.suggesting = true
    try {
      const res = await bridge.suggestGenusCode({
        genus_cn: newGenusForm.genus_cn.trim(),
        genus_latin: newGenusForm.genus_latin.trim(),
        species_cn: newGenusForm.species_cn.trim(),
        species_latin: newGenusForm.species_latin.trim(),
      })
      if (res?.genus_cn && (!newGenusForm.genus_cn.trim() || res.dict_matched)) {
        newGenusForm.genus_cn = res.genus_cn
      }
      if (res?.genus_latin && (!newGenusForm.genus_latin.trim() || res.dict_matched)) {
        newGenusForm.genus_latin = res.genus_latin
      }
      const prevCode = newGenusForm.genus_code
      if (res?.suggested_code) {
        newGenusForm.genus_code = res.suggested_code
        if (!newGenusForm.sheet_name.trim() || newGenusForm.sheet_name === prevCode) {
          newGenusForm.sheet_name = res.suggested_code
        }
      }
      newGenusForm.formula_note = res?.formula_note || ''
      newGenusForm.conflict = Boolean(res?.conflict)
      newGenusForm.needs_manual_genus = Boolean(res?.needs_manual_genus)
    } catch (err) {
      log.warn('属码建议刷新失败:', err)
    } finally {
      newGenusForm.suggesting = false
    }
  }

  async function openNewGenusCreator(idx: number): Promise<void> {
    const item = plannedItems.value[idx]
    if (!item) return
    newGenusForm.targetIndex = idx
    newGenusForm.species_cn = item.species_cn || ''
    newGenusForm.species_latin = item.species_latin || ''
    newGenusForm.genus_cn = ''
    newGenusForm.genus_latin = ''
    newGenusForm.genus_code = ''
    newGenusForm.sheet_name = ''
    newGenusForm.formula_note = ''
    newGenusForm.conflict = false
    newGenusForm.needs_manual_genus = false
    if (item.suggested_rule) {
      newGenusForm.genus_cn = item.suggested_rule.genus_cn || ''
      newGenusForm.genus_latin = item.suggested_rule.genus_latin || ''
      newGenusForm.genus_code = item.suggested_rule.suggested_code || ''
      newGenusForm.sheet_name = item.suggested_rule.suggested_code || ''
      newGenusForm.formula_note = item.suggested_rule.formula_note || ''
      newGenusForm.conflict = Boolean(item.suggested_rule.conflict)
      newGenusForm.needs_manual_genus = Boolean(item.suggested_rule.needs_manual_genus)
    } else {
      await refreshSuggestedGenusCode()
    }
    newGenusForm.visible = true
  }

  async function saveNewGenusAndReplan(): Promise<void> {
    const code = newGenusForm.genus_code.trim().toUpperCase()
    if (!code || !newGenusForm.genus_cn.trim()) {
      appStore.showNotification('属码与中文属名均不能为空', 'warning')
      return
    }
    newGenusForm.saving = true
    try {
      const res = await getBridge().upsertGenusRule({
        genus_code: code,
        genus_cn: newGenusForm.genus_cn.trim(),
        genus_latin: newGenusForm.genus_latin.trim(),
        sheet_name: newGenusForm.sheet_name.trim() || code,
      })
      if (res?.error) {
        appStore.showNotification(`登记新属失败: ${res.error}`, 'error')
        return
      }
      newGenusForm.visible = false
      const inputs = _toDraftInputsFromPlanned()
      if (newGenusForm.targetIndex >= 0 && inputs[newGenusForm.targetIndex]) {
        inputs[newGenusForm.targetIndex]!.genus_code = code
      }
      await runPlan(inputs, false)
      appStore.showNotification(`已登记新属码 ${code} 并重新分配编号`, 'success')
    } finally {
      newGenusForm.saving = false
    }
  }

  async function commitPreservation(): Promise<void> {
    if (plannedItems.value.length === 0) {
      appStore.showNotification('暂无可保藏的菌株条目', 'warning')
      return
    }
    if (hasPhysicalConflict.value) {
      appStore.showNotification('存在物理冰箱孔位冲突，请调整物理映射或改用仅逻辑入库', 'warning')
      return
    }
    committing.value = true
    try {
      const primarySource = plannedItems.value[0]?.source_module || 'manual'
      const res = await getBridge().commitBiobankPreservation({
        connector_id: selectedConnectorId.value || null,
        source_module: primarySource,
        sync_to_remote: syncToRemote.value,
        items: plannedItems.value,
        physical_bindings: manualPhysicalBindings.value,
      })
      if (res?.error || !res?.batch) {
        appStore.showNotification(`保藏提交失败: ${res?.error || '未知错误'}`, 'error')
        return
      }
      lastCommitResult.value = res
      strainStore.clearPreservationQueue()
      plannedItems.value = []
      boxBindings.value = []
      manualPhysicalBindings.value = {}
      await Promise.all([loadBatches(), strainStore.initFromDatabase(true)])

      const blastLinkTasks = (res.items ?? [])
        .filter(
          (item) =>
            item.source_module === 'blast' &&
            typeof item.record_id === 'string' &&
            item.record_id.trim().length > 0
        )
        .map((item) =>
          recordSampleAnalysisLink({
            sampleId: item.record_id,
            module: 'blast',
            taskId: `preservation_blast_${res.batch!.id}_${item.sample_code || item.index}`,
            taskName: item.sample_code ? `BLAST 保藏入库 (${item.sample_code})` : 'BLAST 保藏入库',
            status: 'completed',
            metadata: {
              batch_id: res.batch!.id,
              sample_code: item.sample_code,
              original_code: item.original_code,
              accession: item.accession,
              species: item.species_cn || item.species_latin || item.species,
            },
          })
        )
      if (blastLinkTasks.length > 0) {
        void Promise.allSettled(blastLinkTasks)
      }

      if (res.batch.status === 'remote_synced') {
        appStore.showNotification(
          `保藏完成：本地入库 ${res.batch.total_items} 株，已同步写回并校验远端表格。`,
          'success'
        )
      } else if (res.batch.status === 'remote_failed') {
        appStore.showNotification(
          `本地已保存 ${res.batch.total_items} 株，远端自动写回失败，可点重试或复制 TSV。`,
          'warning'
        )
      } else {
        appStore.showNotification(`本地保藏成功：已入库 ${res.batch.total_items} 株菌株。`, 'success')
      }
    } finally {
      committing.value = false
    }
  }

  function launchCommitTour(): void {
    const stops = lastCommitResult.value?.physical_tour_stops
    if (!stops || stops.length === 0) return
    strainStore.requestLocateIn3D({
      mode: 'batch_tour',
      stops,
      title: '刚入库菌株 3D 巡览',
    })
    strainStore.closePreservationWorkbench()
    if (router && typeof router.push === 'function') {
      void router.push('/strain/storage')
    }
  }

  async function loadBatches(): Promise<void> {
    loadingBatches.value = true
    try {
      const res = await getBridge().listPreservationBatches(30)
      batches.value = Array.isArray(res?.batches) ? res.batches : []
    } finally {
      loadingBatches.value = false
    }
  }

  async function retryRemoteSync(batchId: string): Promise<void> {
    retryingBatchId.value = batchId
    try {
      const res = await getBridge().retryPreservationRemoteSync(batchId)
      if (res?.error) {
        appStore.showNotification(`重试远端同步失败: ${res.error}`, 'error')
        return
      }
      if (lastCommitResult.value?.batch?.id === batchId) {
        lastCommitResult.value = res
      }
      await loadBatches()
      if (res.batch?.status === 'remote_synced') {
        appStore.showNotification('已成功补写远端共享表格并完成二次核验', 'success')
      } else {
        appStore.showNotification(res.remote_result?.message || '远端同步仍未完成', 'warning')
      }
    } finally {
      retryingBatchId.value = ''
    }
  }

  async function copySheetTsv(sheetName: string, tsvText: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(tsvText)
      appStore.showNotification(`已复制分表「${sheetName}」标准 TSV 行，可直接粘贴到在线表格`, 'success')
    } catch (err) {
      appStore.showNotification(`复制失败，请手动复制文本 (${String(err)})`, 'warning')
    }
  }

  function downloadPrintPayloadJson(payload: LabelPrintPayload): void {
    const content = JSON.stringify(payload, null, 2)
    const blob = new Blob([content], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `LabelPrint_${payload.batch_id}.json`
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    appStore.showNotification('已导出 3 管标签打印 JSON', 'success')
  }

  async function exportBatchPrintPayload(batchId: string): Promise<void> {
    const payload = await getBridge().getPreservationPrintPayload(batchId)
    if (payload?.error || !Array.isArray(payload?.jobs)) {
      appStore.showNotification(`获取标签打印数据失败: ${payload?.error || '无任务数据'}`, 'error')
      return
    }
    downloadPrintPayloadJson(payload)
  }

  watch(
    openGetter,
    async (isOpen) => {
      if (isOpen) {
        activeTab.value = 'plan'
        lastCommitResult.value = null
        boxBindings.value = []
        manualPhysicalBindings.value = {}
        await syncQueueAndInitPlan()
        await loadBatches()
      }
    },
    { immediate: true }
  )

  return {
    strainStore,
    activeTab,
    loadingPlan,
    committing,
    loadingBatches,
    retryingBatchId,
    strainConnectors,
    selectedConnectorId,
    syncToRemote,
    refreshRemoteBeforePlan,
    remoteRefreshed,
    remoteWarning,
    rules,
    plannedItems,
    freezerOptions,
    boxBindings,
    manualPhysicalBindings,
    hasPhysicalConflict,
    lastCommitResult,
    batches,
    batchDefaults,
    manualForm,
    newGenusForm,
    runPlan,
    updateBoxBinding,
    applyBatchDefaults,
    addManualDraft,
    removePlannedItem,
    handleGenusCodeChange,
    openNewGenusCreator,
    refreshSuggestedGenusCode,
    saveNewGenusAndReplan,
    commitPreservation,
    launchCommitTour,
    loadBatches,
    retryRemoteSync,
    copySheetTsv,
    downloadPrintPayloadJson,
    exportBatchPrintPayload,
  }
}
