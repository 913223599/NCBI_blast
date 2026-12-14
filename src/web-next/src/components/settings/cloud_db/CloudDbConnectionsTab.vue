<script setup lang="ts">
import { reactive } from 'vue'
import type { CloudDbProvider } from '../../../bridge/domains/cloudDb'
import { useI18n } from '../../../locales'
import {
  countSchemaIssues,
  formatExplainCheck,
  getSchemaTableCounts,
  isSchemaHealthy,
  normalizeAuditChecks,
  type useCloudDbConnections,
} from './useCloudDbConnections'

const props = defineProps<{
  ctx: ReturnType<typeof useCloudDbConnections>
}>()

const { drafts, passwordInputs } = props.ctx
const { t } = useI18n()

const collapsedCards = reactive<Record<string, boolean>>({})

function toggleCardCollapse(profileId: string): void {
  collapsedCards[profileId] = !collapsedCards[profileId]
}
</script>

<template>
  <div class="cloud-tab-body">
    <div class="cloud-tab-toolbar">
      <div class="cloud-tab-toolbar-hint">
        <span>{{ t('cloud_db.connections_tab_hint') }}</span>
      </div>
      <div class="cloud-header-actions">
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          :disabled="ctx.loading.value || ctx.testingAll.value || ctx.auditing.value"
          @click="ctx.loadConfigs()"
        >
          {{ t('cloud_db.refresh_btn') }}
        </button>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          data-testid="run-audit-btn"
          :disabled="ctx.loading.value || ctx.testingAll.value || ctx.auditing.value"
          @click="ctx.runConsistencyAudit()"
        >
          {{ ctx.auditing.value ? t('cloud_db.auditing_btn') : t('cloud_db.run_audit_btn') }}
        </button>
        <button
          type="button"
          class="p-btn p-btn-primary cloud-btn-sm"
          :disabled="ctx.loading.value || ctx.testingAll.value || ctx.auditing.value"
          @click="ctx.testAllEnabled()"
        >
          {{ ctx.testingAll.value ? t('cloud_db.testing_enabled_btn') : t('cloud_db.test_enabled_btn') }}
        </button>
      </div>
    </div>

    <section
      v-if="ctx.auditResult.value"
      class="p-card cloud-audit-card"
      :class="
        ctx.auditResult.value.error_code === 'schema_not_initialized'
          ? 'warn'
          : ctx.auditResult.value.passed
            ? 'ok'
            : 'fail'
      "
      data-testid="cloud-audit-panel"
    >
      <div class="cloud-diag-header">
        <div class="cloud-diag-title">
          <span>{{ t('cloud_db.audit_result_title') }}</span>
          <span
            class="cloud-pill"
            :class="
              ctx.auditResult.value.error_code === 'schema_not_initialized'
                ? 'cloud-pill-warn'
                : ctx.auditResult.value.passed
                  ? 'cloud-pill-ok'
                  : 'cloud-pill-fail'
            "
          >
            {{
              ctx.auditResult.value.error_code === 'schema_not_initialized'
                ? t('cloud_db.audit_not_initialized')
                : ctx.auditResult.value.passed
                  ? t('cloud_db.audit_passed')
                  : ctx.auditResult.value.success
                    ? t('cloud_db.audit_has_issues')
                    : t('cloud_db.audit_failed')
            }}
          </span>
        </div>
        <span v-if="ctx.auditResult.value.checked_at" class="cloud-diag-time">
          {{ ctx.auditResult.value.checked_at }}
        </span>
      </div>

      <div
        v-if="ctx.auditResult.value.error_code === 'schema_not_initialized'"
        class="cloud-audit-guide-banner"
        data-testid="audit-not-initialized-banner"
      >
        <div class="cloud-audit-guide-title">
          {{ t('cloud_db.audit_not_initialized_title') }}
        </div>
        <p class="cloud-audit-guide-desc">
          {{ t('cloud_db.audit_not_initialized_desc') }}
        </p>
        <div
          v-if="(ctx.auditResult.value.missing_tables || []).length > 0"
          class="cloud-table-chips"
        >
          <span class="cloud-diag-label">{{ t('cloud_db.audit_missing_tables_label') }}:</span>
          <span
            v-for="tbl in ctx.auditResult.value.missing_tables"
            :key="`audit-missing-${tbl}`"
            class="cloud-pill cloud-pill-code"
          >
            {{ tbl }}
          </span>
        </div>
      </div>

      <div class="cloud-audit-summary">
        <span>
          {{ t('cloud_db.audit_dbs_label') }}:
          <strong>{{ ctx.auditResult.value.bacterial_db || 'biobank_bacterial' }}</strong>
          /
          <strong>{{ ctx.auditResult.value.viral_db || 'biobank_viral' }}</strong>
        </span>
        <span>
          {{ t('cloud_db.audit_total_issues') }}:
          <strong>{{ ctx.auditResult.value.total_issues ?? 0 }}</strong>
        </span>
      </div>

      <div
        v-if="ctx.auditResult.value.error && ctx.auditResult.value.error_code !== 'schema_not_initialized'"
        class="cloud-diag-error"
      >
        {{ ctx.auditResult.value.error }}
      </div>

      <ul v-if="normalizeAuditChecks(ctx.auditResult.value.checks).length > 0" class="cloud-audit-list">
        <li
          v-for="chk in normalizeAuditChecks(ctx.auditResult.value.checks)"
          :key="chk.id"
          class="cloud-audit-item"
          :class="chk.passed ? 'ok' : 'fail'"
        >
          <span class="cloud-audit-label">{{ chk.label }}</span>
          <span class="cloud-audit-meta">
            <span class="cloud-pill cloud-pill-code">{{
              t('cloud_db.audit_issue_count', { count: chk.issue_count })
            }}</span>
            <span class="cloud-pill" :class="chk.passed ? 'cloud-pill-ok' : 'cloud-pill-fail'">
              {{ chk.passed ? t('cloud_db.audit_item_ok') : t('cloud_db.audit_item_fail') }}
            </span>
          </span>
        </li>
      </ul>
    </section>

    <section
      v-for="profile in ctx.profiles.value"
      :key="profile.profile_id"
      class="p-card cloud-profile-card"
      :class="{ 'is-collapsed': Boolean(collapsedCards[profile.profile_id]) }"
      :data-testid="`cloud-db-card-${profile.profile_id}`"
    >
      <div class="cloud-card-head">
        <div class="cloud-card-title-group">
          <h3 class="cloud-card-title">{{ profile.display_name }}</h3>
          <span class="cloud-pill cloud-pill-code">{{ profile.profile_id }}</span>
          <span class="cloud-pill cloud-pill-code">{{ ctx.drafts[profile.profile_id]?.database || profile.suggested_database }}</span>
          <span v-if="profile.profile_id === 'auth'" class="cloud-pill cloud-pill-info">
            {{ t('cloud_db.auth_slot_badge') }}
          </span>
          <span
            class="cloud-pill"
            :class="ctx.drafts[profile.profile_id]?.enabled ? 'cloud-pill-ok' : ''"
          >
            {{
              ctx.drafts[profile.profile_id]?.enabled
                ? t('cloud_db.status_enabled')
                : t('cloud_db.status_disabled')
            }}
          </span>
          <span v-if="ctx.isDirty(profile.profile_id)" class="cloud-pill cloud-pill-warn">
            {{ t('cloud_db.status_dirty') }}
          </span>
        </div>

        <div class="cloud-card-head-right">
          <label v-if="ctx.drafts[profile.profile_id]" class="cloud-enable-toggle">
            <input
              v-model="drafts[profile.profile_id]!.enabled"
              type="checkbox"
              data-field="enabled"
            />
            <span>{{ t('cloud_db.enabled_label') }}</span>
          </label>
          <button
            type="button"
            class="p-btn p-btn-outline cloud-btn-xs"
            :data-testid="`toggle-card-${profile.profile_id}`"
            @click="toggleCardCollapse(profile.profile_id)"
          >
            {{ collapsedCards[profile.profile_id] ? t('cloud_db.expand_card') : t('cloud_db.collapse_card') }}
          </button>
        </div>
      </div>

      <div v-show="!collapsedCards[profile.profile_id]" class="cloud-card-body">
        <div v-if="ctx.isUnconfiguredProfile(profile)" class="cloud-empty-watermark">
          {{ t('cloud_db.empty_notice') }}
        </div>

        <div v-if="ctx.drafts[profile.profile_id]" class="cloud-form-grid cloud-form-grid-dense">
          <div class="cloud-form-field cloud-span-4">
            <label :for="`cloud-${profile.profile_id}-provider`">{{ t('cloud_db.field.provider') }}</label>
            <select
              :id="`cloud-${profile.profile_id}-provider`"
              :value="ctx.drafts[profile.profile_id]!.provider"
              class="p-input"
              data-field="provider"
              @change="
                ctx.handleProviderChange(
                  profile.profile_id,
                  ($event.target as HTMLSelectElement).value as CloudDbProvider
                )
              "
            >
              <option value="tidb_cloud">{{ t('cloud_db.provider.tidb_cloud') }}</option>
              <option value="mysql">{{ t('cloud_db.provider.mysql') }}</option>
            </select>
          </div>

          <div class="cloud-form-field cloud-span-4">
            <label :for="`cloud-${profile.profile_id}-ssl-mode`">{{ t('cloud_db.field.ssl_mode') }}</label>
            <select
              :id="`cloud-${profile.profile_id}-ssl-mode`"
              v-model="drafts[profile.profile_id]!.ssl_mode"
              class="p-input"
              data-field="ssl_mode"
            >
              <option value="verify_identity">{{ t('cloud_db.ssl.verify_identity') }}</option>
              <option value="verify_ca">{{ t('cloud_db.ssl.verify_ca') }}</option>
              <option value="tls_no_verify">{{ t('cloud_db.ssl.tls_no_verify') }}</option>
              <option value="disabled">{{ t('cloud_db.ssl.disabled') }}</option>
            </select>
          </div>

          <div class="cloud-form-field cloud-span-4">
            <label :for="`cloud-${profile.profile_id}-database`">{{ t('cloud_db.field.database') }}</label>
            <input
              :id="`cloud-${profile.profile_id}-database`"
              v-model="drafts[profile.profile_id]!.database"
              type="text"
              class="p-input"
              data-field="database"
              spellcheck="false"
              autocapitalize="off"
              :placeholder="t('cloud_db.placeholder.database', { suggested: profile.suggested_database })"
            />
          </div>

          <div class="cloud-form-field cloud-span-5">
            <label :for="`cloud-${profile.profile_id}-host`">{{ t('cloud_db.field.host') }}</label>
            <input
              :id="`cloud-${profile.profile_id}-host`"
              v-model="drafts[profile.profile_id]!.host"
              type="text"
              class="p-input"
              data-field="host"
              spellcheck="false"
              autocapitalize="off"
              :placeholder="t('cloud_db.placeholder.host')"
            />
          </div>

          <div class="cloud-form-field cloud-span-2">
            <label :for="`cloud-${profile.profile_id}-port`">{{ t('cloud_db.field.port') }}</label>
            <input
              :id="`cloud-${profile.profile_id}-port`"
              v-model.number="drafts[profile.profile_id]!.port"
              type="number"
              min="1"
              max="65535"
              class="p-input"
              data-field="port"
            />
          </div>

          <div class="cloud-form-field cloud-span-5">
            <label :for="`cloud-${profile.profile_id}-username`">{{ t('cloud_db.field.username') }}</label>
            <input
              :id="`cloud-${profile.profile_id}-username`"
              v-model="drafts[profile.profile_id]!.username"
              type="text"
              class="p-input"
              data-field="username"
              autocomplete="off"
              spellcheck="false"
              autocapitalize="off"
              :placeholder="t('cloud_db.placeholder.username')"
            />
          </div>

          <div class="cloud-form-field cloud-span-12">
            <label :for="`cloud-${profile.profile_id}-password`">
              <span>{{ t('cloud_db.field.password') }}</span>
              <span class="cloud-secret-status" :class="{ empty: !profile.has_password }">
                {{
                  profile.has_password
                    ? t('cloud_db.password_saved_badge', { masked: profile.password_masked })
                    : t('cloud_db.password_empty_badge')
                }}
              </span>
            </label>
            <div class="cloud-password-row">
              <input
                :id="`cloud-${profile.profile_id}-password`"
                v-model="passwordInputs[profile.profile_id]"
                :type="ctx.showPasswords[profile.profile_id] ? 'text' : 'password'"
                class="p-input"
                data-field="password"
                autocomplete="new-password"
                :placeholder="
                  profile.has_password
                    ? t('cloud_db.placeholder.password_keep')
                    : t('cloud_db.placeholder.password_new')
                "
              />
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                @click="ctx.togglePasswordVisible(profile.profile_id)"
              >
                {{
                  ctx.showPasswords[profile.profile_id]
                    ? t('cloud_db.hide_password')
                    : t('cloud_db.show_password')
                }}
              </button>
              <button
                v-if="profile.has_password"
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                :data-testid="`clear-secret-btn-${profile.profile_id}`"
                :disabled="Boolean(ctx.clearingIds[profile.profile_id])"
                @click="ctx.clearSecret(profile)"
              >
                {{ t('cloud_db.clear_password_btn') }}
              </button>
            </div>
          </div>
        </div>

      <div v-if="ctx.isSysDatabaseSelected(profile.profile_id)" class="cloud-sys-warning">
        <span>{{ t('cloud_db.sys_warning', { suggested: profile.suggested_database }) }}</span>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          :data-testid="`use-suggested-db-${profile.profile_id}`"
          @click="ctx.applySuggestedDatabase(profile)"
        >
          {{ t('cloud_db.use_suggested_db_btn', { suggested: profile.suggested_database }) }}
        </button>
      </div>

      <details
        class="cloud-advanced-details"
        :open="Boolean(ctx.expandedAdvanced[profile.profile_id])"
      >
        <summary
          class="cloud-advanced-summary"
          :data-testid="`toggle-advanced-${profile.profile_id}`"
          @click.prevent="ctx.toggleAdvanced(profile.profile_id)"
        >
          {{
            ctx.expandedAdvanced[profile.profile_id]
              ? t('cloud_db.toggle_advanced_hide')
              : t('cloud_db.toggle_advanced_show')
          }}
        </summary>

        <div
          v-if="ctx.expandedAdvanced[profile.profile_id] && ctx.drafts[profile.profile_id]"
          class="cloud-advanced-box"
        >
          <div class="cloud-advanced-grid">
            <div class="cloud-form-field">
              <label :for="`cloud-${profile.profile_id}-connect-timeout`">{{ t('cloud_db.field.connect_timeout') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-connect-timeout`"
                v-model.number="drafts[profile.profile_id]!.connect_timeout_sec"
                type="number"
                min="3"
                max="120"
                class="p-input"
                data-field="connect_timeout_sec"
              />
            </div>

            <div class="cloud-form-field">
              <label :for="`cloud-${profile.profile_id}-read-timeout`">{{ t('cloud_db.field.read_timeout') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-read-timeout`"
                v-model.number="drafts[profile.profile_id]!.read_timeout_sec"
                type="number"
                min="5"
                max="300"
                class="p-input"
                data-field="read_timeout_sec"
              />
            </div>

            <div class="cloud-form-field">
              <label :for="`cloud-${profile.profile_id}-write-timeout`">{{ t('cloud_db.field.write_timeout') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-write-timeout`"
                v-model.number="drafts[profile.profile_id]!.write_timeout_sec"
                type="number"
                min="5"
                max="300"
                class="p-input"
                data-field="write_timeout_sec"
              />
            </div>

            <div class="cloud-form-field">
              <label :for="`cloud-${profile.profile_id}-pool-size`">{{ t('cloud_db.field.pool_size') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-pool-size`"
                v-model.number="drafts[profile.profile_id]!.pool_size"
                type="number"
                min="1"
                max="20"
                class="p-input"
                data-field="pool_size"
              />
            </div>

            <div class="cloud-form-field">
              <label :for="`cloud-${profile.profile_id}-max-overflow`">{{ t('cloud_db.field.max_overflow') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-max-overflow`"
                v-model.number="drafts[profile.profile_id]!.max_overflow"
                type="number"
                min="0"
                max="30"
                class="p-input"
                data-field="max_overflow"
              />
            </div>

            <div class="cloud-form-field">
              <label :for="`cloud-${profile.profile_id}-pool-recycle`">{{ t('cloud_db.field.pool_recycle') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-pool-recycle`"
                v-model.number="drafts[profile.profile_id]!.pool_recycle_sec"
                type="number"
                min="60"
                max="7200"
                class="p-input"
                data-field="pool_recycle_sec"
              />
            </div>

            <div class="cloud-form-field">
              <label :for="`cloud-${profile.profile_id}-retry-count`">{{ t('cloud_db.field.retry_count') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-retry-count`"
                v-model.number="drafts[profile.profile_id]!.retry_count"
                type="number"
                min="0"
                max="10"
                class="p-input"
                data-field="retry_count"
              />
            </div>

            <div class="cloud-form-field cloud-checkbox-field">
              <label class="cloud-checkbox-inline">
                <input
                  v-model="drafts[profile.profile_id]!.pool_pre_ping"
                  type="checkbox"
                  data-field="pool_pre_ping"
                />
                <span>{{ t('cloud_db.field.pool_pre_ping') }}</span>
              </label>
            </div>

            <div class="cloud-form-field cloud-form-field-full">
              <label :for="`cloud-${profile.profile_id}-ssl-ca`">{{ t('cloud_db.field.ssl_ca_path') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-ssl-ca`"
                v-model="drafts[profile.profile_id]!.ssl_ca_path"
                type="text"
                class="p-input"
                data-field="ssl_ca_path"
                :placeholder="t('cloud_db.placeholder.ssl_ca_path')"
              />
            </div>

            <div class="cloud-form-field cloud-form-field-full">
              <label :for="`cloud-${profile.profile_id}-note`">{{ t('cloud_db.field.note') }}</label>
              <input
                :id="`cloud-${profile.profile_id}-note`"
                v-model="drafts[profile.profile_id]!.note"
                type="text"
                class="p-input"
                data-field="note"
                :placeholder="t('cloud_db.placeholder.note')"
              />
            </div>
          </div>
        </div>
      </details>

      <div class="cloud-card-actions">
        <button
          v-if="ctx.isDirty(profile.profile_id)"
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          @click="ctx.resetDraft(profile.profile_id)"
        >
          {{ t('cloud_db.reset_btn') }}
        </button>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          :data-testid="`test-btn-${profile.profile_id}`"
          :disabled="Boolean(ctx.testingIds[profile.profile_id]) || ctx.testingAll.value"
          @click="ctx.testProfile(profile)"
        >
          {{ ctx.testingIds[profile.profile_id] ? t('cloud_db.testing_btn') : t('cloud_db.test_btn') }}
        </button>
        <button
          type="button"
          class="p-btn p-btn-primary cloud-btn-sm"
          :data-testid="`save-btn-${profile.profile_id}`"
          :disabled="Boolean(ctx.savingIds[profile.profile_id])"
          @click="ctx.saveProfile(profile)"
        >
          {{ ctx.savingIds[profile.profile_id] ? t('cloud_db.saving_btn') : t('cloud_db.save_btn') }}
        </button>
      </div>

      <div
        v-if="profile.last_test"
        class="cloud-diag-panel"
        :class="profile.last_test.ok ? 'ok' : 'fail'"
      >
        <div class="cloud-diag-header">
          <div class="cloud-diag-title">
            <span>{{ t('cloud_db.result_title') }}</span>
            <span class="cloud-pill" :class="profile.last_test.ok ? 'cloud-pill-ok' : ''">
              {{ profile.last_test.ok ? t('cloud_db.result_ok') : t('cloud_db.result_fail') }}
            </span>
          </div>
          <span v-if="profile.last_test.tested_at" class="cloud-diag-time">
            {{ t('cloud_db.metric.tested_at') }}: {{ profile.last_test.tested_at }}
          </span>
        </div>

        <div v-if="profile.last_test.ok" class="cloud-diag-grid">
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.metric.connect_ms') }}</span>
            <span class="cloud-diag-value">{{ profile.last_test.connect_ms ?? '-' }} ms</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.metric.query_ms') }}</span>
            <span class="cloud-diag-value">{{ profile.last_test.query_ms ?? '-' }} ms</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.metric.version') }}</span>
            <span class="cloud-diag-value">{{ profile.last_test.server_version || '-' }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.metric.user_db') }}</span>
            <span class="cloud-diag-value">
              {{ profile.last_test.current_user || '-' }} / {{ profile.last_test.current_database || '-' }}
            </span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.metric.tls') }}</span>
            <span class="cloud-diag-value">
              {{ profile.last_test.ssl_version || '-' }} ({{ profile.last_test.ssl_cipher || '-' }})
            </span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.metric.wait_timeout') }}</span>
            <span class="cloud-diag-value">{{ profile.last_test.wait_timeout || '-' }} s</span>
          </div>
          <div class="cloud-diag-item cloud-diag-item-full">
            <span class="cloud-diag-label">{{ t('cloud_db.metric.ips') }}</span>
            <span class="cloud-diag-value">
              {{ (profile.last_test.resolved_ips || []).join(', ') || '-' }}
              ·
              {{
                profile.last_test.is_fake_ip
                  ? t('cloud_db.route_proxy_tag')
                  : t('cloud_db.route_direct_tag')
              }}
            </span>
          </div>
        </div>

        <div v-else class="cloud-diag-error">
          {{ profile.last_test.error }}
        </div>

        <div v-if="profile.last_test.warning" class="cloud-diag-warn">
          {{ profile.last_test.warning }}
        </div>
      </div>

      <div class="cloud-schema-section">
        <div class="cloud-schema-head">
          <span class="cloud-schema-title">
            {{
              profile.profile_id === 'auth'
                ? t('cloud_db.auth_schema_section_title')
                : t('cloud_db.schema_section_title')
            }}
          </span>
          <div class="cloud-schema-actions">
            <button
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              :data-testid="`inspect-schema-btn-${profile.profile_id}`"
              :disabled="Boolean(ctx.inspectingIds[profile.profile_id]) || Boolean(ctx.migratingIds[profile.profile_id])"
              @click="ctx.inspectSchema(profile)"
            >
              {{
                ctx.inspectingIds[profile.profile_id]
                  ? t('cloud_db.inspecting_schema_btn')
                  : t('cloud_db.inspect_schema_btn')
              }}
            </button>
            <button
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              :data-testid="`dry-run-migrate-btn-${profile.profile_id}`"
              :disabled="Boolean(ctx.inspectingIds[profile.profile_id]) || Boolean(ctx.migratingIds[profile.profile_id])"
              @click="ctx.dryRunMigrate(profile)"
            >
              {{ t('cloud_db.dry_run_migrate_btn') }}
            </button>
            <button
              type="button"
              class="p-btn p-btn-primary cloud-btn-sm"
              :data-testid="`migrate-btn-${profile.profile_id}`"
              :disabled="Boolean(ctx.inspectingIds[profile.profile_id]) || Boolean(ctx.migratingIds[profile.profile_id])"
              @click="ctx.applyMigrate(profile)"
            >
              {{
                ctx.migratingIds[profile.profile_id]
                  ? t('cloud_db.migrating_btn')
                  : t('cloud_db.migrate_btn')
              }}
            </button>
          </div>
        </div>

        <div
          v-if="ctx.schemaStates[profile.profile_id]"
          class="cloud-diag-panel"
          :class="isSchemaHealthy(ctx.schemaStates[profile.profile_id]!) ? 'ok' : 'fail'"
          :data-testid="`schema-status-${profile.profile_id}`"
        >
          <div class="cloud-diag-header">
            <div class="cloud-diag-title">
              <span>{{ t('cloud_db.schema_version') }}: {{ ctx.schemaStates[profile.profile_id]!.schema_version || '-' }}</span>
              <span
                class="cloud-pill"
                :class="isSchemaHealthy(ctx.schemaStates[profile.profile_id]!) ? 'cloud-pill-ok' : 'cloud-pill-fail'"
              >
                {{
                  isSchemaHealthy(ctx.schemaStates[profile.profile_id]!)
                    ? t('cloud_db.schema_ok')
                    : t('cloud_db.schema_incomplete')
                }}
              </span>
            </div>
            <span v-if="ctx.schemaStates[profile.profile_id]!.checked_at" class="cloud-diag-time">
              {{ ctx.schemaStates[profile.profile_id]!.checked_at }}
            </span>
          </div>

          <div v-if="ctx.schemaStates[profile.profile_id]!.success" class="cloud-diag-grid">
            <div class="cloud-diag-item">
              <span class="cloud-diag-label">{{ t('cloud_db.schema_table_count') }}</span>
              <span class="cloud-diag-value">
                {{ getSchemaTableCounts(ctx.schemaStates[profile.profile_id]!).existing }} /
                {{ getSchemaTableCounts(ctx.schemaStates[profile.profile_id]!).expected }}
              </span>
            </div>
            <div class="cloud-diag-item">
              <span class="cloud-diag-label">{{ t('cloud_db.schema_engine') }}</span>
              <span class="cloud-diag-value">
                {{ ctx.schemaStates[profile.profile_id]!.is_tidb ? 'TiDB' : 'MySQL' }}
                ({{ ctx.schemaStates[profile.profile_id]!.engine_version || ctx.schemaStates[profile.profile_id]!.server_version || '-' }})
              </span>
            </div>
            <div class="cloud-diag-item">
              <span class="cloud-diag-label">{{ t('cloud_db.field.database') }}</span>
              <span class="cloud-diag-value">{{ ctx.schemaStates[profile.profile_id]!.database || '-' }}</span>
            </div>
          </div>

          <div
            v-if="(ctx.schemaStates[profile.profile_id]!.missing_tables || []).length > 0"
            class="cloud-schema-diff"
          >
            {{
              t('cloud_db.schema_missing_tables', {
                count: ctx.schemaStates[profile.profile_id]!.missing_tables!.length,
              })
            }}:
            {{ ctx.schemaStates[profile.profile_id]!.missing_tables!.join(', ') }}
          </div>
          <div
            v-if="countSchemaIssues(ctx.schemaStates[profile.profile_id]!.missing_columns) > 0"
            class="cloud-schema-diff"
          >
            {{
              t('cloud_db.schema_missing_columns', {
                count: countSchemaIssues(ctx.schemaStates[profile.profile_id]!.missing_columns),
              })
            }}
          </div>
          <div
            v-if="countSchemaIssues(ctx.schemaStates[profile.profile_id]!.missing_indexes) > 0"
            class="cloud-schema-diff"
          >
            {{
              t('cloud_db.schema_missing_indexes', {
                count: countSchemaIssues(ctx.schemaStates[profile.profile_id]!.missing_indexes),
              })
            }}
          </div>

          <div v-if="ctx.schemaStates[profile.profile_id]!.error" class="cloud-diag-error">
            {{ ctx.schemaStates[profile.profile_id]!.error }}
          </div>
        </div>

        <div
          v-if="ctx.migrateStates[profile.profile_id]"
          class="cloud-diag-panel"
          :class="ctx.migrateStates[profile.profile_id]!.ok ? 'ok' : 'fail'"
          :data-testid="`migrate-status-${profile.profile_id}`"
        >
          <div class="cloud-diag-header">
            <div class="cloud-diag-title">
              <span>
                {{
                  ctx.migrateStates[profile.profile_id]!.dry_run
                    ? t('cloud_db.migrate_mode_dry_run')
                    : t('cloud_db.migrate_mode_apply')
                }}
              </span>
              <span
                class="cloud-pill"
                :class="ctx.migrateStates[profile.profile_id]!.ok ? 'cloud-pill-ok' : 'cloud-pill-fail'"
              >
                {{
                  ctx.migrateStates[profile.profile_id]!.ok
                    ? t('cloud_db.migrate_status_ok')
                    : t('cloud_db.migrate_status_fail')
                }}
              </span>
              <span
                v-if="ctx.migrateStates[profile.profile_id]!.schema_version"
                class="cloud-pill cloud-pill-code"
              >
                {{ ctx.migrateStates[profile.profile_id]!.schema_version }}
              </span>
            </div>
            <span v-if="ctx.migrateStates[profile.profile_id]!.checked_at" class="cloud-diag-time">
              {{ ctx.migrateStates[profile.profile_id]!.checked_at }}
            </span>
          </div>

          <div
            v-if="(ctx.migrateStates[profile.profile_id]!.planned_tables || []).length > 0"
            class="cloud-table-chips"
          >
            <span class="cloud-diag-label">
              {{
                t('cloud_db.planned_tables_label', {
                  count: ctx.migrateStates[profile.profile_id]!.planned_tables!.length,
                })
              }}:
            </span>
            <span
              v-for="tbl in ctx.migrateStates[profile.profile_id]!.planned_tables"
              :key="`plan-${tbl}`"
              class="cloud-pill cloud-pill-code"
            >
              {{ tbl }}
            </span>
          </div>

          <div
            v-if="(ctx.migrateStates[profile.profile_id]!.applied_tables || []).length > 0"
            class="cloud-table-chips"
          >
            <span class="cloud-diag-label">
              {{
                t('cloud_db.applied_tables_label', {
                  count: ctx.migrateStates[profile.profile_id]!.applied_tables!.length,
                })
              }}:
            </span>
            <span
              v-for="tbl in ctx.migrateStates[profile.profile_id]!.applied_tables"
              :key="`applied-${tbl}`"
              class="cloud-pill cloud-pill-code"
            >
              {{ tbl }}
            </span>
          </div>

          <details
            v-if="(ctx.migrateStates[profile.profile_id]!.planned_statements || []).length > 0"
            class="cloud-sql-preview"
          >
            <summary>
              {{
                t('cloud_db.planned_sql_preview', {
                  count: ctx.migrateStates[profile.profile_id]!.planned_statements!.length,
                })
              }}
            </summary>
            <pre class="cloud-sql-code">{{ ctx.migrateStates[profile.profile_id]!.planned_statements!.join(';\n\n') }}</pre>
          </details>

          <div
            v-if="(ctx.migrateStates[profile.profile_id]!.explain_checks || []).length > 0"
            class="cloud-explain-box"
          >
            <div class="cloud-explain-title">{{ t('cloud_db.explain_checks_title') }}</div>
            <ul class="cloud-explain-list">
              <li
                v-for="(item, idx) in ctx.migrateStates[profile.profile_id]!.explain_checks!.map(formatExplainCheck)"
                :key="`${item.key}-${idx}`"
                class="cloud-explain-item"
              >
                <span class="cloud-explain-name">{{ item.title }}</span>
                <span class="cloud-explain-badges">
                  <span v-if="item.accessType" class="cloud-pill cloud-pill-code">
                    {{ item.accessType }}
                  </span>
                  <span v-if="item.indexName" class="cloud-pill cloud-pill-code">
                    {{ item.indexName }}
                  </span>
                  <span
                    class="cloud-pill"
                    :class="item.passed ? 'cloud-pill-ok' : 'cloud-pill-warn'"
                  >
                    {{
                      item.passed
                        ? t('cloud_db.explain_pass')
                        : t('cloud_db.explain_fail')
                    }}
                  </span>
                </span>
              </li>
            </ul>
          </div>

          <div v-if="ctx.migrateStates[profile.profile_id]!.error" class="cloud-diag-error">
            {{ ctx.migrateStates[profile.profile_id]!.error }}
          </div>
        </div>
      </div>
      </div>
    </section>
  </div>
</template>

<style scoped src="../cloudDbPanel.css"></style>
