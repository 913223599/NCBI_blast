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

const log = createLogger('BiobankConnectors')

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

const isOAuth2Plugin = computed(() => {
  return selectedPlugin.value?.manifest.auth_type === 'oauth2'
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

  if (props.connector) {
    formName.value = props.connector.name
    formPluginId.value = props.connector.plugin_id
    formTargetType.value = props.connector.target_type === 'strain_records' ? 'strain_records' : 'matching_assays'
    formEnabled.value = props.connector.enabled
    populateSchemaDefaults(props.connector.plugin_id, props.connector.config ?? {})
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

function handlePluginSwitch(): void {
  if (isEditing.value) return
  const pluginObj = props.plugins.find((p) => p.plugin_id === formPluginId.value)
  if (!formName.value.trim() && pluginObj) {
    formName.value = `${pluginObj.manifest.name} 实例`
  }
  populateSchemaDefaults(formPluginId.value, {})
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

async function persistConnector(andTest: boolean): Promise<void> {
  const validationError = validateRequiredFields()
  if (validationError) {
    appStore.showNotification(validationError, 'warning')
    return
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
      return
    }

    localSavedConnector.value = res.connector
    clearReactiveRecord(secretValues)
    emit('saved', res.connector)

    if (!andTest) {
      appStore.showNotification(`已保存连接器「${res.connector.name}」`, 'success')
      if (!isOAuth2Plugin.value || Boolean(currentId)) {
        emit('close')
      }
      return
    }

    const testRes = await getBridge().testBiobankConnector(res.connector.id)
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
  <dialog
    ref="dialogRef"
    class="connector-config-dialog"
    closedby="any"
    aria-labelledby="connector-modal-title"
    @close="handleDialogClose"
  >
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
        <div class="form-grid">
          <div class="field-group">
            <label for="connector-name-input" class="field-label">
              连接器名称 <span class="required-mark">*</span>
            </label>
            <input
              id="connector-name-input"
              v-model="formName"
              type="text"
              class="wb-input"
              placeholder="例如：实验室噬菌体配型总表"
              data-testid="connector-name-input"
            />
          </div>

          <div class="field-group">
            <label for="connector-plugin-select" class="field-label">
              连接器插件类型 <span class="required-mark">*</span>
            </label>
            <select
              id="connector-plugin-select"
              v-model="formPluginId"
              class="wb-select"
              :disabled="isEditing"
              data-testid="connector-plugin-select"
              @change="handlePluginSwitch"
            >
              <option v-for="plugin in availablePlugins" :key="plugin.plugin_id" :value="plugin.plugin_id">
                {{ plugin.manifest.name }}{{ plugin.enabled ? '' : ' (已停用)' }}
              </option>
            </select>
          </div>

          <div class="field-group">
            <label for="connector-target-select" class="field-label">目标数据模型</label>
            <select
              id="connector-target-select"
              v-model="formTargetType"
              class="wb-select"
              data-testid="connector-target-select"
            >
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

        <section v-if="schemaFields.length > 0" class="schema-section">
          <h4 class="section-heading">插件参数配置</h4>
          <div class="schema-fields">
            <div v-for="field in schemaFields" :key="field.key" class="field-group">
              <label :for="`cfg-${field.key}`" class="field-label">
                {{ field.label }}
                <span v-if="field.required" class="required-mark">*</span>
              </label>

              <template v-if="field.field_type === 'password'">
                <input
                  :id="`cfg-${field.key}`"
                  v-model="secretValues[field.key]"
                  type="password"
                  class="wb-input"
                  autocomplete="new-password"
                  :placeholder="getSecretPlaceholder(field)"
                  :data-testid="`config-field-${field.key}`"
                />
              </template>

              <template v-else-if="field.field_type === 'select'">
                <select
                  :id="`cfg-${field.key}`"
                  v-model="configValues[field.key]"
                  class="wb-select"
                  :data-testid="`config-field-${field.key}`"
                >
                  <option v-for="opt in field.options ?? []" :key="opt.value" :value="opt.value">
                    {{ opt.label }}
                  </option>
                </select>
              </template>

              <template v-else-if="field.field_type === 'boolean'">
                <label class="checkbox-label">
                  <input
                    :id="`cfg-${field.key}`"
                    v-model="configValues[field.key]"
                    type="checkbox"
                    :data-testid="`config-field-${field.key}`"
                  />
                  <span>{{ field.help_text || field.label }}</span>
                </label>
              </template>

              <template v-else-if="field.field_type === 'textarea'">
                <textarea
                  :id="`cfg-${field.key}`"
                  v-model="configValues[field.key] as string"
                  rows="4"
                  class="wb-textarea"
                  :placeholder="field.placeholder || ''"
                  :data-testid="`config-field-${field.key}`"
                ></textarea>
              </template>

              <template v-else-if="field.field_type === 'path'">
                <div class="path-input-row">
                  <input
                    :id="`cfg-${field.key}`"
                    v-model="configValues[field.key]"
                    type="text"
                    class="wb-input path-text-input"
                    :placeholder="field.placeholder || '请输入本地文件路径或目录'"
                    :data-testid="`config-field-${field.key}`"
                  />
                  <button
                    v-if="hasElectronFileDialog"
                    type="button"
                    class="wb-btn-outline"
                    :data-testid="`browse-path-${field.key}`"
                    @click="handleBrowsePath(field.key)"
                  >
                    浏览文件/目录
                  </button>
                </div>
              </template>

              <template v-else>
                <input
                  :id="`cfg-${field.key}`"
                  v-model="configValues[field.key]"
                  :type="field.field_type === 'url' ? 'url' : 'text'"
                  class="wb-input"
                  :placeholder="field.placeholder || ''"
                  :data-testid="`config-field-${field.key}`"
                />
              </template>

              <p v-if="field.help_text && field.field_type !== 'boolean'" class="field-help">
                {{ field.help_text }}
              </p>
            </div>
          </div>
        </section>

        <section v-if="isOAuth2Plugin" class="oauth-guide-box" data-testid="oauth-guide-section">
          <h4 class="section-heading">腾讯文档 OAuth2 授权引导</h4>
          <p v-if="!effectiveConnector?.id" class="oauth-hint">
            请先点击底部「保存配置」，连接器实例创建成功后即可在此完成 OAuth2 授权跳转与 Code 换取。
          </p>
          <div v-else class="oauth-steps">
            <div class="oauth-step-row">
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="oauthBusy"
                data-testid="oauth-open-btn"
                @click="handleOpenOAuthPage"
              >
                1. 打开腾讯文档授权页
              </button>
              <span class="oauth-hint">授权完成后从回调地址复制 code 参数</span>
            </div>
            <div class="oauth-step-row">
              <label for="oauth-code-input" class="sr-only">授权 Code</label>
              <input
                id="oauth-code-input"
                v-model="oauthCode"
                type="text"
                class="wb-input oauth-code-input"
                placeholder="2. 粘贴授权 Code 并按 Enter 或点击右侧按钮换取 Token"
                data-testid="oauth-code-input"
                @keydown="handleOAuthCodeKeydown"
              />
              <button
                type="button"
                class="wb-btn-primary"
                :disabled="oauthBusy || !oauthCode.trim()"
                data-testid="oauth-exchange-btn"
                @click="handleExchangeOAuthCode"
              >
                2. 粘贴授权 Code 并换取 Token
              </button>
            </div>
          </div>
        </section>

        <div
          v-if="testResultMessage"
          class="test-result-banner"
          :class="testResultOk ? 'ok' : 'warn'"
        >
          {{ testResultMessage }}
        </div>
      </div>

      <footer class="wb-dialog-footer">
        <button type="button" class="wb-btn-outline" :disabled="saving" @click="emit('close')">
          取消
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          :disabled="saving"
          data-testid="connector-save-btn"
          @click="persistConnector(false)"
        >
          保存配置
        </button>
        <button
          type="button"
          class="wb-btn-primary"
          :disabled="saving"
          data-testid="connector-save-test-btn"
          @click="persistConnector(true)"
        >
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
  gap: 16px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}

.schema-section {
  border-top: 1px solid #e2e8f0;
  padding-top: 14px;
}

.section-heading {
  margin: 0 0 10px;
  font-size: 0.86rem;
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

.field-help {
  margin: 0;
  font-size: 0.74rem;
  color: #64748b;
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

.path-input-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.path-text-input {
  flex: 1;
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
