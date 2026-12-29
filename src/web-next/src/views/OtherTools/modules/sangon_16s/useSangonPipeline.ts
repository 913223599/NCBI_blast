/**
 * useSangonPipeline - 生工 16S 测序结果自动化 BLAST 与导出状态机（聚合 Facade）
 * 辅助函数已拆离至 ./sangonHelpers.ts，邮件操作至 ./useSangonMailActions.ts，订单与认证操作至 ./useSangonOrderActions.ts。
 */
import { computed, onMounted, onUnmounted, ref, watch, type Ref } from 'vue'
import { useRouter } from 'vue-router'
import { getBridge } from '../../../../bridge'
import { useAppStore } from '../../../../stores/app'
import { useStrainStore, type PreservationDraftItem, type StrainRecord } from '../../../../stores/strain'
import { parseTubeSlotLabels } from '../../../../stores/strain/freezerNaming'
import { createLogger } from '../../../../utils/logger'
import type { MailDraftPayload } from '../../components/MailComposeModal.vue'
import type { CleanupOption } from '../../components/CleanupDialog.vue'
import type {
  SangonMailAuthSnapshot,
  SangonMailConfigSnapshot,
} from '../../components/SangonMailConfigModal.vue'
import type {
  BrowserEnvStatus,
  DownloadCandidateItem,
  IgnoredOrderRule,
  MailScanSummary,
  OrderFilterKey,
  SangonAuthMeta,
  SangonFailedSampleItem,
  SangonOrderItem,
  SangonRuntimeState,
  SangonSampleManifestSource,
  SangonSettingsMeta,
  ScannedMailItem,
} from '../../sangonTypes'
import { getJson, openLocalPath, postJson } from '../../api'
import {
  buildCsvWithBom,
  normalizeOriginalCodeValue,
  ORIGINAL_CODE_HEADER,
  parseOriginalCodesFromClipboard,
} from '../../../../utils/originalCodePaste'
import {
  extractErrorMessage,
  isProcessingStatus,
  normalizeOrderKeyFrontend,
  statusLabel,
} from './sangonHelpers'
import { hasOrderDownloadChannelImpl, isOrderDownloadableImpl } from './useSangonPipelineShared'
import { useSangonMailActions } from './useSangonMailActions'
import { useSangonOrderActions, type MailPipelineRawConfig } from './useSangonOrderActions'

export { isProcessingStatus, normalizeOrderKeyFrontend, statusLabel }

const API = '/api/other_tools/sangon_16s'
const MAIL_API = '/api/other_tools/mail_pipeline'
const logger = createLogger('SangonPipeline')

interface OrderResultsResponse {
  order_no?: string
  dir_name: string
  headers?: string[]
  rows?: Array<Record<string, string>>
  updated_count?: number
  sample_manifest_source?: SangonSampleManifestSource
  failed_samples?: SangonFailedSampleItem[]
}

interface OverviewResponse {
  sangon_root?: string
  downloads_dir?: string
  root_exists?: boolean
  db_16s_ready?: boolean
  orders?: SangonOrderItem[]
  download_candidates?: DownloadCandidateItem[]
  ignored_download_count?: number
  settings?: Partial<SangonSettingsMeta>
  sangon_auth?: SangonAuthMeta
  browser_env?: BrowserEnvStatus
  runtime?: SangonRuntimeState
}

interface MailOverviewConfigResponse {
  config?: MailPipelineRawConfig
  auth?: Partial<SangonMailAuthSnapshot>
}

export function useSangonPipeline(mailRecordsRef?: Ref<{ expand?: () => void } | null>) {
  const safeMailRecordsRef = mailRecordsRef ?? ref<{ expand?: () => void } | null>(null)
  const strainStore = useStrainStore()
  const appStore = useAppStore()
  let router: ReturnType<typeof useRouter> | undefined
  try {
    router = useRouter()
  } catch {
    router = undefined
  }
  const sangonRoot = ref('')
  const downloadsDir = ref('')
  const rootExists = ref(false)
  const db16sReady = ref(false)
  const orders = ref<SangonOrderItem[]>([])
  const downloadCandidates = ref<DownloadCandidateItem[]>([])
  const ignoredDownloadCount = ref(0)
  const ignoredOrdersMap = ref<Record<string, IgnoredOrderRule>>({})
  const ignoreKeywords = ref<string[]>([])
  const showIgnoreModal = ref(false)
  const mailAccount = ref('')
  const mailDisplayName = ref('元昇生物注释服务')
  const mailReplyTo = ref('')

  const orderFilter = ref<OrderFilterKey>('all')
  const orderPage = ref(1)
  const orderPageSize = ref(6)

  const checkedOrderNames = ref<string[]>([])
  const selectedOrder = ref<SangonOrderItem | null>(null)
  const resultHeaders = ref<string[]>([])
  const resultRows = ref<Array<Record<string, string>>>([])
  const failedRowMetaMap = ref<Record<string, SangonFailedSampleItem>>({})
  const checkedResultQueries = ref<string[]>([])
  const resultAnchorQuery = ref<string | null>(null)
  let suppressNextChangeKey: string | null = null
  const sendingToPreservation = ref(false)
  const sendingToReport = ref(false)

  async function sendOrderToDetectionReport(order: SangonOrderItem | null): Promise<void> {
    if (!order) return
    sendingToReport.value = true
    errorMessage.value = ''
    try {
      await flushOriginalCodesSave(true)
      const res = await postJson<{ project?: { project_id?: string } }>(
        '/api/other_tools/detection_report/import/from-sangon',
        {
          order_name: order.dir_name,
          sangon_root: sangonRoot.value || undefined,
        }
      )
      const projectId = res.project?.project_id
      actionMessage.value = `已将订单 ${order.dir_name} 发送到检测报告工作台`
      if (projectId && router && typeof router.push === 'function') {
        await router.push({ path: '/automation/detection-report', query: { projectId } })
      }
    } catch (err: unknown) {
      errorMessage.value = extractErrorMessage(err)
    } finally {
      sendingToReport.value = false
    }
  }
  const searchKeyword = ref('')
  const resultPage = ref(1)
  const resultPageSize = ref(20)
  const originalCodesDirty = ref(false)
  const savingOriginalCodes = ref(false)
  const originalCodesSaveState = ref<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const forceReblast = ref(false)

  const scannedMails = ref<ScannedMailItem[]>([])
  const hasScannedMails = ref(false)
  const scanningMail = ref(false)
  const recentCreatedDirs = ref<string[]>([])

  const mailFilter = ref({
    dedup: true,
    autoCreate: true,
    ignoreHistory: false,
  })

  const mailSummary = ref<MailScanSummary>({
    rawTotal: 0,
    uniqueTotal: 0,
    dedupRemoved: 0,
    skippedKnown: 0,
    ignoredCount: 0,
    newCount: 0,
    createdCount: 0,
    existingCount: 0,
    nonSequencingCount: 0,
  })

  const busy = ref(false)
  const actionMessage = ref('')
  const errorMessage = ref('')

  const showCleanup = ref(false)
  const cleanupTargetOrders = ref<string[]>([])

  const showAuthModal = ref(false)
  const mailConfigLoaded = ref(false)
  const mailRawConfig = ref<MailPipelineRawConfig>({})
  const mailConfigForm = ref<SangonMailConfigSnapshot>({
    imap_server: 'imap.qq.com',
    imap_port: 993,
    account: '',
    smtp_server: 'smtp.qq.com',
    smtp_port: 465,
    smtp_account: '',
    smtp_display_name: '元昇生物注释服务',
    reply_to: '',
  })
  const mailAuthInfo = ref<SangonMailAuthSnapshot>({
    imap_ready: false,
    imap_masked: '',
    imap_file: '',
    smtp_ready: false,
    smtp_masked: '',
    smtp_file: '',
    smtp_separate: false,
  })
  const mailConfigHint = ref('')
  const pendingMailAction = ref<'scan_mail' | null>(null)
  const mailConfigSubmitLabel = computed(() =>
    pendingMailAction.value === 'scan_mail' ? '保存并重新检查新订单' : '保存配置'
  )

  const sangonAuth = ref<SangonAuthMeta>({
    account: '',
    password_ready: false,
    password_masked: '',
    password_file: '',
    auto_confirm_fee: true,
  })
  const browserEnv = ref<BrowserEnvStatus | null>(null)
  const repairingBrowser = ref(false)
  const showSangonAuthModal = ref(false)
  const sangonAuthHint = ref('')
  const autoConfirmFee = ref(true)
  const initializedSangonSettings = ref(false)
  const autoBlastAfterDownload = ref(true)
  const pendingDownloadTask = ref<{ orderNames: string[]; autoRunBlast: boolean; forceRedownload?: boolean } | null>(null)

  const showSendModal = ref(false)
  const loadingSendDraft = ref(false)
  const sendingMail = ref(false)
  const sendOrderTarget = ref<SangonOrderItem | null>(null)
  const sendDraft = ref<MailDraftPayload>({
    to: '',
    replyTo: '',
    fromName: '元昇生物注释服务',
    cc: '',
    subject: '',
    body: '',
    attachmentName: '',
  })

  const runtime = ref<SangonRuntimeState>({
    running: false,
    current_order: null,
    current_stage: 'idle',
    progress: 0,
    started_at: null,
    finished_at: null,
    last_message: '',
    summary: { total: 0, processed: 0, skipped_missing: 0, failed: 0 },
    logs: [],
  })
  const trackingRun = ref(false)
  const showLogs = ref(false)

  const cleanupOptions: CleanupOption[] = [
    { key: 'raw_extracted', label: '解压数据 (原始数据/)', desc: '删除解压出的文件，保留原始压缩包', checked: true },
    { key: 'blast_cache', label: 'BLAST 中间缓存', desc: '删除 results/blast/<订单>_16s 报告缓存', checked: true },
    { key: 'result_csv', label: '鉴定结果 CSV', desc: '删除 BLAST结果/16S鉴定结果.csv' },
    { key: 'order_dir', label: '整个订单目录', desc: '删除该订单全部文件夹与压缩包（同时保留清理记忆防止扫描重建）', danger: true },
    { key: 'scan_index', label: '清除扫描去重记忆', desc: '清空选中订单的已扫描/已清理记录，之后可被检查新订单再次识别' },
  ]

  let pollTimer: ReturnType<typeof setInterval> | null = null
  let followUpTimer: ReturnType<typeof setTimeout> | null = null
  let originalCodesSaveTimer: ReturnType<typeof setTimeout> | null = null
  let savedToastTimer: ReturnType<typeof setTimeout> | null = null
  let originalCodesRevision = 0

  function isOrderMarkedNew(ord: SangonOrderItem): boolean {
    return !ord.ignored && Boolean(ord.is_new || recentCreatedDirs.value.includes(ord.dir_name))
  }

  const activeOrders = computed(() => orders.value.filter((o) => !o.ignored))
  const ignoredOrders = computed(() => orders.value.filter((o) => Boolean(o.ignored)))
  const ignoredOrdersCount = computed(() => Object.keys(ignoredOrdersMap.value || {}).length)
  const claimableCandidates = computed(() => downloadCandidates.value.filter((c) => !c.archived && !c.ignored))

  const orderFilterTabs = computed(() => {
    let pending = 0
    let processing = 0
    let completed = 0
    for (const o of activeOrders.value) {
      if (o.status === 'pending') pending += 1
      else if (o.status === 'completed') completed += 1
      else processing += 1
    }
    return [
      { key: 'all' as OrderFilterKey, label: '全部', count: activeOrders.value.length },
      { key: 'pending' as OrderFilterKey, label: '待下载', count: pending },
      { key: 'processing' as OrderFilterKey, label: '处理中', count: processing },
      { key: 'completed' as OrderFilterKey, label: '已完成', count: completed },
      { key: 'ignored' as OrderFilterKey, label: '已忽略', count: ignoredOrders.value.length },
    ]
  })

  const filteredOrders = computed(() => {
    const f = orderFilter.value
    if (f === 'ignored') return ignoredOrders.value
    if (f === 'all') return activeOrders.value
    if (f === 'pending') return activeOrders.value.filter((o) => o.status === 'pending')
    if (f === 'completed') return activeOrders.value.filter((o) => o.status === 'completed')
    return activeOrders.value.filter((o) => isProcessingStatus(o.status))
  })

  const pagedOrders = computed(() => {
    const start = (orderPage.value - 1) * orderPageSize.value
    return filteredOrders.value.slice(start, start + orderPageSize.value)
  })

  function hasOrderSourceData(ord: SangonOrderItem): boolean {
    return Boolean(ord.zip_count > 0 || ord.consensus_fasta_count > 0 || ord.blast_report_count > 0 || ord.download_zip_ready)
  }

  function isOrderRunnable(ord: SangonOrderItem, reblast = forceReblast.value): boolean {
    if (ord.ignored) return false
    if (ord.status !== 'completed') return hasOrderSourceData(ord)
    return reblast && (ord.zip_count > 0 || ord.consensus_fasta_count > 0 || ord.blast_report_count > 0)
  }

  const runnableOrdersCount = computed(() => activeOrders.value.filter((o) => isOrderRunnable(o)).length)
  const downloadableOrders = computed(() => activeOrders.value.filter((o) => isOrderDownloadableImpl(o)))

  const checkedDownloadableNames = computed(() =>
    checkedOrderNames.value.filter((name) => {
      const ord = activeOrders.value.find((o) => o.dir_name === name)
      return ord ? isOrderDownloadableImpl(ord) : false
    })
  )

  const targetDownloadCount = computed(() =>
    checkedDownloadableNames.value.length > 0 ? checkedDownloadableNames.value.length : downloadableOrders.value.length
  )

  const awaitingDownloadCount = computed(() =>
    activeOrders.value.filter((o) => o.status === 'pending' && !hasOrderSourceData(o)).length
  )

  const needsWebLoginCount = computed(() =>
    downloadableOrders.value.filter((o) => !o.download_zip_ready && Boolean(o.download_url || o.cx_order_id)).length
  )

  const browserEnvShortLabel = computed(() => {
    if (!browserEnv.value) return '未检测'
    if (!browserEnv.value.enabled) return '已禁用'
    return browserEnv.value.ready ? '已就绪' : '需修复'
  })

  const showBrowserWarningBar = computed(() => {
    if (!browserEnv.value) return false
    if (!browserEnv.value.enabled) return needsWebLoginCount.value > 0
    return !browserEnv.value.ready
  })

  const browserFirstIssueText = computed(() => {
    const first = browserEnv.value?.issues?.[0]?.message
    if (first) return first
    if (browserEnv.value && !browserEnv.value.enabled) {
      return 'config.json 已配置 headless_browser.enabled=false，生工官网自动下载功能当前不可用'
    }
    return '无头浏览器 (Playwright Chromium) 尚未就绪，建议先执行自修复检查'
  })

  const runtimeLogsList = computed(() => runtime.value?.logs || [])

  const activeAdvancedTags = computed(() => {
    const tags: string[] = []
    if (forceReblast.value) tags.push('强制重新比对')
    if (!autoBlastAfterDownload.value) tags.push('仅下载暂不比对')
    if (!autoConfirmFee.value) tags.push('遇费用弹窗暂停')
    if (!mailFilter.value.dedup) tags.push('已关闭去重')
    if (!mailFilter.value.autoCreate) tags.push('仅识别不自动建目录')
    if (mailFilter.value.ignoreHistory) tags.push('忽略清理记忆')
    return tags
  })

  const filteredResultRows = computed(() => {
    const kw = searchKeyword.value.trim().toLowerCase()
    if (!kw) return resultRows.value
    return resultRows.value.filter((row) => Object.values(row).some((v) => String(v || '').toLowerCase().includes(kw)))
  })

  const pagedResultRows = computed(() => {
    const start = (resultPage.value - 1) * resultPageSize.value
    return filteredResultRows.value.slice(start, start + resultPageSize.value)
  })

  watch(searchKeyword, () => {
    resultPage.value = 1
  })

  watch(orderFilter, () => {
    const visible = new Set(filteredOrders.value.map((o) => o.dir_name))
    checkedOrderNames.value = checkedOrderNames.value.filter((n) => visible.has(n))
  })

  watch(
    () => selectedOrder.value?.dir_name,
    () => {
      checkedResultQueries.value = []
    }
  )

  watch([orderFilter, () => filteredOrders.value.length], () => {
    const maxPage = Math.max(1, Math.ceil(filteredOrders.value.length / orderPageSize.value))
    if (orderPage.value > maxPage) orderPage.value = maxPage
  })

  const completedOrdersCount = computed(() => activeOrders.value.filter((o) => o.status === 'completed').length)
  const totalIdentifiedSamples = computed(() => activeOrders.value.reduce((acc, o) => acc + (o.total_samples || 0), 0))
  const totalFailedSamples = computed(() => activeOrders.value.reduce((acc, o) => acc + (o.failed_count || 0), 0))
  const allChecked = computed(
    () => filteredOrders.value.length > 0 && filteredOrders.value.every((o) => checkedOrderNames.value.includes(o.dir_name))
  )

  function setInfo(msg: string): void {
    actionMessage.value = msg
    errorMessage.value = ''
  }

  function setError(err: unknown): void {
    errorMessage.value = extractErrorMessage(err)
    actionMessage.value = ''
  }

  function toggleCheckAll(ev: Event): void {
    const checked = (ev.target as HTMLInputElement).checked
    const currentNames = filteredOrders.value.map((o) => o.dir_name)
    if (checked) {
      checkedOrderNames.value = Array.from(new Set([...checkedOrderNames.value, ...currentNames]))
    } else {
      checkedOrderNames.value = checkedOrderNames.value.filter((n) => !currentNames.includes(n))
    }
  }

  function normalizeResultPayload(
    headers: string[],
    rows: Array<Record<string, string>>,
  ): { headers: string[]; rows: Array<Record<string, string>> } {
    const rawHeaders = (headers || []).map((h) => String(h || '').trim()).filter(Boolean)
    const hasOrig = rawHeaders.includes(ORIGINAL_CODE_HEADER)
    const nextHeaders = hasOrig
      ? [ORIGINAL_CODE_HEADER, ...rawHeaders.filter((h) => h !== ORIGINAL_CODE_HEADER)]
      : [ORIGINAL_CODE_HEADER, ...rawHeaders]
    const nextRows = (rows || []).map((r) => {
      const normalized: Record<string, string> = {
        ...r,
        [ORIGINAL_CODE_HEADER]: String(
          r?.[ORIGINAL_CODE_HEADER] ?? r?.['原编号'] ?? r?.['样本编号'] ?? ''
        ),
      }
      return normalized
    })
    return { headers: nextHeaders, rows: nextRows }
  }

  function clearOriginalCodesSaveTimer(): void {
    if (originalCodesSaveTimer) {
      clearTimeout(originalCodesSaveTimer)
      originalCodesSaveTimer = null
    }
  }

  function clearSavedToastTimer(): void {
    if (savedToastTimer) {
      clearTimeout(savedToastTimer)
      savedToastTimer = null
    }
  }

  function collectOriginalCodesPayload(): Record<string, string> {
    const payload: Record<string, string> = {}
    for (const row of resultRows.value) {
      const qKey = _rowQueryKey(row)
      if (!qKey) continue
      payload[qKey] = String(row[ORIGINAL_CODE_HEADER] || '').trim()
    }
    return payload
  }

  async function flushOriginalCodesSave(silent = false): Promise<boolean> {
    clearOriginalCodesSaveTimer()
    const order = selectedOrder.value
    if (!order || !originalCodesDirty.value) return true
    if (savingOriginalCodes.value) return true

    const targetRevision = originalCodesRevision
    let saveSucceeded = false
    savingOriginalCodes.value = true
    originalCodesSaveState.value = 'saving'
    clearSavedToastTimer()
    try {
      const payload = collectOriginalCodesPayload()
      await postJson<OrderResultsResponse>(
        `${API}/order/${encodeURIComponent(order.dir_name)}/original_codes`,
        {
          sangon_root: sangonRoot.value || null,
          original_codes: payload,
        },
      )
      saveSucceeded = true
      if (originalCodesRevision === targetRevision) {
        originalCodesDirty.value = false
        originalCodesSaveState.value = 'saved'
        savedToastTimer = setTimeout(() => {
          if (originalCodesSaveState.value === 'saved' && !originalCodesDirty.value) {
            originalCodesSaveState.value = 'idle'
          }
        }, 2500)
      }
      if (!silent) {
        appStore.showNotification('已保存原始编号至订单结果 CSV', 'success')
      }
      return true
    } catch (err: unknown) {
      originalCodesSaveState.value = 'error'
      setError(err)
      return false
    } finally {
      savingOriginalCodes.value = false
      if (saveSucceeded && originalCodesRevision > targetRevision) {
        void flushOriginalCodesSave(silent)
      }
    }
  }

  function scheduleOriginalCodesSave(): void {
    clearOriginalCodesSaveTimer()
    originalCodesSaveTimer = setTimeout(() => {
      void flushOriginalCodesSave(true)
    }, 800)
  }

  function updateRowOriginalCode(row: Record<string, string>, value: string): void {
    row[ORIGINAL_CODE_HEADER] = value
    originalCodesRevision += 1
    originalCodesDirty.value = true
    if (originalCodesSaveState.value === 'error' || originalCodesSaveState.value === 'saved') {
      originalCodesSaveState.value = 'idle'
    }
    clearSavedToastTimer()
    scheduleOriginalCodesSave()
  }

  function pasteRowOriginalCodes(startFilteredIdx: number, rawText: string): boolean {
    if (!/[\r\n]/.test(rawText || '')) return false
    const values = parseOriginalCodesFromClipboard(rawText)
    if (values.length <= 1) return false
    const list = filteredResultRows.value
    let applied = 0
    for (let i = 0; i < values.length; i += 1) {
      const targetRow = list[startFilteredIdx + i]
      if (!targetRow) break
      targetRow[ORIGINAL_CODE_HEADER] = values[i] ?? ''
      applied += 1
    }
    if (applied > 0) {
      originalCodesRevision += 1
      originalCodesDirty.value = true
      if (originalCodesSaveState.value === 'error' || originalCodesSaveState.value === 'saved') {
        originalCodesSaveState.value = 'idle'
      }
      clearSavedToastTimer()
      void flushOriginalCodesSave(true)
      appStore.showNotification(`已批量填入 ${applied} 条原始编号`, 'success')
    }
    return applied > 0
  }

  async function exportCurrentResultsCsv(): Promise<void> {
    if (!selectedOrder.value || resultRows.value.length === 0) {
      appStore.showNotification('当前没有可导出的鉴定结果', 'warning')
      return
    }
    const ok = await flushOriginalCodesSave(true)
    if (!ok) return
    const orderTag = selectedOrder.value.order_no || selectedOrder.value.dir_name
    const fileName = `16S鉴定结果_${orderTag}.csv`
    const csvContent = buildCsvWithBom(resultHeaders.value, resultRows.value)
    try {
      const bridge = getBridge()
      if (typeof bridge.save_file === 'function') {
        bridge.save_file(csvContent, fileName)
        appStore.showNotification(`已导出 ${fileName}`, 'success')
        return
      }
    } catch (err) {
      logger.warn('bridge.save_file 调用失败，降级使用浏览器下载', {
        error: extractErrorMessage(err),
      })
    }
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = fileName
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    appStore.showNotification(`已导出 ${fileName}`, 'success')
  }

  async function openResultCsvPath(csvPath: string): Promise<void> {
    await flushOriginalCodesSave(true)
    await openLocalPath(csvPath)
  }

  function _sampleSortNum(qKey: string): number {
    const m = String(qKey || '').trim().match(/^-(\d+)$/)
    return m && m[1] ? Number(m[1]) : Number.MAX_SAFE_INTEGER
  }

  function mergeFailedSampleRows(
    headers: string[],
    rows: Array<Record<string, string>>,
    manifestSource: SangonSampleManifestSource | undefined,
    failedSamples: SangonFailedSampleItem[] | undefined,
  ): { rows: Array<Record<string, string>>; metaMap: Record<string, SangonFailedSampleItem> } {
    const metaMap: Record<string, SangonFailedSampleItem> = {}
    const rowByKey = new Map<string, Record<string, string>>()
    for (const r of rows) {
      const k = _rowQueryKey(r)
      if (k) rowByKey.set(k, r)
    }
    const merged = [...rows]
    if (manifestSource === 'order_page' && failedSamples && failedSamples.length > 0) {
      for (const fs of failedSamples) {
        const sno = String(fs.sample_no || '').trim()
        if (!sno) continue
        metaMap[sno] = fs
        const existingRow = rowByKey.get(sno)
        if (existingRow) {
          if (!String(existingRow[ORIGINAL_CODE_HEADER] || '').trim() && fs.original_code) {
            existingRow[ORIGINAL_CODE_HEADER] = String(fs.original_code)
          }
          continue
        }
        const isPending = fs.status === 'pending'
        const statusLabelText = isPending ? '处理中' : '测序失败'
        const detailText = String(fs.reason || fs.status_text || statusLabelText).trim()
        const placeholder: Record<string, string> = {}
        for (const h of headers) {
          if (h === ORIGINAL_CODE_HEADER) placeholder[h] = String(fs.original_code || '')
          else if (h === '查询序列') placeholder[h] = sno
          else if (h === '鉴定物种(中文翻译)') placeholder[h] = detailText
          else if (h === '原始鉴定物种(拉丁文)') placeholder[h] = statusLabelText
          else if (h === '分类/菌株信息' || h === '基因/序列库' || h === '详细标题') placeholder[h] = ''
          else placeholder[h] = '-'
        }
        merged.push(placeholder)
        rowByKey.set(sno, placeholder)
      }
    }
    // 兜底识别后端 CSV 中已自带的“测序失败”/“处理中”占位行
    for (const r of merged) {
      const sno = _rowQueryKey(r)
      if (!sno || metaMap[sno]) continue
      const latin = String(r['原始鉴定物种(拉丁文)'] || '').trim()
      if (latin === '测序失败' || latin === '处理中') {
        metaMap[sno] = {
          sample_no: sno,
          status: latin === '处理中' ? 'pending' : 'failed',
          status_text: latin,
          reason: String(r['鉴定物种(中文翻译)'] || '').trim(),
          original_code: String(r[ORIGINAL_CODE_HEADER] || '').trim(),
        }
      }
    }
    merged.sort((a, b) => {
      const na = _sampleSortNum(_rowQueryKey(a))
      const nb = _sampleSortNum(_rowQueryKey(b))
      if (na !== nb) return na - nb
      return 0
    })
    return { rows: merged, metaMap }
  }

  function isFailedOrPendingRow(row: Record<string, string>): boolean {
    const key = _rowQueryKey(row)
    return Boolean(key && failedRowMetaMap.value[key])
  }

  const failedResultRowCount = computed(() => Object.keys(failedRowMetaMap.value).length)

  async function selectOrderAndLoadResults(order: SangonOrderItem): Promise<void> {
    if (selectedOrder.value && selectedOrder.value.dir_name !== order.dir_name) {
      await flushOriginalCodesSave(true)
    }
    selectedOrder.value = order
    resultPage.value = 1
    originalCodesDirty.value = false
    originalCodesSaveState.value = 'idle'
    originalCodesRevision += 1
    clearOriginalCodesSaveTimer()
    clearSavedToastTimer()
    if (!order.has_result_csv) {
      resultHeaders.value = []
      resultRows.value = []
      failedRowMetaMap.value = {}
      return
    }
    try {
      const data = await getJson<OrderResultsResponse>(`${API}/order/${encodeURIComponent(order.dir_name)}/results`)
      const normalized = normalizeResultPayload(data.headers || [], data.rows || [])
      const effectiveSource = data.sample_manifest_source ?? order.sample_manifest_source
      const effectiveFailed =
        data.sample_manifest_source === 'order_page'
          ? data.failed_samples
          : order.sample_manifest_source === 'order_page'
            ? order.failed_samples
            : undefined
      const merged = mergeFailedSampleRows(normalized.headers, normalized.rows, effectiveSource, effectiveFailed)
      resultHeaders.value = normalized.headers
      resultRows.value = merged.rows
      failedRowMetaMap.value = merged.metaMap
    } catch (err: unknown) {
      setError(err)
    }
  }

  async function loadOverview(): Promise<void> {
    try {
      const data = await getJson<OverviewResponse>(`${API}/overview`)
      sangonRoot.value = data.sangon_root || sangonRoot.value
      downloadsDir.value = data.downloads_dir || downloadsDir.value
      rootExists.value = Boolean(data.root_exists)
      db16sReady.value = Boolean(data.db_16s_ready)
      orders.value = data.orders || []
      downloadCandidates.value = data.download_candidates || []
      ignoredDownloadCount.value = data.ignored_download_count || 0
      if (data.settings) {
        ignoredOrdersMap.value = data.settings.ignored_orders || {}
        ignoreKeywords.value = data.settings.ignore_subject_keywords || []
      }
      if (data.sangon_auth) {
        sangonAuth.value = data.sangon_auth
        if (!initializedSangonSettings.value) {
          autoConfirmFee.value = data.sangon_auth.auto_confirm_fee ?? true
          initializedSangonSettings.value = true
        }
      }
      if (data.browser_env) {
        browserEnv.value = data.browser_env
      }
      const nextRuntime: SangonRuntimeState = data.runtime || runtime.value
      runtime.value = nextRuntime

      if (nextRuntime?.running) {
        trackingRun.value = true
        const pct = Number(nextRuntime.progress ?? 0)
        setInfo(`流水线运行中 (${pct}%)：${nextRuntime.last_message || '正在处理...'}`)
      } else if (trackingRun.value) {
        trackingRun.value = false
        const summary = nextRuntime?.summary
        const msg = nextRuntime?.last_message || '生工 16S 流水线处理结束'
        if (nextRuntime?.current_stage === 'failed') {
          setError(msg)
          showLogs.value = true
        } else {
          setInfo(msg)
          if (summary && ((summary.skipped_missing > 0 && summary.processed === 0) || summary.failed > 0)) {
            showLogs.value = true
          }
        }
        if (selectedOrder.value) {
          const refreshed = orders.value.find((o) => o.dir_name === selectedOrder.value?.dir_name)
          if (refreshed?.has_result_csv) {
            await selectOrderAndLoadResults(refreshed)
          }
        }
      }

      if (!mailConfigLoaded.value || !mailAccount.value) {
        try {
          const mailMeta = await getJson<MailOverviewConfigResponse>(`${MAIL_API}/overview`)
          const cfg = mailMeta.config
          if (cfg) {
            mailRawConfig.value = { ...cfg }
            mailConfigForm.value = {
              imap_server: cfg.imap_server || 'imap.qq.com',
              imap_port: Number(cfg.imap_port) || 993,
              account: cfg.account || '',
              smtp_server: cfg.smtp_server || 'smtp.qq.com',
              smtp_port: Number(cfg.smtp_port) || 465,
              smtp_account: cfg.smtp_account || '',
              smtp_display_name: cfg.smtp_display_name || '元昇生物注释服务',
              reply_to: cfg.reply_to || '',
            }
            mailAccount.value = cfg.account || cfg.smtp_account || ''
            if (cfg.smtp_display_name) mailDisplayName.value = cfg.smtp_display_name
            mailReplyTo.value = cfg.reply_to || ''
          }
          if (mailMeta.auth) {
            mailAuthInfo.value = {
              imap_ready: Boolean(mailMeta.auth.imap_ready),
              imap_masked: mailMeta.auth.imap_masked || '',
              imap_file: mailMeta.auth.imap_file || '',
              smtp_ready: Boolean(mailMeta.auth.smtp_ready),
              smtp_masked: mailMeta.auth.smtp_masked || '',
              smtp_file: mailMeta.auth.smtp_file || '',
              smtp_separate: Boolean(mailMeta.auth.smtp_separate),
            }
          }
          mailConfigLoaded.value = true
        } catch {
          // 忽略邮件配置加载异常
        }
      }

      const visibleSet = new Set(filteredOrders.value.map((o) => o.dir_name))
      checkedOrderNames.value = checkedOrderNames.value.filter((n) => visibleSet.has(n))

      if (selectedOrder.value) {
        const updated = orders.value.find((o) => o.dir_name === selectedOrder.value?.dir_name) || null
        if (updated && updated.ignored && orderFilter.value !== 'ignored') {
          selectedOrder.value = null
          resultRows.value = []
        } else {
          selectedOrder.value = updated
        }
      }
      if (!selectedOrder.value && activeOrders.value.length > 0) {
        const firstCompleted = activeOrders.value.find((o) => o.has_result_csv) || activeOrders.value[0]
        if (firstCompleted) await selectOrderAndLoadResults(firstCompleted)
      }
    } catch (err: unknown) {
      errorMessage.value = `加载失败: ${extractErrorMessage(err)}`
    }
  }

  function clearFollowUpTimer(): void {
    if (followUpTimer) {
      clearTimeout(followUpTimer)
      followUpTimer = null
    }
  }

  function scheduleFollowUpRefresh(): void {
    clearFollowUpTimer()
    followUpTimer = setTimeout(() => {
      void loadOverview()
    }, 450)
  }

  const mailActions = useSangonMailActions({
    mailRecordsRef: safeMailRecordsRef,
    sangonRoot,
    mailAccount,
    mailDisplayName,
    mailReplyTo,
    orders,
    scannedMails,
    hasScannedMails,
    scanningMail,
    recentCreatedDirs,
    mailFilter,
    mailSummary,
    ignoredOrdersMap,
    ignoreKeywords,
    checkedOrderNames,
    orderFilter,
    orderPage,
    showSendModal,
    loadingSendDraft,
    sendingMail,
    sendOrderTarget,
    sendDraft,
    busy,
    setInfo,
    setError,
    loadOverview,
    onMailConfigRequired: (hint, afterSaveAction) => {
      void orderActions.openAuthEditor(hint, afterSaveAction)
    },
  })

  const orderActions = useSangonOrderActions({
    sangonRoot,
    downloadsDir,
    activeOrders,
    checkedOrderNames,
    selectedOrder,
    orderFilter,
    checkedDownloadableNames,
    downloadableOrders,
    awaitingDownloadCount,
    runnableOrdersCount,
    forceReblast,
    autoBlastAfterDownload,
    autoConfirmFee,
    sangonAuth,
    browserEnv,
    repairingBrowser,
    showSangonAuthModal,
    sangonAuthHint,
    pendingDownloadTask,
    showCleanup,
    cleanupTargetOrders,
    showAuthModal,
    mailAccount,
    mailDisplayName,
    mailReplyTo,
    mailRawConfig,
    mailConfigForm,
    mailAuthInfo,
    mailConfigHint,
    pendingMailAction,
    recentCreatedDirs,
    runtime,
    trackingRun,
    showLogs,
    busy,
    setInfo,
    setError,
    loadOverview,
    selectOrderAndLoadResults,
    scheduleFollowUpRefresh,
    clearFollowUpTimer,
    onMailConfigSavedScan: () => mailActions.handleCheckNewOrders(),
  })

  let pollInFlight = false
  onMounted(() => {
    void loadOverview()
    pollTimer = setInterval(() => {
      if (pollInFlight) return
      if (runtime.value?.running || trackingRun.value) {
        pollInFlight = true
        void loadOverview().finally(() => {
          pollInFlight = false
        })
      }
    }, 1200)
  })

  onUnmounted(() => {
    if (pollTimer) clearInterval(pollTimer)
    clearFollowUpTimer()
    clearOriginalCodesSaveTimer()
    clearSavedToastTimer()
  })

  async function openSendResultWithSave(order: SangonOrderItem): Promise<void> {
    await flushOriginalCodesSave(true)
    await mailActions.openSendResultModal(order)
  }

  function _extractPrimaryName(rawVal: string): string {
    const first = String(rawVal || '').split(',')[0] || ''
    return (first.split('(')[0] || '').trim()
  }

  function _rowQueryKey(row: Record<string, string>): string {
    if (row['查询序列'] !== undefined) {
      return String(row['查询序列'] || '').trim()
    }
    for (const [k, v] of Object.entries(row)) {
      if (k !== ORIGINAL_CODE_HEADER && String(v || '').trim()) {
        return String(v).trim()
      }
    }
    return ''
  }

  function _normalizeOriginalCodeKey(val: unknown): string {
    const cleaned = normalizeOriginalCodeValue(val)
    return cleaned ? cleaned.toUpperCase() : ''
  }

  const preservedCodeIndex = computed<Map<string, StrainRecord>>(() => {
    const index = new Map<string, StrainRecord>()
    for (const record of strainStore.records) {
      const candidates = [
        record.strain,
        record.metadata?.originalCode,
        record.metadata?.original_code,
      ]
      const hasPhysical = Boolean(record.freezerId && record.boxId)
      for (const raw of candidates) {
        const key = _normalizeOriginalCodeKey(raw)
        if (!key) continue
        const existing = index.get(key)
        if (!existing || (hasPhysical && !(existing.freezerId && existing.boxId))) {
          index.set(key, record)
        }
      }
    }
    return index
  })

  const preservedRowMap = computed<Record<string, StrainRecord>>(() => {
    const map: Record<string, StrainRecord> = {}
    const index = preservedCodeIndex.value
    if (index.size === 0) return map
    for (const row of resultRows.value) {
      const queryKey = _rowQueryKey(row)
      if (!queryKey) continue
      const filledOrigKey = _normalizeOriginalCodeKey(row[ORIGINAL_CODE_HEADER])
      const matchedByOrig = filledOrigKey ? index.get(filledOrigKey) : undefined
      if (matchedByOrig) {
        map[queryKey] = matchedByOrig
        continue
      }
      const normQueryKey = _normalizeOriginalCodeKey(queryKey)
      if (!normQueryKey) continue
      const matchedByQuery = index.get(normQueryKey)
      if (matchedByQuery) {
        map[queryKey] = matchedByQuery
      }
    }
    return map
  })

  const unpreservedFilteredRows = computed(() =>
    filteredResultRows.value.filter(
      (row) => !isFailedOrPendingRow(row) && !preservedRowMap.value[_rowQueryKey(row)]
    )
  )

  const selectableFilteredRows = computed(() =>
    filteredResultRows.value.filter((row) => !isFailedOrPendingRow(row))
  )

  const allResultRowsChecked = computed(() => {
    const pool =
      unpreservedFilteredRows.value.length > 0
        ? unpreservedFilteredRows.value
        : selectableFilteredRows.value
    if (pool.length === 0) return false
    const selected = new Set(checkedResultQueries.value)
    return pool.every((r) => selected.has(_rowQueryKey(r)))
  })

  function toggleCheckAllResults(ev: Event): void {
    const checked = (ev.target as HTMLInputElement).checked
    if (checked) {
      const targetRows = unpreservedFilteredRows.value
      checkedResultQueries.value = targetRows.map((r) => _rowQueryKey(r)).filter(Boolean)
      if (selectableFilteredRows.value.length > 0 && targetRows.length === 0) {
        appStore.showNotification('当前鉴定结果均已保藏，如需复查可手动单选勾选', 'info')
      }
    } else {
      checkedResultQueries.value = []
    }
    resultAnchorQuery.value = null
  }

  function applyResultRowToggle(queryKey: string, useShift: boolean): void {
    if (!queryKey || failedRowMetaMap.value[queryKey]) return
    const next = new Set(checkedResultQueries.value)
    if (useShift && resultAnchorQuery.value) {
      const allKeys = selectableFilteredRows.value.map((r) => _rowQueryKey(r)).filter(Boolean)
      const fromIdx = allKeys.indexOf(resultAnchorQuery.value)
      const toIdx = allKeys.indexOf(queryKey)
      if (fromIdx !== -1 && toIdx !== -1) {
        const start = Math.min(fromIdx, toIdx)
        const end = Math.max(fromIdx, toIdx)
        for (let i = start; i <= end; i += 1) {
          const key = allKeys[i]
          if (key) next.add(key)
        }
        checkedResultQueries.value = Array.from(next)
        resultAnchorQuery.value = queryKey
        return
      }
    }
    if (next.has(queryKey)) {
      next.delete(queryKey)
    } else {
      next.add(queryKey)
    }
    checkedResultQueries.value = Array.from(next)
    resultAnchorQuery.value = queryKey
  }

  function handleResultCheckClick(queryKey: string, ev: MouseEvent): void {
    if (!queryKey || failedRowMetaMap.value[queryKey]) return
    suppressNextChangeKey = queryKey
    queueMicrotask(() => {
      if (suppressNextChangeKey === queryKey) {
        suppressNextChangeKey = null
      }
    })
    applyResultRowToggle(queryKey, ev.shiftKey)
  }

  function handleResultCheckChange(queryKey: string, ev: Event): void {
    if (suppressNextChangeKey === queryKey) {
      suppressNextChangeKey = null
      return
    }
    if (!queryKey || failedRowMetaMap.value[queryKey]) return
    const checked = (ev.target as HTMLInputElement).checked
    const next = new Set(checkedResultQueries.value)
    if (checked) {
      next.add(queryKey)
    } else {
      next.delete(queryKey)
    }
    checkedResultQueries.value = Array.from(next)
    resultAnchorQuery.value = queryKey
  }

  function toggleResultRowSelection(queryKey: string, ev?: MouseEvent): void {
    applyResultRowToggle(queryKey, Boolean(ev?.shiftKey))
  }

  function selectUnpreservedResults(): void {
    const next = unpreservedFilteredRows.value.map((r) => _rowQueryKey(r)).filter(Boolean)
    checkedResultQueries.value = next
    resultAnchorQuery.value = null
    appStore.showNotification(`已选中未保藏鉴定结果 ${next.length} 条`, 'info')
  }

  function invertResultSelection(): void {
    const current = new Set(checkedResultQueries.value)
    const next = selectableFilteredRows.value
      .map((r) => _rowQueryKey(r))
      .filter((k) => Boolean(k) && !current.has(k))
    checkedResultQueries.value = next
    resultAnchorQuery.value = null
  }

  function clearResultSelection(): void {
    checkedResultQueries.value = []
    resultAnchorQuery.value = null
  }

  function locatePreservedRecordIn3D(record: StrainRecord): void {
    if (!record.freezerId || !record.boxId) return
    strainStore.requestLocateIn3D({
      mode: 'single',
      target: {
        freezerId: record.freezerId,
        shelfId: record.shelfId,
        cabinetId: record.cabinetId,
        drawerId: record.drawerId,
        boxId: record.boxId,
        position: record.position,
        positions: parseTubeSlotLabels(record.position, record.metadata),
        sampleCode: record.sampleCode,
        species: record.species,
      },
    })
    if (router && typeof router.push === 'function') {
      void router.push('/strain/storage')
    }
  }

  async function sendCheckedResultsToPreservation(): Promise<void> {
    if (!selectedOrder.value) return
    const selectedSet = new Set(checkedResultQueries.value)
    const pickedRows = resultRows.value.filter((r) => selectedSet.has(_rowQueryKey(r)))
    if (pickedRows.length === 0) {
      appStore.showNotification('请先勾选需要送去保藏的菌株', 'warning')
      return
    }
    await flushOriginalCodesSave(true)

    sendingToPreservation.value = true
    let seqMap: Record<string, string> = {}
    let seqExtractWarning = ''
    try {
      const bridge = getBridge()
      if (typeof bridge.extractSangonSequences === 'function') {
        const res = await bridge.extractSangonSequences({
          order_dir_name: selectedOrder.value.dir_name,
          query_titles: pickedRows.map((r) => _rowQueryKey(r)),
        })
        if (!res || res.success === false || res.error) {
          const reason = res?.error || '后端返回提取失败状态'
          logger.warn('生工 16S 序列提取失败', {
            orderDir: selectedOrder.value.dir_name,
            reason,
          })
          seqExtractWarning = reason
        } else {
          seqMap = res.sequences ?? {}
        }
      }
    } catch (err) {
      const reason = extractErrorMessage(err) || '网络或接口调用异常'
      logger.warn('生工 16S 序列提取异常', {
        orderDir: selectedOrder.value.dir_name,
        error: reason,
      })
      seqExtractWarning = reason
      seqMap = {}
    } finally {
      sendingToPreservation.value = false
    }

    if (seqExtractWarning) {
      appStore.showNotification(
        `生工 16S 序列提取失败（${seqExtractWarning}），已先带入菌株信息，请在工作台核对序列`,
        'warning'
      )
    }

    const orderPrefix = selectedOrder.value.order_no || selectedOrder.value.dir_name
    const drafts: PreservationDraftItem[] = pickedRows.map((row) => {
      const queryKey = _rowQueryKey(row)
      const speciesCn = _extractPrimaryName(row['鉴定物种(中文翻译)'] || '')
      const speciesLatin = _extractPrimaryName(row['原始鉴定物种(拉丁文)'] || '')
      const acc = String(row['访问号'] || row['NCBI登录号'] || row['登录号'] || row['Accession'] || '').trim()
      const filledOriginalCode = normalizeOriginalCodeValue(
        row[ORIGINAL_CODE_HEADER] ?? row['原编号'] ?? row['样本编号']
      )
      return {
        source_module: 'sangon_16s',
        original_code: filledOriginalCode,
        species_cn: speciesCn,
        species_latin: speciesLatin,
        species: speciesCn || speciesLatin || queryKey,
        accession: acc && acc !== '-' ? acc : '',
        sequence: seqMap[queryKey] || '',
        source: '',
        notes: orderPrefix ? `生工16S测序订单: ${orderPrefix}` : '',
        is_verified: '是',
      } as PreservationDraftItem
    })

    strainStore.enqueuePreservationDrafts(drafts)
    strainStore.openPreservationWorkbench()
    if (router && typeof router.push === 'function') {
      void router.push('/strain/catalog')
    }
    appStore.showNotification(`已将 ${drafts.length} 株生工 16S 鉴定菌株送入保藏工作台`, 'success')
  }

  return {
    openLocalPath,
    sangonRoot,
    downloadsDir,
    rootExists,
    db16sReady,
    orders,
    downloadCandidates,
    ignoredDownloadCount,
    ignoredOrdersMap,
    ignoreKeywords,
    showIgnoreModal,
    mailAccount,
    mailDisplayName,
    mailReplyTo,
    orderFilter,
    orderPage,
    orderPageSize,
    checkedOrderNames,
    selectedOrder,
    resultHeaders,
    resultRows,
    failedRowMetaMap,
    failedResultRowCount,
    isFailedOrPendingRow,
    searchKeyword,
    resultPage,
    resultPageSize,
    originalCodesDirty,
    savingOriginalCodes,
    originalCodesSaveState,
    forceReblast,
    scannedMails,
    hasScannedMails,
    scanningMail,
    recentCreatedDirs,
    mailFilter,
    mailSummary,
    busy,
    actionMessage,
    errorMessage,
    showCleanup,
    cleanupTargetOrders,
    showAuthModal,
    mailConfigForm,
    mailAuthInfo,
    mailConfigHint,
    mailConfigSubmitLabel,
    sangonAuth,
    browserEnv,
    repairingBrowser,
    showSangonAuthModal,
    sangonAuthHint,
    autoConfirmFee,
    autoBlastAfterDownload,
    showSendModal,
    loadingSendDraft,
    sendingMail,
    sendOrderTarget,
    sendDraft,
    runtime,
    showLogs,
    cleanupOptions,
    activeOrders,
    ignoredOrders,
    ignoredOrdersCount,
    claimableCandidates,
    orderFilterTabs,
    filteredOrders,
    pagedOrders,
    runnableOrdersCount,
    downloadableOrders,
    checkedDownloadableNames,
    targetDownloadCount,
    awaitingDownloadCount,
    needsWebLoginCount,
    browserEnvShortLabel,
    showBrowserWarningBar,
    browserFirstIssueText,
    runtimeLogsList,
    activeAdvancedTags,
    filteredResultRows,
    pagedResultRows,
    preservedRowMap,
    checkedResultQueries,
    sendingToPreservation,
    sendingToReport,
    allResultRowsChecked,
    completedOrdersCount,
    totalIdentifiedSamples,
    totalFailedSamples,
    allChecked,
    isProcessingStatus,
    isOrderMarkedNew,
    hasOrderSourceData,
    isOrderRunnable,
    hasOrderDownloadChannel: hasOrderDownloadChannelImpl,
    isOrderDownloadable: isOrderDownloadableImpl,
    statusLabel,
    toggleCheckAll,
    toggleCheckAllResults,
    handleResultCheckClick,
    handleResultCheckChange,
    toggleResultRowSelection,
    selectUnpreservedResults,
    invertResultSelection,
    clearResultSelection,
    locatePreservedRecordIn3D,
    sendCheckedResultsToPreservation,
    sendOrderToDetectionReport,
    updateRowOriginalCode,
    pasteRowOriginalCodes,
    flushOriginalCodesSave,
    exportCurrentResultsCsv,
    openResultCsvPath,
    loadOverview,
    selectOrderAndLoadResults,
    ...orderActions,
    ...mailActions,
    openSendResultModal: openSendResultWithSave,
  }
}
