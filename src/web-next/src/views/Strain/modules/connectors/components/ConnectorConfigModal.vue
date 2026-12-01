<script setup lang="ts">
/**
 * ConnectorConfigModal - 动态连接器配置与 OAuth2 授权弹窗
 * 基于原生 <dialog>（不附加冗余 role/aria-modal），按插件 manifest.config_schema 动态渲染表单，
 * 对密钥字段执行前端脱敏掩码隔离，并内置腾讯文档 OAuth2 授权跳转与 Code 换取流程。
 */
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  BiobankConnectorRecord,
  BiobankPluginItem,
  ConfigFieldSchema,
  ConnectorSavePayload,
} from '../../../../../bridge/domains/biobankConnectors'
import { useAppStore } from '../../../../../stores/app'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import { createLogger } from '../../../../../utils/logger'
import { hasBridgeError } from '../composables/useConnectorsWorkspace'
import ConfigFieldRow from './ConfigFieldRow.vue'

const log = createLogger('BiobankConnectors')

interface SetupGuideContent {
  title: string
  steps: string[]
  tip?: string
}

const props = defineProps<{
  open: boolean
  plugins: BiobankPluginItem[]
  connector: BiobankConnectorRecord | null
  presetPluginId?: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'saved', connector: BiobankConnectorRecord): void
}>()

const appStore = useAppStore()
const dialogRef = ref<HTMLDialogElement | null>(null)
const saving = ref(false)
const oauthBusy = ref(false)
const urlParseBusy = ref(false)
const browserLoginBusy = ref(false)
const quickUrlInput = ref('')
const urlParseNotes = ref('')
const testResultMessage = ref('')
const testResultOk = ref<boolean | null>(null)
const oauthCode = ref('')
const localSavedConnector = ref<BiobankConnectorRecord | null>(null)

const formName = ref('')
const formPluginId = ref('')
const formTargetType = ref<'matching_assays' | 'strain_records'>('matching_assays')
const formEnabled = ref(true)
const configValues = reactive<Record<string, string | boolean>>({})
const secretValues = reactive<Record<string, string>>({})

const effectiveConnector = computed(() => localSavedConnector.value ?? props.connector)
const isEditing = computed(() => Boolean(effectiveConnector.value?.id))
const hasElectronFileDialog = computed(() => typeof window !== 'undefined' && Boolean(window.electronAPI?.openFileDialog))

const availablePlugins = computed(() => {
  const currentPid = formPluginId.value || props.connector?.plugin_id || ''
  return props.plugins.filter((item) => item.enabled || item.plugin_id === currentPid)
})

const selectedPlugin = computed(() => {
  return props.plugins.find((item) => item.plugin_id === formPluginId.value) ?? null
})

const schemaFields = computed<ConfigFieldSchema[]>(() => {
  return selectedPlugin.value?.manifest.config_schema ?? []
})

const basicSchemaFields = computed<ConfigFieldSchema[]>(() => {
  return schemaFields.value.filter((item) => !item.advanced)
})

const advancedSchemaFields = computed<ConfigFieldSchema[]>(() => {
  return schemaFields.value.filter((item) => Boolean(item.advanced))
})

const isOAuth2Plugin = computed(() => {
  return selectedPlugin.value?.manifest.auth_type === 'oauth2'
})

const isBrowserLoginPlugin = computed(() => {
  return formPluginId.value === 'tencent_docs_browser'
})

const pluginSetupGuide = computed<SetupGuideContent>(() => {
  const pid = formPluginId.value
  if (pid === 'tencent_docs_browser') {
    return {
      title: '腾讯文档扫码直连填写引导（推荐：无需企业管理员审批）',
      steps: [
        '1. 在上方粘贴文档链接并点击「智能识别并预填」（支持 saas.docs.qq.com 企业版与 docs.qq.com 个人版）。',
        '2. 点击底部「保存并打开浏览器扫码登录」，在弹出的浏览器窗口中用微信或企业微信扫码授权。',
        '3. 登录态将自动保存在本地档案中，之后即可返回列表点击「向导同步」读取工作表并入库。',
      ],
      tip: '提示：若该企业表格被设置禁止导出，在浏览器中全选复制表格后使用「从剪贴板快速粘贴同步」也可立即入库。',
    }
  }
  if (pid === 'tencent_docs_openapi') {
    return {
      title: '腾讯文档 OpenAPI V2 参数获取与防错引导',
      steps: [
        '1. 文档 File ID：请填链接 /sheet/<FileID> 后的纯文档 ID（例如 DExampleSheetId0001），也可直接粘贴完整链接由系统自动剥离。',
        '2. Client ID / Client Secret：仅由企业管理员在【腾讯文档开放平台】申请并获批的自建应用可见；请注意：腾讯云 OneID (oauth2.account.tencent.com) 是企业统一登录应用平台，不是腾讯文档开放平台。',
        '3. 高级/开发者参数保持默认（OAuth2 授权/Token/OpenAPI 地址勿替换为 OneID 地址）；Access Token、Refresh Token 与 Open ID 保持留空，授权完成后会自动写入。',
      ],
      tip: '若贵单位仅开通了 OneID 而未获批腾讯文档 OpenAPI 应用，请点击右上方按钮改用「腾讯文档扫码直连」。',
    }
  }
  if (pid === 'feishu_bitable') {
    return {
      title: '飞书多维表格参数获取方式',
      steps: [
        '1. App Token 与 Table ID：直接粘贴飞书多维表格 URL 到上方解析栏即可自动提取。',
        '2. App ID 与 App Secret：在飞书开放平台「企业自建应用 -> 凭证与基础信息」复制，并开通 bitable:app 只读权限。',
      ],
    }
  }
  if (pid === 'local_file_sync') {
    return {
      title: '本地文件/目录同步填写引导',
      steps: [
        '1. 点击「浏览文件/目录」选择本地 .xlsx / .xls / .csv / .tsv 文件或包含表格的文件夹。',
        '2. 保存后点击「向导同步」，系统会自动解析工作表并校验 14 位菌株编码与配型指标。',
      ],
    }
  }
  return {
    title: '当前连接器使用提示',
    steps: [
      '1. 从浏览器打开任意在线表格，全选需要同步的区域并 Ctrl+C 复制。',
      '2. 若直接同步，推荐使用顶部「从剪贴板快速粘贴同步」，无需填写任何连接凭据。',
    ],
  }
})

function clearReactiveRecord(target: Record<string, unknown>): void {
  for (const key of Object.keys(target)) {
    delete target[key]
  }
}

function resolveDefaultPluginId(): string {
  if (props.connector?.plugin_id) return props.connector.plugin_id
  if (props.presetPluginId && props.plugins.some((p) => p.plugin_id === props.presetPluginId)) {
    return props.presetPluginId
  }
  const firstEnabled = props.plugins.find((p) => p.enabled)
  return firstEnabled?.plugin_id ?? props.plugins[0]?.plugin_id ?? ''
}

function populateSchemaDefaults(pluginId: string, existingConfig: Record<string, unknown>): void {
  clearReactiveRecord(configValues)
  clearReactiveRecord(secretValues)
  const plugin = props.plugins.find((p) => p.plugin_id === pluginId)
  for (const field of plugin?.manifest.config_schema ?? []) {
    if (field.field_type === 'password') {
      // 密钥字段永不回填明文，仅留空等待用户显式修改
      secretValues[field.key] = ''
      continue
    }
    const rawVal = existingConfig[field.key] ?? field.default
    if (field.field_type === 'boolean') {
      configValues[field.key] = Boolean(rawVal)
    } else {
      configValues[field.key] = rawVal !== undefined && rawVal !== null ? String(rawVal) : ''
    }
  }
}

function initFormFromProps(): void {
  localSavedConnector.value = props.connector
  testResultMessage.value = ''
  testResultOk.value = null
  oauthCode.value = ''
  quickUrlInput.value = ''
  urlParseNotes.value = ''

  if (props.connector) {
    formName.value = props.connector.name
    formPluginId.value = props.connector.plugin_id
    formTargetType.value = props.connector.target_type === 'strain_records' ? 'strain_records' : 'matching_assays'
    formEnabled.value = props.connector.enabled
    populateSchemaDefaults(props.connector.plugin_id, props.connector.config ?? {})
    const existingDocUrl = props.connector.config?.doc_url
    if (typeof existingDocUrl === 'string' && existingDocUrl.trim()) {
      quickUrlInput.value = existingDocUrl
    }
    return
  }

  const pid = resolveDefaultPluginId()
  const pluginObj = props.plugins.find((p) => p.plugin_id === pid)
  formPluginId.value = pid
  formName.value = pluginObj ? `${pluginObj.manifest.name} 实例` : ''
  formTargetType.value = 'matching_assays'
  formEnabled.value = true
  populateSchemaDefaults(pid, {})
}

function syncDialogVisibility(open: boolean): void {
  const dialog = dialogRef.value
  if (!dialog) return
  if (open) {
    if (!dialog.open) {
      if (typeof dialog.showModal === 'function') {
        dialog.showModal()
      } else {
        dialog.setAttribute('open', '')
      }
    }
    return
  }
  if (dialog.open || dialog.hasAttribute('open')) {
    if (typeof dialog.close === 'function') {
      dialog.close('cancel')
    } else {
      dialog.removeAttribute('open')
    }
  }
}

watch(
  () => [props.open, props.connector?.id, props.presetPluginId] as const,
  async ([open]) => {
    if (open) {
      initFormFromProps()
    }
    await nextTick()
    syncDialogVisibility(open)
  },
  { immediate: true }
)

function extractFileIdHint(rawFileId: string, rawDocUrl: string): string {
  const candidate = rawFileId.trim() || rawDocUrl.trim()
  if (!candidate) return ''
  const matched = /\/(?:sheet|smartsheet|doc|slide)\/([A-Za-z0-9_-]{6,128})/i.exec(candidate)
  if (matched?.[1]) return matched[1]
  return rawFileId.trim()
}

function preserveFieldsOnSwitch(targetPluginId: string): void {
  const prevDocUrl = String(configValues.doc_url ?? quickUrlInput.value ?? '').trim()
  const cleanFileId = extractFileIdHint(String(configValues.file_id ?? ''), prevDocUrl)
  const prevDocType = String(configValues.doc_type ?? 'sheet')
  const pluginObj = props.plugins.find((p) => p.plugin_id === targetPluginId)
  if (pluginObj && (!formName.value.trim() || formName.value.endsWith('实例'))) {
    formName.value = `${pluginObj.manifest.name} 实例`
  }
  populateSchemaDefaults(targetPluginId, {
    ...(prevDocUrl ? { doc_url: prevDocUrl } : {}),
    ...(cleanFileId ? { file_id: cleanFileId } : {}),
    doc_type: prevDocType,
  })
}

function handlePluginSwitch(): void {
  if (isEditing.value) return
  preserveFieldsOnSwitch(formPluginId.value)
}

function handleQuickSwitchPlugin(targetPluginId: string): void {
  if (isEditing.value) return
  if (!availablePlugins.value.some((p) => p.plugin_id === targetPluginId)) {
    appStore.showNotification(`目标插件 ${targetPluginId} 未启用，请先在插件市场开启。`, 'warning')
    return
  }
  formPluginId.value = targetPluginId
  preserveFieldsOnSwitch(targetPluginId)
}

async function handleParseOnlineUrl(): Promise<void> {
  const raw = quickUrlInput.value.trim()
  if (!raw) {
    appStore.showNotification('请先粘贴腾讯文档或飞书在线表格链接', 'warning')
    return
  }
  urlParseBusy.value = true
  try {
    const res = await getBridge().parseOnlineDocUrl(raw)
    const err = hasBridgeError(res)
    if (err || !res.parsed) {
      appStore.showNotification(`链接识别失败: ${err || '无效 URL'}`, 'error')
      return
    }
    const parsed = res.parsed
    urlParseNotes.value = parsed.notes || ''

    if (
      !isEditing.value &&
      parsed.recommended_plugin_id &&
      availablePlugins.value.some((p) => p.plugin_id === parsed.recommended_plugin_id)
    ) {
      formPluginId.value = parsed.recommended_plugin_id
      populateSchemaDefaults(parsed.recommended_plugin_id, parsed.suggested_config ?? {})
      const pluginObj = props.plugins.find((p) => p.plugin_id === parsed.recommended_plugin_id)
      const labelPrefix = parsed.is_enterprise ? '企业版' : '个人版'
      const suffix = parsed.file_id ? parsed.file_id.slice(0, 8) : ''
      if (pluginObj && (!formName.value.trim() || formName.value.endsWith('实例'))) {
        formName.value = suffix ? `腾讯文档${labelPrefix}-${suffix}` : `${pluginObj.manifest.name} 实例`
      }
    } else {
      for (const [key, val] of Object.entries(parsed.suggested_config ?? {})) {
        if (val !== undefined && val !== null) {
          configValues[key] = String(val)
        }
      }
    }
    appStore.showNotification('已完成在线链接识别并预填核心参数', 'success')
  } finally {
    urlParseBusy.value = false
  }
}

function handleQuickUrlKeydown(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  void handleParseOnlineUrl()
}

function getSecretPlaceholder(field: ConfigFieldSchema): string {
  const masked = effectiveConnector.value?.masked_secrets?.[field.key]
  if (masked) {
    return `已配置: ${masked}，留空保持不变`
  }
  return field.placeholder || '请输入密钥'
}

async function handleBrowsePath(fieldKey: string): Promise<void> {
  const api = window.electronAPI
  if (!api?.openFileDialog) return
  try {
    const selected = await api.openFileDialog({
      title: '选择本地数据文件或目录',
      properties: ['openFile'],
    })
    if (Array.isArray(selected) && selected[0]) {
      configValues[fieldKey] = selected[0]
    }
  } catch (err) {
    log.warn('调用系统文件选择对话框失败:', err)
  }
}

function validateRequiredFields(): string | null {
  if (!formName.value.trim()) return '请填写连接器名称'
  if (!formPluginId.value) return '请选择连接器插件'
  for (const field of schemaFields.value) {
    if (!field.required) continue
    if (field.field_type === 'password') {
      const hasExisting = Boolean(effectiveConnector.value?.masked_secrets?.[field.key])
      const inputVal = (secretValues[field.key] ?? '').trim()
      if (!hasExisting && !inputVal) {
        return `请填写必填密钥字段: ${field.label}`
      }
      continue
    }
    if (field.field_type === 'boolean') continue
    const val = String(configValues[field.key] ?? '').trim()
    if (!val) {
      return `请填写必填字段: ${field.label}`
    }
  }
  return null
}

function buildSavePayload(): ConnectorSavePayload {
  const configPayload: Record<string, unknown> = {}
  const secretsPayload: Record<string, unknown> = {}

  for (const field of schemaFields.value) {
    if (field.field_type === 'password') {
      const val = (secretValues[field.key] ?? '').trim()
      if (val) {
        secretsPayload[field.key] = val
      }
      continue
    }
    if (field.field_type === 'boolean') {
      configPayload[field.key] = Boolean(configValues[field.key])
    } else {
      configPayload[field.key] = String(configValues[field.key] ?? '').trim()
    }
  }

  const payload: ConnectorSavePayload = {
    plugin_id: formPluginId.value,
    name: formName.value.trim(),
    enabled: formEnabled.value,
    target_type: formTargetType.value,
    config: configPayload,
  }
  if (Object.keys(secretsPayload).length > 0) {
    payload.secrets = secretsPayload
  }
  return payload
}

async function saveConnectorInternal(closeWhenDone: boolean): Promise<BiobankConnectorRecord | null> {
  const validationError = validateRequiredFields()
  if (validationError) {
    appStore.showNotification(validationError, 'warning')
    return null
  }

  saving.value = true
  testResultMessage.value = ''
  testResultOk.value = null
  try {
    const payload = buildSavePayload()
    const currentId = effectiveConnector.value?.id
    const res = currentId
      ? await getBridge().updateBiobankConnector(currentId, payload)
      : await getBridge().createBiobankConnector(payload)

    const err = hasBridgeError(res)
    if (err || !res.connector) {
      appStore.showNotification(`保存连接器失败: ${err || '未知错误'}`, 'error')
      return null
    }

    localSavedConnector.value = res.connector
    clearReactiveRecord(secretValues)
    emit('saved', res.connector)
    if (closeWhenDone) {
      appStore.showNotification(`已保存连接器「${res.connector.name}」`, 'success')
      if ((!isOAuth2Plugin.value && !isBrowserLoginPlugin.value) || Boolean(currentId)) {
        emit('close')
      }
    }
    return res.connector
  } finally {
    saving.value = false
  }
}

async function persistConnector(andTest: boolean): Promise<void> {
  const saved = await saveConnectorInternal(!andTest)
  if (!saved || !andTest) return

  saving.value = true
  try {
    const testRes = await getBridge().testBiobankConnector(saved.id)
    const testErr = hasBridgeError(testRes)
    if (testErr) {
      testResultOk.value = false
      testResultMessage.value = testErr
      appStore.showNotification(`连通测试失败: ${testErr}`, 'error')
      return
    }
    testResultOk.value = Boolean(testRes.ok)
    testResultMessage.value = testRes.message || (testRes.ok ? '连通测试通过' : '连通测试未通过')
    appStore.showNotification(testResultMessage.value, testRes.ok ? 'success' : 'warning')
  } finally {
    saving.value = false
  }
}

async function handleBrowserLoginClick(): Promise<void> {
  const saved = await saveConnectorInternal(false)
  if (!saved) return
  browserLoginBusy.value = true
  testResultMessage.value = '正在打开内置浏览器窗口，请用微信或企业微信扫码登录腾讯文档...'
  testResultOk.value = null
  try {
    const docUrl = typeof configValues.doc_url === 'string' ? configValues.doc_url : quickUrlInput.value.trim()
    const res = await getBridge().openBrowserLogin(saved.id, {
      doc_url: docUrl || undefined,
      timeout_sec: 180,
    })
    const err = hasBridgeError(res)
    if (err) {
      testResultOk.value = false
      testResultMessage.value = `扫码登录失败: ${err}`
      appStore.showNotification(testResultMessage.value, 'error')
      return
    }
    testResultOk.value = Boolean(res.logged_in)
    testResultMessage.value = res.message || (res.logged_in ? '扫码登录成功，可立即读取工作表' : '未完成扫码登录')
    appStore.showNotification(testResultMessage.value, res.logged_in ? 'success' : 'warning')
  } finally {
    browserLoginBusy.value = false
  }
}

async function handleOpenOAuthPage(): Promise<void> {
  const connId = effectiveConnector.value?.id
  if (!connId) return
  oauthBusy.value = true
  try {
    const res = await getBridge().buildConnectorOAuthUrl(connId)
    const err = hasBridgeError(res)
    if (err || !res.authorize_url) {
      appStore.showNotification(`生成授权链接失败: ${err || '未返回授权 URL'}`, 'error')
      return
    }
    if (window.electronAPI?.openExternal) {
      await window.electronAPI.openExternal(res.authorize_url)
    } else {
      window.open(res.authorize_url, '_blank', 'noopener')
    }
  } finally {
    oauthBusy.value = false
  }
}

async function handleExchangeOAuthCode(): Promise<void> {
  const connId = effectiveConnector.value?.id
  const code = oauthCode.value.trim()
  if (!connId || !code) {
    appStore.showNotification('请先粘贴授权回调 Code', 'warning')
    return
  }
  oauthBusy.value = true
  try {
    const res = await getBridge().exchangeConnectorOAuthCode(connId, code)
    const err = hasBridgeError(res)
    if (err || res.ok === false) {
      appStore.showNotification(`换取 Token 失败: ${err || res.message || '授权码无效'}`, 'error')
      return
    }
    oauthCode.value = ''
    appStore.showNotification(res.message || 'OAuth2 授权成功，Token 已加密保存', 'success')
    const listRes = await getBridge().listBiobankConnectors()
    const updated = listRes.connectors?.find((c) => c.id === connId)
    if (updated) {
      localSavedConnector.value = updated
      emit('saved', updated)
    }
  } finally {
    oauthBusy.value = false
  }
}

function handleOAuthCodeKeydown(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  void handleExchangeOAuthCode()
}

function handleDialogClose(): void {
  if (props.open) {
    emit('close')
  }
}
</script>

<template>
  <dialog ref="dialogRef" class="connector-config-dialog" closedby="any" aria-labelledby="connector-modal-title"
    @close="handleDialogClose">
    <div v-if="open" class="modal-shell">
      <header class="wb-dialog-header">
        <div>
          <h3 id="connector-modal-title" class="modal-title">
            {{ isEditing ? '编辑数据源连接器' : '新建数据源连接器' }}
          </h3>
          <p class="modal-subtitle">
            所有密钥字段仅在后端加密隔离存储，前端仅显示脱敏掩码。
          </p>
        </div>
        <button type="button" class="wb-btn-outline" @click="emit('close')">关闭</button>
      </header>

      <div class="wb-dialog-body modal-body">
        <!-- 智能粘贴在线文档链接栏 -->
        <section class="smart-url-box" data-testid="smart-url-parser-box">
          <div class="smart-url-header">
            <label for="smart-url-input" class="smart-url-title">
              智能粘贴在线文档链接（自动识别腾讯文档个人/企业版与飞书多维表格并预填参数）
            </label>
          </div>
          <div class="smart-url-row">
            <input id="smart-url-input" v-model="quickUrlInput" type="url" class="wb-input smart-url-input"
              placeholder="例如：https://docs.qq.com/sheet/DExampleSheetId0001 或企业版/飞书链接" data-testid="smart-url-input"
              @keydown="handleQuickUrlKeydown" />
            <button type="button" class="wb-btn-primary" :disabled="urlParseBusy || !quickUrlInput.trim()"
              data-testid="smart-url-parse-btn" @click="handleParseOnlineUrl">
              {{ urlParseBusy ? '识别中...' : '智能识别并预填' }}
            </button>
          </div>
          <p v-if="urlParseNotes" class="smart-url-notes" data-testid="smart-url-notes">
            {{ urlParseNotes }}
          </p>
        </section>

        <div class="form-grid">
          <div class="field-group">
            <label for="connector-name-input" class="field-label">
              连接器名称 <span class="required-mark">*</span>
            </label>
            <input id="connector-name-input" v-model="formName" type="text" class="wb-input" placeholder="例如：实验室噬菌体配型总表"
              data-testid="connector-name-input" />
          </div>

          <div class="field-group">
            <label for="connector-plugin-select" class="field-label">
              连接器插件类型 <span class="required-mark">*</span>
            </label>
            <select id="connector-plugin-select" v-model="formPluginId" class="wb-select" :disabled="isEditing"
              data-testid="connector-plugin-select" @change="handlePluginSwitch">
              <option v-for="plugin in availablePlugins" :key="plugin.plugin_id" :value="plugin.plugin_id">
                {{ plugin.manifest.name }}{{ plugin.enabled ? '' : ' (已停用)' }}
              </option>
            </select>
          </div>

          <div class="field-group">
            <label for="connector-target-select" class="field-label">目标数据模型</label>
            <select id="connector-target-select" v-model="formTargetType" class="wb-select"
              data-testid="connector-target-select">
              <option value="matching_assays">配型谱 (matching_assays)</option>
              <option value="strain_records">菌毒种台账 (strain_records)</option>
            </select>
          </div>

          <div class="field-group checkbox-group">
            <label class="checkbox-label">
              <input v-model="formEnabled" type="checkbox" data-testid="connector-enabled-checkbox" />
              <span>启用该连接器</span>
            </label>
          </div>
        </div>

        <!-- 参数获取与填写引导卡 -->
        <section class="setup-guide-box" data-testid="connector-setup-guide">
          <div class="setup-guide-header">
            <h4 class="section-heading">{{ pluginSetupGuide.title }}</h4>
            <button v-if="formPluginId === 'tencent_docs_openapi' && !isEditing" type="button" class="wb-btn-outline"
              data-testid="switch-to-browser-plugin-btn" @click="handleQuickSwitchPlugin('tencent_docs_browser')">
              无管理员权限？一键改用腾讯文档扫码直连
            </button>
          </div>
          <ul class="setup-guide-list">
            <li v-for="(step, idx) in pluginSetupGuide.steps" :key="idx">
              {{ step }}
            </li>
          </ul>
          <p v-if="pluginSetupGuide.tip" class="setup-guide-tip">
            {{ pluginSetupGuide.tip }}
          </p>
        </section>

        <section v-if="schemaFields.length > 0" class="schema-section">
          <h4 class="section-heading">插件核心参数配置</h4>
          <div class="schema-fields">
            <ConfigFieldRow v-for="field in basicSchemaFields" :key="field.key" :field="field"
              :model-value="configValues[field.key]" :secret-value="secretValues[field.key]"
              :placeholder-text="field.field_type === 'password' ? getSecretPlaceholder(field) : field.placeholder || ''"
              :has-electron-file-dialog="hasElectronFileDialog" @update:model-value="configValues[field.key] = $event"
              @update:secret-value="secretValues[field.key] = $event" @browse="handleBrowsePath" />
          </div>

          <details v-if="advancedSchemaFields.length > 0" class="advanced-fields-details"
            data-testid="advanced-fields-details">
            <summary class="advanced-fields-summary">
              展开高级/开发者参数（OAuth 端点、回调地址与 Token 等，共 {{ advancedSchemaFields.length }} 项）
            </summary>
            <div class="schema-fields advanced-fields-body">
              <ConfigFieldRow v-for="field in advancedSchemaFields" :key="field.key" :field="field"
                :model-value="configValues[field.key]" :secret-value="secretValues[field.key]"
                :placeholder-text="field.field_type === 'password' ? getSecretPlaceholder(field) : field.placeholder || ''"
                :has-electron-file-dialog="hasElectronFileDialog" @update:model-value="configValues[field.key] = $event"
                @update:secret-value="secretValues[field.key] = $event" @browse="handleBrowsePath" />
            </div>
          </details>
        </section>

        <!-- 腾讯文档扫码直连引导区 -->
        <section v-if="isBrowserLoginPlugin" class="browser-login-box" data-testid="browser-login-guide">
          <div class="browser-login-row">
            <div>
              <h4 class="section-heading">浏览器微信/企业微信扫码登录</h4>
              <p class="oauth-hint">
                点击右侧按钮将保存配置并弹出内置浏览器窗口；扫码进入文档后窗口会自动记录本地登录档案。
              </p>
            </div>
            <button type="button" class="wb-btn-primary" :disabled="saving || browserLoginBusy"
              data-testid="modal-browser-login-btn" @click="handleBrowserLoginClick">
              {{ browserLoginBusy ? '等待扫码登录...' : '保存并打开浏览器扫码登录' }}
            </button>
          </div>
        </section>

        <section v-if="isOAuth2Plugin" class="oauth-guide-box" data-testid="oauth-guide-section">
          <h4 class="section-heading">腾讯文档 OAuth2 授权引导</h4>
          <p v-if="!effectiveConnector?.id" class="oauth-hint">
            请先点击底部「保存配置」，连接器实例创建成功后即可在此完成 OAuth2 授权跳转与 Code 换取。
          </p>
          <div v-else class="oauth-steps">
            <div class="oauth-step-row">
              <button type="button" class="wb-btn-outline" :disabled="oauthBusy" data-testid="oauth-open-btn"
                @click="handleOpenOAuthPage">
                1. 打开腾讯文档授权页
              </button>
              <span class="oauth-hint">授权完成后从回调地址复制 code 参数</span>
            </div>
            <div class="oauth-step-row">
              <label for="oauth-code-input" class="sr-only">授权 Code</label>
              <input id="oauth-code-input" v-model="oauthCode" type="text" class="wb-input oauth-code-input"
                placeholder="2. 粘贴授权 Code 并按 Enter 或点击右侧按钮换取 Token" data-testid="oauth-code-input"
                @keydown="handleOAuthCodeKeydown" />
              <button type="button" class="wb-btn-primary" :disabled="oauthBusy || !oauthCode.trim()"
                data-testid="oauth-exchange-btn" @click="handleExchangeOAuthCode">
                2. 粘贴授权 Code 并换取 Token
              </button>
            </div>
          </div>
        </section>

        <div v-if="testResultMessage" class="test-result-banner" :class="testResultOk ? 'ok' : 'warn'">
          {{ testResultMessage }}
        </div>
      </div>

      <footer class="wb-dialog-footer">
        <button type="button" class="wb-btn-outline" :disabled="saving" @click="emit('close')">
          取消
        </button>
        <button type="button" class="wb-btn-outline" :disabled="saving" data-testid="connector-save-btn"
          @click="persistConnector(false)">
          保存配置
        </button>
        <button type="button" class="wb-btn-primary" :disabled="saving" data-testid="connector-save-test-btn"
          @click="persistConnector(true)">
          保存并测试连通
        </button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.connector-config-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  background: #ffffff;
  color: #0f172a;
  width: min(760px, calc(100vw - 32px));
  max-height: 88vh;
  box-shadow: 0 20px 44px rgba(15, 23, 42, 0.18);
}

.connector-config-dialog::backdrop {
  background: rgba(15, 23, 42, 0.48);
}

.modal-shell {
  display: flex;
  flex-direction: column;
  max-height: 88vh;
}

.modal-title {
  margin: 0;
  font-size: 1rem;
  font-weight: 700;
  color: #0f172a;
}

.modal-subtitle {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.modal-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.smart-url-box {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.smart-url-title {
  font-size: 0.8rem;
  font-weight: 700;
  color: #1e40af;
}

.smart-url-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.smart-url-input {
  flex: 1;
  min-width: 240px;
}

.smart-url-notes {
  margin: 0;
  font-size: 0.76rem;
  color: #1e3a8a;
  line-height: 1.45;
}

.setup-guide-box {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.setup-guide-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.setup-guide-header .section-heading {
  margin: 0;
}

.setup-guide-list {
  margin: 0;
  padding-left: 18px;
  font-size: 0.78rem;
  color: #475569;
  line-height: 1.55;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.setup-guide-tip {
  margin: 0;
  font-size: 0.76rem;
  color: #0369a1;
}

.advanced-fields-details {
  margin-top: 12px;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
}

.advanced-fields-summary {
  cursor: pointer;
  font-size: 0.8rem;
  font-weight: 600;
  color: #475569;
  user-select: none;
}

.advanced-fields-body {
  margin-top: 12px;
}

.browser-login-box {
  background: #f0f9ff;
  border: 1px solid #bae6fd;
  border-radius: 10px;
  padding: 12px 14px;
}

.browser-login-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}

.schema-section {
  border-top: 1px solid #e2e8f0;
  padding-top: 12px;
}

.section-heading {
  margin: 0 0 8px;
  font-size: 0.85rem;
  font-weight: 700;
  color: #1e293b;
}

.schema-fields {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.field-group {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field-label {
  font-size: 0.8rem;
  font-weight: 600;
  color: #334155;
}

.required-mark {
  color: #dc2626;
}

.checkbox-group {
  justify-content: flex-end;
}

.checkbox-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 0.82rem;
  color: #334155;
  cursor: pointer;
}

.oauth-guide-box {
  background: #f8fafc;
  border: 1px solid #bfdbfe;
  border-radius: 10px;
  padding: 12px 14px;
}

.oauth-steps {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.oauth-step-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.oauth-code-input {
  flex: 1;
  min-width: 220px;
}

.oauth-hint {
  margin: 0;
  font-size: 0.78rem;
  color: #475569;
}

.test-result-banner {
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 0.82rem;
  font-weight: 600;
}

.test-result-banner.ok {
  background: #dcfce7;
  color: #15803d;
}

.test-result-banner.warn {
  background: #fee2e2;
  color: #b91c1c;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
}
</style>
