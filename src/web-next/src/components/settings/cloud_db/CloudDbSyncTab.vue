<script setup lang="ts">
import { computed } from 'vue'
import type { CloudDbProfileId, CloudDbShadowTableDiff } from '../../../bridge/domains/cloudDb'
import { useI18n } from '../../../locales'
import { normalizePushBreakdown, type useCloudDbSync } from './useCloudDbSync'

const props = defineProps<{
  ctx: ReturnType<typeof useCloudDbSync>
}>()

const { operatorName, policyDraft } = props.ctx
const { t } = useI18n()

const syncTargets: Array<{ id: CloudDbProfileId; titleKey: string }> = [
  { id: 'bacterial', titleKey: 'cloud_db.sync_target_bacterial' },
  { id: 'viral', titleKey: 'cloud_db.sync_target_viral' },
]

const sortedShadowComparisonRows = computed<Array<{ tableName: string; diff: CloudDbShadowTableDiff }>>(() => {
  const tables = props.ctx.lastPullResult.value?.shadow_comparison?.tables
  if (!tables) return []
  return Object.entries(tables)
    .map(([tableName, diff]) => ({ tableName, diff }))
    .sort((a, b) => {
      if (a.diff.matched !== b.diff.matched) return a.diff.matched ? 1 : -1
      const aEmpty = (a.diff.shadow_count ?? 0) === 0 && (a.diff.prod_count ?? 0) === 0
      const bEmpty = (b.diff.shadow_count ?? 0) === 0 && (b.diff.prod_count ?? 0) === 0
      if (aEmpty !== bEmpty) return aEmpty ? 1 : -1
      return a.tableName.localeCompare(b.tableName)
    })
})

function formatCompareMethodLabel(method?: string): string {
  switch (method) {
    case 'watermark_fast_path':
      return t('cloud_db.pull_method_l0')
    case 'incremental_window':
      return t('cloud_db.pull_method_l1')
    case 'table_hash_matched':
      return t('cloud_db.pull_method_l2')
    case 'pk_range_diff':
      return t('cloud_db.pull_method_l3')
    default:
      return ''
  }
}

function formatPullTargetModeLabel(mode?: string): string {
  return mode === 'production'
    ? t('cloud_db.pull_mode_production')
    : t('cloud_db.pull_mode_readonly')
}

function resolvePullProfileId(raw?: string): CloudDbProfileId | null {
  if (raw === 'bacterial' || raw === 'viral') return raw
  return null
}

function handleHealLastPullDiff(): void {
  const pid = resolvePullProfileId(props.ctx.lastPullResult.value?.profile_id)
  if (!pid) return
  void props.ctx.reconcileHashes(pid)
}

function enableBidirectionalAutoSync(): void {
  policyDraft.auto_sync_enabled = true
  policyDraft.target_mode = 'production'
  policyDraft.daily_reconcile_enabled = true
  void props.ctx.saveSyncPolicy()
}
</script>

<template>
  <div class="cloud-tab-body">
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
          :disabled="ctx.syncLoading.value || ctx.syncToggling.value"
          @click="ctx.refreshAllSyncState(false)"
        >
          {{ ctx.syncLoading.value ? t('cloud_db.sync_refreshing_btn') : t('cloud_db.sync_refresh_btn') }}
        </button>
      </div>

      <div class="cloud-sync-switch-bar">
        <div class="cloud-sync-switch-meta">
          <span class="cloud-sync-switch-label">{{ t('cloud_db.sync_switch_label') }}</span>
          <span
            class="cloud-pill"
            :class="ctx.syncStatus.value?.sync_enabled ? 'cloud-pill-ok' : 'cloud-pill-warn'"
          >
            {{
              ctx.syncStatus.value?.sync_enabled
                ? t('cloud_db.sync_switch_on')
                : t('cloud_db.sync_switch_off')
            }}
          </span>
          <span class="cloud-pill cloud-pill-code">
            {{ t('cloud_db.sync_device_id') }}: {{ ctx.syncStatus.value?.device_id || '-' }}
          </span>
        </div>
        <button
          type="button"
          class="p-btn cloud-btn-sm"
          :class="ctx.syncStatus.value?.sync_enabled ? 'p-btn-outline' : 'p-btn-primary'"
          data-testid="sync-toggle-btn"
          :disabled="ctx.syncToggling.value || ctx.syncLoading.value"
          @click="ctx.toggleSyncEnabled()"
        >
          {{
            ctx.syncToggling.value
              ? t('cloud_db.sync_toggling_btn')
              : ctx.syncStatus.value?.sync_enabled
                ? t('cloud_db.sync_toggle_disable_btn')
                : t('cloud_db.sync_toggle_enable_btn')
          }}
        </button>
      </div>

      <div class="cloud-sync-switch-bar">
        <div class="cloud-sync-switch-meta">
          <span class="cloud-sync-switch-label">{{ t('cloud_db.readonly_label') }}</span>
          <span
            class="cloud-pill"
            :class="ctx.readOnlyMode.value ? 'cloud-pill-fail' : 'cloud-pill-ok'"
          >
            {{
              ctx.readOnlyMode.value
                ? t('cloud_db.readonly_on_badge')
                : t('cloud_db.readonly_off_badge')
            }}
          </span>
        </div>
        <div class="cloud-operator-inline">
          <label for="cloud-sync-operator-input" class="cloud-operator-label">
            {{ t('cloud_db.operator_label') }}
          </label>
          <input
            id="cloud-sync-operator-input"
            v-model="operatorName"
            type="text"
            class="p-input cloud-operator-input"
            data-testid="sync-operator-input"
            :placeholder="t('cloud_db.operator_placeholder')"
          />
          <button
            type="button"
            class="p-btn p-btn-outline cloud-btn-sm"
            data-testid="sync-operator-save-btn"
            :disabled="ctx.policySaving.value"
            @click="ctx.saveOperatorName()"
          >
            {{ t('cloud_db.operator_save_btn') }}
          </button>
          <button
            type="button"
            class="p-btn cloud-btn-sm"
            :class="ctx.readOnlyMode.value ? 'p-btn-primary' : 'p-btn-outline'"
            data-testid="sync-readonly-toggle-btn"
            :disabled="ctx.policySaving.value"
            @click="ctx.toggleReadOnlyMode()"
          >
            {{
              ctx.readOnlyMode.value
                ? t('cloud_db.readonly_disable_btn')
                : t('cloud_db.readonly_enable_btn')
            }}
          </button>
        </div>
      </div>

      <div
        v-if="ctx.readOnlyMode.value"
        class="cloud-sys-warning"
        data-testid="sync-readonly-banner"
      >
        <span>{{ t('cloud_db.readonly_push_blocked_hint') }}</span>
      </div>

      <div class="cloud-sync-targets">
        <div v-for="target in syncTargets" :key="target.id" class="cloud-sync-target-card">
          <div class="cloud-sync-target-head">
            <div class="cloud-sync-target-title">{{ t(target.titleKey) }}</div>
            <div class="cloud-sync-primary-actions">
              <button
                type="button"
                class="p-btn p-btn-primary cloud-btn-sm"
                :data-testid="`sync-push-${target.id}`"
                :disabled="!ctx.syncStatus.value?.sync_enabled || ctx.readOnlyMode.value || Boolean(ctx.pushingIds[target.id])"
                @click="ctx.pushOutbox(target.id, false)"
              >
                {{ ctx.pushingIds[target.id] ? t('cloud_db.sync_pushing_btn') : t('cloud_db.sync_push_btn') }}
              </button>
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                :data-testid="`sync-pull-prod-${target.id}`"
                :disabled="Boolean(ctx.pullingIds[target.id])"
                @click="ctx.pullToLocal(target.id, { target_mode: 'production' })"
              >
                {{ ctx.pullingIds[target.id] ? t('cloud_db.pull_prod_running_btn') : t('cloud_db.pull_prod_btn') }}
              </button>
            </div>
          </div>

          <details
            class="cloud-sync-tools-details"
            :data-testid="`sync-tools-details-${target.id}`"
          >
            <summary class="cloud-sync-tools-summary">
              {{ t('cloud_db.sync_tools_summary') }}
            </summary>
            <div class="cloud-sync-tools-list">
              <div class="cloud-sync-tool-row">
                <button
                  type="button"
                  class="p-btn p-btn-outline cloud-btn-xs"
                  :data-testid="`sync-pull-shadow-${target.id}`"
                  :disabled="Boolean(ctx.pullingIds[target.id])"
                  @click="ctx.pullToLocal(target.id, { target_mode: 'shadow' })"
                >
                  {{ ctx.pullingIds[target.id] ? t('cloud_db.pulling_btn') : t('cloud_db.pull_shadow_btn') }}
                </button>
                <span class="cloud-sync-tool-desc">{{ t('cloud_db.sync_tool_diff_desc') }}</span>
              </div>

              <div class="cloud-sync-tool-row">
                <button
                  type="button"
                  class="p-btn p-btn-outline cloud-btn-xs"
                  :data-testid="`sync-dry-run-${target.id}`"
                  :disabled="Boolean(ctx.pushingIds[target.id])"
                  @click="ctx.pushOutbox(target.id, true)"
                >
                  {{ ctx.pushingIds[target.id] ? t('cloud_db.sync_pushing_btn') : t('cloud_db.sync_dry_run_btn') }}
                </button>
                <span class="cloud-sync-tool-desc">{{ t('cloud_db.sync_tool_preview_desc') }}</span>
              </div>

              <div class="cloud-sync-tool-row">
                <button
                  type="button"
                  class="p-btn p-btn-outline cloud-btn-xs"
                  :data-testid="`sync-reconcile-${target.id}`"
                  :disabled="Boolean(ctx.reconcilingIds[target.id])"
                  @click="ctx.reconcileHashes(target.id)"
                >
                  {{ ctx.reconcilingIds[target.id] ? t('cloud_db.reconciling_btn') : t('cloud_db.reconcile_btn') }}
                </button>
                <span class="cloud-sync-tool-desc">{{ t('cloud_db.sync_tool_reconcile_desc') }}</span>
              </div>

              <div class="cloud-sync-tool-row">
                <button
                  type="button"
                  class="p-btn p-btn-outline cloud-btn-xs"
                  :data-testid="`sync-preflight-${target.id}`"
                  :disabled="Boolean(ctx.preflightingIds[target.id])"
                  @click="ctx.preflightMerge(target.id)"
                >
                  {{ ctx.preflightingIds[target.id] ? t('cloud_db.preflighting_btn') : t('cloud_db.preflight_btn') }}
                </button>
                <span class="cloud-sync-tool-desc">{{ t('cloud_db.sync_tool_preflight_desc') }}</span>
              </div>
            </div>
          </details>
        </div>
      </div>

      <div v-if="!ctx.syncStatus.value?.sync_enabled" class="cloud-sync-hint">
        {{ t('cloud_db.sync_push_disabled_hint') }}
      </div>

      <div
        v-if="
          ctx.pushProgress.value &&
          (ctx.pushingIds[ctx.pushProgress.value.profile_id] ||
            ctx.pushProgress.value.stage === 'pushing' ||
            ctx.pushProgress.value.stage === 'scanning')
        "
        class="cloud-sync-progress-box"
        data-testid="sync-push-progress"
      >
        <div class="cloud-sync-progress-head">
          <div class="cloud-sync-progress-meta">
            <span class="cloud-sync-progress-title">{{ t('cloud_db.sync_progress_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.pushProgress.value.profile_id }}</span>
            <span class="cloud-pill cloud-pill-code">
              {{
                ctx.pushProgress.value.stage === 'scanning'
                  ? t('cloud_db.sync_progress_scanning')
                  : ctx.pushProgress.value.stage === 'done'
                    ? t('cloud_db.sync_progress_done')
                    : t('cloud_db.sync_progress_pushing')
              }}
            </span>
            <span v-if="ctx.pushProgress.value.current_table" class="cloud-pill cloud-pill-code">
              {{ ctx.pushProgress.value.current_table }}
            </span>
          </div>
          <span class="cloud-sync-progress-pct">{{ ctx.pushProgress.value.percent }}%</span>
        </div>
        <div
          class="cloud-sync-progress-track"
          :class="{ 'is-active': ctx.pushProgress.value.stage === 'scanning' || ctx.pushProgress.value.stage === 'pushing' }"
        >
          <div
            class="cloud-sync-progress-bar"
            :class="{ 'is-active': ctx.pushProgress.value.stage === 'scanning' || ctx.pushProgress.value.stage === 'pushing' }"
            :style="{ width: `${Math.min(100, Math.max(0, ctx.pushProgress.value.percent))}%` }"
          ></div>
        </div>
        <div class="cloud-sync-progress-foot">
          <span>
            {{ t('cloud_db.sync_progress_rows') }}:
            <strong>{{ ctx.pushProgress.value.processed_rows }} / {{ ctx.pushProgress.value.total_rows }}</strong>
          </span>
          <span>
            {{ t('cloud_db.sync_progress_elapsed') }}:
            <strong>{{ ctx.pushProgress.value.elapsed_sec.toFixed(1) }}s</strong>
          </span>
        </div>
      </div>

      <div
        v-if="
          ctx.pullProgress.value &&
          (ctx.pullingIds[ctx.pullProgress.value.profile_id] ||
            ctx.pullProgress.value.stage === 'pulling' ||
            ctx.pullProgress.value.stage === 'scanning')
        "
        class="cloud-sync-progress-box"
        data-testid="sync-pull-progress"
      >
        <div class="cloud-sync-progress-head">
          <div class="cloud-sync-progress-meta">
            <span class="cloud-sync-progress-title">{{ t('cloud_db.pull_progress_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.pullProgress.value.profile_id }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.pullProgress.value.target_mode }}</span>
            <span v-if="ctx.pullProgress.value.current_table" class="cloud-pill cloud-pill-code">
              {{ ctx.pullProgress.value.current_table }}
            </span>
          </div>
          <span class="cloud-sync-progress-pct">{{ ctx.pullProgress.value.percent }}%</span>
        </div>
        <div
          class="cloud-sync-progress-track"
          :class="{ 'is-active': ctx.pullProgress.value.stage === 'scanning' || ctx.pullProgress.value.stage === 'pulling' }"
        >
          <div
            class="cloud-sync-progress-bar"
            :class="{ 'is-active': ctx.pullProgress.value.stage === 'scanning' || ctx.pullProgress.value.stage === 'pulling' }"
            :style="{ width: `${Math.min(100, Math.max(0, ctx.pullProgress.value.percent))}%` }"
          ></div>
        </div>
        <div class="cloud-sync-progress-foot">
          <span>
            {{ t('cloud_db.pull_progress_tables') }}:
            <strong>{{ ctx.pullProgress.value.completed_tables }} / {{ ctx.pullProgress.value.total_tables }}</strong>
            · {{ t('cloud_db.pull_metric_pulled') }}:
            <strong>{{ ctx.pullProgress.value.pulled_count }}</strong>
          </span>
          <span>
            {{ t('cloud_db.sync_progress_elapsed') }}:
            <strong>{{ ctx.pullProgress.value.elapsed_sec.toFixed(1) }}s</strong>
          </span>
        </div>
      </div>

      <div
        v-if="ctx.lastPushResult.value"
        class="cloud-diag-panel"
        :class="ctx.lastPushResult.value.ok ? 'ok' : 'fail'"
        data-testid="sync-push-summary"
      >
        <div class="cloud-diag-header">
          <div class="cloud-diag-title">
            <span>{{ t('cloud_db.sync_summary_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.lastPushResult.value.profile_id }}</span>
            <span class="cloud-pill cloud-pill-code">
              {{ ctx.lastPushResult.value.dry_run ? t('cloud_db.sync_mode_dry_run') : t('cloud_db.sync_mode_live') }}
            </span>
            <span class="cloud-pill" :class="ctx.lastPushResult.value.ok ? 'cloud-pill-ok' : 'cloud-pill-fail'">
              {{ ctx.lastPushResult.value.ok ? t('cloud_db.sync_result_ok') : t('cloud_db.sync_result_fail') }}
            </span>
          </div>
          <span v-if="ctx.lastPushResult.value.checked_at" class="cloud-diag-time">
            {{ ctx.lastPushResult.value.checked_at }}
          </span>
        </div>

        <div class="cloud-sync-metrics">
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_planned') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPushResult.value.planned_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_pushed') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPushResult.value.pushed_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_idempotent') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPushResult.value.idempotent_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_conflict') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPushResult.value.conflict_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_degraded') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPushResult.value.degraded_sequences ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_blocked') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPushResult.value.blocked_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_reconnect') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPushResult.value.reconnect_count ?? 0 }}</span>
          </div>
        </div>

        <div v-if="normalizePushBreakdown(ctx.lastPushResult.value).length > 0" class="cloud-explain-box">
          <div class="cloud-explain-title">{{ t('cloud_db.sync_breakdown_title') }}</div>
          <ul class="cloud-explain-list">
            <li
              v-for="row in normalizePushBreakdown(ctx.lastPushResult.value)"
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

        <div v-if="ctx.lastPushResult.value.error" class="cloud-diag-error">
          {{ ctx.lastPushResult.value.error }}
        </div>
      </div>

      <div
        v-if="ctx.lastPullResult.value"
        class="cloud-diag-panel"
        :class="ctx.lastPullResult.value.ok ? 'ok' : 'fail'"
        data-testid="sync-pull-summary"
      >
        <div class="cloud-diag-header">
          <div class="cloud-diag-title">
            <span>{{ t('cloud_db.pull_summary_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.lastPullResult.value.profile_id }}</span>
            <span class="cloud-pill cloud-pill-code">
              {{ formatPullTargetModeLabel(ctx.lastPullResult.value.target_mode) }}
            </span>
            <span
              v-if="ctx.lastPullResult.value.compare_mode === 'three_tier_indexed'"
              class="cloud-pill cloud-pill-info"
            >
              {{ t('cloud_db.pull_mode_indexed') }}
            </span>
            <span
              v-if="ctx.lastPullResult.value.shadow_comparison"
              class="cloud-pill"
              :class="ctx.lastPullResult.value.shadow_comparison.matched ? 'cloud-pill-ok' : 'cloud-pill-warn'"
            >
              {{
                ctx.lastPullResult.value.shadow_comparison.matched
                  ? t('cloud_db.pull_shadow_matched')
                  : t('cloud_db.pull_shadow_diff')
              }}
            </span>
          </div>
          <div class="cloud-diag-header-right">
            <button
              v-if="
                ctx.lastPullResult.value.shadow_comparison &&
                !ctx.lastPullResult.value.shadow_comparison.matched &&
                resolvePullProfileId(ctx.lastPullResult.value.profile_id)
              "
              type="button"
              class="p-btn p-btn-primary cloud-btn-xs"
              data-testid="sync-diff-heal-btn"
              :disabled="Boolean(ctx.reconcilingIds[ctx.lastPullResult.value.profile_id])"
              @click="handleHealLastPullDiff()"
            >
              {{
                ctx.reconcilingIds[ctx.lastPullResult.value.profile_id]
                  ? t('cloud_db.reconciling_btn')
                  : t('cloud_db.sync_diff_heal_btn')
              }}
            </button>
            <span v-if="ctx.lastPullResult.value.upper_bound_ts" class="cloud-diag-time">
              {{ ctx.lastPullResult.value.upper_bound_ts }}
            </span>
          </div>
        </div>

        <div class="cloud-sync-metrics">
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.pull_metric_pulled') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPullResult.value.pulled_count ?? 0 }}</span>
          </div>
          <div v-if="ctx.lastPullResult.value.hash_stats" class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.pull_metric_skipped_rows') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPullResult.value.hash_stats.skipped_rows ?? 0 }}</span>
          </div>
          <div v-if="ctx.lastPullResult.value.hash_stats" class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.pull_metric_diff_buckets') }}</span>
            <span class="cloud-diag-value">
              {{ ctx.lastPullResult.value.hash_stats.diff_buckets ?? 0 }} /
              {{ ctx.lastPullResult.value.hash_stats.buckets_scanned ?? 0 }}
            </span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.pull_metric_deleted') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPullResult.value.deleted_count ?? 0 }}</span>
          </div>
          <div v-if="ctx.lastPullResult.value.elapsed_sec != null" class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.pull_metric_elapsed') }}</span>
            <span class="cloud-diag-value">{{ Number(ctx.lastPullResult.value.elapsed_sec).toFixed(2) }}s</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.sync_metric_reconnect') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPullResult.value.reconnect_count ?? 0 }}</span>
          </div>
        </div>

        <div v-if="sortedShadowComparisonRows.length > 0" class="cloud-explain-box">
          <div class="cloud-explain-title">{{ t('cloud_db.pull_shadow_table_diff_title') }}</div>
          <ul class="cloud-explain-list">
            <li
              v-for="item in sortedShadowComparisonRows"
              :key="`pull-diff-${item.tableName}`"
              class="cloud-explain-item"
              :class="{ 'is-empty-table': item.diff.shadow_count === 0 && item.diff.prod_count === 0 && item.diff.matched }"
            >
              <span class="cloud-explain-name">{{ item.tableName }}</span>
              <span class="cloud-explain-badges">
                <span
                  v-if="formatCompareMethodLabel(item.diff.compare_method)"
                  class="cloud-pill cloud-pill-info"
                >
                  {{ formatCompareMethodLabel(item.diff.compare_method) }}
                </span>
                <span class="cloud-pill cloud-pill-code">
                  {{ item.diff.shadow_count }} / {{ item.diff.prod_count }}
                </span>
                <span class="cloud-pill" :class="item.diff.matched ? 'cloud-pill-ok' : 'cloud-pill-warn'">
                  {{ item.diff.matched ? t('cloud_db.audit_item_ok') : t('cloud_db.pull_shadow_diff') }}
                </span>
              </span>
            </li>
          </ul>
        </div>

        <div v-if="ctx.lastPullResult.value.error" class="cloud-diag-error">
          {{ ctx.lastPullResult.value.error }}
        </div>
      </div>

      <div
        v-if="ctx.lastReconcileResult.value"
        class="cloud-diag-panel"
        :class="ctx.lastReconcileResult.value.ok ? 'ok' : 'fail'"
        data-testid="sync-reconcile-summary"
      >
        <div class="cloud-diag-header">
          <div class="cloud-diag-title">
            <span>{{ t('cloud_db.reconcile_summary_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.lastReconcileResult.value.profile_id }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.lastReconcileResult.value.target_mode || 'shadow' }}</span>
          </div>
          <span v-if="ctx.lastReconcileResult.value.checked_at" class="cloud-diag-time">
            {{ ctx.lastReconcileResult.value.checked_at }}
          </span>
        </div>
        <div class="cloud-sync-metrics">
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.reconcile_cloud_rows') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastReconcileResult.value.total_cloud_rows ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.reconcile_local_rows') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastReconcileResult.value.total_local_rows ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.reconcile_drift_count') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastReconcileResult.value.drift_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.reconcile_healed_count') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastReconcileResult.value.healed_count ?? 0 }}</span>
          </div>
        </div>
        <div v-if="ctx.lastReconcileResult.value.error" class="cloud-diag-error">
          {{ ctx.lastReconcileResult.value.error }}
        </div>
      </div>

      <div
        v-if="ctx.lastPreflightResult.value"
        class="cloud-diag-panel"
        :class="
          (ctx.lastPreflightResult.value.same_code_diff_id_conflicts?.length ?? 0) > 0
            ? 'fail'
            : ctx.lastPreflightResult.value.ok
              ? 'ok'
              : 'fail'
        "
        data-testid="sync-preflight-summary"
      >
        <div class="cloud-diag-header">
          <div class="cloud-diag-title">
            <span>{{ t('cloud_db.preflight_summary_title') }}</span>
            <span class="cloud-pill cloud-pill-code">{{ ctx.lastPreflightResult.value.profile_id }}</span>
            <span v-if="ctx.lastPreflightResult.value.recommended_action" class="cloud-pill cloud-pill-info">
              {{ ctx.lastPreflightResult.value.recommended_action }}
            </span>
          </div>
          <span v-if="ctx.lastPreflightResult.value.checked_at" class="cloud-diag-time">
            {{ ctx.lastPreflightResult.value.checked_at }}
          </span>
        </div>

        <div class="cloud-sync-metrics">
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.preflight_local_count') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPreflightResult.value.local_sample_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.preflight_cloud_count') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPreflightResult.value.cloud_active_sample_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.preflight_only_local') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPreflightResult.value.only_local_count ?? 0 }}</span>
          </div>
          <div class="cloud-diag-item">
            <span class="cloud-diag-label">{{ t('cloud_db.preflight_only_cloud') }}</span>
            <span class="cloud-diag-value">{{ ctx.lastPreflightResult.value.only_cloud_count ?? 0 }}</span>
          </div>
        </div>

        <p v-if="ctx.lastPreflightResult.value.recommendation_reason" class="cloud-sync-desc">
          {{ ctx.lastPreflightResult.value.recommendation_reason }}
        </p>

        <ul
          v-if="(ctx.lastPreflightResult.value.same_code_diff_id_conflicts || []).length > 0"
          class="cloud-explain-list"
        >
          <li
            v-for="item in ctx.lastPreflightResult.value.same_code_diff_id_conflicts"
            :key="`pref-${item.sample_code}-${item.local_id}`"
            class="cloud-explain-item"
          >
            <span class="cloud-explain-name">{{ item.sample_code }}</span>
            <span class="cloud-explain-badges">
              <span class="cloud-pill cloud-pill-code">local: {{ item.local_id }}</span>
              <span class="cloud-pill cloud-pill-fail">cloud: {{ item.cloud_id }}</span>
            </span>
          </li>
        </ul>

        <div v-if="ctx.lastPreflightResult.value.error" class="cloud-diag-error">
          {{ ctx.lastPreflightResult.value.error }}
        </div>
      </div>
    </section>

    <section class="p-card cloud-sync-card" data-testid="sync-scheduler-card">
      <div class="cloud-card-head">
        <div>
          <h3 class="cloud-card-title">{{ t('cloud_db.scheduler_title') }}</h3>
          <p class="cloud-sync-desc">{{ t('cloud_db.scheduler_desc') }}</p>
        </div>
        <div class="cloud-header-actions">
          <button
            type="button"
            class="p-btn p-btn-outline cloud-btn-sm"
            data-testid="scheduler-pause-btn"
            :disabled="ctx.schedulerControlling.value || ctx.schedulerStatus.value?.paused"
            @click="ctx.controlScheduler('pause')"
          >
            {{ t('cloud_db.scheduler_pause_btn') }}
          </button>
          <button
            type="button"
            class="p-btn p-btn-outline cloud-btn-sm"
            data-testid="scheduler-resume-btn"
            :disabled="ctx.schedulerControlling.value || !ctx.schedulerStatus.value?.paused"
            @click="ctx.controlScheduler('resume')"
          >
            {{ t('cloud_db.scheduler_resume_btn') }}
          </button>
          <button
            type="button"
            class="p-btn p-btn-primary cloud-btn-sm"
            data-testid="scheduler-trigger-btn"
            :disabled="ctx.schedulerControlling.value"
            @click="ctx.controlScheduler('trigger_now')"
          >
            {{ t('cloud_db.scheduler_trigger_btn') }}
          </button>
        </div>
      </div>

      <div class="cloud-scheduler-status-strip">
        <span
          class="cloud-pill"
          :class="ctx.schedulerStatus.value?.running ? 'cloud-pill-ok' : 'cloud-pill-warn'"
        >
          {{
            ctx.schedulerStatus.value?.running
              ? t('cloud_db.scheduler_running')
              : t('cloud_db.scheduler_stopped')
          }}
        </span>
        <span
          class="cloud-pill"
          :class="ctx.schedulerStatus.value?.paused ? 'cloud-pill-warn' : 'cloud-pill-ok'"
        >
          {{
            ctx.schedulerStatus.value?.paused
              ? t('cloud_db.scheduler_paused')
              : t('cloud_db.scheduler_active')
          }}
        </span>
        <span class="cloud-pill cloud-pill-code">
          {{ t('cloud_db.scheduler_backoff_interval') }}:
          {{ ctx.schedulerStatus.value?.current_pull_interval_sec ?? ctx.policyDraft.pull_min_interval_sec }}s
        </span>
        <span class="cloud-pill cloud-pill-code">
          {{ t('cloud_db.scheduler_last_push') }}: {{ ctx.schedulerStatus.value?.last_push_at || '-' }}
        </span>
        <span class="cloud-pill cloud-pill-code">
          {{ t('cloud_db.scheduler_last_pull') }}: {{ ctx.schedulerStatus.value?.last_pull_at || '-' }}
        </span>
        <span class="cloud-pill cloud-pill-code">
          {{ t('cloud_db.scheduler_last_reconcile') }}: {{ ctx.schedulerStatus.value?.last_reconcile_at || '-' }}
        </span>
      </div>

      <div class="cloud-form-grid">
        <div class="cloud-form-field cloud-checkbox-field">
          <label class="cloud-checkbox-inline">
            <input
              v-model="policyDraft.auto_sync_enabled"
              type="checkbox"
              data-testid="policy-auto-sync-checkbox"
            />
            <span>{{ t('cloud_db.policy_auto_sync') }}</span>
          </label>
        </div>

        <div class="cloud-form-field cloud-checkbox-field">
          <label class="cloud-checkbox-inline">
            <input
              v-model="policyDraft.daily_reconcile_enabled"
              type="checkbox"
              data-testid="policy-daily-reconcile-checkbox"
            />
            <span>{{ t('cloud_db.policy_daily_reconcile') }}</span>
          </label>
        </div>

        <div class="cloud-form-field">
          <label for="policy-push-debounce">{{ t('cloud_db.policy_push_debounce') }}</label>
          <input
            id="policy-push-debounce"
            v-model.number="policyDraft.push_debounce_sec"
            type="number"
            min="0.2"
            max="60"
            step="0.5"
            class="p-input"
          />
        </div>

        <div class="cloud-form-field">
          <label for="policy-target-mode">{{ t('cloud_db.policy_target_mode') }}</label>
          <select id="policy-target-mode" v-model="policyDraft.target_mode" class="p-input">
            <option value="shadow">{{ t('cloud_db.target_mode_shadow') }}</option>
            <option value="production">{{ t('cloud_db.target_mode_production') }}</option>
          </select>
        </div>

        <div class="cloud-form-field">
          <label for="policy-pull-min">{{ t('cloud_db.policy_pull_min') }}</label>
          <input
            id="policy-pull-min"
            v-model.number="policyDraft.pull_min_interval_sec"
            type="number"
            min="5"
            max="3600"
            class="p-input"
          />
        </div>

        <div class="cloud-form-field">
          <label for="policy-pull-max">{{ t('cloud_db.policy_pull_max') }}</label>
          <input
            id="policy-pull-max"
            v-model.number="policyDraft.pull_max_interval_sec"
            type="number"
            min="10"
            max="86400"
            class="p-input"
          />
        </div>
      </div>

      <div class="cloud-explain-box" data-testid="sync-auto-guidance">
        <div class="cloud-explain-title">{{ t('cloud_db.auto_sync_guidance_title') }}</div>
        <p class="cloud-sync-desc">{{ t('cloud_db.auto_sync_guidance_desc') }}</p>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          data-testid="sync-enable-bidirectional-btn"
          :disabled="ctx.policySaving.value"
          @click="enableBidirectionalAutoSync"
        >
          {{ t('cloud_db.auto_sync_enable_btn') }}
        </button>
      </div>

      <div class="cloud-card-actions">
        <button
          type="button"
          class="p-btn p-btn-primary cloud-btn-sm"
          data-testid="sync-policy-save-btn"
          :disabled="ctx.policySaving.value"
          @click="ctx.saveSyncPolicy()"
        >
          {{ ctx.policySaving.value ? t('cloud_db.saving_btn') : t('cloud_db.policy_save_btn') }}
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped src="../cloudDbPanel.css"></style>
