import { computed, reactive, ref } from 'vue'
import { getBridge } from '../../../bridge'
import type {
  CloudDbAuthAuditLog,
  CloudDbAuthInvite,
  CloudDbAuthRole,
  CloudDbAuthStatusResult,
  CloudDbAuthUser,
} from '../../../bridge/domains/cloudDb'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useAuthStore } from '../../../stores/auth'
import { createLogger } from '../../../utils/logger'

const logger = createLogger('CloudDbAuth')

export function useCloudDbAuth() {
  const { t } = useI18n()
  const appStore = useAppStore()
  const authStore = useAuthStore()
  const confirmDialog = useConfirmDialog()

  const authLoading = ref(false)
  const authToggling = ref(false)
  const authStatus = ref<CloudDbAuthStatusResult | null>(null)
  const authUsers = ref<CloudDbAuthUser[]>([])
  const usersLoading = ref(false)
  const authInvites = ref<CloudDbAuthInvite[]>([])
  const invitesLoading = ref(false)
  const creatingInvite = ref(false)
  const latestPlainInvite = ref('')
  const revokingInviteIds = reactive<Record<string, boolean>>({})
  const authAuditLogs = ref<CloudDbAuthAuditLog[]>([])
  const auditLogsLoading = ref(false)

  // 会话 Token 仅保存在内存 state，供设置页试登录验证，绝不阻塞实验室其余业务页面
  const sessionToken = ref('')
  const currentUser = ref<CloudDbAuthUser | null>(null)

  const bootstrapping = ref(false)
  const loggingIn = ref(false)
  const loggingOut = ref(false)
  const creatingUser = ref(false)
  const changingPassword = ref(false)
  const togglingUserIds = reactive<Record<string, boolean>>({})

  const initAdminForm = reactive({
    username: '',
    display_name: '',
    password: '',
  })

  const loginForm = reactive({
    username: '',
    password: '',
  })

  const createUserForm = reactive({
    username: '',
    display_name: '',
    role: 'member' as CloudDbAuthRole,
    password: '',
  })

  const changePasswordForm = reactive({
    username: '',
    old_password: '',
    new_password: '',
  })

  const inviteForm = reactive({
    role: 'member' as CloudDbAuthRole,
    max_uses: 1,
    expires_days: 7,
    note: '',
  })

  const authEnabled = computed(() => Boolean(authStatus.value?.auth_enabled))
  const adminExists = computed(() =>
    Boolean(
      authStatus.value?.admin_initialized ??
        authStatus.value?.admin_exists ??
        authStatus.value?.has_admin ??
        authStatus.value?.initialized
    )
  )

  async function loadAuthStatus(): Promise<CloudDbAuthStatusResult | null> {
    authLoading.value = true
    try {
      const res = await getBridge().get_auth_status?.()
      if (res && typeof res === 'object' && 'auth_enabled' in res) {
        authStatus.value = res
        authStore.applyStatus(res)
      }
      return res ?? null
    } catch (err) {
      logger.error('加载认证服务状态失败:', err)
      return null
    } finally {
      authLoading.value = false
    }
  }

  async function loadAuthUsers(): Promise<void> {
    usersLoading.value = true
    try {
      const res = await getBridge().list_auth_users?.()
      if (res?.success && Array.isArray(res.users)) {
        authUsers.value = res.users
      }
    } catch (err) {
      logger.error('加载用户列表失败:', err)
    } finally {
      usersLoading.value = false
    }
  }

  async function toggleAuthEnabled(): Promise<void> {
    const nextEnabled = !authEnabled.value
    if (nextEnabled) {
      const confirmed = await confirmDialog.confirm({
        title: t('cloud_db.auth.confirm_enable_title'),
        message: t('cloud_db.auth.confirm_enable_msg'),
      })
      if (!confirmed) return
    }

    authToggling.value = true
    try {
      const res = await getBridge().toggle_auth_enabled(nextEnabled)
      if (res?.success) {
        if (authStatus.value) {
          authStatus.value = { ...authStatus.value, auth_enabled: res.auth_enabled }
        } else {
          authStatus.value = { success: true, auth_enabled: res.auth_enabled }
        }
        appStore.showNotification(
          res.auth_enabled
            ? t('cloud_db.auth.toggle_on_msg')
            : t('cloud_db.auth.toggle_off_msg'),
          'info'
        )
        await loadAuthStatus()
      } else {
        appStore.showNotification(
          t('cloud_db.auth.toggle_failed_msg', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('切换认证服务开关异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.toggle_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      authToggling.value = false
    }
  }

  async function submitBootstrapAdmin(): Promise<boolean> {
    const username = initAdminForm.username.trim()
    const password = initAdminForm.password
    if (!username || password.length < 8) return false

    bootstrapping.value = true
    try {
      const res = await getBridge().bootstrap_auth_admin({
        username,
        password,
        display_name: initAdminForm.display_name.trim() || undefined,
      })
      if (res?.success) {
        const token = res.token || res.access_token || ''
        if (token) {
          sessionToken.value = token
        }
        if (res.user) {
          currentUser.value = res.user
          if (token) {
            authStore.applySession(token, res.user)
          }
          if (!changePasswordForm.username) {
            changePasswordForm.username = res.user.username
          }
        }
        initAdminForm.password = ''
        appStore.showNotification(
          t('cloud_db.auth.bootstrap_success_msg', { username }),
          'success'
        )
        await Promise.all([loadAuthStatus(), loadAuthUsers()])
        return true
      }
      appStore.showNotification(
        t('cloud_db.auth.bootstrap_failed_msg', { reason: res?.error || 'unknown error' }),
        'error'
      )
      return false
    } catch (err) {
      logger.error('初始化管理员异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.bootstrap_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return false
    } finally {
      bootstrapping.value = false
    }
  }

  async function submitLogin(): Promise<boolean> {
    const username = loginForm.username.trim()
    const password = loginForm.password
    if (!username || !password) return false

    loggingIn.value = true
    try {
      const res = await getBridge().auth_login({ username, password })
      if (res?.success) {
        const token = res.token || res.access_token || ''
        sessionToken.value = token
        if (res.user) {
          currentUser.value = res.user
        } else if (token) {
          const meRes = await getBridge().get_auth_me(token)
          if (meRes?.success && meRes.user) {
            currentUser.value = meRes.user
          }
        }
        if (token && currentUser.value) {
          authStore.applySession(token, currentUser.value)
        }
        if (!changePasswordForm.username) {
          changePasswordForm.username = currentUser.value?.username || username
        }
        loginForm.password = ''
        appStore.showNotification(
          t('cloud_db.auth.login_success_msg', { username }),
          'success'
        )
        await loadAuthUsers()
        return true
      }
      appStore.showNotification(
        t('cloud_db.auth.login_failed_msg', { reason: res?.error || 'unknown error' }),
        'error'
      )
      return false
    } catch (err) {
      logger.error('账户试登录异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.login_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return false
    } finally {
      loggingIn.value = false
    }
  }

  async function logout(): Promise<void> {
    loggingOut.value = true
    try {
      await getBridge().auth_logout(sessionToken.value || undefined)
      sessionToken.value = ''
      currentUser.value = null
      authStore.clearSession()
      appStore.showNotification(t('cloud_db.auth.logout_success_msg'), 'info')
    } catch (err) {
      logger.error('退出登录异常:', err)
    } finally {
      loggingOut.value = false
    }
  }

  async function submitCreateUser(): Promise<boolean> {
    const username = createUserForm.username.trim()
    const password = createUserForm.password
    if (!username || password.length < 8) return false

    creatingUser.value = true
    try {
      const res = await getBridge().create_auth_user({
        username,
        password,
        display_name: createUserForm.display_name.trim() || undefined,
        role: createUserForm.role,
      })
      if (res?.success) {
        createUserForm.username = ''
        createUserForm.display_name = ''
        createUserForm.password = ''
        appStore.showNotification(
          t('cloud_db.auth.create_user_success_msg', { username }),
          'success'
        )
        await loadAuthUsers()
        return true
      }
      appStore.showNotification(
        t('cloud_db.auth.create_user_failed_msg', { reason: res?.error || 'unknown error' }),
        'error'
      )
      return false
    } catch (err) {
      logger.error('新增用户异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.create_user_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return false
    } finally {
      creatingUser.value = false
    }
  }

  async function toggleUserActive(user: CloudDbAuthUser): Promise<void> {
    const uid = user.id || user.user_id || ''
    if (!uid) return
    const nextActive = !user.is_active
    togglingUserIds[uid] = true
    try {
      const res = await getBridge().set_auth_user_active(uid, nextActive)
      if (res?.success) {
        appStore.showNotification(
          nextActive
            ? t('cloud_db.auth.user_enabled_msg', { username: user.username })
            : t('cloud_db.auth.user_disabled_msg', { username: user.username }),
          'info'
        )
        await loadAuthUsers()
      } else {
        appStore.showNotification(
          t('cloud_db.auth.user_toggle_failed_msg', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('启停用户异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.user_toggle_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      togglingUserIds[uid] = false
    }
  }

  async function submitChangePassword(): Promise<boolean> {
    const username = changePasswordForm.username.trim() || currentUser.value?.username || ''
    if (!username || !changePasswordForm.old_password || changePasswordForm.new_password.length < 8) {
      return false
    }
    changingPassword.value = true
    try {
      const res = await getBridge().change_auth_password({
        username,
        old_password: changePasswordForm.old_password,
        new_password: changePasswordForm.new_password,
        token: sessionToken.value || undefined,
      })
      if (res?.success) {
        changePasswordForm.old_password = ''
        changePasswordForm.new_password = ''
        appStore.showNotification(t('cloud_db.auth.change_pwd_success_msg'), 'success')
        return true
      }
      appStore.showNotification(
        t('cloud_db.auth.change_pwd_failed_msg', { reason: res?.error || 'unknown error' }),
        'error'
      )
      return false
    } catch (err) {
      logger.error('修改密码异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.change_pwd_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return false
    } finally {
      changingPassword.value = false
    }
  }

  async function loadAuthInvites(): Promise<void> {
    invitesLoading.value = true
    try {
      const res = await getBridge().list_auth_invites?.(sessionToken.value || undefined)
      if (res?.success && Array.isArray(res.invites)) {
        authInvites.value = res.invites
      }
    } catch (err) {
      logger.error('加载邀请码列表失败:', err)
    } finally {
      invitesLoading.value = false
    }
  }

  async function submitCreateInvite(): Promise<boolean> {
    creatingInvite.value = true
    try {
      const res = await getBridge().create_auth_invite?.(
        {
          role: inviteForm.role,
          max_uses: Number(inviteForm.max_uses) || 1,
          expires_days: Number(inviteForm.expires_days ?? 7),
          note: inviteForm.note.trim() || undefined,
          created_by: currentUser.value?.username || 'admin',
        },
        sessionToken.value || undefined
      )
      if (res?.success && res.invite_code) {
        latestPlainInvite.value = res.invite_code
        inviteForm.note = ''
        appStore.showNotification(t('cloud_db.auth.invite_create_success_msg'), 'success')
        await Promise.all([loadAuthInvites(), loadAuthAuditLogs()])
        return true
      }
      appStore.showNotification(
        t('cloud_db.auth.invite_create_failed_msg', { reason: res?.error || 'unknown error' }),
        'error'
      )
      return false
    } catch (err) {
      logger.error('签发邀请码异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.invite_create_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return false
    } finally {
      creatingInvite.value = false
    }
  }

  async function revokeInvite(inviteId: string): Promise<void> {
    if (!inviteId) return
    revokingInviteIds[inviteId] = true
    try {
      const res = await getBridge().revoke_auth_invite?.(inviteId, sessionToken.value || undefined)
      if (res?.success) {
        appStore.showNotification(t('cloud_db.auth.invite_revoke_success_msg'), 'info')
        await Promise.all([loadAuthInvites(), loadAuthAuditLogs()])
      } else {
        appStore.showNotification(
          t('cloud_db.auth.invite_revoke_failed_msg', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('吊销邀请码异常:', err)
      appStore.showNotification(
        t('cloud_db.auth.invite_revoke_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      revokingInviteIds[inviteId] = false
    }
  }

  async function copyLatestInvite(): Promise<void> {
    if (!latestPlainInvite.value || typeof navigator === 'undefined' || !navigator.clipboard) return
    try {
      await navigator.clipboard.writeText(latestPlainInvite.value)
      appStore.showNotification(t('cloud_db.auth.invite_copied_msg'), 'success')
    } catch (err) {
      logger.warn('复制邀请码失败:', err)
    }
  }

  async function loadAuthAuditLogs(limit = 30): Promise<void> {
    auditLogsLoading.value = true
    try {
      const res = await getBridge().list_auth_audit_logs?.(limit, sessionToken.value || undefined)
      if (res?.success && Array.isArray(res.logs)) {
        authAuditLogs.value = res.logs
      }
    } catch (err) {
      logger.error('加载认证审计日志失败:', err)
    } finally {
      auditLogsLoading.value = false
    }
  }

  return {
    authLoading,
    authToggling,
    authStatus,
    authUsers,
    usersLoading,
    authInvites,
    invitesLoading,
    creatingInvite,
    latestPlainInvite,
    revokingInviteIds,
    authAuditLogs,
    auditLogsLoading,
    sessionToken,
    currentUser,
    bootstrapping,
    loggingIn,
    loggingOut,
    creatingUser,
    changingPassword,
    togglingUserIds,
    initAdminForm,
    loginForm,
    createUserForm,
    changePasswordForm,
    inviteForm,
    authEnabled,
    adminExists,
    loadAuthStatus,
    loadAuthUsers,
    loadAuthInvites,
    submitCreateInvite,
    revokeInvite,
    copyLatestInvite,
    loadAuthAuditLogs,
    toggleAuthEnabled,
    submitBootstrapAdmin,
    submitLogin,
    logout,
    submitCreateUser,
    toggleUserActive,
    submitChangePassword,
  }
}
