<script setup lang="ts">
import { useI18n } from '../../../locales'
import type { useCloudDbAuth } from './useCloudDbAuth'

const props = defineProps<{
  ctx: ReturnType<typeof useCloudDbAuth>
}>()

const { inviteForm } = props.ctx
const { t } = useI18n()

function inviteStatusClass(status: string): string {
  if (status === 'active') return 'cloud-pill-ok'
  if (status === 'revoked') return 'cloud-pill-fail'
  return 'cloud-pill-warn'
}

function inviteStatusLabel(status: string): string {
  if (status === 'active') return t('cloud_db.auth.invite_status_active')
  if (status === 'revoked') return t('cloud_db.auth.invite_status_revoked')
  if (status === 'expired') return t('cloud_db.auth.invite_status_expired')
  if (status === 'exhausted') return t('cloud_db.auth.invite_status_exhausted')
  return status
}
</script>

<template>
  <section class="p-card cloud-sync-card" data-testid="auth-invites-card">
    <div class="cloud-card-head">
      <div>
        <h3 class="cloud-card-title">{{ t('cloud_db.auth.invites_title') }}</h3>
        <p class="cloud-sync-desc">{{ t('cloud_db.auth.invites_desc') }}</p>
      </div>
      <button
        type="button"
        class="p-btn p-btn-outline cloud-btn-sm"
        :disabled="ctx.invitesLoading.value"
        @click="ctx.loadAuthInvites()"
      >
        {{ t('cloud_db.refresh_btn') }}
      </button>
    </div>

    <form
      class="cloud-invite-create-row"
      data-testid="auth-create-invite-form"
      @submit.prevent="ctx.submitCreateInvite()"
    >
      <div class="cloud-form-field">
        <label for="auth-invite-role">{{ t('cloud_db.auth.field_role') }}</label>
        <select
          id="auth-invite-role"
          v-model="inviteForm.role"
          name="invite_role"
          class="p-input"
        >
          <option value="member">{{ t('cloud_db.auth.role_operator') }}</option>
          <option value="viewer">{{ t('cloud_db.auth.role_viewer') }}</option>
          <option value="admin">{{ t('cloud_db.auth.role_admin') }}</option>
        </select>
      </div>

      <div class="cloud-form-field">
        <label for="auth-invite-max-uses">{{ t('cloud_db.auth.invite_max_uses') }}</label>
        <input
          id="auth-invite-max-uses"
          v-model.number="inviteForm.max_uses"
          name="max_uses"
          type="number"
          min="1"
          max="500"
          class="p-input"
        />
      </div>

      <div class="cloud-form-field">
        <label for="auth-invite-expires-days">{{ t('cloud_db.auth.invite_expires_days') }}</label>
        <input
          id="auth-invite-expires-days"
          v-model.number="inviteForm.expires_days"
          name="expires_days"
          type="number"
          min="0"
          max="365"
          class="p-input"
        />
      </div>

      <div class="cloud-form-field cloud-invite-note-field">
        <label for="auth-invite-note">{{ t('cloud_db.auth.invite_note') }}</label>
        <input
          id="auth-invite-note"
          v-model="inviteForm.note"
          name="invite_note"
          type="text"
          class="p-input"
          :placeholder="t('cloud_db.auth.invite_note_placeholder')"
        />
      </div>

      <div class="cloud-invite-submit-wrap">
        <button
          type="submit"
          class="p-btn p-btn-primary cloud-btn-sm"
          data-testid="auth-create-invite-submit"
          :disabled="ctx.creatingInvite.value"
        >
          {{
            ctx.creatingInvite.value
              ? t('cloud_db.auth.submitting_btn')
              : t('cloud_db.auth.invite_create_btn')
          }}
        </button>
      </div>
    </form>

    <div
      v-if="ctx.latestPlainInvite.value"
      class="cloud-invite-plain-banner"
      data-testid="auth-latest-invite-banner"
    >
      <div>
        <strong>{{ t('cloud_db.auth.invite_plain_title') }}</strong>
        <code class="cloud-invite-code-box">{{ ctx.latestPlainInvite.value }}</code>
      </div>
      <button
        type="button"
        class="p-btn p-btn-outline cloud-btn-sm"
        @click="ctx.copyLatestInvite()"
      >
        {{ t('cloud_db.auth.invite_copy_btn') }}
      </button>
    </div>

    <div v-if="ctx.authInvites.value.length === 0" class="cloud-empty-watermark">
      {{ t('cloud_db.auth.invites_empty') }}
    </div>

    <div v-else class="cloud-sync-table-wrap">
      <table class="cloud-sync-table" data-testid="auth-invites-table">
        <thead>
          <tr>
            <th>{{ t('cloud_db.auth.invite_col_prefix') }}</th>
            <th>{{ t('cloud_db.auth.field_role') }}</th>
            <th>{{ t('cloud_db.auth.invite_col_usage') }}</th>
            <th>{{ t('cloud_db.auth.invite_note') }}</th>
            <th>{{ t('cloud_db.auth.invite_col_expires') }}</th>
            <th>{{ t('cloud_db.auth.col_status') }}</th>
            <th>{{ t('cloud_db.auth.col_actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="inv in ctx.authInvites.value" :key="inv.id">
            <td><span class="cloud-pill cloud-pill-code">{{ inv.code_prefix }}</span></td>
            <td><span class="cloud-pill cloud-pill-info">{{ inv.role }}</span></td>
            <td>{{ inv.used_count }} / {{ inv.max_uses }}</td>
            <td>{{ inv.note || '-' }}</td>
            <td>{{ inv.expires_at || t('cloud_db.auth.invite_never_expires') }}</td>
            <td>
              <span class="cloud-pill" :class="inviteStatusClass(inv.status)">
                {{ inviteStatusLabel(inv.status) }}
              </span>
            </td>
            <td>
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                :data-testid="`auth-invite-revoke-${inv.id}`"
                :disabled="inv.status !== 'active' || Boolean(ctx.revokingInviteIds[inv.id])"
                @click="ctx.revokeInvite(inv.id)"
              >
                {{ t('cloud_db.auth.invite_revoke_btn') }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>

  <section class="p-card cloud-sync-card" data-testid="auth-audit-logs-card">
    <div class="cloud-card-head">
      <div>
        <h3 class="cloud-card-title">{{ t('cloud_db.auth.audit_title') }}</h3>
        <p class="cloud-sync-desc">{{ t('cloud_db.auth.audit_desc') }}</p>
      </div>
      <button
        type="button"
        class="p-btn p-btn-outline cloud-btn-sm"
        :disabled="ctx.auditLogsLoading.value"
        @click="ctx.loadAuthAuditLogs()"
      >
        {{ t('cloud_db.refresh_btn') }}
      </button>
    </div>

    <div v-if="ctx.authAuditLogs.value.length === 0" class="cloud-empty-watermark">
      {{ t('cloud_db.auth.audit_empty') }}
    </div>

    <div v-else class="cloud-sync-table-wrap">
      <table class="cloud-sync-table" data-testid="auth-audit-logs-table">
        <thead>
          <tr>
            <th>{{ t('cloud_db.auth.audit_col_time') }}</th>
            <th>{{ t('cloud_db.auth.field_username') }}</th>
            <th>{{ t('cloud_db.auth.audit_col_action') }}</th>
            <th>{{ t('cloud_db.auth.audit_col_detail') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in ctx.authAuditLogs.value" :key="item.id">
            <td>{{ item.created_at }}</td>
            <td><span class="cloud-pill cloud-pill-code">{{ item.username || '-' }}</span></td>
            <td><span class="cloud-pill cloud-pill-info">{{ item.action }}</span></td>
            <td>{{ item.detail || '-' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped src="../cloudDbPanel.css"></style>
<style scoped>
.cloud-invite-create-row {
  display: grid;
  grid-template-columns: 120px 96px 96px 1fr auto;
  gap: 10px;
  align-items: end;
  margin-bottom: 12px;
}

.cloud-invite-submit-wrap {
  display: flex;
  align-items: flex-end;
}

.cloud-invite-plain-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  margin-bottom: 12px;
  border-radius: 10px;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
  font-size: 13px;
}

.cloud-invite-code-box {
  margin-left: 8px;
  padding: 2px 8px;
  border-radius: 6px;
  background: #ffffff;
  border: 1px solid #6ee7b7;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 14px;
  font-weight: 700;
  letter-spacing: 0.04em;
}

@media (max-width: 960px) {
  .cloud-invite-create-row {
    grid-template-columns: 1fr 1fr;
  }

  .cloud-invite-note-field,
  .cloud-invite-submit-wrap {
    grid-column: span 2;
  }
}
</style>
