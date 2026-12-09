<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from '../../../locales'
import CloudDbAuthInvitesSection from './CloudDbAuthInvitesSection.vue'
import type { useCloudDbAuth } from './useCloudDbAuth'

const props = defineProps<{
  ctx: ReturnType<typeof useCloudDbAuth>
  authProfileConfigured: boolean
  authSchemaReady: boolean
}>()

const { initAdminForm, loginForm, createUserForm, changePasswordForm } = props.ctx

const emit = defineEmits<{
  goToConnections: []
}>()

const { t } = useI18n()

const showInitPwd = ref(false)
const showLoginPwd = ref(false)
const showCreatePwd = ref(false)
const showOldPwd = ref(false)
const showNewPwd = ref(false)
</script>

<template>
  <div class="cloud-tab-body">
    <div
      v-if="!ctx.authEnabled.value"
      class="cloud-auth-standby-banner"
      data-testid="auth-standby-banner"
    >
      <div class="cloud-auth-standby-title">
        <span>{{ t('cloud_db.auth.standby_title') }}</span>
        <span class="cloud-pill cloud-pill-warn">{{ t('cloud_db.auth.standby_badge') }}</span>
      </div>
      <p class="cloud-auth-standby-desc">{{ t('cloud_db.auth.standby_banner') }}</p>
    </div>

    <section class="p-card cloud-sync-card" data-testid="auth-status-card">
      <div class="cloud-card-head">
        <div>
          <h3 class="cloud-card-title">{{ t('cloud_db.auth.section_title') }}</h3>
          <p class="cloud-sync-desc">{{ t('cloud_db.auth.section_desc') }}</p>
        </div>
        <div class="cloud-header-actions">
          <button
            type="button"
            class="p-btn p-btn-outline cloud-btn-sm"
            :disabled="ctx.authLoading.value"
            @click="ctx.loadAuthStatus()"
          >
            {{ t('cloud_db.refresh_btn') }}
          </button>
          <button
            type="button"
            class="p-btn cloud-btn-sm"
            :class="ctx.authEnabled.value ? 'p-btn-outline' : 'p-btn-primary'"
            data-testid="auth-toggle-btn"
            :disabled="ctx.authToggling.value || ctx.authLoading.value"
            @click="ctx.toggleAuthEnabled()"
          >
            {{
              ctx.authToggling.value
                ? t('cloud_db.sync_toggling_btn')
                : ctx.authEnabled.value
                  ? t('cloud_db.auth.disable_btn')
                  : t('cloud_db.auth.enable_btn')
            }}
          </button>
        </div>
      </div>

      <div class="cloud-scheduler-status-strip">
        <span
          class="cloud-pill"
          :class="ctx.authEnabled.value ? 'cloud-pill-ok' : 'cloud-pill-warn'"
        >
          {{
            ctx.authEnabled.value
              ? t('cloud_db.auth.enabled_badge')
              : t('cloud_db.auth.standby_badge')
          }}
        </span>
        <span
          class="cloud-pill"
          :class="
            authProfileConfigured ||
            ctx.authStatus.value?.profile_configured ||
            ctx.authStatus.value?.cluster_configured
              ? 'cloud-pill-ok'
              : 'cloud-pill-warn'
          "
        >
          {{
            authProfileConfigured ||
            ctx.authStatus.value?.profile_configured ||
            ctx.authStatus.value?.cluster_configured
              ? t('cloud_db.auth.cluster_configured')
              : t('cloud_db.auth.cluster_unconfigured')
          }}
        </span>
        <span
          class="cloud-pill"
          :class="authSchemaReady || ctx.authStatus.value?.schema_ready ? 'cloud-pill-ok' : 'cloud-pill-warn'"
        >
          {{
            authSchemaReady || ctx.authStatus.value?.schema_ready
              ? t('cloud_db.auth.schema_ready')
              : t('cloud_db.auth.schema_unready')
          }}
        </span>
        <span class="cloud-pill" :class="ctx.adminExists.value ? 'cloud-pill-ok' : ''">
          {{
            ctx.adminExists.value
              ? t('cloud_db.auth.admin_ready')
              : t('cloud_db.auth.admin_missing')
          }}
        </span>
      </div>

      <div
        v-if="
          !(
            authProfileConfigured ||
            ctx.authStatus.value?.profile_configured ||
            ctx.authStatus.value?.cluster_configured
          ) || !(authSchemaReady || ctx.authStatus.value?.schema_ready)
        "
        class="cloud-sys-warning"
      >
        <span>{{ t('cloud_db.auth.cluster_guide_hint') }}</span>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          data-testid="auth-goto-connections-btn"
          @click="emit('goToConnections')"
        >
          {{ t('cloud_db.auth.goto_connections_btn') }}
        </button>
      </div>
    </section>

    <div class="cloud-auth-grid">
      <section class="p-card cloud-auth-card">
        <div class="cloud-card-head">
          <div>
            <h3 class="cloud-card-title">{{ t('cloud_db.auth.bootstrap_title') }}</h3>
            <p class="cloud-sync-desc">{{ t('cloud_db.auth.bootstrap_desc') }}</p>
          </div>
        </div>

        <form
          class="cloud-auth-form"
          data-testid="auth-bootstrap-form"
          @submit.prevent="ctx.submitBootstrapAdmin()"
        >
          <div class="cloud-form-field">
            <label for="auth-init-username">{{ t('cloud_db.auth.field_username') }}</label>
            <input
              id="auth-init-username"
              v-model="initAdminForm.username"
              name="username"
              type="text"
              class="p-input"
              autocomplete="username"
              spellcheck="false"
              autocapitalize="off"
              autocorrect="off"
              required
              :placeholder="t('cloud_db.auth.placeholder_admin_username')"
            />
          </div>

          <div class="cloud-form-field">
            <label for="auth-init-display-name">{{ t('cloud_db.auth.field_display_name') }}</label>
            <input
              id="auth-init-display-name"
              v-model="initAdminForm.display_name"
              name="display_name"
              type="text"
              class="p-input"
              autocomplete="name"
              :placeholder="t('cloud_db.auth.placeholder_display_name')"
            />
          </div>

          <div class="cloud-form-field">
            <label for="auth-init-password">{{ t('cloud_db.auth.field_password') }}</label>
            <div class="cloud-password-row">
              <input
                id="auth-init-password"
                v-model="initAdminForm.password"
                name="password"
                :type="showInitPwd ? 'text' : 'password'"
                class="p-input"
                autocomplete="new-password"
                required
                minlength="8"
                :placeholder="t('cloud_db.auth.placeholder_new_password')"
              />
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                @click="showInitPwd = !showInitPwd"
              >
                {{ showInitPwd ? t('cloud_db.hide_password') : t('cloud_db.show_password') }}
              </button>
            </div>
          </div>

          <div class="cloud-card-actions">
            <button
              type="submit"
              class="p-btn p-btn-primary cloud-btn-sm"
              data-testid="auth-bootstrap-submit"
              :disabled="ctx.bootstrapping.value"
            >
              {{
                ctx.bootstrapping.value
                  ? t('cloud_db.auth.submitting_btn')
                  : t('cloud_db.auth.bootstrap_submit_btn')
              }}
            </button>
          </div>
        </form>
      </section>

      <section class="p-card cloud-auth-card">
        <div class="cloud-card-head">
          <div>
            <h3 class="cloud-card-title">{{ t('cloud_db.auth.login_title') }}</h3>
            <p class="cloud-sync-desc">{{ t('cloud_db.auth.login_desc') }}</p>
          </div>
        </div>

        <form
          class="cloud-auth-form"
          data-testid="auth-login-form"
          @submit.prevent="ctx.submitLogin()"
        >
          <div class="cloud-form-field">
            <label for="auth-login-username">{{ t('cloud_db.auth.field_username') }}</label>
            <input
              id="auth-login-username"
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

          <div class="cloud-form-field">
            <label for="auth-login-password">{{ t('cloud_db.auth.field_password') }}</label>
            <div class="cloud-password-row">
              <input
                id="auth-login-password"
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
                class="p-btn p-btn-outline cloud-btn-sm"
                @click="showLoginPwd = !showLoginPwd"
              >
                {{ showLoginPwd ? t('cloud_db.hide_password') : t('cloud_db.show_password') }}
              </button>
            </div>
          </div>

          <div class="cloud-card-actions">
            <button
              type="submit"
              class="p-btn p-btn-primary cloud-btn-sm"
              data-testid="auth-login-submit"
              :disabled="ctx.loggingIn.value"
            >
              {{
                ctx.loggingIn.value
                  ? t('cloud_db.auth.logging_in_btn')
                  : t('cloud_db.auth.login_submit_btn')
              }}
            </button>
          </div>
        </form>

        <div
          v-if="ctx.currentUser.value || ctx.sessionToken.value"
          class="cloud-diag-panel ok"
          data-testid="auth-current-session"
        >
          <div class="cloud-diag-header">
            <div class="cloud-diag-title">
              <span>{{ t('cloud_db.auth.session_title') }}</span>
              <span class="cloud-pill cloud-pill-ok">{{ ctx.currentUser.value?.role || 'user' }}</span>
            </div>
            <button
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              data-testid="auth-logout-btn"
              :disabled="ctx.loggingOut.value"
              @click="ctx.logout()"
            >
              {{ t('cloud_db.auth.logout_btn') }}
            </button>
          </div>
          <div class="cloud-audit-summary">
            <span>
              {{ t('cloud_db.auth.field_username') }}:
              <strong>{{ ctx.currentUser.value?.username || '-' }}</strong>
            </span>
            <span v-if="ctx.currentUser.value?.display_name">
              {{ t('cloud_db.auth.field_display_name') }}:
              <strong>{{ ctx.currentUser.value.display_name }}</strong>
            </span>
          </div>
        </div>
      </section>

      <section class="p-card cloud-auth-card">
        <div class="cloud-card-head">
          <div>
            <h3 class="cloud-card-title">{{ t('cloud_db.auth.create_user_title') }}</h3>
            <p class="cloud-sync-desc">{{ t('cloud_db.auth.create_user_desc') }}</p>
          </div>
        </div>

        <form
          class="cloud-auth-form"
          data-testid="auth-create-user-form"
          @submit.prevent="ctx.submitCreateUser()"
        >
          <div class="cloud-form-field">
            <label for="auth-create-username">{{ t('cloud_db.auth.field_username') }}</label>
            <input
              id="auth-create-username"
              v-model="createUserForm.username"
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

          <div class="cloud-form-field">
            <label for="auth-create-display-name">{{ t('cloud_db.auth.field_display_name') }}</label>
            <input
              id="auth-create-display-name"
              v-model="createUserForm.display_name"
              name="display_name"
              type="text"
              class="p-input"
              autocomplete="name"
              :placeholder="t('cloud_db.auth.placeholder_display_name')"
            />
          </div>

          <div class="cloud-form-field">
            <label for="auth-create-role">{{ t('cloud_db.auth.field_role') }}</label>
            <select
              id="auth-create-role"
              v-model="createUserForm.role"
              name="role"
              class="p-input"
            >
              <option value="member">{{ t('cloud_db.auth.role_operator') }}</option>
              <option value="viewer">{{ t('cloud_db.auth.role_viewer') }}</option>
              <option value="admin">{{ t('cloud_db.auth.role_admin') }}</option>
            </select>
          </div>

          <div class="cloud-form-field">
            <label for="auth-create-password">{{ t('cloud_db.auth.field_password') }}</label>
            <div class="cloud-password-row">
              <input
                id="auth-create-password"
                v-model="createUserForm.password"
                name="password"
                :type="showCreatePwd ? 'text' : 'password'"
                class="p-input"
                autocomplete="new-password"
                required
                minlength="8"
                :placeholder="t('cloud_db.auth.placeholder_new_password')"
              />
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                @click="showCreatePwd = !showCreatePwd"
              >
                {{ showCreatePwd ? t('cloud_db.hide_password') : t('cloud_db.show_password') }}
              </button>
            </div>
          </div>

          <div class="cloud-card-actions">
            <button
              type="submit"
              class="p-btn p-btn-primary cloud-btn-sm"
              data-testid="auth-create-user-submit"
              :disabled="ctx.creatingUser.value"
            >
              {{
                ctx.creatingUser.value
                  ? t('cloud_db.auth.submitting_btn')
                  : t('cloud_db.auth.create_user_submit_btn')
              }}
            </button>
          </div>
        </form>
      </section>

      <section class="p-card cloud-auth-card">
        <div class="cloud-card-head">
          <div>
            <h3 class="cloud-card-title">{{ t('cloud_db.auth.change_pwd_title') }}</h3>
            <p class="cloud-sync-desc">{{ t('cloud_db.auth.change_pwd_desc') }}</p>
          </div>
        </div>

        <form
          class="cloud-auth-form"
          data-testid="auth-change-pwd-form"
          @submit.prevent="ctx.submitChangePassword()"
        >
          <div class="cloud-form-field">
            <label for="auth-change-username">{{ t('cloud_db.auth.field_username') }}</label>
            <input
              id="auth-change-username"
              v-model="changePasswordForm.username"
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

          <div class="cloud-form-field">
            <label for="auth-old-password">{{ t('cloud_db.auth.field_old_password') }}</label>
            <div class="cloud-password-row">
              <input
                id="auth-old-password"
                v-model="changePasswordForm.old_password"
                name="old_password"
                :type="showOldPwd ? 'text' : 'password'"
                class="p-input"
                autocomplete="current-password"
                required
                :placeholder="t('cloud_db.auth.placeholder_current_password')"
              />
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                @click="showOldPwd = !showOldPwd"
              >
                {{ showOldPwd ? t('cloud_db.hide_password') : t('cloud_db.show_password') }}
              </button>
            </div>
          </div>

          <div class="cloud-form-field">
            <label for="auth-new-password">{{ t('cloud_db.auth.field_new_password') }}</label>
            <div class="cloud-password-row">
              <input
                id="auth-new-password"
                v-model="changePasswordForm.new_password"
                name="new_password"
                :type="showNewPwd ? 'text' : 'password'"
                class="p-input"
                autocomplete="new-password"
                required
                minlength="8"
                :placeholder="t('cloud_db.auth.placeholder_new_password')"
              />
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                @click="showNewPwd = !showNewPwd"
              >
                {{ showNewPwd ? t('cloud_db.hide_password') : t('cloud_db.show_password') }}
              </button>
            </div>
          </div>

          <div class="cloud-card-actions">
            <button
              type="submit"
              class="p-btn p-btn-primary cloud-btn-sm"
              data-testid="auth-change-pwd-submit"
              :disabled="ctx.changingPassword.value"
            >
              {{
                ctx.changingPassword.value
                  ? t('cloud_db.auth.submitting_btn')
                  : t('cloud_db.auth.change_pwd_submit_btn')
              }}
            </button>
          </div>
        </form>
      </section>
    </div>

    <section class="p-card cloud-sync-card">
      <div class="cloud-card-head">
        <div>
          <h3 class="cloud-card-title">{{ t('cloud_db.auth.users_table_title') }}</h3>
          <p class="cloud-sync-desc">{{ t('cloud_db.auth.users_table_desc') }}</p>
        </div>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          :disabled="ctx.usersLoading.value"
          @click="ctx.loadAuthUsers()"
        >
          {{ t('cloud_db.refresh_btn') }}
        </button>
      </div>

      <div v-if="ctx.authUsers.value.length === 0" class="cloud-empty-watermark">
        {{ t('cloud_db.auth.users_empty') }}
      </div>

      <div v-else class="cloud-sync-table-wrap">
        <table class="cloud-sync-table" data-testid="auth-users-table">
          <thead>
            <tr>
              <th>{{ t('cloud_db.auth.field_username') }}</th>
              <th>{{ t('cloud_db.auth.field_display_name') }}</th>
              <th>{{ t('cloud_db.auth.field_role') }}</th>
              <th>{{ t('cloud_db.auth.col_status') }}</th>
              <th>{{ t('cloud_db.auth.col_last_login') }}</th>
              <th>{{ t('cloud_db.auth.col_actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="user in ctx.authUsers.value" :key="user.id || user.user_id || user.username">
              <td><span class="cloud-pill cloud-pill-code">{{ user.username }}</span></td>
              <td>{{ user.display_name || '-' }}</td>
              <td><span class="cloud-pill cloud-pill-info">{{ user.role }}</span></td>
              <td>
                <span class="cloud-pill" :class="user.is_active ? 'cloud-pill-ok' : 'cloud-pill-fail'">
                  {{ user.is_active ? t('cloud_db.status_enabled') : t('cloud_db.status_disabled') }}
                </span>
              </td>
              <td>{{ user.last_login_at || '-' }}</td>
              <td>
                <button
                  type="button"
                  class="p-btn p-btn-outline cloud-btn-sm"
                  :data-testid="`auth-user-toggle-${user.id || user.user_id || user.username}`"
                  :disabled="Boolean(ctx.togglingUserIds[user.id || user.user_id || ''])"
                  @click="ctx.toggleUserActive(user)"
                >
                  {{ user.is_active ? t('cloud_db.auth.user_disable_btn') : t('cloud_db.auth.user_enable_btn') }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <CloudDbAuthInvitesSection :ctx="ctx" />
  </div>
</template>

<style scoped src="../cloudDbPanel.css"></style>
