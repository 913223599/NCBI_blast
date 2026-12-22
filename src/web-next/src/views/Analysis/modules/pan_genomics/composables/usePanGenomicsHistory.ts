/**
 * usePanGenomicsHistory - 泛基因组比较分析历史记录与持久化回看 Composable
 * 负责历史列表拉取、结果按需回读（含竞态保护）、重命名、取消、删除与 WebSocket 实时状态同步。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { getBridge, onEvent } from '../../../../../bridge'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { createLogger } from '../../../../../utils/logger'
import type {
  PanGenomicsAnalysisResult,
  PanGenomicsHistoryItem,
  PanGenomicsTaskStatus,
} from '../types'

const logger = createLogger('PanGenomicsHistory')
const COLLAPSED_STORAGE_KEY = 'pan_genomics_history_collapsed'

interface PanWsPayload {
  task_id?: string
  progress?: number
  message?: string
  error?: string
  status?: PanGenomicsTaskStatus
}

interface UsePanGenomicsHistoryOptions {
  onResultLoaded: (result: PanGenomicsAnalysisResult, taskId: string) => void
  onError: (message: string | null) => void
}

function readCollapsedPreference(): boolean {
  try {
    return localStorage.getItem(COLLAPSED_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

function saveCollapsedPreference(collapsed: boolean): void {
  try {
    localStorage.setItem(COLLAPSED_STORAGE_KEY, collapsed ? '1' : '0')
  } catch {
    // 浏览器禁用或配额满时忽略本地偏好保存
  }
}

export function usePanGenomicsHistory(options: UsePanGenomicsHistoryOptions) {
  const appStore = useAppStore()
  const confirmDialog = useConfirmDialog()

  const historyTasks = ref<PanGenomicsHistoryItem[]>([])
  const activeTaskId = ref<string>('')
  const isHistoryLoading = ref(false)
  const isResultLoading = ref(false)
  const loadingTaskId = ref<string>('')
  const liveProgress = ref<number>(0)
  const liveStep = ref<string>('')
  const isHistoryCollapsed = ref<boolean>(readCollapsedPreference())

  let resultRequestSeq = 0
  let unsubscribeWs: (() => void) | null = null

  const activeHistoryItem = computed<PanGenomicsHistoryItem | null>(() => {
    if (!activeTaskId.value) return null
    return historyTasks.value.find((item) => item.task_id === activeTaskId.value) ?? null
  })

  const latestCompletedTask = computed<PanGenomicsHistoryItem | null>(() => {
    const completed = historyTasks.value.filter((item) => item.status === 'completed')
    if (completed.length === 0) return null
    return completed.reduce((latest, cur) => {
      const tLatest = String(latest.created_at || '')
      const tCur = String(cur.created_at || '')
      return tCur.localeCompare(tLatest) > 0 ? cur : latest
    })
  })

  function setHistoryCollapsed(collapsed: boolean): void {
    isHistoryCollapsed.value = collapsed
    saveCollapsedPreference(collapsed)
  }

  function toggleHistoryCollapsed(): void {
    setHistoryCollapsed(!isHistoryCollapsed.value)
  }

  function invalidatePendingResult(): void {
    resultRequestSeq += 1
    isResultLoading.value = false
    loadingTaskId.value = ''
  }

  async function fetchHistory(limit: number = 200): Promise<void> {
    const bridge = getBridge()
    if (typeof bridge.get_pan_genomics_history !== 'function') {
      return
    }
    isHistoryLoading.value = true
    try {
      const res = await bridge.get_pan_genomics_history(limit)
      if (res?.success && Array.isArray(res.data)) {
        historyTasks.value = res.data
      }
    } catch (err) {
      logger.warn('加载泛基因组历史记录失败:', err)
    } finally {
      isHistoryLoading.value = false
    }
  }

  async function loadResultByTaskId(
    taskId: string,
    loadOptions: { silentMissing?: boolean } = {}
  ): Promise<boolean> {
    const bridge = getBridge()
    if (typeof bridge.get_pan_genomics_result !== 'function') {
      return false
    }

    const reqSeq = ++resultRequestSeq
    activeTaskId.value = taskId
    loadingTaskId.value = taskId
    isResultLoading.value = true
    options.onError(null)

    try {
      const res = await bridge.get_pan_genomics_result(taskId)
      if (reqSeq !== resultRequestSeq) {
        return false
      }
      if (res?.success && res.data) {
        const resolvedId = res.data.task_id || taskId
        activeTaskId.value = resolvedId
        options.onResultLoaded(res.data, resolvedId)
        return true
      }
      if (!loadOptions.silentMissing) {
        options.onError(res?.error || res?.message || '未找到该条记录保存的分析结果文件')
      }
      return false
    } catch (err) {
      if (reqSeq !== resultRequestSeq) {
        return false
      }
      const msg = err instanceof Error ? err.message : String(err)
      logger.error(`读取泛基因组历史结果失败 (${taskId}):`, err)
      if (!loadOptions.silentMissing) {
        options.onError(`加载历史分析结果失败: ${msg}`)
      }
      return false
    } finally {
      if (reqSeq === resultRequestSeq) {
        isResultLoading.value = false
        loadingTaskId.value = ''
      }
    }
  }

  async function selectHistoryTask(item: PanGenomicsHistoryItem): Promise<void> {
    if (item.status === 'completed') {
      await loadResultByTaskId(item.task_id)
      return
    }
    invalidatePendingResult()
    activeTaskId.value = item.task_id
    if (item.status === 'running' || item.status === 'queued' || item.status === 'pending') {
      liveProgress.value = item.progress || 0
      liveStep.value = item.current_step || (item.status === 'running' ? '分析进行中...' : '排队等待中...')
      options.onError(null)
      appStore.showNotification('该分析任务仍在队列或计算中，完成后将自动保存', 'info')
      return
    }
    if (item.status === 'failed') {
      options.onError(`该次分析未完成: ${item.error_msg || '计算异常'}`)
      return
    }
    options.onError('该次分析已取消，未生成可查阅的结果文件')
  }

  async function renameHistoryTask(item: PanGenomicsHistoryItem): Promise<boolean> {
    const bridge = getBridge()
    if (typeof bridge.rename_pan_genomics_task !== 'function') {
      return false
    }
    const nextRaw = await confirmDialog.prompt({
      title: '重命名分析记录',
      message: '请输入便于后续检索的分析名称',
      inputLabel: '记录名称',
      placeholder: '例如：气单胞菌组 B 对比',
      initialValue: item.task_name,
      confirmText: '保存',
      cancelText: '取消',
    })
    if (nextRaw === null) return false

    const nextName = nextRaw.trim()
    if (!nextName) {
      appStore.showNotification('分析名称不能为空', 'warning')
      return false
    }
    if (nextName === item.task_name) {
      return false
    }
    if (nextName.length > 120) {
      appStore.showNotification('分析名称不能超过 120 个字符', 'warning')
      return false
    }

    try {
      const res = await bridge.rename_pan_genomics_task(item.task_id, nextName)
      if (res?.success && res.data) {
        const idx = historyTasks.value.findIndex((t) => t.task_id === item.task_id)
        if (idx >= 0) {
          historyTasks.value[idx] = {
            ...historyTasks.value[idx]!,
            ...res.data,
            task_name: res.data.task_name || nextName,
          }
        }
        appStore.showNotification('分析记录已重命名', 'success')
        return true
      }
      appStore.showNotification(res?.error || '重命名失败，请重试', 'error')
      return false
    } catch (err) {
      logger.error('重命名泛基因组记录失败:', err)
      appStore.showNotification('重命名失败，请重试', 'error')
      return false
    }
  }

  async function deleteHistoryTask(
    item: PanGenomicsHistoryItem,
    onClearCurrent: () => void
  ): Promise<boolean> {
    const bridge = getBridge()
    if (typeof bridge.delete_pan_genomics_task !== 'function') {
      return false
    }
    const confirmed = await confirmDialog.confirm({
      title: '删除历史记录',
      message: `确定要删除“${item.task_name}”及其保存的分析结果文件吗？删除后无法恢复。`,
      confirmText: '确认删除',
      cancelText: '取消',
      danger: true,
    })
    if (!confirmed) return false

    try {
      const res = await bridge.delete_pan_genomics_task(item.task_id)
      if (res?.success) {
        historyTasks.value = historyTasks.value.filter((t) => t.task_id !== item.task_id)
        if (activeTaskId.value === item.task_id) {
          invalidatePendingResult()
          activeTaskId.value = ''
          onClearCurrent()
        }
        appStore.showNotification('已删除该条分析记录', 'success')
        return true
      }
      appStore.showNotification(res?.error || '删除失败，请重试', 'error')
      return false
    } catch (err) {
      logger.error('删除泛基因组记录失败:', err)
      appStore.showNotification('删除失败，请重试', 'error')
      return false
    }
  }

  async function cancelHistoryTask(item: PanGenomicsHistoryItem): Promise<boolean> {
    const bridge = getBridge()
    if (typeof bridge.cancel_pan_genomics_task !== 'function') {
      return false
    }
    try {
      const res = await bridge.cancel_pan_genomics_task(item.task_id)
      if (res?.success) {
        appStore.showNotification('已发送取消请求', 'info')
        await fetchHistory()
        return true
      }
      appStore.showNotification(res?.error || '取消任务失败', 'error')
      return false
    } catch (err) {
      logger.error('取消泛基因组任务失败:', err)
      appStore.showNotification('取消任务失败', 'error')
      return false
    }
  }

  function handleWsEvent(eventType: string, rawData: unknown): void {
    if (eventType === 'pan_genomics_queue_update') {
      void fetchHistory()
      return
    }
    const payload = rawData as PanWsPayload | null
    if (!payload) return

    if (eventType === 'pan_genomics_progress') {
      if (typeof payload.progress === 'number' && Number.isFinite(payload.progress)) {
        liveProgress.value = Math.max(0, Math.min(100, payload.progress))
      }
      if (payload.message) {
        liveStep.value = payload.message
      }
      if (payload.task_id) {
        const target = historyTasks.value.find((t) => t.task_id === payload.task_id)
        if (target) {
          if (typeof payload.progress === 'number') {
            target.progress = payload.progress
          }
          if (payload.message) {
            target.current_step = payload.message
          }
          if (payload.status) {
            target.status = payload.status
          }
        }
      }
      return
    }

    if (eventType === 'pan_genomics_completed' || eventType === 'pan_genomics_error') {
      void fetchHistory()
    }
  }

  onMounted(() => {
    void fetchHistory()
    if (typeof onEvent === 'function') {
      unsubscribeWs = onEvent(handleWsEvent)
    }
  })

  onUnmounted(() => {
    if (unsubscribeWs) {
      unsubscribeWs()
      unsubscribeWs = null
    }
  })

  return {
    historyTasks,
    activeTaskId,
    activeHistoryItem,
    latestCompletedTask,
    isHistoryLoading,
    isResultLoading,
    loadingTaskId,
    liveProgress,
    liveStep,
    isHistoryCollapsed,
    setHistoryCollapsed,
    toggleHistoryCollapsed,
    invalidatePendingResult,
    fetchHistory,
    loadResultByTaskId,
    selectHistoryTask,
    renameHistoryTask,
    deleteHistoryTask,
    cancelHistoryTask,
  }
}
