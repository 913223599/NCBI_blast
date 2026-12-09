<script setup lang="ts">
/**
 * 应用级使用验证门禁（登录验证 + 自助注册/邀请码激活）
 * 仅在 authStore.shouldBlockApp 为 true 时挂载覆盖工作台。
 */
import { reactive, ref } from 'vue'
import { useAuthStore } from '../../stores/auth'
import { useI18n } from '../../locales'

const authStore = useAuthStore()
const { t } = useI18n()

type GateTab = 'login' | 'register'
const activeTab = ref<GateTab>('login')
const submitting = ref(false)
const showLoginPwd = ref(false)
const showRegPwd = ref(false)
const errorMessage = ref('')
const pendingNotice = ref('')

const loginForm = reactive({
  username: '',
  password: '',
})

const registerForm = reactive({
  username: '',
  display_name: '',
  password: '',
  invite_code: '',
})

function switchTab(tab: GateTab): void {
  activeTab.value = tab
  errorMessage.value = ''
  if (tab === 'login') {
    pendingNotice.value = ''
  }
}

async function handleLogin(): Promise<void> {
  const username = loginForm.username.trim()
  const password = loginForm.password
  if (!username || !password) return

  errorMessage.value = ''
  pendingNotice.value = ''
  submitting.value = true
  try {
    const res = await authStore.login(username, password)
    if (res?.success) {
      loginForm.password = ''
      return
    }
    if (res?.error_code === 'account_disabled') {
      errorMessage.value = t('auth_gate.error_account_disabled')
    } else {
      errorMessage.value = res?.error || t('auth_gate.error_login_failed')
    }
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : t('auth_gate.error_login_failed')
  } finally {
    submitting.value = false
  }
}

async function handleRegister(): Promise<void> {
  const username = registerForm.username.trim()
  const password = registerForm.password
  if (!username || password.length < 8) {
    errorMessage.value = t('auth_gate.error_password_length')
    return
  }

  errorMessage.value = ''
  pendingNotice.value = ''
  submitting.value = true
  try {
    const res = await authStore.register({
      username,
      password,
      display_name: registerForm.display_name.trim() || undefined,
      invite_code: registerForm.invite_code.trim() || undefined,
    })
    if (res?.success) {
      registerForm.password = ''
      if (res.verified) {
        registerForm.invite_code = ''
        return
      }
      pendingNotice.value = res.message || t('auth_gate.register_pending_notice')
      loginForm.username = username
      return
    }
    errorMessage.value = res?.error || t('auth_gate.error_register_failed')
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : t('auth_gate.error_register_failed')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div
    v-if="authStore.shouldBlockApp"
    class="auth-gate-backdrop"
    data-testid="auth-gate-overlay"
    aria-labelledby="auth-gate-title"
  >
    <section class="auth-gate-card">
      <header class="auth-gate-header">
        <span class="auth-gate-badge">{{ t('auth_gate.badge') }}</span>
        <h2 id="auth-gate-title" class="auth-gate-title">{{ t('auth_gate.title') }}</h2>
        <p class="auth-gate-subtitle">{{ t('auth_gate.subtitle') }}</p>
      </header>

      <div class="auth-gate-tabs" role="tablist">
        <button
          type="button"
          role="tab"
          class="auth-gate-tab"
          :class="{ active: activeTab === 'login' }"
          :aria-selected="activeTab === 'login'"
          data-testid="auth-gate-tab-login"
          @click="switchTab('login')"
        >
          {{ t('auth_gate.tab_login') }}
        </button>
        <button
          type="button"
          role="tab"
          class="auth-gate-tab"
          :class="{ active: activeTab === 'register' }"
          :aria-selected="activeTab === 'register'"
          data-testid="auth-gate-tab-register"
          @click="switchTab('register')"
        >
          {{ t('auth_gate.tab_register') }}
        </button>
      </div>

      <div
        v-if="errorMessage"
        class="auth-gate-alert auth-gate-alert-error"
        role="alert"
        data-testid="auth-gate-error"
      >
        {{ errorMessage }}
      </div>

      <div
        v-if="pendingNotice"
        class="auth-gate-alert auth-gate-alert-info"
        aria-live="polite"
        data-testid="auth-gate-pending-notice"
      >
        <span>{{ pendingNotice }}</span>
        <button
          type="button"
          class="auth-gate-link-btn"
          @click="switchTab('login')"
        >
          {{ t('auth_gate.back_to_login') }}
        </button>
      </div>

      <form
        v-if="activeTab === 'login'"
        class="auth-gate-form"
        data-testid="auth-gate-login-form"
        @submit.prevent="handleLogin"
      >
        <div class="auth-gate-field">
          <label for="gate-login-username">{{ t('cloud_db.auth.field_username') }}</label>
          <input
            id="gate-login-username"
            v-model="loginForm.username"
            name="username"
            type="text"
            class="p-input"
            autocomplete="username"
            spellcheck="false"
            autocapitalize="off"
            autocorrect="off"
            required
            :placeholder="t('cloud_db.auth.placeholder_username')"
          />
        </div>

        <div class="auth-gate-field">
          <label for="gate-login-password">{{ t('cloud_db.auth.field_password') }}</label>
          <div class="auth-gate-pwd-row">
            <input
              id="gate-login-password"
              v-model="loginForm.password"
              name="password"
              :type="showLoginPwd ? 'text' : 'password'"
              class="p-input"
              autocomplete="current-password"
              required
              :placeholder="t('cloud_db.auth.placeholder_current_password')"
            />
            <button
              type="button"
              class="p-btn p-btn-outline auth-gate-pwd-toggle"
              @click="showLoginPwd = !showLoginPwd"
            >
              {{ showLoginPwd ? t('cloud_db.hide_password') : t('cloud_db.show_password') }}
            </button>
          </div>
        </div>

        <button
          type="submit"
          class="p-btn p-btn-primary auth-gate-submit"
          data-testid="auth-gate-login-submit"
          :disabled="submitting"
        >
          {{ submitting ? t('cloud_db.auth.submitting_btn') : t('auth_gate.login_submit_btn') }}
        </button>
      </form>

      <form
        v-else
        class="auth-gate-form"
        data-testid="auth-gate-register-form"
        @submit.prevent="handleRegister"
      >
        <div class="auth-gate-field">
          <label for="gate-reg-username">{{ t('cloud_db.auth.field_username') }}</label>
          <input
            id="gate-reg-username"
            v-model="registerForm.username"
            name="username"
            type="text"
            class="p-input"
            autocomplete="username"
            spellcheck="false"
            autocapitalize="off"
            autocorrect="off"
            required
            :placeholder="t('cloud_db.auth.placeholder_username')"
          />
        </div>

        <div class="auth-gate-field">
          <label for="gate-reg-display-name">{{ t('cloud_db.auth.field_display_name') }}</label>
          <input
            id="gate-reg-display-name"
            v-model="registerForm.display_name"
            name="display_name"
            type="text"
            class="p-input"
            autocomplete="name"
            :placeholder="t('cloud_db.auth.placeholder_display_name')"
          />
        </div>

        <div class="auth-gate-field">
          <label for="gate-reg-password">{{ t('cloud_db.auth.field_password') }}</label>
          <div class="auth-gate-pwd-row">
            <input
              id="gate-reg-password"
              v-model="registerForm.password"
              name="password"
              :type="showRegPwd ? 'text' : 'password'"
              class="p-input"
              autocomplete="new-password"
              required
              minlength="8"
              :placeholder="t('cloud_db.auth.placeholder_new_password')"
            />
            <button
              type="button"
              class="p-btn p-btn-outline auth-gate-pwd-toggle"
              @click="showRegPwd = !showRegPwd"
            >
              {{ showRegPwd ? t('cloud_db.hide_password') : t('cloud_db.show_password') }}
            </button>
          </div>
        </div>

        <div class="auth-gate-field">
          <label for="gate-reg-invite">{{ t('auth_gate.field_invite_code') }}</label>
          <input
            id="gate-reg-invite"
            v-model="registerForm.invite_code"
            name="invite_code"
            type="text"
            class="p-input"
            autocomplete="one-time-code"
            spellcheck="false"
            autocapitalize="characters"
            autocorrect="off"
            :placeholder="t('auth_gate.placeholder_invite_code')"
          />
          <span class="auth-gate-hint">{{ t('auth_gate.invite_hint') }}</span>
        </div>

        <button
          type="submit"
          class="p-btn p-btn-primary auth-gate-submit"
          data-testid="auth-gate-register-submit"
          :disabled="submitting"
        >
          {{ submitting ? t('cloud_db.auth.submitting_btn') : t('auth_gate.register_submit_btn') }}
        </button>
      </form>
    </section>
  </div>
</template>

<style scoped>
.auth-gate-backdrop {
  position: fixed;
  inset: 0;
  z-index: 9500;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.72);
  backdrop-filter: blur(6px);
}

.auth-gate-card {
  width: 100%;
  max-width: 440px;
  padding: 28px;
  border-radius: 16px;
  background: var(--bg-card, #ffffff);
  border: 1px solid var(--border-color, #e2e8f0);
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.28);
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.auth-gate-header {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.auth-gate-badge {
  align-self: flex-start;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  color: #1d4ed8;
  background: #dbeafe;
}

.auth-gate-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--text-primary, #0f172a);
}

.auth-gate-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--text-secondary, #475569);
  line-height: 1.5;
}

.auth-gate-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  padding: 4px;
  border-radius: 10px;
  background: var(--bg-subtle, #f1f5f9);
}

.auth-gate-tab {
  border: none;
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  color: var(--text-secondary, #475569);
  background: transparent;
  transition: background 0.15s ease, color 0.15s ease;
}

.auth-gate-tab.active {
  background: var(--bg-card, #ffffff);
  color: var(--text-primary, #0f172a);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.1);
}

.auth-gate-alert {
  padding: 10px 12px;
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.5;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.auth-gate-alert-error {
  background: #fef2f2;
  color: #b91c1c;
  border: 1px solid #fecaca;
}

.auth-gate-alert-info {
  background: #eff6ff;
  color: #1e40af;
  border: 1px solid #bfdbfe;
}

.auth-gate-link-btn {
  align-self: flex-start;
  padding: 0;
  border: none;
  background: transparent;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 600;
  text-decoration: underline;
  cursor: pointer;
}

.auth-gate-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.auth-gate-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.auth-gate-field label {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary, #0f172a);
}

.auth-gate-pwd-row {
  display: flex;
  gap: 8px;
}

.auth-gate-pwd-row .p-input {
  flex: 1;
}

.auth-gate-pwd-toggle {
  white-space: nowrap;
}

.auth-gate-hint {
  font-size: 12px;
  color: var(--text-secondary, #64748b);
  line-height: 1.4;
}

.auth-gate-submit {
  width: 100%;
  justify-content: center;
  padding: 10px 14px;
  margin-top: 4px;
}
</style>
