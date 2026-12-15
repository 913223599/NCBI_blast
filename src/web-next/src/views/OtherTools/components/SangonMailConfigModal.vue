<script setup lang="ts">
/**
 * SangonMailConfigModal - 生工 16S 原地邮箱配置弹窗（原生 <dialog>）
 * 支持在当前页直接配置收件/发件邮箱账号、服务器端口与授权码，无需跳转至其他模块。
 */
import { computed, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { safeCloseDialog, safeShowModal } from '../../../utils/dialogHelper'

export interface SangonMailConfigSnapshot {
  imap_server: string
  imap_port: number
  account: string
  smtp_server: string
  smtp_port: number
  smtp_account: string
  smtp_display_name: string
  reply_to: string
}

export interface SangonMailAuthSnapshot {
  imap_ready: boolean
  imap_masked: string
  imap_file: string
  smtp_ready: boolean
  smtp_masked: string
  smtp_file: string
  smtp_separate: boolean
}

export interface SangonMailConfigSubmitPayload {
  imap_server: string
  imap_port: number
  account: string
  smtp_server: string
  smtp_port: number
  smtp_account: string
  smtp_display_name: string
  reply_to: string
  imap_auth_code: string | null
  smtp_auth_code: string | null
}

const props = defineProps<{
  visible: boolean
  config: SangonMailConfigSnapshot
  auth: SangonMailAuthSnapshot
  busy?: boolean
  hintText?: string
  submitLabel?: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'save', payload: SangonMailConfigSubmitPayload): void
}>()

const titleId = `sangon-mail-config-title-${useId()}`
const dialogRef = ref<HTMLDialogElement | null>(null)

const imapServer = ref('imap.qq.com')
const imapPort = ref(993)
const account = ref('')
const imapAuthCode = ref('')
const smtpServer = ref('smtp.qq.com')
const smtpPort = ref(465)
const smtpAccount = ref('')
const smtpDisplayName = ref('元昇生物注释服务')
const replyTo = ref('')
const smtpAuthCode = ref('')
const validationError = ref('')

let pressedOutside = false

const smtpSummaryText = computed(() => {
  const effectiveAccount = smtpAccount.value.trim() || account.value.trim()
  if (!effectiveAccount) return '默认与收件邮箱一致（未填写）'
  if (smtpAccount.value.trim() && smtpAccount.value.trim() !== account.value.trim()) {
    return `独立发件账号：${smtpAccount.value.trim()}`
  }
  return `默认同收件邮箱：${effectiveAccount}`
})

function hydrateForm(): void {
  imapServer.value = props.config.imap_server || 'imap.qq.com'
  imapPort.value = Number(props.config.imap_port) || 993
  account.value = props.config.account || ''
  imapAuthCode.value = ''
  smtpServer.value = props.config.smtp_server || 'smtp.qq.com'
  smtpPort.value = Number(props.config.smtp_port) || 465
  smtpAccount.value = props.config.smtp_account || ''
  smtpDisplayName.value = props.config.smtp_display_name || '元昇生物注释服务'
  replyTo.value = props.config.reply_to || ''
  smtpAuthCode.value = ''
  validationError.value = ''
}

function applyProviderPreset(provider: 'qq' | '163'): void {
  if (provider === 'qq') {
    imapServer.value = 'imap.qq.com'
    imapPort.value = 993
    smtpServer.value = 'smtp.qq.com'
    smtpPort.value = 465
    return
  }
  imapServer.value = 'imap.163.com'
  imapPort.value = 993
  smtpServer.value = 'smtp.163.com'
  smtpPort.value = 465
}

function syncDialogVisibility(open: boolean): void {
  const dlg = dialogRef.value
  if (!dlg) return
  if (open) {
    hydrateForm()
    safeShowModal(dlg)
  } else {
    safeCloseDialog(dlg)
  }
}

watch(
  () => props.visible,
  (open) => {
    syncDialogVisibility(open)
  }
)

function isOutsideDialog(ev: PointerEvent, dlg: HTMLDialogElement): boolean {
  const rect = dlg.getBoundingClientRect()
  return ev.clientX < rect.left || ev.clientX > rect.right || ev.clientY < rect.top || ev.clientY > rect.bottom
}

function handlePointerDown(ev: PointerEvent): void {
  if ('closedBy' in HTMLDialogElement.prototype) return
  const dlg = dialogRef.value
  pressedOutside = dlg ? isOutsideDialog(ev, dlg) : false
}

function handlePointerUp(ev: PointerEvent): void {
  if ('closedBy' in HTMLDialogElement.prototype) return
  const dlg = dialogRef.value
  if (dlg && pressedOutside && isOutsideDialog(ev, dlg)) {
    requestClose()
  }
  pressedOutside = false
}

function handleNativeClose(): void {
  if (dialogRef.value) {
    dialogRef.value.returnValue = ''
  }
  if (props.visible) {
    emit('close')
  }
}

function requestClose(): void {
  safeCloseDialog(dialogRef.value)
  if (props.visible) {
    emit('close')
  }
}

function handleSubmit(): void {
  const cleanAccount = account.value.trim()
  if (!cleanAccount) {
    validationError.value = '请先填写收件邮箱账号'
    return
  }
  if (/\s/.test(cleanAccount)) {
    validationError.value = '收件邮箱账号不能包含空格或换行'
    return
  }
  const cleanSmtpAccount = smtpAccount.value.trim() || cleanAccount
  if (/\s/.test(cleanSmtpAccount)) {
    validationError.value = '发件邮箱账号不能包含空格或换行'
    return
  }
  validationError.value = ''
  const nextImapCode = imapAuthCode.value.trim()
  const nextSmtpCode = smtpAuthCode.value.trim()

  emit('save', {
    imap_server: imapServer.value.trim() || 'imap.qq.com',
    imap_port: Number(imapPort.value) || 993,
    account: cleanAccount,
    smtp_server: smtpServer.value.trim() || 'smtp.qq.com',
    smtp_port: Number(smtpPort.value) || 465,
    smtp_account: cleanSmtpAccount,
    smtp_display_name: smtpDisplayName.value.trim() || '元昇生物注释服务',
    reply_to: replyTo.value.trim(),
    imap_auth_code: nextImapCode ? nextImapCode : null,
    smtp_auth_code: nextSmtpCode ? nextSmtpCode : null,
  })
}

onMounted(() => {
  if (props.visible) {
    syncDialogVisibility(true)
  }
})

onUnmounted(() => {
  safeCloseDialog(dialogRef.value)
})
</script>

<template>
  <dialog
    ref="dialogRef"
    class="mail-config-dialog"
    closedby="any"
    :aria-labelledby="titleId"
    @close="handleNativeClose"
    @pointerdown="handlePointerDown"
    @pointerup="handlePointerUp"
  >
    <div class="dialog-shell">
      <div class="dialog-header">
        <div>
          <h1 :id="titleId" class="dialog-title">邮箱配置</h1>
          <p class="dialog-subtitle">配置后立即用于本页「检查新订单」与结果邮件发送，与全站邮件配置共享保存。</p>
        </div>
        <button
          type="button"
          class="close-btn"
          aria-label="关闭邮箱配置弹窗"
          @click="requestClose"
        >
          &times;
        </button>
      </div>

      <form class="dialog-form" @submit.prevent="handleSubmit">
        <div class="dialog-body">
          <div v-if="hintText" class="hint-banner">{{ hintText }}</div>
          <div v-if="validationError" class="error-banner">{{ validationError }}</div>

          <div class="section-head">
            <span class="section-title">收件邮箱（检查生工新订单）</span>
            <div class="preset-group">
              <button type="button" class="preset-btn" @click="applyProviderPreset('qq')">QQ 邮箱预设</button>
              <button type="button" class="preset-btn" @click="applyProviderPreset('163')">163 邮箱预设</button>
            </div>
          </div>

          <div class="field-grid">
            <label class="field-label full-span">
              <span>收件邮箱账号</span>
              <input
                v-model="account"
                name="mail-account"
                type="email"
                autofocus
                autocomplete="username"
                placeholder="例如：name@qq.com"
                class="field-input"
              />
            </label>

            <label class="field-label full-span">
              <span class="label-row">
                <span>邮箱授权码（IMAP）</span>
                <span :class="['status-pill', auth.imap_ready ? 'ok' : 'warn']">
                  {{ auth.imap_ready ? `已保存 (${auth.imap_masked})` : '未配置' }}
                </span>
              </span>
              <input
                v-model="imapAuthCode"
                name="imap-auth-code"
                type="password"
                autocomplete="new-password"
                :placeholder="auth.imap_ready ? '已配置，留空则保持原授权码不变' : '请输入邮箱 IMAP 授权码（非登录密码）'"
                class="field-input"
              />
            </label>

            <label class="field-label">
              <span>IMAP 服务器</span>
              <input
                v-model="imapServer"
                name="imap-server"
                type="text"
                placeholder="imap.qq.com"
                class="field-input"
              />
            </label>

            <label class="field-label">
              <span>IMAP SSL 端口</span>
              <input
                v-model.number="imapPort"
                name="imap-port"
                type="number"
                min="1"
                max="65535"
                class="field-input"
              />
            </label>
          </div>

          <details class="smtp-details">
            <summary class="smtp-summary">
              <span>发件与回传设置（发送 16S 结果邮件）</span>
              <span class="smtp-summary-meta">{{ smtpSummaryText }}</span>
            </summary>

            <div class="field-grid smtp-grid">
              <label class="field-label full-span">
                <span>发件邮箱账号（留空则默认与收件邮箱相同）</span>
                <input
                  v-model="smtpAccount"
                  name="smtp-account"
                  type="email"
                  placeholder="留空自动使用上方收件邮箱账号"
                  class="field-input"
                />
              </label>

              <label class="field-label">
                <span>SMTP 服务器</span>
                <input
                  v-model="smtpServer"
                  name="smtp-server"
                  type="text"
                  placeholder="smtp.qq.com"
                  class="field-input"
                />
              </label>

              <label class="field-label">
                <span>SMTP SSL 端口</span>
                <input
                  v-model.number="smtpPort"
                  name="smtp-port"
                  type="number"
                  min="1"
                  max="65535"
                  class="field-input"
                />
              </label>

              <label class="field-label">
                <span>发件人显示名</span>
                <input
                  v-model="smtpDisplayName"
                  name="smtp-display-name"
                  type="text"
                  placeholder="元昇生物注释服务"
                  class="field-input"
                />
              </label>

              <label class="field-label">
                <span>默认回传邮箱（可选）</span>
                <input
                  v-model="replyTo"
                  name="reply-to"
                  type="email"
                  placeholder="留空则在发信时手动填写"
                  class="field-input"
                />
              </label>

              <label class="field-label full-span">
                <span class="label-row">
                  <span>独立发件授权码（SMTP，可选）</span>
                  <span :class="['status-pill', auth.smtp_ready ? 'ok' : 'muted']">
                    {{
                      auth.smtp_separate
                        ? `独立配置 (${auth.smtp_masked})`
                        : auth.smtp_ready
                          ? '复用收件授权码'
                          : '未配置'
                    }}
                  </span>
                </span>
                <input
                  v-model="smtpAuthCode"
                  name="smtp-auth-code"
                  type="password"
                  autocomplete="new-password"
                  placeholder="发件与收件同邮箱时留空即可自动复用"
                  class="field-input"
                />
              </label>
            </div>
          </details>

          <div v-if="auth.imap_file" class="file-hint">
            授权码仅保存于本机独立密钥文件（{{ auth.imap_file }}），不写入代码仓库。
          </div>
        </div>

        <div class="dialog-footer">
          <button type="button" class="btn-outline" :disabled="busy" @click="requestClose">取消</button>
          <button type="submit" class="btn-primary" :disabled="busy">
            {{ busy ? '保存中...' : (submitLabel || '保存配置') }}
          </button>
        </div>
      </form>
    </div>
  </dialog>
</template>

<style scoped>
.mail-config-dialog {
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  width: min(560px, calc(100vw - 32px));
  max-height: calc(100vh - 48px);
  background: #ffffff;
  color: #1e293b;
  box-shadow: 0 20px 50px rgba(15, 23, 42, 0.24);
  overflow: hidden;
}

.mail-config-dialog[open] {
  display: flex;
  flex-direction: column;
}

.mail-config-dialog:modal {
  overscroll-behavior: contain;
}

.mail-config-dialog::backdrop {
  background: rgba(15, 23, 42, 0.45);
  overflow: hidden;
  overscroll-behavior: contain;
}

.dialog-shell {
  display: flex;
  flex-direction: column;
  max-height: calc(100vh - 48px);
}

.dialog-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px 12px;
  border-bottom: 1px solid #e2e8f0;
}

.dialog-title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: #0f172a;
}

.dialog-subtitle {
  margin: 4px 0 0;
  font-size: 12px;
  color: #64748b;
}

.close-btn {
  border: none;
  background: transparent;
  font-size: 20px;
  line-height: 1;
  color: #64748b;
  cursor: pointer;
  padding: 2px 6px;
  border-radius: 6px;
}

.close-btn:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.dialog-form {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
}

.dialog-body {
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow-y: auto;
}

.hint-banner {
  padding: 10px 12px;
  border-radius: 8px;
  background: #fffbeb;
  border: 1px solid #fcd34d;
  color: #92400e;
  font-size: 12px;
  line-height: 1.5;
}

.error-banner {
  padding: 8px 12px;
  border-radius: 8px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  font-size: 12px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.section-title {
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
}

.preset-group {
  display: flex;
  gap: 6px;
}

.preset-btn {
  padding: 3px 8px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 11px;
  cursor: pointer;
}

.preset-btn:hover {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.field-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 12px;
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12px;
  color: #334155;
}

.field-label.full-span {
  grid-column: 1 / -1;
}

.label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.status-pill {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.status-pill.ok {
  background: #dcfce7;
  color: #166534;
}

.status-pill.warn {
  background: #fef3c7;
  color: #92400e;
}

.status-pill.muted {
  background: #f1f5f9;
  color: #64748b;
}

.field-input {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  font-size: 13px;
  color: #0f172a;
  background: #ffffff;
}

.field-input:focus {
  outline: none;
  border-color: #2563eb;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.14);
}

.smtp-details {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
  padding: 10px 12px;
}

.smtp-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
  color: #334155;
  list-style: none;
}

.smtp-summary::-webkit-details-marker {
  display: none;
}

.smtp-summary-meta {
  font-weight: 400;
  color: #64748b;
  font-size: 11px;
}

.smtp-grid {
  margin-top: 12px;
}

.file-hint {
  font-size: 11px;
  color: #64748b;
  word-break: break-all;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 20px 16px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
}

.btn-outline {
  padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 13px;
  cursor: pointer;
}

.btn-outline:hover:not(:disabled) {
  background: #f1f5f9;
}

.btn-primary {
  padding: 7px 16px;
  border-radius: 8px;
  border: 1px solid #2563eb;
  background: #2563eb;
  color: #ffffff;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.btn-primary:hover:not(:disabled) {
  background: #1d4ed8;
}

.btn-outline:disabled,
.btn-primary:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
