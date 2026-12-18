/**
 * usePhageDiscovery - 前噬菌体与噬菌体智能发现工作台 Composable
 * 底层队列同步、日志裁剪与定时兜底轮询统一委托 useTaskQueueWorkbench。
 */
import { ref, type Ref } from 'vue'
import { getBridge, onEvent } from '../../../../../bridge/electron-bridge'
import { useTaskQueueWorkbench } from '../../../../../composables/useTaskQueueWorkbench'
import { createLogger } from '../../../../../utils/logger'
import { notifyUser } from '../../../../../utils/notify'
import type {
  PhageBatchSubmitPayload,
  PhageCapabilities,
  PhageContigInspectItem,
  PhageContigOverlayData,
  PhageLogItem,
  PhageQueueSnapshot,
  PhageScanForm,
  PhageScanResultPayload,
  PhageTaskRecord,
} from '../types'

const log = createLogger('PhageDiscovery')

function formatNowTime(): string {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`
}

interface PhageWsEventData {
  task_id?: string
  progress?: number
  message?: string
  status?: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
  line?: string
  level?: string
  error?: string
}

const DEFAULT_QUEUE_SNAPSHOT: PhageQueueSnapshot = {
  max_workers: 1,
  running: [],
  queued: [],
  running_count: 0,
  queued_count: 0,
}

export function usePhageDiscovery() {
  const bridge = getBridge()

  const capabilities = ref<PhageCapabilities | null>(null)
  const errorMsg = ref<string>('')
  const isCapabilitiesLoading = ref<boolean>(false)
  const isInspecting = ref<boolean>(false)

  const inspectedContigs = ref<PhageContigInspectItem[]>([])
  const inspectTotalBp = ref<number>(0)
  const selectedContigIds = ref<string[]>([])

  function extractPhageQueueState(snap: PhageQueueSnapshot) {
    const runningIds = snap.running || []
    const waitingMap = new Map<string, number>()
    if (Array.isArray(snap.waiting_tasks) && snap.waiting_tasks.length > 0) {
      snap.waiting_tasks.forEach((w, idx) => {
        waitingMap.set(w.task_id, typeof w.position === 'number' ? w.position : idx + 1)
      })
    } else {
      ; (snap.queued || []).forEach((tid, idx) => {
        waitingMap.set(tid, idx + 1)
      })
    }
    return { runningIds, waitingMap }
  }

  const wb = useTaskQueueWorkbench<PhageTaskRecord, PhageQueueSnapshot, PhageScanResultPayload, PhageLogItem>({
    getTaskId: (t) => t.task_id,
    getTaskStatus: (t) => t.status,
    getTaskProgress: (t) => t.progress || 0,
    initialQueueStatus: { ...DEFAULT_QUEUE_SNAPSHOT },
    extractQueueState: extractPhageQueueState,
    applyTaskQueueState: (task, state, position) => {
      if (state === 'running') {
        task.status = 'running'
        delete task.queue_position
      } else {
        const pos = position ?? 1
        task.status = 'queued'
        task.queue_position = pos
        task.current_step = `排队等待中 (#${pos})`
      }
    },
    applyTaskHeal: (task, matched, targetState) => {
      Object.assign(task, matched)
      if (targetState === 'terminal') {
        task.status = matched.status
      }
    },
    isQueueBusyFn: (q, tasks) => {
      const snap = q || DEFAULT_QUEUE_SNAPSHOT
      return (
        Boolean(snap.is_busy || snap.paused || snap.is_paused) ||
        snap.running_count > 0 ||
        snap.queued_count > 0 ||
        tasks.some((t) => ['running', 'queued', 'pending'].includes(t.status))
      )
    },
    fetchHistoryAndQueue: async () => {
      const [histRes, snap] = await Promise.all([
        bridge.get_phage_discovery_history(100).catch((err: unknown) => {
          log.error('加载历史记录失败:', err)
          return null
        }),
        bridge.get_phage_discovery_queue_status().catch((err: unknown) => {
          log.error('拉取队列状态失败:', err)
          return null
        }),
      ])
      const tasks: PhageTaskRecord[] | undefined = Array.isArray(histRes?.tasks)
        ? histRes.tasks
        : undefined
      const queue = (snap as PhageQueueSnapshot | null) || undefined
      if (tasks && queue) {
        const { runningIds, waitingMap } = extractPhageQueueState(queue)
        const runningSet = new Set(runningIds)
        tasks.forEach((item) => {
          if (runningSet.has(item.task_id) && item.status === 'queued') {
            item.status = 'running'
          } else if (waitingMap.has(item.task_id) && item.status === 'queued') {
            item.queue_position = waitingMap.get(item.task_id)
          }
        })
      }
      return { tasks, queue }
    },
    subscribeEvent: onEvent,
    pollIntervalMs: 2500,
    maxLogs: 300,
    onMountInit: async (ctx) => {
      await Promise.all([loadCapabilities(), ctx.fetchHistory()])
    },
    onWsEvent: (eventType, data, ctx) => {
      if (eventType === 'phage_discovery_queue_update' && data && typeof data === 'object') {
        ctx.syncQueueSnapshot(data as PhageQueueSnapshot)
        return
      }
      if (!data || typeof data !== 'object') return
      const payload = data as PhageWsEventData
      if (!payload.task_id) return

      const activeId = ctx.currentTask.value?.task_id
      if (eventType === 'phage_discovery_progress') {
        const targetInHist = ctx.historyTasks.value.find((t) => t.task_id === payload.task_id)
        if (targetInHist && !ctx.isTerminal(targetInHist.status)) {
          if (typeof payload.progress === 'number' && payload.progress >= 0) {
            targetInHist.progress = Math.max(targetInHist.progress || 0, payload.progress)
          }
          if (payload.message) targetInHist.current_step = payload.message
          if (payload.status) targetInHist.status = payload.status
        }
        if (activeId === payload.task_id && ctx.currentTask.value && !ctx.isTerminal(ctx.currentTask.value.status)) {
          if (typeof payload.progress === 'number' && payload.progress >= 0) {
            ctx.currentTask.value.progress = Math.max(ctx.currentTask.value.progress || 0, payload.progress)
          }
          if (payload.message) ctx.currentTask.value.current_step = payload.message
          if (payload.status) ctx.currentTask.value.status = payload.status
        }
      } else if (eventType === 'phage_discovery_log') {
        if (activeId === payload.task_id) {
          ctx.markTaskRunningOnLog(payload.task_id)
          ctx.appendLog({
            time: formatNowTime(),
            line: String(payload.line || ''),
            level: String(payload.level || 'info'),
          })
        }
      } else if (eventType === 'phage_discovery_done') {
        void ctx.fetchHistory()
        if (activeId === payload.task_id) {
          void loadTaskResult(payload.task_id)
        }
      } else if (eventType === 'phage_discovery_error') {
        void ctx.fetchHistory()
        if (activeId === payload.task_id && ctx.currentTask.value) {
          ctx.currentTask.value.status = payload.status || 'failed'
          ctx.currentTask.value.error_msg = String(payload.error || '扫描任务执行异常')
          ctx.currentTask.value.current_step =
            ctx.currentTask.value.status === 'cancelled' ? '任务已中止' : '扫描失败'
        }
      }
    },
  })

  const queueStatus = wb.queueStatus as Ref<PhageQueueSnapshot>

  async function loadCapabilities(): Promise<void> {
    isCapabilitiesLoading.value = true
    try {
      const caps: PhageCapabilities = await bridge.get_phage_discovery_models()
      capabilities.value = caps
    } catch (err) {
      log.error('探测 V4.2 模型能力失败:', err)
    } finally {
      isCapabilitiesLoading.value = false
    }
  }

  async function loadHistory(): Promise<void> {
    await wb.fetchHistory()
  }

  async function loadTaskResult(taskId: string): Promise<void> {
    wb.isResultLoading.value = true
    try {
      const res = await bridge.get_phage_discovery_result(taskId)
      if (res?.task) {
        wb.currentTask.value = res.task
      }
      wb.resultData.value = res?.result?.summary ? res.result : null
    } catch (err) {
      errorMsg.value = `读取扫描结果失败: ${String(err)}`
    } finally {
      wb.isResultLoading.value = false
    }
  }

  async function selectTask(task: PhageTaskRecord): Promise<void> {
    errorMsg.value = ''
    const isSwitching = wb.currentTask.value?.task_id !== task.task_id
    if (isSwitching) {
      wb.clearLogs()
    }
    wb.currentTask.value = { ...task }
    wb.activeTaskId.value = task.task_id
    wb.resultData.value = null
    await wb.fetchHistory()
    if (task.status === 'completed') {
      await loadTaskResult(task.task_id)
    }
  }

  function startNewTask(): void {
    errorMsg.value = ''
    wb.currentTask.value = null
    wb.activeTaskId.value = ''
    wb.resultData.value = null
    wb.clearLogs()
  }

  async function inspectInput(payload: { fasta_path?: string; fasta_content?: string }): Promise<boolean> {
    if (!payload.fasta_path && !payload.fasta_content?.trim()) {
      inspectedContigs.value = []
      inspectTotalBp.value = 0
      selectedContigIds.value = []
      return false
    }
    isInspecting.value = true
    errorMsg.value = ''
    try {
      const res = await bridge.inspect_phage_discovery_fasta(payload)
      const list: PhageContigInspectItem[] = Array.isArray(res?.contigs) ? res.contigs : []
      inspectedContigs.value = list
      inspectTotalBp.value = Number(res?.total_bp || 0)
      selectedContigIds.value = list.map((c) => c.id)
      return true
    } catch (err) {
      inspectedContigs.value = []
      inspectTotalBp.value = 0
      selectedContigIds.value = []
      errorMsg.value = `序列预检失败: ${String(err)}`
      return false
    } finally {
      isInspecting.value = false
    }
  }

  async function saveCustomConfig(payload: {
    default_model_dir?: string
    models_root?: string
    blast_db?: string
  }): Promise<boolean> {
    errorMsg.value = ''
    try {
      const res = await bridge.save_phage_discovery_config(payload)
      if (res?.capabilities) {
        capabilities.value = res.capabilities
      } else {
        await loadCapabilities()
      }
      return true
    } catch (err) {
      errorMsg.value = `保存路径配置失败: ${String(err)}`
      return false
    }
  }

  async function submitTask(form: PhageScanForm): Promise<void> {
    errorMsg.value = ''
    wb.isSubmitting.value = true
    wb.clearLogs()
    try {
      const payload = {
        task_name: form.task_name.trim() || 'PhageDiscovery_Task',
        fasta_path: form.fasta_path || null,
        fasta_content: form.fasta_content?.trim() ? form.fasta_content : null,
        selected_contigs:
          form.selected_contigs.length > 0 && form.selected_contigs.length < inspectedContigs.value.length
            ? form.selected_contigs
            : null,
        model_id: form.model_id || capabilities.value?.models?.[0]?.model_id || 'stage1_2',
        custom_model_dir: form.custom_model_dir.trim() || null,
        device: form.device,
        workers: form.workers > 0 ? form.workers : null,
        apply_protein_gate: form.apply_protein_gate,
        blast_db: form.blast_db.trim() || null,
        enable_checkv: Boolean(form.enable_checkv),
        seed_threshold: form.seed_threshold,
        extend_threshold: form.extend_threshold,
        sub_threshold: form.sub_threshold,
        merge_gap_bp: form.merge_gap_bp,
        min_region_bp: form.min_region_bp,
      }
      const res = await bridge.run_phage_discovery_task(payload)
      const taskId: string = String(res?.task_id || '')
      if (taskId) {
        const queuePos = Number(res?.queue_position || 1)
        const busy = Boolean(res?.is_busy || wb.isEngineBusy.value || queuePos > 1)
        const activeModel =
          (capabilities.value?.models || []).find((m) => m.model_id === payload.model_id) ||
          capabilities.value?.models?.[0]
        const placeholder: PhageTaskRecord = {
          task_id: taskId,
          task_name: payload.task_name,
          model_id: res?.model?.model_id || activeModel?.model_id || 'unified',
          model_version: res?.model?.version || activeModel?.version || 'Unified V4',
          device: res?.device || form.device,
          apply_protein_gate: form.apply_protein_gate,
          status: 'queued',
          progress: 0,
          queue_position: queuePos,
          current_step: busy ? `排队等待中 (#${queuePos})` : '已加入扫描调度队列...',
          created_at: new Date().toISOString().slice(0, 19).replace('T', ' '),
          updated_at: new Date().toISOString().slice(0, 19).replace('T', ' '),
          summary: {},
          files: {},
          result_path: '',
        }
        wb.historyTasks.value = [placeholder, ...wb.historyTasks.value.filter((t) => t.task_id !== taskId)]
        wb.currentTask.value = placeholder
        wb.activeTaskId.value = taskId
        wb.resultData.value = null
        wb.appendLog({
          time: formatNowTime(),
          line: `[QUEUE] 已提交扫描任务 ${taskId} (位次: #${queuePos}, 设备: ${placeholder.device})`,
          level: 'info',
        })
        await wb.fetchHistory()
      }
    } catch (err) {
      errorMsg.value = `提交扫描任务失败: ${String(err)}`
    } finally {
      wb.isSubmitting.value = false
    }
  }

  async function submitBatchTasks(batch: PhageBatchSubmitPayload): Promise<void> {
    errorMsg.value = ''
    wb.isSubmitting.value = true
    wb.clearLogs()
    try {
      const form = batch.form
      const payload = {
        files: batch.files,
        task_name_prefix: batch.task_name_prefix || null,
        model_id: form.model_id || capabilities.value?.models?.[0]?.model_id || 'stage1_2',
        custom_model_dir: form.custom_model_dir.trim() || null,
        device: form.device,
        workers: form.workers > 0 ? form.workers : null,
        apply_protein_gate: form.apply_protein_gate,
        blast_db: form.blast_db.trim() || null,
        enable_checkv: Boolean(form.enable_checkv),
        seed_threshold: form.seed_threshold,
        extend_threshold: form.extend_threshold,
        sub_threshold: form.sub_threshold,
        merge_gap_bp: form.merge_gap_bp,
        min_region_bp: form.min_region_bp,
      }
      const res = await bridge.run_phage_discovery_batch(payload)
      const created = Array.isArray(res?.tasks) ? res.tasks : []
      if (created.length > 0) {
        const activeModel =
          (capabilities.value?.models || []).find((m) => m.model_id === payload.model_id) ||
          capabilities.value?.models?.[0]
        const nowIso = new Date().toISOString().slice(0, 19).replace('T', ' ')
        const placeholders: PhageTaskRecord[] = created.map((item, idx) => {
          const queuePos = Number(item.queue_position || idx + 1)
          return {
            task_id: item.task_id,
            task_name: item.task_name,
            model_id: item.model?.model_id || activeModel?.model_id || 'unified',
            model_version: item.model?.version || activeModel?.version || 'Unified V4',
            device: item.device || form.device,
            apply_protein_gate: form.apply_protein_gate,
            status: 'queued',
            progress: 0,
            queue_position: queuePos,
            current_step: queuePos > 1 ? `排队等待中 (#${queuePos})` : '已加入扫描调度队列...',
            created_at: nowIso,
            updated_at: nowIso,
            summary: {},
            files: {},
            result_path: '',
          }
        })
        const createdIds = new Set(placeholders.map((p) => p.task_id))
        wb.historyTasks.value = [
          ...placeholders,
          ...wb.historyTasks.value.filter((t) => !createdIds.has(t.task_id)),
        ]
        const first = placeholders[0]
        if (first) {
          wb.currentTask.value = first
          wb.activeTaskId.value = first.task_id
          wb.resultData.value = null
          wb.appendLog({
            time: formatNowTime(),
            line: `[QUEUE] 已批量提交 ${placeholders.length} 个扫描任务，当前聚焦首个任务 ${first.task_name}`,
            level: 'info',
          })
        }
        const failCnt = Number(res?.failed_count || 0)
        notifyUser(
          failCnt > 0
            ? `已批量加入 ${placeholders.length} 个任务，${failCnt} 个文件提交失败`
            : `已批量加入 ${placeholders.length} 个扫描任务至异步队列`,
          failCnt > 0 ? 'warning' : 'success'
        )
        await wb.fetchHistory()
      }
    } catch (err) {
      errorMsg.value = `批量提交扫描任务失败: ${String(err)}`
    } finally {
      wb.isSubmitting.value = false
    }
  }

  async function cancelTask(taskId: string): Promise<void> {
    errorMsg.value = ''
    try {
      const res = (await bridge.cancel_phage_discovery_task(taskId)) as {
        success?: boolean
        status?: string
        error?: string
        detail?: string
      } | null
      if (res?.success === false || res?.status === 'not_found') {
        errorMsg.value = `取消任务失败: ${res?.error || res?.detail || '未找到目标任务或无法取消'}`
        return
      }
      if (res?.status === 'cancelled') {
        if (wb.currentTask.value?.task_id === taskId) {
          wb.currentTask.value.status = 'cancelled'
          wb.currentTask.value.current_step = '任务已取消'
          wb.isRunning.value = false
        }
        const matched = wb.historyTasks.value.find((t) => t.task_id === taskId)
        if (matched) {
          matched.status = 'cancelled'
          matched.current_step = '任务已取消'
        }
      } else if (res?.status === 'cancelling') {
        if (wb.currentTask.value?.task_id === taskId) {
          wb.currentTask.value.current_step = '正在安全终止扫描任务...'
        }
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `取消任务失败: ${String(err)}`
    }
  }

  async function pauseQueue(): Promise<void> {
    errorMsg.value = ''
    try {
      const res = (await bridge.pause_phage_discovery_queue?.()) as {
        success?: boolean
        error?: string
        detail?: string
        data?: PhageQueueSnapshot
        queue?: PhageQueueSnapshot
        running_count?: number
      } | null
      if (res?.success === false) {
        errorMsg.value = `挂起队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap =
        res?.queue ??
        res?.data ??
        (res && typeof res.running_count === 'number' ? (res as unknown as PhageQueueSnapshot) : null)
      if (snap) {
        wb.syncQueueSnapshot(snap)
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `挂起队列失败: ${String(err)}`
    }
  }

  async function resumeQueue(): Promise<void> {
    errorMsg.value = ''
    try {
      const res = (await bridge.resume_phage_discovery_queue?.()) as {
        success?: boolean
        error?: string
        detail?: string
        data?: PhageQueueSnapshot
        queue?: PhageQueueSnapshot
        running_count?: number
      } | null
      if (res?.success === false) {
        errorMsg.value = `恢复队列失败: ${res.error || res.detail || '未知错误'}`
        return
      }
      const snap =
        res?.queue ??
        res?.data ??
        (res && typeof res.running_count === 'number' ? (res as unknown as PhageQueueSnapshot) : null)
      if (snap) {
        wb.syncQueueSnapshot(snap)
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `恢复队列失败: ${String(err)}`
    }
  }

  async function deleteTask(taskId: string): Promise<void> {
    try {
      await bridge.delete_phage_discovery_task(taskId)
      if (wb.currentTask.value?.task_id === taskId) {
        startNewTask()
      }
      await wb.fetchHistory()
    } catch (err) {
      errorMsg.value = `删除任务失败: ${String(err)}`
    }
  }

  function downloadFile(taskId: string, fileType: 'fasta' | 'tsv' | 'gff3' | 'gbk'): void {
    const url = bridge.get_phage_discovery_download_url(taskId, fileType)
    window.open(url, '_blank', 'noopener,noreferrer')
  }

  async function openResultsFolder(taskId: string): Promise<void> {
    try {
      await bridge.open_phage_discovery_folder(taskId)
    } catch (err) {
      errorMsg.value = `打开输出目录失败: ${String(err)}`
    }
  }

  async function fetchRegionGbk(taskId: string, regionIndex: number): Promise<{ gbkText: string; taskName: string }> {
    const res = await bridge.get_phage_discovery_region_gbk(taskId, regionIndex)
    const reg = res?.region
    const taskName = reg ? `${reg.region_id} (${reg.contig_id}:${reg.start_1based}-${reg.end_1based})` : taskId
    return {
      gbkText: String(res?.gbk_text || ''),
      taskName,
    }
  }

  async function fetchContigOverlay(taskId: string, contigId?: string): Promise<PhageContigOverlayData> {
    const res = await bridge.get_phage_discovery_overlay(taskId, contigId)
    return res as PhageContigOverlayData
  }

  async function fetchContigOverlayGbk(
    taskId: string,
    contigId?: string
  ): Promise<{ gbkText: string; taskName: string }> {
    const res = await bridge.get_phage_discovery_overlay_gbk(taskId, contigId)
    const cid = String(res?.contig_id || contigId || 'Contig')
    const regionCnt = Number(res?.region_count || 0)
    return {
      gbkText: String(res?.gbk_text || ''),
      taskName: `${cid} 全基因组叠图 (${regionCnt} Prophage)`,
    }
  }

  async function fetchFastaForAnnotation(
    taskId: string,
    regionIndex?: number
  ): Promise<{ fastaText: string; taskName: string }> {
    const res = await bridge.get_phage_discovery_fasta_text(taskId, regionIndex)
    return {
      fastaText: String(res?.fasta_text || ''),
      taskName: String(res?.label || taskId),
    }
  }

  return {
    capabilities,
    historyList: wb.historyTasks,
    currentTask: wb.currentTask,
    currentResult: wb.resultData,
    queueStatus,
    consoleLogs: wb.consoleLogs,
    errorMsg,
    isCapabilitiesLoading,
    isSubmitting: wb.isSubmitting,
    isResultLoading: wb.isResultLoading,
    isInspecting,
    isQueued: wb.isQueued,
    isRunning: wb.isTaskRunning,
    isQueueBusy: wb.isEngineBusy,
    inspectedContigs,
    inspectTotalBp,
    selectedContigIds,
    loadCapabilities,
    loadHistory,
    inspectInput,
    saveCustomConfig,
    submitTask,
    submitBatchTasks,
    selectTask,
    startNewTask,
    cancelTask,
    pauseQueue,
    resumeQueue,
    deleteTask,
    downloadFile,
    openResultsFolder,
    fetchRegionGbk,
    fetchContigOverlay,
    fetchContigOverlayGbk,
    fetchFastaForAnnotation,
  }
}
