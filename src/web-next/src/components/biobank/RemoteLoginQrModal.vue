<script setup lang="ts">
/**
 * 远程扫码登录弹窗：后端 headless 打开腾讯文档登录页并回传二维码，
 * 当前浏览器客户端直接展示，扫码成功后服务器保存共享会话。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { getBridge } from '../../bridge'
import type { RemoteBrowserLoginSession } from '../../bridge/domains/biobankConnectors'
import { BioDialog } from '../ui'

interface Props {
  open: boolean
  connectorId: string
  connectorName?: string
  docUrl?: string
}

const props = withDefaults(defineProps<Props>(), {
  connectorName: '',
  docUrl: '',
})

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'success'): void
}>()

const session = ref<RemoteBrowserLoginSession | null>(null)
const starting = ref(false)
const errorText = ref('')
const remaining = ref(0)
let pollTimer: ReturnType<typeof setInterval> | null = null
let countdownTimer: ReturnType<typeof setInterval> | null = null
let autoCloseTimer: ReturnType<typeof setTimeout> | null = null
let pollingInFlight = false

const qrSrc = computed(() => session.value?.qr_data_url || '')
const pageShot = computed(() => session.value?.page_shot || '')
const showPageShot = computed(() => Boolean(pageShot.value) && session.value?.status === 'scanned')
const statusText = computed(() => {
  if (starting.value) return '正在打开登录页并获取二维码…'
  if (errorText.value) return errorText.value
  return session.value?.message || '等待二维码…'
})
const finished = computed(() =>
  ['success', 'expired', 'cancelled', 'error'].includes(String(session.value?.status || ''))
)

async function onPageShotClick(event: MouseEvent): Promise<void> {
  const sid = session.value?.session_id
  if (!sid || !props.connectorId) return
  const target = event.currentTarget as HTMLElement
  const rect = target.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return
  const xRatio = Math.min(0.995, Math.max(0.005, (event.clientX - rect.left) / rect.width))
  const yRatio = Math.min(0.995, Math.max(0.005, (event.clientY - rect.top) / rect.height))
  try {
    await getBridge().clickBrowserLoginSession(props.connectorId, sid, {
      x_ratio: xRatio,
      y_ratio: yRatio,
    })
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '页面点选失败'
  }
}

function stopTimers(): void {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (countdownTimer) {
    clearInterval(countdownTimer)
    countdownTimer = null
  }
  if (autoCloseTimer) {
    clearTimeout(autoCloseTimer)
    autoCloseTimer = null
  }
  pollingInFlight = false
}

async function startSession(): Promise<void> {
  if (!props.connectorId) return
  if (session.value?.session_id && !finished.value) {
    await cancelCurrent()
  }
  stopTimers()
  errorText.value = ''
  session.value = null
  starting.value = true
  try {
    const res = await getBridge().createBrowserLoginSession(props.connectorId, {
      doc_url: props.docUrl || undefined,
      wait_timeout_sec: 180,
    })
    if (res?.ok === false || !res?.session?.session_id) {
      errorText.value = res?.error || '创建扫码会话失败'
      return
    }
    session.value = res.session
    remaining.value = res.session.remaining_sec ?? 0
    pollTimer = setInterval(() => void pollSession(), 1500)
    countdownTimer = setInterval(() => {
      remaining.value = Math.max(0, remaining.value - 1)
    }, 1000)
    void pollSession()
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '创建扫码会话失败'
  } finally {
    starting.value = false
  }
}

async function pollSession(): Promise<void> {
  const sid = session.value?.session_id
  if (!sid || !props.connectorId || pollingInFlight) return
  pollingInFlight = true
  try {
    const res = await getBridge().getBrowserLoginSession(props.connectorId, sid)
    if (session.value?.session_id !== sid) return
    if (res?.session) {
      session.value = res.session
      remaining.value = res.session.remaining_sec ?? remaining.value
      if (res.session.status === 'success') {
        stopTimers()
        emit('success')
        autoCloseTimer = setTimeout(() => {
          autoCloseTimer = null
          emit('close')
        }, 800)
      } else if (['expired', 'cancelled', 'error'].includes(String(res.session.status))) {
        stopTimers()
      }
    }
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '查询扫码状态失败'
  } finally {
    pollingInFlight = false
  }
}

async function cancelCurrent(): Promise<void> {
  const sid = session.value?.session_id
  const status = String(session.value?.status || '')
  const active = Boolean(sid) && !['success', 'expired', 'cancelled', 'error'].includes(status)
  stopTimers()
  if (active && sid && props.connectorId) {
    try {
      await getBridge().cancelBrowserLoginSession(props.connectorId, sid)
    } catch {
      // 取消失败不阻塞关闭
    }
  }
}

async function close(): Promise<void> {
  await cancelCurrent()
  session.value = null
  emit('close')
}

async function refreshQr(): Promise<void> {
  await startSession()
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      void startSession()
    } else {
      void cancelCurrent().finally(() => {
        session.value = null
      })
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  stopTimers()
  void cancelCurrent()
})
</script>

<template>
  <BioDialog
    :open="open"
    title="扫码登录腾讯文档"
    :subtitle="connectorName || connectorId"
    size="sm"
    :teleport="true"
    dialog-test-id="remote-login-qr-modal"
    close-test-id="remote-login-close"
    @close="close"
  >
    <div class="qr-body">
      <div class="qr-image-box" :class="{ 'page-shot-box': showPageShot }">
        <img
          v-if="showPageShot"
          :src="pageShot"
          alt="扫码后登录页"
          class="page-shot"
          data-testid="remote-login-page-shot"
          @click="onPageShotClick"
        />
        <img v-else-if="qrSrc" :src="qrSrc" alt="腾讯文档登录二维码" class="qr-image" data-testid="remote-login-qr-image" />
        <div v-else class="qr-placeholder" data-testid="remote-login-qr-placeholder">
          {{ starting ? '正在获取二维码…' : '暂无二维码' }}
        </div>
      </div>
      <p class="qr-status" data-testid="remote-login-status">{{ statusText }}</p>
      <p v-if="showPageShot" class="qr-action-hint">
        已扫码：直接在上方页面里点选要登录的账号/企业，或点击「进入」按钮；登录成功后弹窗会自动关闭。
      </p>
      <p v-if="remaining > 0 && !finished" class="qr-countdown">
        二维码剩余有效时间约 {{ Math.floor(remaining / 60) }}:{{ String(remaining % 60).padStart(2, '0') }}
      </p>
      <p class="qr-warning">
        注意：这是<strong>服务器共享登录会话</strong>，局域网内所有用户共用该腾讯文档登录态；后续如需按用户隔离，需要账号体系支持。
      </p>
    </div>

    <template #footer>
      <button type="button" class="wb-btn-outline" :disabled="starting" data-testid="remote-login-refresh" @click="refreshQr">
        刷新二维码
      </button>
      <button type="button" class="wb-btn-primary" data-testid="remote-login-done" @click="close">
        取消
      </button>
    </template>
  </BioDialog>
</template>

<style scoped>
.qr-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.qr-image-box {
  width: 240px;
  height: 240px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #f8fafc;
  overflow: hidden;
}

.qr-image-box.page-shot-box {
  width: 360px;
  height: 240px;
  align-items: flex-start;
}

.page-shot {
  width: 100%;
  height: auto;
  cursor: crosshair;
  border-radius: 6px;
}

.qr-action-hint {
  margin: 0;
  font-size: 0.7rem;
  color: #2563eb;
  text-align: center;
  line-height: 1.5;
}

.qr-image {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.qr-placeholder {
  font-size: 0.78rem;
  color: #94a3b8;
}

.qr-status {
  margin: 0;
  font-size: 0.8rem;
  color: #334155;
  text-align: center;
  min-height: 20px;
}

.qr-countdown {
  margin: 0;
  font-size: 0.72rem;
  color: #2563eb;
}

.qr-warning {
  margin: 4px 0 0;
  font-size: 0.7rem;
  color: #b45309;
  line-height: 1.5;
  text-align: center;
}

.qr-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 18px;
  border-top: 1px solid #e2e8f0;
}
</style>
