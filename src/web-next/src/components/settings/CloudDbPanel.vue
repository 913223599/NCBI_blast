<script setup lang="ts">
import type { CloudDbProvider } from '../../bridge/domains/cloudDb'
import { useI18n } from '../../locales'
import { useCloudDbPanel } from './useCloudDbPanel'

const { t } = useI18n()

const {
  loading,
  loadError,
  driverAvailable,
  driverName,
  secretStoreRel,
  profiles,
  drafts,
  passwordInputs,
  showPasswords,
  expandedAdvanced,
  savingIds,
  testingIds,
  clearingIds,
  inspectingIds,
  migratingIds,
  schemaStates,
  migrateStates,
  testingAll,
  auditing,
  auditResult,
  syncLoading,
  syncToggling,
  syncStatus,
  pushingIds,
  pushProgress,
  lastPushResult,
  syncReviewRows,
  loadConfigs,
  loadSyncStatus,
  toggleSyncEnabled,
  pushOutbox,
  normalizePushBreakdown,
  isDirty,
  resetDraft,
  handleProviderChange,
  applySuggestedDatabase,
  isSysDatabaseSelected,
  isUnconfiguredProfile,
  saveProfile,
  testProfile,
  testAllEnabled,
  clearSecret,
  togglePasswordVisible,
  toggleAdvanced,
  inspectSchema,
  dryRunMigrate,
  applyMigrate,
  runConsistencyAudit,
  countSchemaIssues,
  getSchemaTableCounts,
  isSchemaHealthy,
  normalizeAuditChecks,
  formatExplainCheck,
} = useCloudDbPanel()
</script>

<template>
  <div class="panel">
    <header class="panel-header">
      <div class="cloud-header-row">
        <div>
          <h2>{{ t('cloud_db.title') }}</h2>
          <p class="desc">{{ t('cloud_db.subtitle') }}</p>
        </div>
        <div class="cloud-header-actions">
          <button
            type="button"
            class="p-btn p-btn-outline cloud-btn-sm"
            :disabled="loading || testingAll || auditing"
            @click="loadConfigs()"
          >
            {{ t('cloud_db.refresh_btn') }}
          </button>
          <button
            type="button"
            class="p-btn p-btn-outline cloud-btn-sm"
            data-testid="run-audit-btn"
            :disabled="loading || testingAll || auditing"
            @click="runConsistencyAudit()"
          >
            {{ auditing ? t('cloud_db.auditing_btn') : t('cloud_db.run_audit_btn') }}
          </button>
          <button
            type="button"
            class="p-btn p-btn-primary cloud-btn-sm"
            :disabled="loading || testingAll || auditing"
            @click="testAllEnabled()"
          >
            {{ testingAll ? t('cloud_db.testing_enabled_btn') : t('cloud_db.test_enabled_btn') }}
          </button>
        </div>
      </div>
      <div class="cloud-scope-banner">
        {{ t('cloud_db.scope_notice') }}
      </div>
    </header>

    <div class="cloud-meta-strip">
      <div class="cloud-driver-pill">
        <span class="p-status-dot" :class="{ active: driverAvailable }"></span>
        <span>
          {{
            driverAvailable
              ? t('cloud_db.driver_ready', { driver: driverName })
              : t('cloud_db.driver_missing', { driver: driverName })
          }}
        </span>
      </div>
      <span class="cloud-secret-hint">
        {{ t('cloud_db.secret_isolation_hint', { path: secretStoreRel }) }}
      </span>
    </div>

    <div v-if="loading && profiles.length === 0" class="cloud-loading-box">
      <div class="spinner"></div>
      <span>{{ t('cloud_db.loading') }}</span>
    </div>

    <div v-if="loadError" class="cloud-error-box">
      <span>{{ loadError }}</span>
    </div>

    <section
      v-if="auditResult"
      class="p-card cloud-audit-card"
      :class="
        auditResult.error_code === 'schema_not_initialized'
          ? 'warn'
          : auditResult.passed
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
              auditResult.error_code === 'schema_not_initialized'
                ? 'cloud-pill-warn'
                : auditResult.passed
                  ? 'cloud-pill-ok'
                  : 'cloud-pill-fail'
            "
          >
            {{
              auditResult.error_code === 'schema_not_initialized'
                ? t('cloud_db.audit_not_initialized')
                : auditResult.passed
                  ? t('cloud_db.audit_passed')
                  : auditResult.success
                    ? t('cloud_db.audit_has_issues')
                    : t('cloud_db.audit_failed')
            }}
          </span>
        </div>
        <span v-if="auditResult.checked_at" class="cloud-diag-time">
          {{ auditResult.checked_at }}
        </span>
      </div>

      <div
        v-if="auditResult.error_code === 'schema_not_initialized'"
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
          v-if="(auditResult.missing_tables || []).length > 0"
          class="cloud-table-chips"
        >
          <span class="cloud-diag-label">{{ t('cloud_db.audit_missing_tables_label') }}:</span>
          <span
            v-for="tbl in auditResult.missing_tables"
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
          <strong>{{ auditResult.bacterial_db || 'biobank_bacterial' }}</strong>
          /
          <strong>{{ auditResult.viral_db || 'biobank_viral' }}</strong>
        </span>
        <span>
          {{ t('cloud_db.audit_total_issues') }}:
          <strong>{{ auditResult.total_issues ?? 0 }}</strong>
        </span>
      </div>

      <div
        v-if="auditResult.error && auditResult.error_code !== 'schema_not_initialized'"
        class="cloud-diag-error"
      >
        {{ auditResult.error }}
      </div>

      <ul v-if="normalizeAuditChecks(auditResult.checks).length > 0" class="cloud-audit-list">
        <li
          v-for="chk in normalizeAuditChecks(auditResult.checks)"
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

    <section class="p-card cloud-sync-card" data-testid="cloud-sync-panel">
      <div class="cloud-card-head">
        <div>
          <h3 class="cloud-card-title">{{ t('cloud_db.sync_section_title') }}</h3>
          <p class="cloud-sync-desc">{{ t('cloud_db.sync_section_desc') }}</p>
        </div>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          data-testid="sync-refresh-btn"
          :disabled="syncLoading || syncToggling"
          @click="loadSyncStatus(false)"
        >
          {{ syncLoading ? t('cloud_db.sync_refreshing_btn') : t('cloud_db.sync_refresh_btn') }}
        </button>
      </div>

      <div class="cloud-sync-switch-bar">
        <div class="cloud-sync-switch-meta">
          <span class="cloud-sync-switch-label">{{ t('cloud_db.sync_switch_label') }}</span>
          <span
            class="cloud-pill"
            :class="syncStatus?.sync_enabled ? 'cloud-pill-ok' : 'cloud-pill-warn'"
          >
            {{
              syncStatus?.sync_enabled
                ? t('cloud_db.sync_switch_on')
                : t('cloud_db.sync_switch_off')
            }}
          </span>
          <span class="cloud-pill cloud-pill-code">
            {{ t('cloud_db.sync_device_id') }}: {{ syncStatus?.device_id || '-' }}
          </span>
        </div>
        <button
          type="button"
          class="p-btn cloud-btn-sm"
          :class="syncStatus?.sync_enabled ? 'p-btn-outline' : 'p-btn-primary'"
          data-testid="sync-toggle-btn"
          :disabled="syncToggling || syncLoading"
          @click="toggleSyncEnabled()"
        >
          {{
            syncToggling
              ? t('cloud_db.sync_toggling_btn')
              : syncStatus?.sync_enabled
                ? t('cloud_db.sync_toggle_disable_btn')
                : t('cloud_db.sync_toggle_enable_btn')
          }}
        </button>
      </div>

      <div class="cloud-outbox-grid">
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_pending') }}</span>
          <span class="cloud-outbox-num">{{ syncStatus?.outbox_counts?.pending ?? 0 }}</span>
        </div>
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_pushed') }}</span>
          <span class="cloud-outbox-num ok">{{ syncStatus?.outbox_counts?.pushed ?? 0 }}</span>
        </div>
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_conflict') }}</span>
          <div class="cloud-outbox-conflict-row">
            <span class="cloud-outbox-num warn">{{ syncStatus?.outbox_counts?.conflict ?? 0 }}</span>
            <span v-if="(syncStatus?.open_conflict_count ?? 0) > 0" class="cloud-pill cloud-pill-fail">
              {{ t('cloud_db.sync_open_conflicts_badge', { count: syncStatus?.open_conflict_count ?? 0 }) }}
            </span>
          </div>
        </div>
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_failed') }}</span>
          <span class="cloud-outbox-num fail">{{ syncStatus?.outbox_counts?.failed ?? 0 }}</span>
        </div>
      </div>

      <div class="cloud-sync-targets">
        <div class="cloud-sync-target-box">
          <span class="cloud-sync-target-title">{{ t('cloud_db.sync_target_bacterial') }}</span>
          <div class="cloud-sync-target-actions">
            <button
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              data-testid="sync-dry-run-bacterial"
              :disabled="Boolean(pushingIds.bacterial)"
              @click="pushOutbox('bacterial', true)"
            >
              {{ pushingIds.bacterial ? t('cloud_db.sync_pushing_btn') : t('cloud_db.sync_dry_run_btn') }}
            </button>
            <button
              type="button"
              class="p-btn p-btn-primary cloud-btn-sm"
              data-testid="sync-push-bacterial"
              :disabled="!syncStatus?.sync_enabled || Boolean(pushingIds.bacterial)"
              @click="pushOutbox('bacterial', false)"
            >
              {{ pushingIds.bacterial ? t('cloud_db.sync_pushing_btn') : t('cloud_db.sync_push_btn') }}
            </button>
          </div>
        </div>

        <div class="cloud-sync-target-box">
          <span class="cloud-sync-target-title">{{ t('cloud_db.sync_target_viral') }}</span>
          <div class="cloud-sync-target-actions">
            <button
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              data-testid="sync-dry-run-viral"
              :disabled="Boolean(pushingIds.viral)"
              @click="pushOutbox('viral', true)"
            >
              {{ pushingIds.viral ? t('cloud_db.sync_pushing_btn') : t('cloud_db.sync_dry_run_btn') }}
            </button>
            <button
              type="button"
              class="p-btn p-btn-primary cloud-btn-sm"
              data-testid="sync-push-viral"
              :disabled="!syncStatus?.sync_enabled || Boolean(pushingIds.viral)"
              @click="pushOutbox('viral', false)"
            >
              {{ pushingIds.viral ? t('cloud_db.sync_pushing_btn') : t('cloud_db.sync_push_btn') }}
            </button>
          </div>
        </div>
      </div>

      <div v-if="!syncStatus?.sync_enabled" class="cloud-sync-hint">
        {{ t('cloud_db.sync_push_disabled_hint') }}
      </div>

      <div
        v-if="
          pushProgress &&
          (pushingIds[pushProgress.profile_id] ||
            pushProgress.stage === 'pushing' ||
            pushProgress.stage === 'scanning')
        "
        class="cloud-sync-progress-box"
        data-testid="sync-push-progress"
      >
        <div class="cloud-sync-progress-head">
          <div class="cloud-sync-progress-meta">
            <span class="cloud-sync-progress-title">{{ t('cloud_db.sync_progress_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ pushProgress.profile_id }}</span>
            <span class="cloud-pill cloud-pill-code">
              {{
                pushProgress.stage === 'scanning'
                  ? t('cloud_db.sync_progress_scanning')
                  : pushProgress.stage === 'done'
                    ? t('cloud_db.sync_progress_done')
                    : t('cloud_db.sync_progress_pushing')
              }}
            </span>
            <span v-if="pushProgress.current_table" class="cloud-pill cloud-pill-code">
              {{ pushProgress.current_table }}
            </span>
          </div>
          <span class="cloud-sync-progress-pct">{{ pushProgress.percent }}%</span>
        </div>
        <div
          class="cloud-sync-progress-track"
          :class="{ 'is-active': pushProgress.stage === 'scanning' || pushProgress.stage === 'pushing' }"
        >
          <div
            class="cloud-sync-progress-bar"
            :class="{ 'is-active': pushProgress.stage === 'scanning' || pushProgress.stage === 'pushing' }"
            :style="{ width: `${Math.min(100, Math.max(0, pushProgress.percent))}%` }"
          ></div>
        </div>
        <div class="cloud-sync-progress-foot">
          <span>
            {{ t('cloud_db.sync_progress_rows') }}:
            <strong>{{ pushProgress.processed_rows }} / {{ pushProgress.total_rows }}</strong>
          </span>
          <span>
            {{ t('cloud_db.sync_progress_elapsed') }}:
            <strong>{{ pushProgress.elapsed_sec.toFixed(1) }}s</strong>
          </span>
        </div>
      </div>

      <div
        v-if="lastPushResult"
        class="cloud-diag-panel"
        :class="lastPushResult.ok ? 'ok' : 'fail'"
        data-testid="sync-push-summary"
      >
        <div class="cloud-diag-header">
          <div class="cloud-diag-title">
            <span>{{ t('cloud_db.sync_summary_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ lastPushResult.profile_id }}</span>
            <span class="cloud-pill cloud-pill-code">
              {{ lastPushResult.dry_run ? t('cloud_db.sync_mode_dry_run') : t('cloud_db.sync_mode_live') }}
            </span>
            <span class="cloud-pill" :class="lastPushResult.ok ? 'cloud-pill-ok' : 'cloud-pill-fail'">
              {{ lastPushResult.ok ? t('cloud_db.sync_result_ok') : t('cloud_db.sync_result_fail') }}
            </span>
          </div>
          <span v-if="lastPushResult.checked_at" class="cloud-diag-time">
            {{ lastPushResult.checked_at }}
          </span>
        </div>

        <div class="cloud-sync-metrics">
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_planned') }}</span>
            <span class="cloud-diag-value">{{ lastPushResult.planned_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_pushed') }}</span>
            <span class="cloud-diag-value">{{ lastPushResult.pushed_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_idempotent') }}</span>
            <span class="cloud-diag-value">{{ lastPushResult.idempotent_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_conflict') }}</span>
            <span class="cloud-diag-value">{{ lastPushResult.conflict_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_degraded') }}</span>
            <span class="cloud-diag-value">{{ lastPushResult.degraded_sequences ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_blocked') }}</span>
            <span class="cloud-diag-value">{{ lastPushResult.blocked_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_reconnect') }}</span>
            <span class="cloud-diag-value">{{ lastPushResult.reconnect_count ?? 0 }}</span>
          </div>
        </div>

        <div v-if="normalizePushBreakdown(lastPushResult).length > 0" class="cloud-explain-box">
          <div class="cloud-explain-title">{{ t('cloud_db.sync_breakdown_title') }}</div>
          <ul class="cloud-explain-list">
            <li
              v-for="row in normalizePushBreakdown(lastPushResult)"
              :key="`brk-${row.tableName}`"
              class="cloud-explain-item"
            >
              <span class="cloud-explain-name">{{ row.tableName }}</span>
              <span class="cloud-explain-badges">
                <span class="cloud-pill cloud-pill-code">
                  {{ t('cloud_db.sync_metric_planned') }}: {{ row.planned }}
                </span>
                <span class="cloud-pill cloud-pill-code">
                  {{ t('cloud_db.sync_metric_pushed') }}: {{ row.pushed }}
                </span>
                <span v-if="row.conflict > 0" class="cloud-pill cloud-pill-fail">
                  {{ t('cloud_db.sync_metric_conflict') }}: {{ row.conflict }}
                </span>
              </span>
            </li>
          </ul>
        </div>

        <div v-if="lastPushResult.error" class="cloud-diag-error">
          {{ lastPushResult.error }}
        </div>
      </div>

      <div
        v-if="syncReviewRows.length > 0"
        class="cloud-sync-conflicts-box"
        data-testid="sync-conflicts-panel"
      >
        <div class="cloud-explain-title">{{ t('cloud_db.sync_conflicts_title') }}</div>
        <div class="cloud-sync-table-wrap">
          <table class="cloud-sync-table">
            <thead>
              <tr>
                <th>{{ t('cloud_db.sync_col_target') }}</th>
                <th>{{ t('cloud_db.sync_col_table') }}</th>
                <th>{{ t('cloud_db.sync_col_entity') }}</th>
                <th>{{ t('cloud_db.sync_col_type') }}</th>
                <th>{{ t('cloud_db.sync_col_reason') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in syncReviewRows" :key="item.key">
                <td>{{ item.dbTarget }}</td>
                <td><span class="cloud-pill cloud-pill-code">{{ item.tableName }}</span></td>
                <td><span class="cloud-pill cloud-pill-code">{{ item.entityId }}</span></td>
                <td><span class="cloud-pill cloud-pill-warn">{{ item.type }}</span></td>
                <td>{{ item.reason }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <section
      v-for="profile in profiles"
      :key="profile.profile_id"
      class="p-card"
      :data-testid="`cloud-db-card-${profile.profile_id}`"
    >
      <div class="cloud-card-head">
        <div class="cloud-card-title-group">
          <h3 class="cloud-card-title">{{ profile.display_name }}</h3>
          <span class="cloud-pill cloud-pill-code">{{ profile.profile_id }}</span>
          <span class="cloud-pill cloud-pill-code">{{ profile.suggested_database }}</span>
          <span
            class="cloud-pill"
            :class="drafts[profile.profile_id]?.enabled ? 'cloud-pill-ok' : ''"
          >
            {{
              drafts[profile.profile_id]?.enabled
                ? t('cloud_db.status_enabled')
                : t('cloud_db.status_disabled')
            }}
          </span>
          <span v-if="isDirty(profile.profile_id)" class="cloud-pill cloud-pill-warn">
            {{ t('cloud_db.status_dirty') }}
          </span>
        </div>

        <label v-if="drafts[profile.profile_id]" class="cloud-enable-toggle">
          <input
            v-model="drafts[profile.profile_id]!.enabled"
            type="checkbox"
            data-field="enabled"
          />
          <span>{{ t('cloud_db.enabled_label') }}</span>
        </label>
      </div>

      <div v-if="isUnconfiguredProfile(profile)" class="cloud-empty-watermark">
        {{ t('cloud_db.empty_notice') }}
      </div>

      <div v-if="drafts[profile.profile_id]" class="cloud-form-grid">
        <div class="cloud-form-field">
          <label>{{ t('cloud_db.field.provider') }}</label>
          <select
            :value="drafts[profile.profile_id]!.provider"
            class="p-input"
            data-field="provider"
            @change="
              handleProviderChange(
                profile.profile_id,
                ($event.target as HTMLSelectElement).value as CloudDbProvider
              )
            "
          >
            <option value="tidb_cloud">{{ t('cloud_db.provider.tidb_cloud') }}</option>
            <option value="mysql">{{ t('cloud_db.provider.mysql') }}</option>
          </select>
        </div>

        <div class="cloud-form-field">
          <label>{{ t('cloud_db.field.ssl_mode') }}</label>
          <select v-model="drafts[profile.profile_id]!.ssl_mode" class="p-input" data-field="ssl_mode">
            <option value="verify_identity">{{ t('cloud_db.ssl.verify_identity') }}</option>
            <option value="verify_ca">{{ t('cloud_db.ssl.verify_ca') }}</option>
            <option value="tls_no_verify">{{ t('cloud_db.ssl.tls_no_verify') }}</option>
            <option value="disabled">{{ t('cloud_db.ssl.disabled') }}</option>
          </select>
        </div>

        <div class="cloud-form-field">
          <label>{{ t('cloud_db.field.host') }}</label>
          <input
            v-model="drafts[profile.profile_id]!.host"
            type="text"
            class="p-input"
            data-field="host"
            :placeholder="t('cloud_db.placeholder.host')"
          />
        </div>

        <div class="cloud-form-field">
          <label>{{ t('cloud_db.field.port') }}</label>
          <input
            v-model.number="drafts[profile.profile_id]!.port"
            type="number"
            min="1"
            max="65535"
            class="p-input"
            data-field="port"
          />
        </div>

        <div class="cloud-form-field">
          <label>{{ t('cloud_db.field.database') }}</label>
          <input
            v-model="drafts[profile.profile_id]!.database"
            type="text"
            class="p-input"
            data-field="database"
            :placeholder="t('cloud_db.placeholder.database', { suggested: profile.suggested_database })"
          />
        </div>

        <div class="cloud-form-field">
          <label>{{ t('cloud_db.field.username') }}</label>
          <input
            v-model="drafts[profile.profile_id]!.username"
            type="text"
            class="p-input"
            data-field="username"
            autocomplete="off"
            :placeholder="t('cloud_db.placeholder.username')"
          />
        </div>

        <div class="cloud-form-field cloud-form-field-full">
          <label>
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
              v-model="passwordInputs[profile.profile_id]"
              :type="showPasswords[profile.profile_id] ? 'text' : 'password'"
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
              @click="togglePasswordVisible(profile.profile_id)"
            >
              {{
                showPasswords[profile.profile_id]
                  ? t('cloud_db.hide_password')
                  : t('cloud_db.show_password')
              }}
            </button>
            <button
              v-if="profile.has_password"
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              :data-testid="`clear-secret-btn-${profile.profile_id}`"
              :disabled="Boolean(clearingIds[profile.profile_id])"
              @click="clearSecret(profile)"
            >
              {{ t('cloud_db.clear_password_btn') }}
            </button>
          </div>
        </div>
      </div>

      <div v-if="isSysDatabaseSelected(profile.profile_id)" class="cloud-sys-warning">
        <span>{{ t('cloud_db.sys_warning', { suggested: profile.suggested_database }) }}</span>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          @click="applySuggestedDatabase(profile)"
        >
          {{ t('cloud_db.use_suggested_db_btn', { suggested: profile.suggested_database }) }}
        </button>
      </div>

      <div class="cloud-advanced-toggle-row">
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          :data-testid="`toggle-advanced-${profile.profile_id}`"
          @click="toggleAdvanced(profile.profile_id)"
        >
          {{
            expandedAdvanced[profile.profile_id]
              ? t('cloud_db.toggle_advanced_hide')
              : t('cloud_db.toggle_advanced_show')
          }}
        </button>
      </div>

      <div v-if="expandedAdvanced[profile.profile_id] && drafts[profile.profile_id]" class="cloud-advanced-box">
        <div class="cloud-advanced-grid">
          <div class="cloud-form-field">
            <label>{{ t('cloud_db.field.connect_timeout') }}</label>
            <input
              v-model.number="drafts[profile.profile_id]!.connect_timeout_sec"
              type="number"
              min="3"
              max="120"
              class="p-input"
              data-field="connect_timeout_sec"
            />
          </div>

          <div class="cloud-form-field">
            <label>{{ t('cloud_db.field.read_timeout') }}</label>
            <input
              v-model.number="drafts[profile.profile_id]!.read_timeout_sec"
              type="number"
              min="5"
              max="300"
              class="p-input"
              data-field="read_timeout_sec"
            />
          </div>

          <div class="cloud-form-field">
            <label>{{ t('cloud_db.field.write_timeout') }}</label>
            <input
              v-model.number="drafts[profile.profile_id]!.write_timeout_sec"
              type="number"
              min="5"
              max="300"
              class="p-input"
              data-field="write_timeout_sec"
            />
          </div>

          <div class="cloud-form-field">
            <label>{{ t('cloud_db.field.pool_size') }}</label>
            <input
              v-model.number="drafts[profile.profile_id]!.pool_size"
              type="number"
              min="1"
              max="20"
              class="p-input"
              data-field="pool_size"
            />
          </div>

          <div class="cloud-form-field">
            <label>{{ t('cloud_db.field.max_overflow') }}</label>
            <input
              v-model.number="drafts[profile.profile_id]!.max_overflow"
              type="number"
              min="0"
              max="30"
              class="p-input"
              data-field="max_overflow"
            />
          </div>

          <div class="cloud-form-field">
            <label>{{ t('cloud_db.field.pool_recycle') }}</label>
            <input
              v-model.number="drafts[profile.profile_id]!.pool_recycle_sec"
              type="number"
              min="60"
              max="7200"
              class="p-input"
              data-field="pool_recycle_sec"
            />
          </div>

          <div class="cloud-form-field">
            <label>{{ t('cloud_db.field.retry_count') }}</label>
            <input
              v-model.number="drafts[profile.profile_id]!.retry_count"
              type="number"
              min="0"
              max="10"
              class="p-input"
              data-field="retry_count"
            />
          </div>

          <div class="cloud-form-field" style="display: flex; align-items: flex-end; padding-bottom: 8px;">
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
            <label>{{ t('cloud_db.field.ssl_ca_path') }}</label>
            <input
              v-model="drafts[profile.profile_id]!.ssl_ca_path"
              type="text"
              class="p-input"
              data-field="ssl_ca_path"
              :placeholder="t('cloud_db.placeholder.ssl_ca_path')"
            />
          </div>

          <div class="cloud-form-field cloud-form-field-full">
            <label>{{ t('cloud_db.field.note') }}</label>
            <input
              v-model="drafts[profile.profile_id]!.note"
              type="text"
              class="p-input"
              data-field="note"
              :placeholder="t('cloud_db.placeholder.note')"
            />
          </div>
        </div>
      </div>

      <div class="cloud-card-actions">
        <button
          v-if="isDirty(profile.profile_id)"
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          @click="resetDraft(profile.profile_id)"
        >
          {{ t('cloud_db.reset_btn') }}
        </button>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          :data-testid="`test-btn-${profile.profile_id}`"
          :disabled="Boolean(testingIds[profile.profile_id]) || testingAll"
          @click="testProfile(profile)"
        >
          {{ testingIds[profile.profile_id] ? t('cloud_db.testing_btn') : t('cloud_db.test_btn') }}
        </button>
        <button
          type="button"
          class="p-btn p-btn-primary cloud-btn-sm"
          :data-testid="`save-btn-${profile.profile_id}`"
          :disabled="Boolean(savingIds[profile.profile_id])"
          @click="saveProfile(profile)"
        >
          {{ savingIds[profile.profile_id] ? t('cloud_db.saving_btn') : t('cloud_db.save_btn') }}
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
          <div class="cloud-diag-item" style="grid-column: 1 / -1;">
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
          <span class="cloud-schema-title">{{ t('cloud_db.schema_section_title') }}</span>
          <div class="cloud-schema-actions">
            <button
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              :data-testid="`inspect-schema-btn-${profile.profile_id}`"
              :disabled="Boolean(inspectingIds[profile.profile_id]) || Boolean(migratingIds[profile.profile_id])"
              @click="inspectSchema(profile)"
            >
              {{
                inspectingIds[profile.profile_id]
                  ? t('cloud_db.inspecting_schema_btn')
                  : t('cloud_db.inspect_schema_btn')
              }}
            </button>
            <button
              type="button"
              class="p-btn p-btn-outline cloud-btn-sm"
              :data-testid="`dry-run-migrate-btn-${profile.profile_id}`"
              :disabled="Boolean(inspectingIds[profile.profile_id]) || Boolean(migratingIds[profile.profile_id])"
              @click="dryRunMigrate(profile)"
            >
              {{ t('cloud_db.dry_run_migrate_btn') }}
            </button>
            <button
              type="button"
              class="p-btn p-btn-primary cloud-btn-sm"
              :data-testid="`migrate-btn-${profile.profile_id}`"
              :disabled="Boolean(inspectingIds[profile.profile_id]) || Boolean(migratingIds[profile.profile_id])"
              @click="applyMigrate(profile)"
            >
              {{
                migratingIds[profile.profile_id]
                  ? t('cloud_db.migrating_btn')
                  : t('cloud_db.migrate_btn')
              }}
            </button>
          </div>
        </div>

        <div
          v-if="schemaStates[profile.profile_id]"
          class="cloud-diag-panel"
          :class="isSchemaHealthy(schemaStates[profile.profile_id]!) ? 'ok' : 'fail'"
          :data-testid="`schema-status-${profile.profile_id}`"
        >
          <div class="cloud-diag-header">
            <div class="cloud-diag-title">
              <span>{{ t('cloud_db.schema_version') }}: {{ schemaStates[profile.profile_id]!.schema_version || '-' }}</span>
              <span
                class="cloud-pill"
                :class="isSchemaHealthy(schemaStates[profile.profile_id]!) ? 'cloud-pill-ok' : 'cloud-pill-fail'"
              >
                {{
                  isSchemaHealthy(schemaStates[profile.profile_id]!)
                    ? t('cloud_db.schema_ok')
                    : t('cloud_db.schema_incomplete')
                }}
              </span>
            </div>
            <span v-if="schemaStates[profile.profile_id]!.checked_at" class="cloud-diag-time">
              {{ schemaStates[profile.profile_id]!.checked_at }}
            </span>
          </div>

          <div v-if="schemaStates[profile.profile_id]!.success" class="cloud-diag-grid">
            <div class="cloud-diag-item">
              <span class="cloud-diag-label">{{ t('cloud_db.schema_table_count') }}</span>
              <span class="cloud-diag-value">
                {{ getSchemaTableCounts(schemaStates[profile.profile_id]!).existing }} / {{ getSchemaTableCounts(schemaStates[profile.profile_id]!).expected }}
              </span>
            </div>
            <div class="cloud-diag-item">
              <span class="cloud-diag-label">{{ t('cloud_db.schema_engine') }}</span>
              <span class="cloud-diag-value">
                {{ schemaStates[profile.profile_id]!.is_tidb ? 'TiDB' : 'MySQL' }}
                ({{ schemaStates[profile.profile_id]!.engine_version || schemaStates[profile.profile_id]!.server_version || '-' }})
              </span>
            </div>
            <div class="cloud-diag-item">
              <span class="cloud-diag-label">{{ t('cloud_db.field.database') }}</span>
              <span class="cloud-diag-value">{{ schemaStates[profile.profile_id]!.database || '-' }}</span>
            </div>
          </div>

          <div
            v-if="(schemaStates[profile.profile_id]!.missing_tables || []).length > 0"
            class="cloud-schema-diff"
          >
            {{
              t('cloud_db.schema_missing_tables', {
                count: schemaStates[profile.profile_id]!.missing_tables!.length,
              })
            }}:
            {{ schemaStates[profile.profile_id]!.missing_tables!.join(', ') }}
          </div>
          <div
            v-if="countSchemaIssues(schemaStates[profile.profile_id]!.missing_columns) > 0"
            class="cloud-schema-diff"
          >
            {{
              t('cloud_db.schema_missing_columns', {
                count: countSchemaIssues(schemaStates[profile.profile_id]!.missing_columns),
              })
            }}
          </div>
          <div
            v-if="countSchemaIssues(schemaStates[profile.profile_id]!.missing_indexes) > 0"
            class="cloud-schema-diff"
          >
            {{
              t('cloud_db.schema_missing_indexes', {
                count: countSchemaIssues(schemaStates[profile.profile_id]!.missing_indexes),
              })
            }}
          </div>

          <div v-if="schemaStates[profile.profile_id]!.error" class="cloud-diag-error">
            {{ schemaStates[profile.profile_id]!.error }}
          </div>
        </div>

        <div
          v-if="migrateStates[profile.profile_id]"
          class="cloud-diag-panel"
          :class="migrateStates[profile.profile_id]!.ok ? 'ok' : 'fail'"
          :data-testid="`migrate-status-${profile.profile_id}`"
        >
          <div class="cloud-diag-header">
            <div class="cloud-diag-title">
              <span>
                {{
                  migrateStates[profile.profile_id]!.dry_run
                    ? t('cloud_db.migrate_mode_dry_run')
                    : t('cloud_db.migrate_mode_apply')
                }}
              </span>
              <span
                class="cloud-pill"
                :class="migrateStates[profile.profile_id]!.ok ? 'cloud-pill-ok' : 'cloud-pill-fail'"
              >
                {{
                  migrateStates[profile.profile_id]!.ok
                    ? t('cloud_db.migrate_status_ok')
                    : t('cloud_db.migrate_status_fail')
                }}
              </span>
              <span
                v-if="migrateStates[profile.profile_id]!.schema_version"
                class="cloud-pill cloud-pill-code"
              >
                {{ migrateStates[profile.profile_id]!.schema_version }}
              </span>
            </div>
            <span v-if="migrateStates[profile.profile_id]!.checked_at" class="cloud-diag-time">
              {{ migrateStates[profile.profile_id]!.checked_at }}
            </span>
          </div>

          <div
            v-if="(migrateStates[profile.profile_id]!.planned_tables || []).length > 0"
            class="cloud-table-chips"
          >
            <span class="cloud-diag-label">
              {{
                t('cloud_db.planned_tables_label', {
                  count: migrateStates[profile.profile_id]!.planned_tables!.length,
                })
              }}:
            </span>
            <span
              v-for="tbl in migrateStates[profile.profile_id]!.planned_tables"
              :key="`plan-${tbl}`"
              class="cloud-pill cloud-pill-code"
            >
              {{ tbl }}
            </span>
          </div>

          <div
            v-if="(migrateStates[profile.profile_id]!.applied_tables || []).length > 0"
            class="cloud-table-chips"
          >
            <span class="cloud-diag-label">
              {{
                t('cloud_db.applied_tables_label', {
                  count: migrateStates[profile.profile_id]!.applied_tables!.length,
                })
              }}:
            </span>
            <span
              v-for="tbl in migrateStates[profile.profile_id]!.applied_tables"
              :key="`applied-${tbl}`"
              class="cloud-pill cloud-pill-code"
            >
              {{ tbl }}
            </span>
          </div>

          <details
            v-if="(migrateStates[profile.profile_id]!.planned_statements || []).length > 0"
            class="cloud-sql-preview"
          >
            <summary>
              {{
                t('cloud_db.planned_sql_preview', {
                  count: migrateStates[profile.profile_id]!.planned_statements!.length,
                })
              }}
            </summary>
            <pre class="cloud-sql-code">{{ migrateStates[profile.profile_id]!.planned_statements!.join(';\n\n') }}</pre>
          </details>

          <div
            v-if="(migrateStates[profile.profile_id]!.explain_checks || []).length > 0"
            class="cloud-explain-box"
          >
            <div class="cloud-explain-title">{{ t('cloud_db.explain_checks_title') }}</div>
            <ul class="cloud-explain-list">
              <li
                v-for="(item, idx) in migrateStates[profile.profile_id]!.explain_checks!.map(formatExplainCheck)"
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

          <div v-if="migrateStates[profile.profile_id]!.error" class="cloud-diag-error">
            {{ migrateStates[profile.profile_id]!.error }}
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped src="./cloudDbPanel.css"></style>
