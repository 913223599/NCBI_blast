/**
 * useSangonOrderActions.ts - 生工 16S 目录迁移、下载认领、队列执行、清理与认证操作
 */
import type { ComputedRef, Ref } from 'vue'
import type {
  SangonMailAuthSnapshot,
  SangonMailConfigSnapshot,
  SangonMailConfigSubmitPayload,
} from '../../components/SangonMailConfigModal.vue'
import type {
  BrowserEnvStatus,
  DownloadCandidateItem,
  OrderFilterKey,
  SangonAuthMeta,
  SangonOrderItem,
  SangonRuntimeState,
} from '../../sangonTypes'
import { describeMigration, getJson, postJson, type MigrationInfo } from '../../api'
import { extractErrorMessage, isOrderDownloadableImpl } from './useSangonPipelineShared'

const API = '/api/other_tools/sangon_16s'
const MAIL_API = '/api/other_tools/mail_pipeline'
const BROWSER_ENV_API = '/api/other_tools/browser_env'

interface SettingsResponse {
  settings?: {
    sangon_root?: string
    downloads_dir?: string
  }
  migration?: MigrationInfo
  sangon_auth?: SangonAuthMeta
}

interface ImportDownloadsResponse {
  created_dirs?: string[]
  scanned_zips?: number
  imported_count?: number
  skipped_existing?: number
}

interface RunPipelineResponse {
  runtime?: SangonRuntimeState
}

interface CleanupResponse {
  scan_index_cleared?: number
  removed_count?: number
  freed_mb?: number
}

export interface MailPipelineRawConfig {
  imap_server?: string
  imap_port?: number
  account?: string
  sender_whitelist?: string[]
  subject_keywords?: string[]
  attachment_exts?: string[]
  max_attach_size_mb?: number
  since_days?: number
  download_dir?: string
  mark_seen?: boolean
  smtp_server?: string
  smtp_port?: number
  smtp_account?: string
  smtp_display_name?: string
  reply_to?: string
  send_dir?: string
}

interface MailOverviewAuthResponse {
  config?: MailPipelineRawConfig
  auth?: Partial<SangonMailAuthSnapshot>
}

interface MailConfigSaveResponse {
  config?: MailPipelineRawConfig
}

interface SangonAuthResponse {
  sangon_auth?: SangonAuthMeta
}

export interface SangonOrderActionsContext {
  sangonRoot: Ref<string>
  downloadsDir: Ref<string>
  activeOrders: ComputedRef<SangonOrderItem[]>
  checkedOrderNames: Ref<string[]>
  selectedOrder: Ref<SangonOrderItem | null>
  orderFilter: Ref<OrderFilterKey>
  checkedDownloadableNames: ComputedRef<string[]>
  downloadableOrders: ComputedRef<SangonOrderItem[]>
  awaitingDownloadCount: ComputedRef<number>
  runnableOrdersCount: ComputedRef<number>
  forceReblast: Ref<boolean>
  autoBlastAfterDownload: Ref<boolean>
  autoConfirmFee: Ref<boolean>
  sangonAuth: Ref<SangonAuthMeta>
  browserEnv: Ref<BrowserEnvStatus | null>
  repairingBrowser: Ref<boolean>
  showSangonAuthModal: Ref<boolean>
  sangonAuthHint: Ref<string>
  pendingDownloadTask: Ref<{ orderNames: string[]; autoRunBlast: boolean; forceRedownload?: boolean } | null>
  showCleanup: Ref<boolean>
  cleanupTargetOrders: Ref<string[]>
  showAuthModal: Ref<boolean>
  mailAccount: Ref<string>
  mailDisplayName: Ref<string>
  mailReplyTo: Ref<string>
  mailRawConfig: Ref<MailPipelineRawConfig>
  mailConfigForm: Ref<SangonMailConfigSnapshot>
  mailAuthInfo: Ref<SangonMailAuthSnapshot>
  mailConfigHint: Ref<string>
  pendingMailAction: Ref<'scan_mail' | null>
  recentCreatedDirs: Ref<string[]>
  runtime: Ref<SangonRuntimeState>
  trackingRun: Ref<boolean>
  showLogs: Ref<boolean>
  busy: Ref<boolean>
  setInfo: (msg: string) => void
  setError: (err: unknown) => void
  loadOverview: () => Promise<void>
  selectOrderAndLoadResults: (order: SangonOrderItem) => Promise<void>
  scheduleFollowUpRefresh: () => void
  clearFollowUpTimer: () => void
  onMailConfigSavedScan?: () => Promise<void>
}

export function useSangonOrderActions(ctx: SangonOrderActionsContext) {
  async function handleSaveRoot(newRoot: string): Promise<void> {
    ctx.busy.value = true
    ctx.setInfo('正在更新目录并迁移数据...')
    try {
      const data = await postJson<SettingsResponse>(`${API}/settings`, { sangon_root: newRoot, migrate: true })
      ctx.sangonRoot.value = data.settings?.sangon_root || newRoot
      const migMsg = describeMigration(data.migration)
      ctx.setInfo(migMsg ? `目录已更新。${migMsg}` : '目录已更新')
      ctx.selectedOrder.value = null
      await ctx.loadOverview()
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.busy.value = false
    }
  }

  async function handleSaveDownloadsDir(newDl: string): Promise<void> {
    ctx.busy.value = true
    ctx.setInfo('正在更新浏览器下载目录...')
    try {
      const data = await postJson<SettingsResponse>(`${API}/settings`, { downloads_dir: newDl, migrate: false })
      ctx.downloadsDir.value = data.settings?.downloads_dir || newDl
      ctx.setInfo('浏览器下载目录已更新')
      await ctx.loadOverview()
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.busy.value = false
    }
  }

  async function handleImportDownloads(autoCreateOrder = false, targetOrders: string[] = []): Promise<void> {
    ctx.busy.value = true
    const orderScope = targetOrders.length ? targetOrders : ctx.checkedOrderNames.value
    ctx.setInfo(
      targetOrders.length === 1 ? `正在认领订单 ${targetOrders[0]} 的下载包...` : '正在从浏览器下载目录认领生工压缩包...'
    )
    try {
      const data = await postJson<ImportDownloadsResponse>(`${API}/import_downloads`, {
        sangon_root: ctx.sangonRoot.value || null,
        downloads_dir: ctx.downloadsDir.value || null,
        order_names: orderScope,
        auto_create_order: autoCreateOrder,
      })
      const createdCnt = (data.created_dirs || []).length
      const createdPart = createdCnt ? `，新建订单目录 ${createdCnt} 个` : ''
      ctx.setInfo(
        `下载包认领完成：扫描到 ${data.scanned_zips ?? 0} 个压缩包，新导入 ${data.imported_count ?? 0} 个${createdPart}，跳过已归档 ${data.skipped_existing ?? 0} 个`
      )
      await ctx.loadOverview()
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.busy.value = false
    }
  }

  async function handleClaimSingleOrder(order: SangonOrderItem): Promise<void> {
    await handleImportDownloads(false, [order.dir_name])
  }

  async function handleClaimSingleCandidate(cand: DownloadCandidateItem): Promise<void> {
    if (cand.matched_dir_name) {
      await handleImportDownloads(false, [cand.matched_dir_name])
    } else {
      await handleImportDownloads(true, [cand.order_no])
    }
  }

  function isOrderMissingGapWithLink(ord: SangonOrderItem): boolean {
    return (
      ord.sample_manifest_source !== 'order_page' &&
      (ord.missing_count || 0) > 0 &&
      Boolean(ord.download_url || ord.cx_order_id)
    )
  }

  async function handleRunPipeline(orderNames: string[] = []): Promise<void> {
    const targets = orderNames.length ? orderNames : ctx.orderFilter.value !== 'ignored' ? ctx.checkedOrderNames.value : []

    if (targets.length > 0) {
      const targetObjs = ctx.activeOrders.value.filter((o) => targets.includes(o.dir_name))
      if (targetObjs.some((o) => isOrderMissingGapWithLink(o))) {
        await handleAutoDownloadOrders(targets, true, true)
        return
      }
    }

    if (!targets.length && ctx.runnableOrdersCount.value === 0) {
      ctx.setInfo(
        ctx.awaitingDownloadCount.value > 0
          ? `当前没有可执行比对的订单：剩余 ${ctx.awaitingDownloadCount.value} 个订单尚未下载压缩包，可点击「自动下载」自动拉取，或手动「打开下载页」下载后认领（非测序通知单可忽略）`
          : '当前没有需要处理的生工 16S 订单'
      )
      return
    }

    ctx.clearFollowUpTimer()
    ctx.setInfo(targets.length ? `正在启动订单处理: ${targets.join(', ')}...` : '正在启动生工 16S 待处理流水线...')
    try {
      const data = await postJson<RunPipelineResponse>(`${API}/run_pipeline`, {
        sangon_root: ctx.sangonRoot.value,
        downloads_dir: ctx.downloadsDir.value || null,
        order_names: targets,
        evalue: '0.05',
        hitlist_size: '50',
        force_reblast: ctx.forceReblast.value,
      })
      ctx.trackingRun.value = true
      ctx.runtime.value = data.runtime || ctx.runtime.value
      ctx.setInfo(ctx.runtime.value?.last_message || '任务已在后台运行')
      ctx.scheduleFollowUpRefresh()
    } catch (err: unknown) {
      ctx.trackingRun.value = false
      ctx.setError(err)
    }
  }

  function openCleanupModal(orderNames?: string[]): void {
    const targets =
      orderNames && orderNames.length
        ? orderNames
        : ctx.checkedOrderNames.value.length
          ? ctx.checkedOrderNames.value
          : ctx.activeOrders.value.length
            ? ctx.activeOrders.value.map((o) => o.dir_name)
            : ['__ALL__']
    ctx.cleanupTargetOrders.value = targets
    ctx.showCleanup.value = true
  }

  async function confirmCleanup(targets: string[]): Promise<void> {
    ctx.busy.value = true
    try {
      const data = await postJson<CleanupResponse>(`${API}/cleanup`, {
        order_names: ctx.cleanupTargetOrders.value,
        targets,
      })
      ctx.showCleanup.value = false
      ctx.recentCreatedDirs.value = []
      const clearedPart = data.scan_index_cleared ? `，清除扫描记忆 ${data.scan_index_cleared} 条` : ''
      ctx.setInfo(`已清理 ${data.removed_count ?? 0} 项${clearedPart}，释放 ${data.freed_mb ?? 0} MB`)
      await ctx.loadOverview()
      if (ctx.selectedOrder.value) await ctx.selectOrderAndLoadResults(ctx.selectedOrder.value)
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.busy.value = false
    }
  }

  function applyMailOverviewSnapshot(data: MailOverviewAuthResponse): void {
    const cfg = data.config
    if (cfg) {
      ctx.mailRawConfig.value = { ...cfg }
      ctx.mailConfigForm.value = {
        imap_server: cfg.imap_server || 'imap.qq.com',
        imap_port: Number(cfg.imap_port) || 993,
        account: cfg.account || '',
        smtp_server: cfg.smtp_server || 'smtp.qq.com',
        smtp_port: Number(cfg.smtp_port) || 465,
        smtp_account: cfg.smtp_account || '',
        smtp_display_name: cfg.smtp_display_name || '元昇生物注释服务',
        reply_to: cfg.reply_to || '',
      }
      ctx.mailAccount.value = cfg.account || cfg.smtp_account || ''
      if (cfg.smtp_display_name) ctx.mailDisplayName.value = cfg.smtp_display_name
      ctx.mailReplyTo.value = cfg.reply_to || ''
    }
    if (data.auth) {
      ctx.mailAuthInfo.value = {
        imap_ready: Boolean(data.auth.imap_ready),
        imap_masked: data.auth.imap_masked || '',
        imap_file: data.auth.imap_file || '',
        smtp_ready: Boolean(data.auth.smtp_ready),
        smtp_masked: data.auth.smtp_masked || '',
        smtp_file: data.auth.smtp_file || '',
        smtp_separate: Boolean(data.auth.smtp_separate),
      }
    }
  }

  async function openAuthEditor(hint = '', afterSaveAction: 'scan_mail' | null = null): Promise<void> {
    ctx.mailConfigHint.value = hint
    ctx.pendingMailAction.value = afterSaveAction
    try {
      const data = await getJson<MailOverviewAuthResponse>(`${MAIL_API}/overview`)
      applyMailOverviewSnapshot(data)
    } catch {
      // 拉取概览失败时仍允许用户使用当前表单原地填写配置
    }
    ctx.showAuthModal.value = true
  }

  function closeAuthEditor(): void {
    ctx.showAuthModal.value = false
    ctx.mailConfigHint.value = ''
    ctx.pendingMailAction.value = null
  }

  async function saveMailConfig(payload: SangonMailConfigSubmitPayload): Promise<void> {
    ctx.busy.value = true
    let shouldTriggerScan = false
    try {
      const existing = ctx.mailRawConfig.value || {}
      // 保留原有邮件流水线的目录、白名单与过滤配置，仅覆盖本弹窗编辑的邮箱核心字段且不触发目录迁移
      const configBody = {
        imap_server: payload.imap_server,
        imap_port: payload.imap_port,
        account: payload.account,
        sender_whitelist: existing.sender_whitelist ?? [],
        subject_keywords: existing.subject_keywords ?? [],
        attachment_exts: existing.attachment_exts ?? ['.fasta', '.fa', '.fna', '.fas', '.fsa', '.seq', '.txt'],
        max_attach_size_mb: existing.max_attach_size_mb ?? 200,
        since_days: existing.since_days ?? 7,
        download_dir: existing.download_dir || 'results/email_downloads',
        mark_seen: Boolean(existing.mark_seen ?? false),
        smtp_server: payload.smtp_server,
        smtp_port: payload.smtp_port,
        smtp_account: payload.smtp_account,
        smtp_display_name: payload.smtp_display_name,
        reply_to: payload.reply_to,
        send_dir: existing.send_dir || 'results/email_sends',
        migrate: false,
      }
      const cfgResp = await postJson<MailConfigSaveResponse>(`${MAIL_API}/config`, configBody)
      applyMailOverviewSnapshot({ config: cfgResp.config || configBody })

      if (payload.imap_auth_code !== null || payload.smtp_auth_code !== null) {
        const authResp = await postJson<MailOverviewAuthResponse>(`${MAIL_API}/auth`, {
          imap_auth_code: payload.imap_auth_code,
          smtp_auth_code: payload.smtp_auth_code,
        })
        applyMailOverviewSnapshot(authResp)
      }

      shouldTriggerScan = ctx.pendingMailAction.value === 'scan_mail'
      ctx.showAuthModal.value = false
      ctx.mailConfigHint.value = ''
      ctx.pendingMailAction.value = null
      ctx.setInfo(`邮箱配置已保存（${payload.account}）`)
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.busy.value = false
    }

    if (shouldTriggerScan && ctx.onMailConfigSavedScan) {
      await ctx.onMailConfigSavedScan()
    }
  }

  function openSangonAuthEditor(hint = ''): void {
    ctx.sangonAuthHint.value = hint
    ctx.showSangonAuthModal.value = true
  }

  function closeSangonAuthEditor(): void {
    ctx.showSangonAuthModal.value = false
    ctx.pendingDownloadTask.value = null
  }

  async function handleAutoDownloadOrders(
    orderNames: string[] = [],
    autoRunBlast = ctx.autoBlastAfterDownload.value,
    forceRedownload = false
  ): Promise<void> {
    const targets = orderNames.length
      ? orderNames
      : ctx.orderFilter.value !== 'ignored' && ctx.checkedDownloadableNames.value.length > 0
        ? ctx.checkedDownloadableNames.value
        : []

    const targetOrderObjs = targets.length
      ? ctx.activeOrders.value.filter((o) =>
          targets.includes(o.dir_name) &&
          (forceRedownload ? Boolean(o.download_url || o.cx_order_id) : isOrderDownloadableImpl(o))
        )
      : ctx.downloadableOrders.value

    if (!targetOrderObjs.length) {
      ctx.setInfo('当前没有可自动下载的待处理订单（请确认已运行「检查新订单」获取下载链接，或直接点击待认领下载包）')
      return
    }

    const needsWebLogin =
      forceRedownload ||
      targetOrderObjs.some(
        (o) => !o.download_zip_ready && Boolean(o.download_url || o.cx_order_id)
      )
    if (needsWebLogin && (!ctx.sangonAuth.value.account || !ctx.sangonAuth.value.password_ready)) {
      ctx.pendingDownloadTask.value = { orderNames: targets, autoRunBlast, forceRedownload }
      openSangonAuthEditor('检测到需登录生工官网下载压缩包，请先保存一次生工账号与登录密码（保存后将自动继续下载）。')
      return
    }
    if (needsWebLogin && ctx.browserEnv.value && !ctx.browserEnv.value.enabled) {
      openSangonAuthEditor(
        '当前未启用自动下载浏览器，请先在下方勾选启用并保存检查。'
      )
      return
    }

    ctx.clearFollowUpTimer()
    ctx.setInfo(
      forceRedownload
        ? `检测到缺号订单，正在重走流程：重新下载并比对（待处理 ${targetOrderObjs.length} 个）...`
        : autoRunBlast
          ? `正在启动自动下载并接续 16S 比对（待处理 ${targetOrderObjs.length} 个）...`
          : `正在启动自动认领/官网下载（待处理 ${targetOrderObjs.length} 个）...`
    )
    try {
      const data = await postJson<RunPipelineResponse>(`${API}/download_orders`, {
        sangon_root: ctx.sangonRoot.value || null,
        downloads_dir: ctx.downloadsDir.value || null,
        order_names: targets,
        auto_run_blast: autoRunBlast,
        auto_confirm_fee: ctx.autoConfirmFee.value,
        evalue: '0.05',
        hitlist_size: '50',
        force_reblast: forceRedownload ? true : ctx.forceReblast.value,
        force_redownload: forceRedownload,
      })
      ctx.trackingRun.value = true
      ctx.showLogs.value = true
      ctx.runtime.value = data.runtime || ctx.runtime.value
      ctx.setInfo(ctx.runtime.value?.last_message || '自动下载任务已在后台启动')
      ctx.scheduleFollowUpRefresh()
    } catch (err: unknown) {
      ctx.trackingRun.value = false
      const detail = extractErrorMessage(err)
      if (detail.includes('生工账号配置') || detail.includes('账号与登录密码')) {
        ctx.pendingDownloadTask.value = { orderNames: targets, autoRunBlast, forceRedownload }
        openSangonAuthEditor(detail)
      } else {
        ctx.setError(err)
      }
    }
  }

  async function handleSaveSangonAuth(payload: {
    account: string
    password: string | null
    auto_confirm_fee: boolean
  }): Promise<void> {
    ctx.busy.value = true
    try {
      const data = await postJson<SangonAuthResponse>(`${API}/auth`, payload)
      if (data.sangon_auth) {
        ctx.sangonAuth.value = data.sangon_auth
        ctx.autoConfirmFee.value = data.sangon_auth.auto_confirm_fee ?? payload.auto_confirm_fee
      }
      ctx.showSangonAuthModal.value = false
      const nextTask = ctx.pendingDownloadTask.value
      ctx.pendingDownloadTask.value = null
      if (nextTask && ctx.sangonAuth.value.account && ctx.sangonAuth.value.password_ready) {
        ctx.setInfo('生工账号配置已保存，正在自动接续下载流程...')
        await handleAutoDownloadOrders(nextTask.orderNames, nextTask.autoRunBlast, nextTask.forceRedownload)
        return
      }
      ctx.setInfo('生工官网账号配置已保存（密码已独立存放于本地 .sangon_auth）')
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.busy.value = false
    }
  }

  async function handleClearSangonPassword(): Promise<void> {
    ctx.busy.value = true
    try {
      const data = await postJson<SangonAuthResponse>(`${API}/auth`, { password: '' })
      if (data.sangon_auth) ctx.sangonAuth.value = data.sangon_auth
      ctx.setInfo('已清除本地保存的生工登录密码')
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.busy.value = false
    }
  }

  async function handleToggleAutoConfirmFee(): Promise<void> {
    try {
      const data = await postJson<SettingsResponse>(`${API}/settings`, { auto_confirm_fee: ctx.autoConfirmFee.value })
      if (data.sangon_auth) {
        ctx.sangonAuth.value = data.sangon_auth
      } else {
        ctx.sangonAuth.value = { ...ctx.sangonAuth.value, auto_confirm_fee: ctx.autoConfirmFee.value }
      }
      ctx.setInfo(
        ctx.autoConfirmFee.value
          ? '已开启：遇到 KBSeq 费用确认弹窗将自动点击确定下载'
          : '已关闭：遇到费用确认弹窗将跳过并等待人工确认'
      )
    } catch (err: unknown) {
      ctx.setError(err)
    }
  }

  async function handleRepairBrowser(payload?: {
    enabled?: boolean
    headless?: boolean
    use_system_browser_fallback?: boolean
    auto_install?: boolean
    probe_launch?: boolean
  }): Promise<void> {
    ctx.repairingBrowser.value = true
    try {
      const data = await postJson<BrowserEnvStatus>(`${BROWSER_ENV_API}/repair`, {
        auto_install: true,
        probe_launch: true,
        ...(payload || {}),
      })
      ctx.browserEnv.value = data
      const acts = (data.actions || []).filter(Boolean)
      if (data.ready) {
        const modeName = data.mode || 'playwright_chromium'
        ctx.setInfo(acts.length ? `无头浏览器已自修复并就绪 (${modeName})：${acts.join('；')}` : `无头浏览器检查通过 (${modeName})`)
      } else if (!data.enabled) {
        ctx.setInfo('已保存设置：自动下载浏览器已禁用')
      } else {
        const detail = (data.warnings || []).join('；') || data.issues?.[0]?.message || '仍未就绪，请检查网络或配置'
        ctx.setError(`无头浏览器自修复未完全就绪：${detail}`)
      }
    } catch (err: unknown) {
      ctx.setError(err)
    } finally {
      ctx.repairingBrowser.value = false
    }
  }

  async function handleSyncOrderManifests(orderNames: string[] = []): Promise<void> {
    const targets = orderNames.length ? orderNames : []
    if (!ctx.sangonAuth.value.account || !ctx.sangonAuth.value.password_ready) {
      openSangonAuthEditor('同步生工订单样本明细需要登录生工官网，请先保存账号与登录密码。')
      return
    }
    ctx.clearFollowUpTimer()
    ctx.setInfo(
      targets.length === 1
        ? `正在同步订单 ${targets[0]} 的生工样本明细...`
        : targets.length > 1
          ? `正在同步所选 ${targets.length} 个订单的生工样本明细...`
          : '正在同步全部订单的生工样本明细...'
    )
    try {
      const data = await postJson<RunPipelineResponse>(`${API}/sync_manifests`, {
        sangon_root: ctx.sangonRoot.value || null,
        order_names: targets,
      })
      ctx.trackingRun.value = true
      ctx.runtime.value = data.runtime || ctx.runtime.value
      ctx.setInfo(ctx.runtime.value?.last_message || '订单明细同步任务已在后台启动')
      ctx.scheduleFollowUpRefresh()
    } catch (err: unknown) {
      ctx.trackingRun.value = false
      const detail = extractErrorMessage(err)
      if (detail.includes('生工账号配置') || detail.includes('账号与密码')) {
        openSangonAuthEditor(detail)
      } else {
        ctx.setError(err)
      }
    }
  }

  return {
    handleSaveRoot,
    handleSaveDownloadsDir,
    handleImportDownloads,
    handleClaimSingleOrder,
    handleClaimSingleCandidate,
    handleRunPipeline,
    openCleanupModal,
    confirmCleanup,
    openAuthEditor,
    closeAuthEditor,
    saveMailConfig,
    openSangonAuthEditor,
    closeSangonAuthEditor,
    handleAutoDownloadOrders,
    handleSyncOrderManifests,
    handleSaveSangonAuth,
    handleClearSangonPassword,
    handleToggleAutoConfirmFee,
    handleRepairBrowser,
  }
}
