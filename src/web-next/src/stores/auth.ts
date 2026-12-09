/**
 * 全局用户使用验证与会话状态管理（Pinia Store）
 * 默认 authEnabled=false（待机不拦截）；启用且管理员已初始化后触发应用级登录/注册验证门禁。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { getBridge } from '../bridge'
import type {
  CloudDbAuthRegisterPayload,
  CloudDbAuthRegisterResult,
  CloudDbAuthSessionResult,
  CloudDbAuthStatusResult,
  CloudDbAuthUser,
} from '../bridge/domains/cloudDb'
import { createLogger } from '../utils/logger'

const logger = createLogger('AuthStore')
const TOKEN_STORAGE_KEY = 'biostation_auth_token'

function readStoredToken(): string {
  if (typeof window === 'undefined' || !window.localStorage) return ''
  try {
    return String(window.localStorage.getItem(TOKEN_STORAGE_KEY) || '').trim()
  } catch {
    return ''
  }
}

function persistStoredToken(token: string): void {
  if (typeof window === 'undefined' || !window.localStorage) return
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token)
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY)
    }
  } catch {
    // 隐私模式或存储受限时忽略持久化异常
  }
}

export const useAuthStore = defineStore('auth', () => {
  const initialized = ref(false)
  const checking = ref(false)
  const authEnabled = ref(false)
  const adminInitialized = ref(false)
  const profileConfigured = ref(false)
  const schemaReady = ref(false)
  const probeError = ref('')

  const sessionToken = ref<string>(readStoredToken())
  const currentUser = ref<CloudDbAuthUser | null>(null)
  const authenticated = computed(() => Boolean(sessionToken.value && currentUser.value))

  // 仅当显式开启门禁且管理员已初始化时才启用全屏使用验证门禁，避免未初始化管理员时自锁
  const shouldBlockApp = computed(
    () => authEnabled.value && adminInitialized.value && !authenticated.value
  )

  function applyStatus(status: CloudDbAuthStatusResult | null | undefined): void {
    if (!status || typeof status !== 'object') return
    authEnabled.value = Boolean(status.auth_enabled)
    adminInitialized.value = Boolean(
      status.admin_initialized ?? status.admin_exists ?? status.has_admin ?? status.initialized
    )
    profileConfigured.value = Boolean(status.profile_configured ?? status.cluster_configured)
    schemaReady.value = Boolean(status.schema_ready)
    probeError.value = String(status.probe_error || '')
  }

  function applySession(token: string, user: CloudDbAuthUser | null): void {
    sessionToken.value = token
    currentUser.value = user
    persistStoredToken(token)
  }

  function clearSession(): void {
    sessionToken.value = ''
    currentUser.value = null
    persistStoredToken('')
  }

  async function refreshStatus(): Promise<CloudDbAuthStatusResult | null> {
    try {
      const bridge = getBridge()
      if (typeof bridge.get_auth_status !== 'function') return null
      const res = await bridge.get_auth_status()
      applyStatus(res)
      return res
    } catch (err) {
      logger.warn('探测认证服务状态失败（保持当前状态）:', err)
      return null
    }
  }

  async function initAuthGate(): Promise<void> {
    checking.value = true
    try {
      const status = await refreshStatus()
      if (!status) return
      const stored = sessionToken.value || readStoredToken()
      if (stored && schemaReady.value) {
        try {
          const meRes = await getBridge().get_auth_me(stored)
          if (meRes?.success && meRes.authenticated && meRes.user) {
            applySession(stored, meRes.user)
          } else {
            clearSession()
          }
        } catch (err) {
          logger.warn('恢复已保存会话失败，将要求重新验证:', err)
          clearSession()
        }
      } else if (!stored) {
        currentUser.value = null
      }
    } finally {
      checking.value = false
      initialized.value = true
    }
  }

  async function login(username: string, password: string): Promise<CloudDbAuthSessionResult> {
    const res = await getBridge().auth_login({ username, password })
    if (res?.success) {
      const token = res.token || res.access_token || ''
      if (token && res.user) {
        applySession(token, res.user)
      } else if (token) {
        const me = await getBridge().get_auth_me(token)
        applySession(token, me?.user ?? null)
      }
    }
    return res
  }

  async function register(
    payload: CloudDbAuthRegisterPayload
  ): Promise<CloudDbAuthRegisterResult> {
    const res = await getBridge().auth_register(payload)
    if (res?.success && res.verified) {
      const token = res.token || res.access_token || ''
      if (token && res.user) {
        applySession(token, res.user)
      }
    }
    return res
  }

  async function logout(): Promise<void> {
    const activeToken = sessionToken.value
    clearSession()
    if (!activeToken) return
    try {
      await getBridge().auth_logout(activeToken)
    } catch (err) {
      logger.warn('远端吊销会话失败（本地令牌已清除）:', err)
    }
  }

  return {
    initialized,
    checking,
    authEnabled,
    adminInitialized,
    profileConfigured,
    schemaReady,
    probeError,
    sessionToken,
    currentUser,
    authenticated,
    shouldBlockApp,
    applyStatus,
    applySession,
    clearSession,
    refreshStatus,
    initAuthGate,
    login,
    register,
    logout,
  }
})
