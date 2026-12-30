/**
 * 在线文档与数据插件子工作台状态管理与桥接协调 (useConnectorsWorkspace)
 * 集中管理插件列表、连接器实例、同步历史与离线快照、远程清单及弹窗抽屉生命周期。
 */
import { getCurrentInstance, onActivated, onDeactivated, onMounted, onUnmounted, ref } from 'vue'
import { getBridge, onEvent } from '../../../../../bridge'
import type {
  BiobankConnectorRecord,
  BiobankPluginItem,
  BiobankSyncRun,
  BiobankSyncSchedulerStatus,
  BrowserLoginStatusResult,
  MatchingConflictSample,
  RemoteCatalogPluginEntry,
  StrainPushConflictItem,
  SyncConflictDetailItem,
} from '../../../../../bridge/domains/biobankConnectors'
import type { MatchingPanel } from '../../../../../bridge/domains/biobankMatching'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { useStrainStore } from '../../../../../stores/strain'
import { createLogger } from '../../../../../utils/logger'

const log = createLogger('BiobankConnectors')

export type ConnectorsWorkspaceTab = 'sources' | 'plugins' | 'snapshots'

export interface BridgeResultLike {
  success?: boolean
  error?: string
}

export interface SyncConflictDialogState {
  open: boolean
  mode: 'strain_push' | 'pull_conflict'
  connector: BiobankConnectorRecord | null
  message: string
  conflicts: SyncConflictDetailItem[]
  remoteNewerSkipped: StrainPushConflictItem[]
  safePushCount: number
  preservedLocalCount: number
}

export function formatMatchingConflictSamples(samples?: MatchingConflictSample[]): string {
  if (!Array.isArray(samples) || samples.length === 0) return ''
  const lines = samples.slice(0, 6).map((item) => {
    const pair = `${item.phage_name} × ${item.host_name}`
    if (item.kind === 'value_diff') {
      const remoteVal = item.remote_grade || item.remote_score || '空'
      const localVal = item.local_grade || item.local_score || '空'
      return `- ${pair}：远端「${remoteVal}」 vs 本地「${localVal}」`
    }
    if (item.kind === 'remote_only') {
      const remoteVal = item.remote_grade || item.remote_score || '有读数'
      return `- ${pair}：仅远端存在（${remoteVal}）`
    }
    const localVal = item.local_grade || item.local_score || '有读数'
    return `- ${pair}：仅本地存在（${localVal}）`
  })
  const more = samples.length > 6 ? `\n… 另有 ${samples.length - 6} 项差异未展开` : ''
  return `\n\n典型差异明细：\n${lines.join('\n')}${more}`
}

export function formatSessionTtlLabel(ttlSec?: number): string {
  const safeTtl = typeof ttlSec === 'number' && Number.isFinite(ttlSec) && ttlSec > 0 ? ttlSec : 28800
  if (safeTtl >= 3600 && safeTtl % 3600 === 0) {
    return `${safeTtl / 3600}小时`
  }
  return `${Math.max(1, Math.floor(safeTtl / 60))}分钟`
}

export function formatBrowserLoginBadge(status?: BrowserLoginStatusResult): string {
  if (!status) return '待扫码登录'
  const ttlLabel = formatSessionTtlLabel(status.ttl_sec)
  if (status.logged_in) {
    if (typeof status.remaining_sec === 'number' && Number.isFinite(status.remaining_sec)) {
      if (status.remaining_sec <= 0) {
        return `登录已过期（${ttlLabel}失效）`
      }
      if (status.remaining_sec >= 3600) {
        const hours = Math.floor(status.remaining_sec / 3600)
        const mins = Math.floor((status.remaining_sec % 3600) / 60)
        return mins > 0 ? `已扫码就绪（剩余 ${hours} 小时 ${mins} 分钟）` : `已扫码就绪（剩余 ${hours} 小时）`
      }
      const mins = Math.floor(status.remaining_sec / 60)
      return mins < 1 ? '已扫码就绪（剩余 <1 分钟）' : `已扫码就绪（剩余 ${mins} 分钟）`
    }
    return '已扫码就绪'
  }
  return status.expired ? `登录已过期（${ttlLabel}失效）` : '待扫码登录'
}

export function isBrowserLoginEffective(status?: BrowserLoginStatusResult): boolean {
  if (!status?.logged_in) return false
  if (typeof status.remaining_sec === 'number' && status.remaining_sec <= 0) {
    return false
  }
  return true
}

export function hasBridgeError(res: BridgeResultLike | null | undefined): string | null {
  if (!res) return '服务未返回有效响应'
  if (res.success === false || res.error) {
    return res.error || '操作失败'
  }
  return null
}

export function useConnectorsWorkspace() {
  const appStore = useAppStore()
  const strainStore = useStrainStore()
  const confirmDialog = useConfirmDialog()

  // 核心工作台状态
  const plugins = ref<BiobankPluginItem[]>([])
  const connectors = ref<BiobankConnectorRecord[]>([])
  const syncRuns = ref<BiobankSyncRun[]>([])
  const remoteCatalogUrl = ref<string>('')
  const remoteCatalogItems = ref<RemoteCatalogPluginEntry[]>([])
  const activeTab = ref<ConnectorsWorkspaceTab>('sources')
  const editingConnector = ref<BiobankConnectorRecord | null>(null)
  const syncTargetConnector = ref<BiobankConnectorRecord | null>(null)
  const selectedSnapshot = ref<Record<string, unknown> | null>(null)
  const loading = ref<boolean>(false)

  // 辅助 UI 状态
  const configModalOpen = ref<boolean>(false)
  const presetPluginId = ref<string>('')
  const presetTargetType = ref<'matching_assays' | 'strain_records' | ''>('')
  const testingConnectorId = ref<string>('')
  const pushingConnectorId = ref<string>('')
  const pushingStrainConnectorId = ref<string>('')
  const browserLoginConnectorId = ref<string>('')
  const browserLoginStatusByConnectorId = ref<Record<string, BrowserLoginStatusResult>>({})
  const remoteLoginConnector = ref<{ id: string; name: string; docUrl?: string } | null>(null)

  function isRemoteClient(): boolean {
    if (typeof window === 'undefined') return false
    const host = (window.location.hostname || '').toLowerCase().replace(/^\[|\]$/g, '')
    return Boolean(host) && !['127.0.0.1', 'localhost', '::1', '0.0.0.0'].includes(host)
  }

  function closeRemoteLogin(): void {
    remoteLoginConnector.value = null
  }
  const selectedSnapshotRun = ref<BiobankSyncRun | null>(null)
  const matchingPanels = ref<MatchingPanel[]>([])
  const schedulerStatus = ref<BiobankSyncSchedulerStatus | null>(null)
  const checkingConnectorId = ref<string>('')
  const savingAutoSyncConnectorId = ref<string>('')
  const togglingScheduler = ref<boolean>(false)
  const cleaningRuns = ref<boolean>(false)
  const conflictDialogState = ref<SyncConflictDialogState>({
    open: false,
    mode: 'strain_push',
    connector: null,
    message: '',
    conflicts: [],
    remoteNewerSkipped: [],
    safePushCount: 0,
    preservedLocalCount: 0,
  })

  function closeConflictDialog(): void {
    conflictDialogState.value = {
      ...conflictDialogState.value,
      open: false,
    }
  }

  async function loadPlugins(): Promise<void> {
    const res = await getBridge().listBiobankPlugins()
    const err = hasBridgeError(res)
    if (err) {
      log.warn('加载插件列表失败:', err)
      return
    }
    plugins.value = Array.isArray(res.plugins) ? res.plugins : []
  }

  async function loadConnectors(): Promise<void> {
    const res = await getBridge().listBiobankConnectors()
    const err = hasBridgeError(res)
    if (err) {
      log.warn('加载连接器列表失败:', err)
      return
    }
    connectors.value = Array.isArray(res.connectors) ? res.connectors : []
    const browserConns = connectors.value.filter((c) => c.plugin_id === 'tencent_docs_browser')
    await Promise.all(browserConns.map((c) => refreshBrowserStatus(c.id)))
  }

  async function refreshBrowserStatus(connectorId: string): Promise<void> {
    try {
      const res = await getBridge().getBrowserLoginStatus(connectorId)
      if (res?.status) {
        browserLoginStatusByConnectorId.value = {
          ...browserLoginStatusByConnectorId.value,
          [connectorId]: res.status,
        }
      }
    } catch (err) {
      log.warn('查询扫码会话状态失败:', err)
    }
  }

  async function refreshAllBrowserStatuses(): Promise<void> {
    const browserConns = connectors.value.filter((c) => c.plugin_id === 'tencent_docs_browser')
    await Promise.all(browserConns.map((c) => refreshBrowserStatus(c.id)))
  }

  async function launchBrowserLogin(connector: BiobankConnectorRecord): Promise<void> {
    const docUrl = typeof connector.config?.doc_url === 'string' ? connector.config.doc_url : undefined
    if (isRemoteClient()) {
      // 远程/局域网访问：服务器无法把浏览器窗口弹到客户端，改为在页面内展示二维码
      remoteLoginConnector.value = { id: connector.id, name: connector.name, docUrl }
      return
    }
    browserLoginConnectorId.value = connector.id
    try {
      appStore.showNotification('正在启动内置浏览器，请使用微信或企业微信扫码登录腾讯文档...', 'info')
      const res = await getBridge().openBrowserLogin(connector.id, { doc_url: docUrl, timeout_sec: 180 })
      const err = hasBridgeError(res)
      if (err) {
        appStore.showNotification(`浏览器扫码登录失败: ${err}`, 'error')
        return
      }
      browserLoginStatusByConnectorId.value = {
        ...browserLoginStatusByConnectorId.value,
        [connector.id]: res,
      }
      if (res.logged_in) {
        await refreshAllBrowserStatuses()
        appStore.showNotification(res.message || '扫码登录成功，可以点击「向导同步」读取表格', 'success')
      } else {
        appStore.showNotification(res.message || '未检测到已完成扫码登录，请重试', 'warning')
      }
    } finally {
      browserLoginConnectorId.value = ''
    }
  }

  async function loadSyncRuns(): Promise<void> {
    const res = await getBridge().listBiobankSyncRuns(undefined, 50)
    const err = hasBridgeError(res)
    if (err) {
      log.warn('加载同步审计记录失败:', err)
      return
    }
    syncRuns.value = Array.isArray(res.runs) ? res.runs : []
  }

  async function loadMatchingPanels(): Promise<void> {
    try {
      const res = await getBridge().listMatchingPanels()
      if (Array.isArray(res?.items)) {
        matchingPanels.value = res.items
      }
    } catch (err) {
      log.warn('加载配型面板列表失败:', err)
    }
  }

  async function loadSchedulerStatus(): Promise<void> {
    try {
      const res = await getBridge().getBiobankSyncSchedulerStatus()
      const err = hasBridgeError(res)
      if (err) {
        log.warn('加载定期同步调度状态失败:', err)
        return
      }
      schedulerStatus.value = res
    } catch (err) {
      log.warn('查询定期同步调度状态异常:', err)
    }
  }

  async function refreshAll(): Promise<void> {
    loading.value = true
    try {
      await Promise.all([
        loadPlugins(),
        loadConnectors(),
        loadSyncRuns(),
        loadMatchingPanels(),
        loadSchedulerStatus(),
      ])
    } finally {
      loading.value = false
    }
  }

  async function toggleSchedulerPause(): Promise<void> {
    const currentlyPaused = Boolean(schedulerStatus.value?.paused)
    togglingScheduler.value = true
    try {
      const res = currentlyPaused
        ? await getBridge().resumeBiobankSyncScheduler()
        : await getBridge().pauseBiobankSyncScheduler()
      const err = hasBridgeError(res)
      if (err) {
        appStore.showNotification(`切换定期同步状态失败: ${err}`, 'error')
        return
      }
      schedulerStatus.value = res
      appStore.showNotification(
        res.paused ? '已暂停后台定期远端检查' : '已恢复后台定期远端检查',
        'info'
      )
    } finally {
      togglingScheduler.value = false
    }
  }

  async function saveConnectorAutoSync(
    connector: BiobankConnectorRecord,
    autoSyncEnabled: boolean,
    syncIntervalMinutes: number,
    sheetId?: string | null
  ): Promise<void> {
    savingAutoSyncConnectorId.value = connector.id
    try {
      const isMultiSheetPlugin =
        connector.plugin_id === 'tencent_docs_browser' || connector.plugin_id === 'local_file_sync'
      const fallbackSheet = isMultiSheetPlugin
        ? connector.target_type === 'strain_records'
          ? '__all_strain_sheets__'
          : connector.target_type === 'matching_assays'
            ? '__all_matching_sheets__'
            : null
        : null
      const resolvedSheet = sheetId ?? connector.auto_sync_sheet_id ?? fallbackSheet
      const res = await getBridge().updateConnectorAutoSync(connector.id, {
        auto_sync_enabled: autoSyncEnabled,
        sync_interval_minutes: syncIntervalMinutes,
        auto_sync_sheet_id: resolvedSheet,
      })
      const err = hasBridgeError(res)
      if (err) {
        appStore.showNotification(`更新定期同步配置失败: ${err}`, 'error')
        return
      }
      await Promise.all([loadConnectors(), loadSchedulerStatus()])
      appStore.showNotification(
        autoSyncEnabled
          ? `已启用每 ${syncIntervalMinutes} 分钟自动检查远端变更`
          : '已关闭该连接器的定期自动检查',
        'success'
      )
    } finally {
      savingAutoSyncConnectorId.value = ''
    }
  }

  async function checkConnectorNow(connector: BiobankConnectorRecord): Promise<void> {
    checkingConnectorId.value = connector.id
    try {
      const res = await getBridge().checkConnectorNow(connector.id, {
        force_refresh: true,
        force_sync: true,
      })
      const err = hasBridgeError(res)
      if (err) {
        appStore.showNotification(`查询远端变更失败: ${err}`, 'error')
        await loadConnectors()
        return
      }
      await Promise.all([loadConnectors(), loadSyncRuns(), loadSchedulerStatus()])
      const run = res.run
      const ins = run?.inserted_count ?? 0
      const upd = run?.updated_count ?? 0
      const del = (run?.deleted_count ?? 0) + (run?.pruned_empty_count ?? 0)
      const missingMarked = run?.missing_marked_count ?? 0
      const guarded = Boolean(run?.deletion_guard_triggered)
      const conflictCount = res.conflict_count ?? run?.conflict_count ?? 0
      const conflictDetails =
        Array.isArray(res.conflict_details) && res.conflict_details.length > 0
          ? res.conflict_details
          : Array.isArray(run?.conflict_details)
            ? run.conflict_details
            : []
      const preservedLocalCount = res.preserved_local_count ?? run?.preserved_local_count ?? 0

      if (guarded) {
        appStore.showNotification(
          '远端同步返回 0 条有效菌株行，已触发防误清空保护，未删除本地记录。请检查工作表选择是否正确。',
          'warning'
        )
      } else if (res.status === 'conflict' || conflictCount > 0) {
        conflictDialogState.value = {
          open: true,
          mode: 'pull_conflict',
          connector,
          message: `检测到 ${Math.max(conflictCount, conflictDetails.length)} 处本地未推送修改与远端变更冲突，已自动保留本地值并暂停推进远端基线（其余无冲突更新：新增 ${ins} 条，更新 ${upd} 条）。`,
          conflicts: conflictDetails,
          remoteNewerSkipped: [],
          safePushCount: 0,
          preservedLocalCount,
        }
        appStore.showNotification(
          `同步检测到 ${Math.max(conflictCount, conflictDetails.length)} 处冲突，已保留本地未推送修改，请在弹窗中查看或打开向导处理。`,
          'warning'
        )
      } else if (res.changed || ins > 0 || upd > 0 || del > 0 || missingMarked > 0) {
        const protSuffix =
          missingMarked > 0 ? `，另有 ${missingMarked} 条因关联序列/配型已保留并标记“远端已删”` : ''
        const localSuffix =
          preservedLocalCount > 0 ? `，已保留 ${preservedLocalCount} 条本地未推送修改` : ''
        appStore.showNotification(
          `检测到远端变更并已同步：新增 ${ins} 条，更新 ${upd} 条，清理已删 ${del} 条${protSuffix}${localSuffix}。`,
          missingMarked > 0 || preservedLocalCount > 0 ? 'warning' : 'success'
        )
      } else {
        appStore.showNotification(
          `远端表格无变更（共核验 ${res.total_rows ?? 0} 条有效记录），本地库已是最新。`,
          'info'
        )
      }

      if (connector.target_type === 'strain_records') {
        try {
          await strainStore.initFromDatabase(true)
        } catch (syncErr) {
          log.warn('刷新全库样本缓存失败:', syncErr)
        }
      }
    } finally {
      checkingConnectorId.value = ''
    }
  }

  function openCreateConnector(
    pluginId = '',
    targetType: 'matching_assays' | 'strain_records' | '' = ''
  ): void {
    editingConnector.value = null
    presetPluginId.value = pluginId
    presetTargetType.value = targetType
    configModalOpen.value = true
  }

  function openEditConnector(connector: BiobankConnectorRecord): void {
    editingConnector.value = connector
    presetPluginId.value = connector.plugin_id
    presetTargetType.value = ''
    configModalOpen.value = true
  }

  function closeConfigModal(): void {
    configModalOpen.value = false
    editingConnector.value = null
    presetPluginId.value = ''
    presetTargetType.value = ''
  }

  async function pushMatchingToConnector(
    connector: BiobankConnectorRecord,
    forceOverwrite = false
  ): Promise<void> {
    pushingConnectorId.value = connector.id
    try {
      const payload = forceOverwrite ? { force_overwrite: true } : {}
      const res = await getBridge().pushMatchingToConnector(connector.id, payload)
      if (!forceOverwrite && (res.error_code === 'remote_conflict' || res.conflict)) {
        const sampleSuffix = formatMatchingConflictSamples(res.conflict_samples)
        const ok = await confirmDialog.confirm({
          title: '检测到远端在线表格有新改动',
          message: `${res.message || '远端在线表格存在本地尚未拉取的变更。'} 建议先取消并点「立即检查并同步」合并；若确认本地为准，可强制覆盖远端。${sampleSuffix}`,
          confirmText: '仍以本地覆盖远端',
          cancelText: '取消（先去拉取同步）',
          danger: true,
        })
        if (ok) {
          await pushMatchingToConnector(connector, true)
        } else {
          appStore.showNotification('已取消推送，请先点击「立即检查并同步」合并远端改动。', 'info')
        }
        return
      }
      const err = hasBridgeError(res)
      if (err || res.ok === false) {
        appStore.showNotification(`推送配型表失败: ${res.message || err || '未知错误'}`, 'error')
        return
      }
      await Promise.all([loadConnectors(), loadSyncRuns()])
      if (res.verified === false) {
        appStore.showNotification(
          `推送已完成写入但远端核验未通过：${res.message || '请检查在线表保存状态后重新推送'}`,
          'warning'
        )
        return
      }
      appStore.showNotification(res.message || '已将配型矩阵与汇总推送至在线表格', 'success')
    } finally {
      pushingConnectorId.value = ''
    }
  }

  async function pushStrainRecordsToConnector(
    connector: BiobankConnectorRecord,
    options?: { forceOverwrite?: boolean; skipConflicts?: boolean }
  ): Promise<void> {
    pushingStrainConnectorId.value = connector.id
    try {
      const payload: { force_overwrite?: boolean; skip_conflicts?: boolean } = {}
      if (options?.forceOverwrite) {
        payload.force_overwrite = true
      } else if (options?.skipConflicts) {
        payload.skip_conflicts = true
      }
      const res = await getBridge().pushStrainRecordsToConnector(connector.id, payload)
      if (
        !options?.forceOverwrite &&
        !options?.skipConflicts &&
        (res.conflict || res.error_code === 'remote_conflict')
      ) {
        conflictDialogState.value = {
          open: true,
          mode: 'strain_push',
          connector,
          message: res.message || '检测到远端台账存在未同步修改，已暂停写入以防误覆盖。',
          conflicts: Array.isArray(res.conflicts) ? res.conflicts : [],
          remoteNewerSkipped: Array.isArray(res.remote_newer_skipped) ? res.remote_newer_skipped : [],
          safePushCount: Number(res.safe_push_count ?? 0),
          preservedLocalCount: 0,
        }
        return
      }
      const err = hasBridgeError(res)
      if (err || res.ok === false) {
        appStore.showNotification(
          `推送台账变更失败: ${res.message || err || '未知错误'}`,
          'error'
        )
        return
      }
      closeConflictDialog()
      await Promise.all([loadConnectors(), loadSyncRuns()])
      if (res.failed_count && res.failed_count > 0) {
        appStore.showNotification(
          `已同步 ${res.pushed_count ?? 0} 条，仍有 ${res.failed_count} 条失败: ${res.message || ''}`,
          'warning'
        )
        return
      }
      if (res.verified === false) {
        appStore.showNotification(
          `写入已完成但回读核验未通过: ${res.message || '请刷新在线表确认'}`,
          'warning'
        )
        return
      }
      const remoteNewerCount = Number(res.remote_newer_skipped_count ?? 0)
      const remoteNewerSuffix =
        remoteNewerCount > 0 && !(res.message || '').includes('保留远端')
          ? `（已自动保留远端他人新增修改 ${remoteNewerCount} 处，建议随后拉取同步）`
          : ''
      const baseMessage =
        res.pushed_count && res.pushed_count > 0
          ? `已将 ${res.pushed_count} 条台账记录同步到在线表格并完成回读核验${
              res.checked_count ? `（核对 ${res.checked_count} 条）` : ''
            }${remoteNewerSuffix}`
          : `${res.message || '本地台账与在线表格已一致'}${remoteNewerSuffix}`
      appStore.showNotification(baseMessage, remoteNewerCount > 0 ? 'warning' : 'success')
    } finally {
      pushingStrainConnectorId.value = ''
    }
  }

  async function retryPushStrainSkipConflicts(): Promise<void> {
    const conn = conflictDialogState.value.connector
    if (!conn) return
    await pushStrainRecordsToConnector(conn, { skipConflicts: true })
  }

  async function retryPushStrainForceOverwrite(): Promise<void> {
    const conn = conflictDialogState.value.connector
    if (!conn) return
    await pushStrainRecordsToConnector(conn, { forceOverwrite: true })
  }

  async function openWizardFromConflictDialog(): Promise<void> {
    const conn = conflictDialogState.value.connector
    closeConflictDialog()
    if (conn) {
      await openSyncWizard(conn)
    }
  }

  async function openSyncWizard(connector: BiobankConnectorRecord): Promise<void> {
    await loadMatchingPanels()
    syncTargetConnector.value = connector
  }

  function closeSyncWizard(): void {
    syncTargetConnector.value = null
  }

  async function openQuickClipboardSync(): Promise<void> {
    const existing = connectors.value.find((item) => item.plugin_id === 'clipboard_tabular' && item.enabled)
    if (existing) {
      await openSyncWizard(existing)
      return
    }
    const clipboardPlugin = plugins.value.find((p) => p.plugin_id === 'clipboard_tabular')
    if (clipboardPlugin && !clipboardPlugin.enabled) {
      appStore.showNotification('剪贴板表格粘贴插件当前已停用，请先在插件市场启用', 'warning')
      activeTab.value = 'plugins'
      return
    }
    loading.value = true
    try {
      const res = await getBridge().createBiobankConnector({
        plugin_id: 'clipboard_tabular',
        name: '剪贴板表格快速同步',
        enabled: true,
        target_type: 'matching_assays',
        config: { delimiter: 'auto' },
      })
      const err = hasBridgeError(res)
      if (err || !res.connector) {
        appStore.showNotification(`创建剪贴板连接器失败: ${err || '未知错误'}`, 'error')
        openCreateConnector('clipboard_tabular')
        return
      }
      await loadConnectors()
      await openSyncWizard(res.connector)
    } finally {
      loading.value = false
    }
  }

  async function testConnector(connectorId: string): Promise<void> {
    testingConnectorId.value = connectorId
    try {
      const res = await getBridge().testBiobankConnector(connectorId)
      const err = hasBridgeError(res)
      if (err) {
        appStore.showNotification(`连通测试失败: ${err}`, 'error')
        return
      }
      if (res.ok) {
        appStore.showNotification(res.message || '连接器连通测试通过', 'success')
      } else {
        appStore.showNotification(res.message || '连接器连通测试未通过', 'warning')
      }
    } finally {
      testingConnectorId.value = ''
    }
  }

  async function deleteConnector(connector: BiobankConnectorRecord): Promise<void> {
    const confirmed = await confirmDialog.confirm({
      title: '删除数据连接器',
      message: `确定要删除连接器「${connector.name}」吗？关联密钥将一并清除，已保存的本地备份会保留。`,
      confirmText: '确认删除',
      danger: true,
    })
    if (!confirmed) return

    const res = await getBridge().deleteBiobankConnector(connector.id)
    const err = hasBridgeError(res)
    if (err) {
      appStore.showNotification(`删除失败: ${err}`, 'error')
      return
    }
    appStore.showNotification(`已删除连接器「${connector.name}」`, 'success')
    await loadConnectors()
  }

  async function handleConnectorSaved(saved: BiobankConnectorRecord): Promise<void> {
    editingConnector.value = saved
    await loadConnectors()
  }

  async function handleSyncCommitted(): Promise<void> {
    syncTargetConnector.value = null
    await Promise.all([loadConnectors(), loadSyncRuns()])
    try {
      await strainStore.initFromDatabase(true)
    } catch (err) {
      log.warn('刷新全库样本缓存失败:', err)
    }
  }

  async function openSnapshot(run: BiobankSyncRun): Promise<void> {
    loading.value = true
    try {
      const res = await getBridge().getBiobankSyncSnapshot(run.id)
      const err = hasBridgeError(res)
      if (err || !res.snapshot) {
        appStore.showNotification(`读取本地快照失败: ${err || '快照文件不存在'}`, 'error')
        return
      }
      selectedSnapshotRun.value = run
      selectedSnapshot.value = res.snapshot
    } finally {
      loading.value = false
    }
  }

  function closeSnapshot(): void {
    selectedSnapshot.value = null
    selectedSnapshotRun.value = null
  }

  async function deleteSyncRun(run: BiobankSyncRun): Promise<void> {
    const confirmed = await confirmDialog.confirm({
      title: '清理同步记录与快照',
      message: `确定要删除同步记录「${run.id}」及其本地备份快照吗？此操作不可撤销。`,
      confirmText: '确认清理',
      danger: true,
    })
    if (!confirmed) return

    cleaningRuns.value = true
    try {
      const res = await getBridge().deleteBiobankSyncRun(run.id)
      const err = hasBridgeError(res)
      if (err) {
        appStore.showNotification(`清理同步快照失败: ${err}`, 'error')
        return
      }
      if (selectedSnapshotRun.value?.id === run.id || selectedSnapshot.value?.run_id === run.id) {
        closeSnapshot()
      }
      await loadSyncRuns()
      appStore.showNotification(
        `已清理同步记录（删除 ${res.deleted_runs ?? 1} 条记录，${res.deleted_files ?? 0} 个快照文件）`,
        'success'
      )
    } finally {
      cleaningRuns.value = false
    }
  }

  async function cleanupSyncRuns(keepLatest: number): Promise<void> {
    const isClearAll = keepLatest === 0
    const confirmed = await confirmDialog.confirm({
      title: isClearAll ? '清空全部快照' : `保留最近 ${keepLatest} 条快照`,
      message: isClearAll
        ? '确定要清空全部同步记录与本地快照文件吗？此操作不可撤销。'
        : `确定要清理历史同步记录与快照，仅保留最近 ${keepLatest} 条吗？此操作不可撤销。`,
      confirmText: isClearAll ? '确认清空' : '确认清理',
      danger: true,
    })
    if (!confirmed) return

    cleaningRuns.value = true
    try {
      const res = await getBridge().cleanupBiobankSyncRuns({ keep_latest: keepLatest })
      const err = hasBridgeError(res)
      if (err) {
        appStore.showNotification(`批量清理快照失败: ${err}`, 'error')
        return
      }
      await loadSyncRuns()
      const openRunId =
        selectedSnapshotRun.value?.id ??
        (typeof selectedSnapshot.value?.run_id === 'string' ? selectedSnapshot.value.run_id : null)
      if (openRunId && !syncRuns.value.some((item) => item.id === openRunId)) {
        closeSnapshot()
      }
      const deletedRuns = res.deleted_runs ?? 0
      const deletedFiles = res.deleted_files ?? 0
      appStore.showNotification(
        deletedRuns > 0
          ? `已清理 ${deletedRuns} 条同步记录与 ${deletedFiles} 个本地快照文件`
          : '当前没有需要清理的同步记录',
        deletedRuns > 0 ? 'success' : 'info'
      )
    } finally {
      cleaningRuns.value = false
    }
  }

  let isWorkspaceActive = true
  let cleanupConnectorEvent: (() => void) | null = onEvent((type: string, rawData: unknown) => {
    if (!isWorkspaceActive) return
    const payload = (rawData || {}) as { module?: string }
    if (type === 'data_updated' && payload.module === 'biobank_connectors') {
      void Promise.all([loadConnectors(), loadSyncRuns(), loadSchedulerStatus()])
    }
  })

  let expiryTimer: ReturnType<typeof setInterval> | null = null

  function startExpiryTimer(): void {
    if (expiryTimer !== null) return
    expiryTimer = setInterval(() => {
      if (!isWorkspaceActive) return
      const browserConns = connectors.value.filter((c) => c.plugin_id === 'tencent_docs_browser')
      for (const conn of browserConns) {
        const st = browserLoginStatusByConnectorId.value[conn.id]
        if (!st?.logged_in) continue
        const expMs = st.expires_at ? Date.parse(st.expires_at) : NaN
        if ((Number.isFinite(expMs) && Date.now() >= expMs) || st.remaining_sec !== undefined) {
          void refreshBrowserStatus(conn.id)
        }
      }
    }, 30_000)
  }

  function stopExpiryTimer(): void {
    if (expiryTimer !== null) {
      clearInterval(expiryTimer)
      expiryTimer = null
    }
  }

  if (getCurrentInstance()) {
    onMounted(() => {
      isWorkspaceActive = true
      startExpiryTimer()
    })
    onActivated(() => {
      isWorkspaceActive = true
      startExpiryTimer()
    })
    onDeactivated(() => {
      isWorkspaceActive = false
      stopExpiryTimer()
    })
    onUnmounted(() => {
      isWorkspaceActive = false
      stopExpiryTimer()
      if (cleanupConnectorEvent) {
        cleanupConnectorEvent()
        cleanupConnectorEvent = null
      }
    })
  }

  return {
    plugins,
    connectors,
    syncRuns,
    remoteCatalogUrl,
    remoteCatalogItems,
    activeTab,
    editingConnector,
    syncTargetConnector,
    selectedSnapshot,
    loading,
    configModalOpen,
    presetPluginId,
    presetTargetType,
    testingConnectorId,
    pushingConnectorId,
    pushingStrainConnectorId,
    browserLoginConnectorId,
    browserLoginStatusByConnectorId,
    remoteLoginConnector,
    closeRemoteLogin,
    refreshAllBrowserStatuses,
    formatBrowserLoginBadge,
    isBrowserLoginEffective,
    selectedSnapshotRun,
    matchingPanels,
    schedulerStatus,
    checkingConnectorId,
    savingAutoSyncConnectorId,
    togglingScheduler,
    cleaningRuns,
    conflictDialogState,
    closeConflictDialog,
    retryPushStrainSkipConflicts,
    retryPushStrainForceOverwrite,
    openWizardFromConflictDialog,
    loadPlugins,
    loadConnectors,
    loadSyncRuns,
    loadSchedulerStatus,
    refreshAll,
    refreshBrowserStatus,
    launchBrowserLogin,
    toggleSchedulerPause,
    saveConnectorAutoSync,
    checkConnectorNow,
    pushMatchingToConnector,
    pushStrainRecordsToConnector,
    openCreateConnector,
    openEditConnector,
    closeConfigModal,
    openSyncWizard,
    closeSyncWizard,
    openQuickClipboardSync,
    testConnector,
    deleteConnector,
    handleConnectorSaved,
    handleSyncCommitted,
    openSnapshot,
    closeSnapshot,
    deleteSyncRun,
    cleanupSyncRuns,
  }
}
