/**
 * useDetectionReport - 检测报告工作台组合式状态机
 */
import { computed, onUnmounted, ref } from 'vue'
import { createLogger } from '../../../../utils/logger'
import {
  addNoGrowthGroups,
  applyGroups,
  approveKnowledge,
  archiveAnimalKbRecord,
  cancelCollabRun,
  createAiTask,
  deletePhoto,
  deleteProject,
  fetchAiPrompt,
  fetchAnimalKb,
  fetchCollabRun,
  fetchGatewayProviders,
  fetchGatewayTask,
  fetchInbox,
  fetchLiterature,
  fetchOverview,
  fetchProbeState,
  gatewayGenerate,
  generateViaLlm,
  loadDemo,
  loadProject,
  pairBridge,
  parseAiReply,
  previewHtmlUrl,
  removeManualGroup,
  resumeCollabRun,
  rotatePhoto,
  saveAnimalKbRecord,
  saveConfig,
  saveProject,
  saveReportEdits,
  seedAnimalKbMemories,
  startCollabReview,
  startProbe,
  updateAnimalKbMemory,
  updatePhotoMeta,
  uploadAnnotations,
  uploadPhoto,
  uploadTable,
  useInboxReply,
  SheetSelectionRequiredError,
} from './detectionReportApi'
import type {
  AiChannelKey,
  AiInboxItem,
  AiProbeState,
  AiProviderItem,
  AnimalKbState,
  DetectionReportConfig,
  DetectionReportSnapshot,
  GatewayCollabRun,
  GatewayProviderItem,
  GatewayWorkerState,
  HostDefinition,
  LiteratureState,
  LlmStatusInfo,
  PhotoCropRect,
  ReportProject,
  ReportProjectListItem,
  ReportStepKey,
  SheetOption,
} from './detectionReportTypes'

const logger = createLogger('detection-report')

export function useDetectionReport() {
  const activeStep = ref<ReportStepKey>('import')
  const busy = ref(false)
  const message = ref('')
  const errorMessage = ref('')

  const snapshot = ref<DetectionReportSnapshot>({ project: null, stats: null, release_errors: [] })
  const projects = ref<ReportProjectListItem[]>([])
  const config = ref<DetectionReportConfig>({
    org_header: '微生物检测分析实验室',
    footer_copyright: '未经许可，部分复制本报告内容无效。',
    default_method: '',
    default_database: '',
    ai_channel: 'electron_window',
    llm_model: '',
    llm_base_url: '',
    custom_ai_platforms: [],
  })
  const tags = ref<string[]>([])
  const categories = ref<string[]>([])
  const hosts = ref<HostDefinition[]>([])
  const photoKinds = ref<Record<string, string>>({})
  const providers = ref<AiProviderItem[]>([])
  const llmStatus = ref<LlmStatusInfo | null>(null)
  const storageRoot = ref('')

  const pendingFile = ref<File | null>(null)
  const sheetChoices = ref<SheetOption[]>([])

  const aiChannel = ref<AiChannelKey>('electron_window')
  const promptText = ref('')
  const inboxItems = ref<AiInboxItem[]>([])
  const pairingCode = ref('')
  const probeState = ref<AiProbeState | null>(null)
  const animalKb = ref<AnimalKbState>({ records: [], memories: [], categories: [], hosts: [], tags: [] })
  const literature = ref<LiteratureState | null>(null)
  const kbPrefill = ref<{ latin: string; host: string; chineseName?: string; category?: string; kind?: string; impact?: string } | null>(null)
  const gatewayProviders = ref<GatewayProviderItem[]>([])
  const workerStates = ref<GatewayWorkerState[]>([])
  const collabRun = ref<GatewayCollabRun | null>(null)
  const collabBusy = ref(false)

  let pollTimer: ReturnType<typeof setInterval> | null = null
  let collabTimer: ReturnType<typeof setInterval> | null = null
  let gatewayTaskTimer: ReturnType<typeof setInterval> | null = null

  function clearNotice(): void {
    errorMessage.value = ''
    message.value = ''
  }

  function setError(err: unknown): void {
    const text = err instanceof Error ? err.message : String(err)
    errorMessage.value = text
    message.value = ''
    logger.warn(text)
  }

  function setInfo(text: string): void {
    message.value = text
    errorMessage.value = ''
  }

  function applySnapshot(next: DetectionReportSnapshot, nextProjects?: ReportProjectListItem[]): void {
    snapshot.value = next
    if (nextProjects) projects.value = nextProjects
  }

  const previewUrl = computed(() => {
    const pid = snapshot.value.project?.project_id
    return pid ? previewHtmlUrl(pid, false, false) : ''
  })

  async function refreshOverview(projectId?: string): Promise<void> {
    busy.value = true
    try {
      const data = await fetchOverview(projectId)
      applySnapshot(
        { project: data.project, stats: data.stats, release_errors: data.release_errors },
        data.projects
      )
      config.value = data.config
      aiChannel.value = data.config.ai_channel || 'electron_window'
      tags.value = data.tags
      categories.value = data.categories
      hosts.value = data.hosts || []
      photoKinds.value = data.photo_kinds
      providers.value = data.providers
      llmStatus.value = data.llm_status || null
      storageRoot.value = data.storage_root
      if (data.project) {
        await refreshAuxData(data.project.project_id)
      }
      await refreshGatewayStatus()
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function refreshAuxData(projectId: string): Promise<void> {
    try {
      const [kb, inbox] = await Promise.all([fetchAnimalKb(), fetchInbox(projectId)])
      animalKb.value = kb
      inboxItems.value = inbox.items
    } catch (err) {
      logger.debug('刷新辅助数据失败', err)
    }
  }

  async function refreshLiterature(): Promise<void> {
    try {
      const [lit, kb] = await Promise.all([fetchLiterature(), fetchAnimalKb()])
      literature.value = lit
      animalKb.value = kb
    } catch (err) {
      setError(err)
    }
  }

  async function handleLoadDemo(): Promise<void> {
    busy.value = true
    clearNotice()
    try {
      const res = await loadDemo()
      applySnapshot(res, res.projects)
      setInfo('已载入内置示例检测报告项目')
      activeStep.value = 'review'
      if (res.project) await refreshAuxData(res.project.project_id)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleSelectProject(projectId: string): Promise<void> {
    if (!projectId) return
    busy.value = true
    clearNotice()
    try {
      const res = await loadProject(projectId)
      applySnapshot(res, res.projects)
      if (res.project) await refreshAuxData(res.project.project_id)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleSaveProject(project: ReportProject): Promise<void> {
    busy.value = true
    try {
      const res = await saveProject(project)
      applySnapshot(res, res.projects)
      setInfo('已保存项目修改')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleDeleteProject(projectId: string, suffix: string): Promise<boolean> {
    busy.value = true
    clearNotice()
    try {
      const res = await deleteProject(projectId, suffix)
      applySnapshot(res, res.projects)
      setInfo('已安全删除指定项目')
      return true
    } catch (err) {
      setError(err)
      return false
    } finally {
      busy.value = false
    }
  }

  async function handleImportFile(file: File, sheet?: string): Promise<void> {
    busy.value = true
    clearNotice()
    try {
      const res = await uploadTable(file, sheet)
      pendingFile.value = null
      sheetChoices.value = []
      applySnapshot(res, res.projects)
      setInfo(`已导入表格 ${file.name}（共 ${res.project?.rows.length ?? 0} 条记录）`)
      if (res.project) await refreshAuxData(res.project.project_id)
    } catch (err) {
      if (err instanceof SheetSelectionRequiredError) {
        pendingFile.value = file
        sheetChoices.value = err.sheets
        setInfo('检测到多个检测结果工作表，请选择一个导入')
      } else {
        setError(err)
      }
    } finally {
      busy.value = false
    }
  }

  async function handleImportAnnotations(file: File): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    clearNotice()
    try {
      const res = await uploadAnnotations(file, pid)
      applySnapshot(res)
      setInfo('标注表回灌完成')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleApplyGroups(assignments: Record<string, string>, scopes: Record<string, string>): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    clearNotice()
    try {
      const res = await applyGroups(pid, assignments, scopes)
      applySnapshot(res)
      setInfo('已更新样本分组，受影响记录已重置为待复核')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleAddNoGrowthGroups(groupIds: string[], category = ''): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid || groupIds.length === 0) return
    busy.value = true
    clearNotice()
    try {
      const res = await addNoGrowthGroups({
        project_id: pid,
        group_ids: groupIds,
        category: category.trim(),
      })
      applySnapshot(res)
      const addedList = res.added || groupIds
      setInfo(`已补录 ${addedList.length} 个无菌落样本组（${addedList.join('、')}），可直接关联平板照片并纳入报告`)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleRemoveManualGroup(groupId: string): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid || !groupId) return
    busy.value = true
    clearNotice()
    try {
      const res = await removeManualGroup(pid, groupId)
      applySnapshot(res)
      setInfo(`已删除手工补录样本组 ${groupId}`)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleUploadPhoto(file: File, kind: string, caption: string, sampleIds: string[]): Promise<void> {
    await handleUploadPhotos([file], kind, caption, sampleIds)
  }

  async function handleUploadPhotos(files: File[], kind: string, caption: string, sampleIds: string[]): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid || files.length === 0) return
    busy.value = true
    clearNotice()
    let uploaded = 0
    try {
      for (const file of files) {
        const res = await uploadPhoto(file, pid, kind, caption, sampleIds)
        applySnapshot(res)
        uploaded += 1
      }
      setInfo(
        uploaded === 1
          ? `已上传附图 ${files[0]!.name}`
          : `已批量上传 ${uploaded} 张附图，可在每张图片卡片下单独指定所属样本`
      )
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleRotatePhoto(photoId: string, angle: 90 | -90 | 180 | 270): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    clearNotice()
    try {
      const res = await rotatePhoto(pid, photoId, angle)
      applySnapshot(res)
      setInfo(angle < 0 ? '已逆时针旋转 90°' : '已顺时针旋转 90°')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleUpdatePhoto(payload: {
    photo_id: string
    caption?: string
    kind?: string
    included?: boolean
    sample_ids?: string[]
    crop?: PhotoCropRect
    width_cm?: number
    height_cm?: number
  }): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    try {
      const res = await updatePhotoMeta({ project_id: pid, ...payload })
      applySnapshot(res)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleDeletePhoto(photoId: string): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    try {
      const res = await deletePhoto(pid, photoId)
      applySnapshot(res)
      setInfo('已移除附图')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleSaveConfig(patch: Partial<DetectionReportConfig>): Promise<boolean> {
    busy.value = true
    try {
      const res = await saveConfig(patch)
      config.value = res.config
      await refreshOverview(snapshot.value.project?.project_id)
      setInfo('已保存报告模板抬头与 AI 配置')
      return true
    } catch (err) {
      setError(err)
      return false
    } finally {
      busy.value = false
    }
  }

  async function handleRefreshPrompt(): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    try {
      const res = await fetchAiPrompt(pid)
      promptText.value = res.prompt
    } catch (err) {
      setError(err)
    }
  }

  async function handleLlmGenerate(): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    clearNotice()
    try {
      const res = await generateViaLlm(pid, config.value.llm_model || undefined, config.value.llm_base_url || undefined)
      if (snapshot.value.project) {
        snapshot.value.project.knowledge = {
          ...snapshot.value.project.knowledge,
          ...res.recognition.content,
          source_mode: 'llm_api',
          origin: `LLM API (${res.model})`,
          approved: false,
          basis: '',
        }
      }
      setInfo(
        res.recognition.complete
          ? `LLM API (${res.model}) 已生成三节九段草稿，请审校后确认`
          : `LLM 已返回内容，但存在格式提示：${res.recognition.warnings.join('；')}`
      )
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleParseManualReply(rawText: string): Promise<void> {
    busy.value = true
    clearNotice()
    try {
      const rec = await parseAiReply(rawText)
      if (snapshot.value.project) {
        snapshot.value.project.knowledge = {
          ...snapshot.value.project.knowledge,
          ...rec.content,
          source_mode: 'manual',
          origin: `${rec.format} 解析导入`,
          approved: false,
          basis: '',
        }
      }
      setInfo(rec.complete ? '回复已解析填入，请完成核对与审校' : `解析存在提示：${rec.warnings.join('；')}`)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleApproveKnowledge(knowledge: Record<string, unknown>, approve: boolean): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    clearNotice()
    try {
      const res = await approveKnowledge(pid, knowledge, approve)
      applySnapshot(res)
      setInfo(approve ? '知识段落已审校并锁定当前数据版本' : '已保存知识段落草稿')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handlePairBridge(): Promise<void> {
    try {
      const res = await pairBridge()
      pairingCode.value = res.pairing_code
      setInfo('已获取本机扩展配对码')
    } catch (err) {
      setError(err)
    }
  }

  async function handleElectronOpenLogin(providerId: string): Promise<void> {
    const provider = providers.value.find((p) => p.id === providerId)
    if (!provider) return
    if (!window.electronAPI?.aiHelper) {
      setError(new Error('当前运行在浏览器模式，内置 AI 窗口仅在桌面端 Electron 中可用'))
      return
    }
    try {
      await window.electronAPI.aiHelper.open({ platformId: provider.id, url: provider.url })
      setInfo(`已打开 ${provider.name} 登录窗口，登录完成后关闭或直接点击「在内置窗口生成并回传」`)
    } catch (err) {
      setError(err)
    }
  }

  async function handleElectronRunTask(providerId: string): Promise<void> {
    const pid = snapshot.value.project?.project_id
    const provider = providers.value.find((p) => p.id === providerId)
    if (!pid || !provider) return
    if (!window.electronAPI?.aiHelper) {
      setError(new Error('当前运行在浏览器模式，内置 AI 窗口仅在桌面端 Electron 中可用'))
      return
    }
    busy.value = true
    clearNotice()
    try {
      const pair = await pairBridge()
      pairingCode.value = pair.pairing_code
      const task = await createAiTask(pid, providerId)
      const res = await window.electronAPI.aiHelper.runTask({
        platformId: provider.id,
        url: provider.url,
        taskId: task.task_id,
        prompt: task.prompt,
        token: pair.pairing_code,
      })
      if (res.ok) {
        await refreshAuxData(pid)
        const payload = res.result as { id?: string } | undefined
        if (payload && typeof payload.id === 'string' && payload.id) {
          try {
            const updated = await useInboxReply(pid, payload.id, false)
            applySnapshot(updated)
            setInfo(`已通过 ${provider.name} 网页端生成并自动填入草稿，请审校后锁定`)
          } catch (applyErr) {
            logger.debug('自动填入草稿未通过校验，保留在收件箱', applyErr)
            setInfo('内置 AI 窗口已回传结果，请在收件箱中审阅填入')
          }
        } else {
          setInfo('内置 AI 窗口已回传结果，请在收件箱中审阅填入')
        }
      } else if (res.needsLogin) {
        setError(new Error(res.message || `请先在弹出的 ${provider.name} 窗口完成登录或验证`))
      } else {
        setError(new Error(res.message || '内置 AI 窗口任务未完成'))
      }
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleElectronProbe(providerId: string): Promise<void> {
    const provider = providers.value.find((p) => p.id === providerId)
    if (!provider) return
    if (!window.electronAPI?.aiHelper) {
      setError(new Error('内置 AI 窗口探针仅在桌面端 Electron 中可用'))
      return
    }
    busy.value = true
    try {
      const pair = await pairBridge()
      pairingCode.value = pair.pairing_code
      const job = await startProbe(providerId)
      await window.electronAPI.aiHelper.runTask({
        platformId: provider.id,
        url: provider.url,
        taskId: job.task_id,
        prompt: job.prompt,
        isProbe: true,
        token: pair.pairing_code,
      })
      probeState.value = await fetchProbeState(providerId)
      setInfo(probeState.value.message)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleUseInboxReply(itemId: string, allowUnlinked: boolean): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    try {
      const res = await useInboxReply(pid, itemId, allowUnlinked)
      applySnapshot(res)
      await refreshAuxData(pid)
      setInfo('已将收件箱回复填入待审校')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleSaveKbRecord(record: Record<string, unknown>): Promise<void> {
    busy.value = true
    try {
      await saveAnimalKbRecord(record)
      if (snapshot.value.project) {
        await refreshOverview(snapshot.value.project.project_id)
      } else {
        animalKb.value = await fetchAnimalKb()
      }
      setInfo('已保存本地病原宿主关联资料，并同步刷新报告建议')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleArchiveKbRecord(recordId: string): Promise<void> {
    busy.value = true
    try {
      await archiveAnimalKbRecord(recordId)
      if (snapshot.value.project) {
        await refreshOverview(snapshot.value.project.project_id)
      } else {
        animalKb.value = await fetchAnimalKb()
      }
      setInfo('已停用本地病原记录，报告建议已同步更新')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleUpdateKbMemory(memoryId: string, tag: string, active: boolean): Promise<void> {
    busy.value = true
    try {
      await updateAnimalKbMemory(memoryId, tag, active)
      animalKb.value = await fetchAnimalKb()
      setInfo('已更新宿主历史默认标注')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  async function handleSeedKbMemories(): Promise<void> {
    busy.value = true
    try {
      const res = await seedAnimalKbMemories()
      animalKb.value = await fetchAnimalKb()
      setInfo(`已整理历史项目人工标注记忆（新增 ${res.added} 条）`)
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  function openPathogenLibrary(prefill?: { latin: string; host: string; chineseName?: string; category?: string; kind?: string; impact?: string }): void {
    kbPrefill.value = prefill ?? null
    activeStep.value = 'library'
    void refreshLiterature()
  }

  async function handleSaveSummaryManual(manual: Record<string, unknown>): Promise<void> {
    const p = snapshot.value.project
    if (!p) return
    busy.value = true
    try {
      const res = await saveReportEdits(p.project_id, p.report_edits || {}, manual)
      applySnapshot(res)
      setInfo('已更新报告结果摘要')
    } catch (err) {
      setError(err)
    } finally {
      busy.value = false
    }
  }

  function startInboxPolling(): void {
    if (pollTimer) return
    pollTimer = setInterval(() => {
      const pid = snapshot.value.project?.project_id
      if (pid && activeStep.value === 'ai' && aiChannel.value === 'browser_extension') {
        void fetchInbox(pid).then((res) => { inboxItems.value = res.items }).catch(() => { /* 忽略轮询瞬时错误 */ })
      }
    }, 5000)
  }

  function stopInboxPolling(): void {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  function stopCollabPolling(): void {
    if (collabTimer) {
      clearInterval(collabTimer)
      collabTimer = null
    }
  }

  function stopGatewayTaskPolling(): void {
    if (gatewayTaskTimer) {
      clearInterval(gatewayTaskTimer)
      gatewayTaskTimer = null
    }
  }

  async function ensureGatewayWebWorkersRunning(targetProviders: string[]): Promise<void> {
    if (!window.electronAPI?.aiGateway) return
    const uniqueWeb = [...new Set(targetProviders.filter((p) => p.startsWith('web_')))]
    if (uniqueWeb.length === 0) return
    const statusRes = await window.electronAPI.aiGateway.status().catch(() => null)
    const currentMap = new Map<string, boolean>()
    if (statusRes?.ok) {
      workerStates.value = statusRes.workers
      for (const w of statusRes.workers) currentMap.set(w.provider, w.running)
    }
    let startedAny = false
    for (const provider of uniqueWeb) {
      const normalized = provider === 'web_qwen' ? 'web_qianwen' : provider
      if (!currentMap.get(normalized)) {
        await window.electronAPI.aiGateway.startWorker({ provider: normalized }).catch((err) => {
          logger.debug('自动启动网页执行器失败', normalized, err)
        })
        startedAny = true
      }
    }
    if (startedAny) {
      await refreshGatewayStatus()
    }
  }

  async function refreshGatewayStatus(): Promise<void> {
    try {
      gatewayProviders.value = await fetchGatewayProviders()
    } catch (err) {
      logger.debug('刷新 AI 网关通道失败', err)
    }
    if (window.electronAPI?.aiGateway) {
      try {
        const res = await window.electronAPI.aiGateway.status()
        if (res.ok) workerStates.value = res.workers
      } catch (err) {
        logger.debug('读取桌面端 AI 执行器状态失败', err)
      }
    }
  }

  async function handleGatewayOpenLogin(provider: string): Promise<void> {
    if (!window.electronAPI?.aiGateway) {
      setError(new Error('内置网页执行器登录窗口仅在 Electron 桌面端可用'))
      return
    }
    try {
      await window.electronAPI.aiGateway.openLogin({ provider })
      await refreshGatewayStatus()
      setInfo(`已打开 ${provider} 独立登录窗口`)
    } catch (err) {
      setError(err)
    }
  }

  async function handleGatewayToggleWorker(provider: string, running: boolean): Promise<void> {
    if (!window.electronAPI?.aiGateway) {
      setError(new Error('内置网页执行器仅在 Electron 桌面端可用'))
      return
    }
    try {
      if (running) {
        await window.electronAPI.aiGateway.stopWorker({ provider })
        setInfo(`已停止 ${provider} 执行器`)
      } else {
        await window.electronAPI.aiGateway.startWorker({ provider })
        setInfo(`已启动 ${provider} 执行器`)
      }
      await refreshGatewayStatus()
    } catch (err) {
      setError(err)
    }
  }

  function startGatewayTaskPolling(taskId: string, provider: string): void {
    stopGatewayTaskPolling()
    const deadline = Date.now() + 5 * 60 * 1000
    gatewayTaskTimer = setInterval(() => {
      if (Date.now() >= deadline) {
        stopGatewayTaskPolling()
        busy.value = false
        setError(new Error(`等待 ${provider} 回复超时，请检查执行器窗口登录状态`))
        return
      }
      void fetchGatewayTask(taskId)
        .then((res) => {
          const st = res.task.status
          if (st === 'succeeded') {
            stopGatewayTaskPolling()
            busy.value = false
            if (res.parsed && snapshot.value.project) {
              snapshot.value.project.knowledge = {
                ...snapshot.value.project.knowledge,
                ...res.parsed.content,
                source_mode: 'ai_gateway',
                origin: `统一网关 (${provider})`,
                approved: false,
                basis: '',
              }
              setInfo(
                res.parsed.complete
                  ? `已通过 ${provider} 生成草稿，请审校确认`
                  : `已收到 ${provider} 回复，存在格式提示：${res.parsed.warnings.join('；')}`
              )
            } else {
              setInfo(`任务已完成，但未识别为三节九段结构，请核对返回结果`)
            }
          } else if (st === 'failed' || st === 'cancelled') {
            stopGatewayTaskPolling()
            busy.value = false
            setError(new Error(res.task.error || `网关任务${st === 'cancelled' ? '已取消' : '执行失败'}`))
          }
        })
        .catch(() => { /* 忽略轮询瞬时错误 */ })
    }, 2000)
  }

  async function handleGatewayGenerate(provider: string): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    busy.value = true
    clearNotice()
    try {
      await ensureGatewayWebWorkersRunning([provider])
      const res = await gatewayGenerate({ project_id: pid, provider })
      if (res.task.status === 'succeeded' && res.parsed && snapshot.value.project) {
        snapshot.value.project.knowledge = {
          ...snapshot.value.project.knowledge,
          ...res.parsed.content,
          source_mode: 'ai_gateway',
          origin: `统一网关 (${provider})`,
          approved: false,
          basis: '',
        }
        setInfo(`已通过 ${provider} 生成草稿，请审校确认`)
        busy.value = false
      } else if (res.task.status === 'failed' || res.task.status === 'cancelled') {
        setError(new Error(res.task.error || '网关任务执行失败'))
        busy.value = false
      } else {
        setInfo(`已提交 ${provider} 任务（${res.task.id.slice(0, 8)}），正在等待网页端生成并回传...`)
        startGatewayTaskPolling(res.task.id, provider)
      }
    } catch (err) {
      busy.value = false
      setError(err)
    }
  }

  function startCollabPolling(runId: string): void {
    stopCollabPolling()
    collabTimer = setInterval(() => {
      if (window.electronAPI?.aiGateway) {
        void window.electronAPI.aiGateway.status()
          .then((res) => { if (res.ok) workerStates.value = res.workers })
          .catch(() => { /* 忽略执行器状态轮询瞬时错误 */ })
      }
      void fetchCollabRun(runId)
        .then((latest) => {
          collabRun.value = latest
          if (['succeeded', 'failed', 'cancelled'].includes(latest.status)) {
            stopCollabPolling()
            collabBusy.value = false
            if (latest.status === 'succeeded') {
              setInfo('多模型协同撰写与审校已完成，可一键填入草稿')
            }
          }
        })
        .catch(() => { /* 忽略轮询瞬时错误 */ })
    }, 2000)
  }

  async function handleStartCollabReview(draftProvider: string, reviewProvider: string): Promise<void> {
    const pid = snapshot.value.project?.project_id
    if (!pid) return
    collabBusy.value = true
    clearNotice()
    try {
      await ensureGatewayWebWorkersRunning([draftProvider, reviewProvider])
      const run = await startCollabReview({
        project_id: pid,
        draft_provider: draftProvider,
        review_provider: reviewProvider,
      })
      collabRun.value = run
      setInfo(`已启动协同审校任务（${run.run_id.slice(0, 8)}）`)
      if (!['succeeded', 'failed', 'cancelled'].includes(run.status)) {
        startCollabPolling(run.run_id)
      } else {
        collabBusy.value = false
      }
    } catch (err) {
      collabBusy.value = false
      setError(err)
    }
  }

  async function handleResumeCollabRun(acknowledgeUncertain: boolean): Promise<void> {
    const runId = collabRun.value?.run_id
    if (!runId) return
    collabBusy.value = true
    clearNotice()
    try {
      const run = await resumeCollabRun(runId, acknowledgeUncertain)
      collabRun.value = run
      setInfo('已从断点恢复协同审校任务')
      startCollabPolling(run.run_id)
    } catch (err) {
      collabBusy.value = false
      setError(err)
    }
  }

  async function handleCancelCollabRun(): Promise<void> {
    const runId = collabRun.value?.run_id
    if (!runId) return
    try {
      stopCollabPolling()
      const run = await cancelCollabRun(runId)
      collabRun.value = run
      collabBusy.value = false
      setInfo('已取消当前协同审校任务')
    } catch (err) {
      collabBusy.value = false
      setError(err)
    }
  }

  function handleApplyCollabDraft(): void {
    const parsed = collabRun.value?.parsed
    if (!parsed || !snapshot.value.project) return
    snapshot.value.project.knowledge = {
      ...snapshot.value.project.knowledge,
      ...parsed.content,
      source_mode: 'ai_gateway_collab',
      origin: '多模型协同审校 DAG',
      approved: false,
      basis: '',
    }
    setInfo(
      parsed.complete
        ? '已将协同审校定稿填入知识段落，请复核并锁定版本'
        : `已填入协同审校结果，存在提示：${parsed.warnings.join('；')}`
    )
  }

  onUnmounted(() => {
    stopInboxPolling()
    stopCollabPolling()
    stopGatewayTaskPolling()
  })

  return {
    activeStep, busy, message, errorMessage, snapshot, projects, config,
    tags, categories, hosts, photoKinds, providers, llmStatus, storageRoot, pendingFile, sheetChoices,
    aiChannel, promptText, inboxItems, pairingCode, probeState, animalKb, literature, kbPrefill,
    previewUrl, gatewayProviders, workerStates, collabRun, collabBusy,
    refreshOverview, refreshAuxData, refreshLiterature, refreshGatewayStatus, handleLoadDemo, handleSelectProject,
    handleSaveProject, handleDeleteProject, handleImportFile, handleImportAnnotations,
    handleApplyGroups, handleAddNoGrowthGroups, handleRemoveManualGroup,
    handleUploadPhoto, handleUploadPhotos, handleRotatePhoto, handleUpdatePhoto, handleDeletePhoto,
    handleSaveConfig, handleRefreshPrompt, handleLlmGenerate,
    handleGatewayGenerate, handleGatewayOpenLogin, handleGatewayToggleWorker,
    handleStartCollabReview, handleResumeCollabRun, handleCancelCollabRun, handleApplyCollabDraft,
    handleParseManualReply, handleApproveKnowledge, handlePairBridge,
    handleElectronOpenLogin, handleElectronRunTask, handleElectronProbe, handleUseInboxReply,
    handleSaveKbRecord, handleArchiveKbRecord, handleUpdateKbMemory, handleSeedKbMemories,
    openPathogenLibrary, handleSaveSummaryManual,
    startInboxPolling, stopInboxPolling, setInfo, setError, clearNotice,
  }
}
