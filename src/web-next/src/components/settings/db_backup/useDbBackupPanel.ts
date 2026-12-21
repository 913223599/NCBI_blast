import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { getBridge, onEvent } from '../../../bridge'
import type {
  DbBackupCatalogItem,
  DbBackupGroup,
  DbBackupHistoryItem,
  DbBackupInspectResponse,
  DbBackupJobSnapshot,
  DbBackupPackageMode,
} from '../../../bridge/domains/dbBackup'
import { useAppStore } from '../../../stores/app'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
import { createLogger } from '../../../utils/logger'

const logger = createLogger('DbBackupPanel')

const DEFAULT_MAX_ZIP_BYTES = 2 * 1024 * 1024 * 1024

export const GROUP_META: Array<{ id: DbBackupGroup; title: string; subtitle: string }> = [
  {
    id: 'business',
    title: '核心业务库',
    subtitle: '菌毒种台账、配型谱、样本序列与本地词典，日常备份重点对象。',
  },
  {
    id: 'analysis',
    title: '分析任务库',
    subtitle: '基因组注释、拼接、泛基因组、BLAST 与系统发育历史任务索引。',
  },
  {
    id: 'reference',
    title: '生信参考库',
    subtitle: '体积较大，跨机迁移建议导出为「文件夹包」并配合移动硬盘拷贝。',
  },
]

export function formatBytes(bytes: number | undefined): string {
  const v = Number(bytes || 0)
  if (!Number.isFinite(v) || v <= 0) return '0 B'
  if (v < 1024) return `${Math.round(v)} B`
  if (v < 1024 ** 2) return `${(v / 1024).toFixed(1)} KB`
  if (v < 1024 ** 3) return `${(v / 1024 ** 2).toFixed(1)} MB`
  return `${(v / 1024 ** 3).toFixed(2)} GB`
}

export function formatTimestamp(raw: string | undefined): string {
  if (!raw) return '未知'
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) return raw
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

export function useDbBackupPanel() {
  const appStore = useAppStore()
  const confirmDialog = useConfirmDialog()

  const activeTab = ref<'export' | 'restore'>('export')
  const loadingCatalog = ref(false)
  const loadingHistory = ref(false)
  const catalogItems = ref<DbBackupCatalogItem[]>([])
  const historyItems = ref<DbBackupHistoryItem[]>([])
  const defaultBackupDir = ref('')
  const defaultDiskFreeBytes = ref(0)
  const maxZipExportBytes = ref(DEFAULT_MAX_ZIP_BYTES)

  // 导出状态
  const selectedExportIds = ref<string[]>([])
  const exportDir = ref('')
  const packageMode = ref<DbBackupPackageMode>('directory')
  const includeCompanionAssets = ref(true)
  const exportNote = ref('')
  const submittingExport = ref(false)

  // 恢复状态
  const restoreSourcePath = ref('')
  const inspecting = ref(false)
  const inspectResult = ref<DbBackupInspectResponse | null>(null)
  const selectedRestoreIds = ref<string[]>([])
  const restoreCompanionAssets = ref(true)
  const rewriteAbsPaths = ref(true)
  const uploadingArchive = ref(false)
  const submittingRestore = ref(false)

  // 运行作业状态
  const currentJob = ref<DbBackupJobSnapshot | null>(null)
  const cancelling = ref(false)

  let eventCleanup: (() => void) | null = null
  let pollTimer: ReturnType<typeof setInterval> | null = null

  const groupedCatalog = computed(() =>
    GROUP_META.map((meta) => ({
      ...meta,
      items: catalogItems.value.filter((it) => it.group === meta.id),
    })).filter((g) => g.items.length > 0)
  )

  const selectedExportItems = computed(() => {
    const idSet = new Set(selectedExportIds.value)
    return catalogItems.value.filter((it) => idSet.has(it.db_id))
  })

  const selectedExportTotalBytes = computed(() =>
    selectedExportItems.value.reduce((acc, it) => acc + (it.size_bytes || 0), 0)
  )

  const zipDisabledBySize = computed(
    () => selectedExportTotalBytes.value > maxZipExportBytes.value
  )

  watch(zipDisabledBySize, (disabled) => {
    if (disabled && packageMode.value === 'zip') {
      packageMode.value = 'directory'
      appStore.showNotification('所选数据库总大小超过 2 GB，已自动切换为文件夹包模式', 'info')
    }
  })

  const hasRunningJob = computed(() => currentJob.value?.status === 'running')

  const isElectronDesktop = computed(() =>
    typeof window !== 'undefined' && Boolean(window.electronAPI?.openFileDialog)
  )

  const isDefaultTargetDir = computed(() => {
    const target = exportDir.value.trim()
    return !target || target === defaultBackupDir.value
  })

  const diskSpaceWarning = computed(() => {
    if (!isDefaultTargetDir.value || defaultDiskFreeBytes.value <= 0) return ''
    const required = selectedExportTotalBytes.value + 32 * 1024 * 1024
    if (selectedExportTotalBytes.value > 0 && defaultDiskFreeBytes.value < required) {
      return `默认备份目录所在磁盘可用空间不足（约需 ${formatBytes(required)}，可用 ${formatBytes(defaultDiskFreeBytes.value)}）`
    }
    return ''
  })

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  function applyStartedJob(job: DbBackupJobSnapshot) {
    const existing = currentJob.value
    if (existing && existing.job_id === job.job_id && existing.status !== 'running') {
      return
    }
    currentJob.value = { ...job }
    ensurePolling()
  }

  function handleJobUpdate(nextJob: DbBackupJobSnapshot) {
    const prevStatus = currentJob.value?.status
    const awaitingStart = submittingExport.value || submittingRestore.value
    currentJob.value = { ...nextJob }
    if (nextJob.status !== 'running') {
      cancelling.value = false
      stopPolling()
      if (prevStatus === 'running' || awaitingStart) {
        if (nextJob.status === 'success') {
          appStore.showNotification(nextJob.message || '操作已完成', 'success')
          void loadHistory()
          void loadCatalog(true)
        } else if (nextJob.status === 'error') {
          appStore.showNotification(nextJob.message || '操作失败', 'error')
        } else if (nextJob.status === 'cancelled') {
          appStore.showNotification(nextJob.message || '任务已取消', 'info')
        }
      }
    } else {
      ensurePolling()
    }
  }

  function ensurePolling() {
    if (!hasRunningJob.value || pollTimer) return
    pollTimer = setInterval(async () => {
      const id = currentJob.value?.job_id
      if (!id) {
        stopPolling()
        return
      }
      try {
        const res = await getBridge().get_db_backup_job(id)
        if (res?.job) handleJobUpdate(res.job)
      } catch (err) {
        logger.debug('轮询备份任务状态失败', err)
      }
    }, 2000)
  }

  async function loadCatalog(forceRefresh = false) {
    loadingCatalog.value = true
    try {
      const res = await getBridge().get_db_backup_catalog(forceRefresh)
      if (res?.success) {
        catalogItems.value = Array.isArray(res.items) ? res.items : []
        defaultBackupDir.value = res.default_backup_dir || ''
        defaultDiskFreeBytes.value = Number(res.default_disk_free_bytes || 0)
        maxZipExportBytes.value = Number(res.max_zip_export_bytes || DEFAULT_MAX_ZIP_BYTES)
        if (!exportDir.value && res.default_backup_dir) {
          exportDir.value = res.default_backup_dir
        }
        if (res.active_job && (!currentJob.value || currentJob.value.status !== 'running')) {
          currentJob.value = res.active_job
          ensurePolling()
        }
      }
    } catch (err) {
      logger.error('加载数据库备份清单失败', err)
      appStore.showNotification(err instanceof Error ? err.message : '加载数据库清单失败', 'error')
    } finally {
      loadingCatalog.value = false
    }
  }

  async function loadHistory() {
    loadingHistory.value = true
    try {
      const res = await getBridge().list_local_db_backups()
      if (res?.success) {
        historyItems.value = Array.isArray(res.items) ? res.items : []
      }
    } catch (err) {
      logger.warn('加载本地历史备份列表失败', err)
    } finally {
      loadingHistory.value = false
    }
  }

  function refreshAll() {
    void loadCatalog(true)
    void loadHistory()
  }

  function isExportSelected(dbId: string): boolean {
    return selectedExportIds.value.includes(dbId)
  }

  function toggleExportItem(dbId: string, checked: boolean) {
    const set = new Set(selectedExportIds.value)
    if (checked) {
      set.add(dbId)
    } else {
      set.delete(dbId)
    }
    selectedExportIds.value = Array.from(set)
  }

  function toggleExportGroup(group: DbBackupGroup) {
    const groupItems = catalogItems.value.filter((it) => it.group === group && it.exists)
    if (groupItems.length === 0) return
    const allSelected = groupItems.every((it) => selectedExportIds.value.includes(it.db_id))
    const set = new Set(selectedExportIds.value)
    for (const it of groupItems) {
      if (allSelected) {
        set.delete(it.db_id)
      } else {
        set.add(it.db_id)
      }
    }
    selectedExportIds.value = Array.from(set)
  }

  function isGroupAllSelected(group: DbBackupGroup): boolean {
    const groupItems = catalogItems.value.filter((it) => it.group === group && it.exists)
    return groupItems.length > 0 && groupItems.every((it) => selectedExportIds.value.includes(it.db_id))
  }

  async function browseExportDir() {
    const chosen = await getBridge().select_backup_directory('选择备份保存目录（推荐移动硬盘）')
    if (chosen) {
      exportDir.value = chosen
    }
  }

  function resetExportDir() {
    exportDir.value = defaultBackupDir.value
  }

  async function startExportForIds(dbIds: string[], overrideMode?: DbBackupPackageMode) {
    if (dbIds.length === 0) {
      appStore.showNotification('请先勾选至少一个需要导出的数据库', 'warning')
      return
    }
    const mode = overrideMode ?? packageMode.value
    submittingExport.value = true
    try {
      const res = await getBridge().start_db_export({
        db_ids: dbIds,
        destination_dir: exportDir.value.trim() || undefined,
        package_mode: mode,
        include_companion_assets: includeCompanionAssets.value,
        note: exportNote.value.trim(),
      })
      if (res?.job) {
        applyStartedJob(res.job)
        if (currentJob.value?.status === 'running') {
          appStore.showNotification('已启动数据库导出任务', 'info')
        }
      }
    } catch (err) {
      appStore.showNotification(err instanceof Error ? err.message : '启动导出失败', 'error')
    } finally {
      submittingExport.value = false
    }
  }

  async function startSelectedExport() {
    await startExportForIds(selectedExportIds.value)
  }

  async function quickExportSingle(item: DbBackupCatalogItem) {
    const mode: DbBackupPackageMode =
      item.size_bytes > maxZipExportBytes.value ? 'directory' : packageMode.value
    await startExportForIds([item.db_id], mode)
  }

  async function inspectSource(pathOverride?: string) {
    const target = (pathOverride ?? restoreSourcePath.value).trim()
    if (!target) {
      appStore.showNotification('请先选择备份文件夹、压缩包或填写路径', 'warning')
      return
    }
    restoreSourcePath.value = target
    inspecting.value = true
    try {
      const res = await getBridge().inspect_db_backup(target)
      inspectResult.value = res
      selectedRestoreIds.value = res.entries
        .filter((e) => e.valid && !e.current_locked)
        .map((e) => e.db_id)
      if (!res.valid) {
        appStore.showNotification('部分备份条目校验未通过，请查看下方异常说明', 'warning')
      }
    } catch (err) {
      inspectResult.value = null
      selectedRestoreIds.value = []
      appStore.showNotification(err instanceof Error ? err.message : '校验备份包失败', 'error')
    } finally {
      inspecting.value = false
    }
  }

  async function browseRestoreFolder() {
    const chosen = await getBridge().select_backup_directory('选择包含 manifest.json 的备份文件夹')
    if (chosen) {
      await inspectSource(chosen)
    }
  }

  async function browseRestoreArchive() {
    const chosen = await getBridge().select_backup_archive('选择 .biobak.zip 数据库备份包')
    if (chosen) {
      await inspectSource(chosen)
    }
  }

  async function handleArchiveUpload(file: File | null) {
    if (!file) return
    uploadingArchive.value = true
    try {
      const res = await getBridge().upload_db_backup_archive(file)
      restoreSourcePath.value = res.source_path
      inspectResult.value = res
      selectedRestoreIds.value = res.entries
        .filter((e) => e.valid && !e.current_locked)
        .map((e) => e.db_id)
      appStore.showNotification('备份包上传并校验完成', 'success')
    } catch (err) {
      appStore.showNotification(err instanceof Error ? err.message : '上传备份包失败', 'error')
    } finally {
      uploadingArchive.value = false
    }
  }

  function isRestoreSelected(dbId: string): boolean {
    return selectedRestoreIds.value.includes(dbId)
  }

  function toggleRestoreItem(dbId: string, checked: boolean) {
    const set = new Set(selectedRestoreIds.value)
    if (checked) {
      set.add(dbId)
    } else {
      set.delete(dbId)
    }
    selectedRestoreIds.value = Array.from(set)
  }

  async function startSelectedRestore() {
    const result = inspectResult.value
    if (!result || selectedRestoreIds.value.length === 0) {
      appStore.showNotification('请先校验备份包并勾选至少一个数据库', 'warning')
      return
    }
    const chosenNames = result.entries
      .filter((e) => selectedRestoreIds.value.includes(e.db_id))
      .map((e) => e.name)
      .join('、')
    const confirmed = await confirmDialog.confirm({
      title: '确认恢复所选数据库',
      message: `即将使用备份覆盖以下数据库：${chosenNames}。\n\n恢复前系统会自动将当前 SQLite 数据库留底至默认备份目录，并清理残留临时日志文件；恢复失败时会自动回滚。是否继续？`,
      confirmText: '确认恢复',
      cancelText: '取消',
      danger: true,
    })
    if (!confirmed) return

    submittingRestore.value = true
    try {
      const res = await getBridge().start_db_restore({
        source_path: result.source_path,
        db_ids: selectedRestoreIds.value,
        include_companion_assets: restoreCompanionAssets.value,
        rewrite_abs_paths: rewriteAbsPaths.value,
      })
      if (res?.job) {
        applyStartedJob(res.job)
        if (currentJob.value?.status === 'running') {
          appStore.showNotification('已启动数据库恢复任务', 'info')
        }
      }
    } catch (err) {
      appStore.showNotification(err instanceof Error ? err.message : '启动恢复失败', 'error')
    } finally {
      submittingRestore.value = false
    }
  }

  async function cancelCurrentJob() {
    const id = currentJob.value?.job_id
    if (!id || cancelling.value) return
    cancelling.value = true
    try {
      const res = await getBridge().cancel_db_backup_job(id)
      if (!res?.success) {
        cancelling.value = false
        appStore.showNotification(res?.error || '取消失败', 'error')
      }
    } catch (err) {
      cancelling.value = false
      appStore.showNotification(err instanceof Error ? err.message : '取消请求失败', 'error')
    }
  }

  async function openPath(targetPath: string) {
    if (!targetPath) return
    try {
      await getBridge().open_db_backup_dir(targetPath)
    } catch (err) {
      appStore.showNotification(err instanceof Error ? err.message : '打开目录失败', 'error')
    }
  }

  function downloadCurrentArchive() {
    const job = currentJob.value
    if (!job || job.status !== 'success' || job.package_mode !== 'zip') return
    const url = getBridge().get_db_backup_download_url(job.job_id)
    window.open(url, '_blank', 'noopener,noreferrer')
  }

  async function loadHistoryForRestore(item: DbBackupHistoryItem) {
    activeTab.value = 'restore'
    await inspectSource(item.path)
  }

  async function deleteHistoryItem(item: DbBackupHistoryItem) {
    const confirmed = await confirmDialog.confirm({
      title: '删除本地备份快照',
      message: `确定要永久删除备份「${item.name}」（${formatBytes(item.size_bytes)}）吗？删除后无法找回。`,
      confirmText: '确认删除',
      cancelText: '取消',
      danger: true,
    })
    if (!confirmed) return
    try {
      await getBridge().delete_local_db_backup(item.path)
      appStore.showNotification('已删除备份快照', 'success')
      if (inspectResult.value?.source_path === item.path) {
        inspectResult.value = null
        selectedRestoreIds.value = []
      }
      await loadHistory()
    } catch (err) {
      appStore.showNotification(err instanceof Error ? err.message : '删除备份失败', 'error')
    }
  }

  onMounted(() => {
    void loadCatalog(false)
    void loadHistory()
    eventCleanup = onEvent((type, data) => {
      if (type === 'db_backup_event' && data && typeof data === 'object' && 'job_id' in data) {
        handleJobUpdate(data as DbBackupJobSnapshot)
      }
    })
  })

  onUnmounted(() => {
    if (eventCleanup) eventCleanup()
    stopPolling()
  })

  return {
    activeTab,
    loadingCatalog,
    loadingHistory,
    catalogItems,
    groupedCatalog,
    historyItems,
    defaultBackupDir,
    defaultDiskFreeBytes,
    maxZipExportBytes,
    selectedExportIds,
    selectedExportTotalBytes,
    exportDir,
    packageMode,
    includeCompanionAssets,
    exportNote,
    submittingExport,
    zipDisabledBySize,
    diskSpaceWarning,
    isElectronDesktop,
    restoreSourcePath,
    inspecting,
    inspectResult,
    selectedRestoreIds,
    restoreCompanionAssets,
    rewriteAbsPaths,
    uploadingArchive,
    submittingRestore,
    currentJob,
    hasRunningJob,
    cancelling,
    refreshAll,
    isExportSelected,
    toggleExportItem,
    toggleExportGroup,
    isGroupAllSelected,
    browseExportDir,
    resetExportDir,
    startSelectedExport,
    quickExportSingle,
    inspectSource,
    browseRestoreFolder,
    browseRestoreArchive,
    handleArchiveUpload,
    isRestoreSelected,
    toggleRestoreItem,
    startSelectedRestore,
    cancelCurrentJob,
    openPath,
    downloadCurrentArchive,
    loadHistoryForRestore,
    deleteHistoryItem,
    formatBytes,
    formatTimestamp,
  }
}
