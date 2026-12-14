<script setup lang="ts">
import { useI18n } from '../../../locales'
import { isForceLocalAllowed, type useCloudDbSync } from './useCloudDbSync'

const props = defineProps<{
  ctx: ReturnType<typeof useCloudDbSync>
}>()

const { conflictNotes } = props.ctx
const { t } = useI18n()
</script>

<template>
  <div class="cloud-tab-body">
    <section class="p-card cloud-sync-card">
      <div class="cloud-card-head">
        <div>
          <h3 class="cloud-card-title">{{ t('cloud_db.conflicts_tab_outbox_title') }}</h3>
          <p class="cloud-sync-desc">{{ t('cloud_db.conflicts_tab_outbox_desc') }}</p>
        </div>
        <button
          type="button"
          class="p-btn p-btn-outline cloud-btn-sm"
          :disabled="ctx.syncLoading.value"
          @click="ctx.refreshAllSyncState(false)"
        >
          {{ ctx.syncLoading.value ? t('cloud_db.sync_refreshing_btn') : t('cloud_db.sync_refresh_btn') }}
        </button>
      </div>

      <div class="cloud-outbox-grid">
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_pending') }}</span>
          <span class="cloud-outbox-num">{{ ctx.syncStatus.value?.outbox_counts?.pending ?? 0 }}</span>
          <span
            v-if="ctx.syncStatus.value?.by_target"
            class="cloud-outbox-sub"
            data-testid="outbox-split-pending"
          >
            {{
              t('cloud_db.sync_stat_by_target', {
                bacterial: ctx.syncStatus.value?.by_target?.bacterial?.pending ?? 0,
                viral: ctx.syncStatus.value?.by_target?.viral?.pending ?? 0,
              })
            }}
          </span>
        </div>
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_pushed') }}</span>
          <span class="cloud-outbox-num ok">{{ ctx.syncStatus.value?.outbox_counts?.pushed ?? 0 }}</span>
          <span
            v-if="ctx.syncStatus.value?.by_target"
            class="cloud-outbox-sub"
            data-testid="outbox-split-pushed"
          >
            {{
              t('cloud_db.sync_stat_by_target', {
                bacterial: ctx.syncStatus.value?.by_target?.bacterial?.pushed ?? 0,
                viral: ctx.syncStatus.value?.by_target?.viral?.pushed ?? 0,
              })
            }}
          </span>
        </div>
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_conflict') }}</span>
          <div class="cloud-outbox-conflict-row">
            <span class="cloud-outbox-num warn">{{ ctx.syncStatus.value?.outbox_counts?.conflict ?? 0 }}</span>
            <span v-if="ctx.openConflictCount.value > 0" class="cloud-pill cloud-pill-fail">
              {{ t('cloud_db.sync_open_conflicts_badge', { count: ctx.openConflictCount.value }) }}
            </span>
          </div>
          <span
            v-if="ctx.syncStatus.value?.by_target"
            class="cloud-outbox-sub"
            data-testid="outbox-split-conflict"
          >
            {{
              t('cloud_db.sync_stat_by_target', {
                bacterial: ctx.syncStatus.value?.by_target?.bacterial?.conflict ?? 0,
                viral: ctx.syncStatus.value?.by_target?.viral?.conflict ?? 0,
              })
            }}
          </span>
        </div>
        <div class="cloud-outbox-stat">
          <span class="cloud-diag-label">{{ t('cloud_db.sync_stat_failed') }}</span>
          <span class="cloud-outbox-num fail">{{ ctx.syncStatus.value?.outbox_counts?.failed ?? 0 }}</span>
          <span
            v-if="ctx.syncStatus.value?.by_target"
            class="cloud-outbox-sub"
            data-testid="outbox-split-failed"
          >
            {{
              t('cloud_db.sync_stat_by_target', {
                bacterial: ctx.syncStatus.value?.by_target?.bacterial?.failed ?? 0,
                viral: ctx.syncStatus.value?.by_target?.viral?.failed ?? 0,
              })
            }}
          </span>
        </div>
      </div>
    </section>

    <section class="p-card cloud-sync-card" data-testid="pull-cursors-section">
      <div class="cloud-card-head">
        <div>
          <h3 class="cloud-card-title">{{ t('cloud_db.cursors_title') }}</h3>
          <p class="cloud-sync-desc">{{ t('cloud_db.cursors_desc') }}</p>
        </div>
      </div>

      <div v-if="(ctx.pullStatus.value?.cursors || []).length === 0" class="cloud-empty-watermark">
        {{ t('cloud_db.cursors_empty') }}
      </div>

      <div v-else class="cloud-sync-table-wrap">
        <table class="cloud-sync-table" data-testid="pull-cursors-table">
          <thead>
            <tr>
              <th>{{ t('cloud_db.sync_col_target') }}</th>
              <th>{{ t('cloud_db.sync_col_table') }}</th>
              <th>{{ t('cloud_db.cursors_col_ts') }}</th>
              <th>{{ t('cloud_db.cursors_col_pk') }}</th>
              <th>{{ t('cloud_db.cursors_col_inflight') }}</th>
              <th>{{ t('cloud_db.cursors_col_rows') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="cursor in ctx.pullStatus.value?.cursors || []"
              :key="`cur-${cursor.db_target}-${cursor.table_name}`"
            >
              <td>{{ cursor.db_target }}</td>
              <td><span class="cloud-pill cloud-pill-code">{{ cursor.table_name }}</span></td>
              <td><span class="cloud-pill cloud-pill-code">{{ cursor.last_cursor_ts || '-' }}</span></td>
              <td><span class="cloud-pill cloud-pill-code">{{ cursor.last_cursor_pk || '-' }}</span></td>
              <td>
                <span
                  class="cloud-pill"
                  :class="
                    cursor.in_flight_active || cursor.in_flight_upper_bound_ts
                      ? 'cloud-pill-warn'
                      : 'cloud-pill-ok'
                  "
                >
                  {{
                    cursor.in_flight_active || cursor.in_flight_upper_bound_ts
                      ? t('cloud_db.cursors_inflight_yes')
                      : t('cloud_db.cursors_inflight_no')
                  }}
                </span>
              </td>
              <td>{{ cursor.last_pulled_rows ?? 0 }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="p-card cloud-sync-card">
      <div class="cloud-card-head">
        <div>
          <h3 class="cloud-card-title">{{ t('cloud_db.sync_conflicts_title') }}</h3>
          <p class="cloud-sync-desc">{{ t('cloud_db.conflicts_resolve_desc') }}</p>
        </div>
      </div>

      <div
        v-if="ctx.openConflicts.value.length === 0 && ctx.syncReviewRows.value.length === 0"
        class="cloud-empty-watermark"
      >
        {{ t('cloud_db.conflicts_empty') }}
      </div>

      <div
        v-if="ctx.syncReviewRows.value.length > 0"
        class="cloud-sync-conflicts-box"
        data-testid="sync-conflicts-panel"
      >
        <div v-if="ctx.openConflicts.value.length > 0" class="cloud-conflict-cards">
          <article
            v-for="conflict in ctx.openConflicts.value"
            :key="conflict.conflict_id"
            class="cloud-conflict-item-card"
            :data-testid="`conflict-item-${conflict.conflict_id}`"
          >
            <div class="cloud-diag-header">
              <div class="cloud-diag-title">
                <span class="cloud-pill cloud-pill-code">{{ conflict.db_target }}</span>
                <span class="cloud-pill cloud-pill-code">{{ conflict.table_name }}</span>
                <span class="cloud-pill cloud-pill-code">{{ conflict.entity_id }}</span>
                <span class="cloud-pill cloud-pill-warn">{{ conflict.conflict_type }}</span>
              </div>
              <span class="cloud-diag-time">{{ conflict.created_at }}</span>
            </div>

            <p class="cloud-conflict-message">{{ conflict.message }}</p>

            <div class="cloud-conflict-versions">
              <span class="cloud-pill cloud-pill-code">
                {{ t('cloud_db.conflict_local_ver') }}: {{ conflict.local_sync_version ?? '-' }}
              </span>
              <span class="cloud-pill cloud-pill-code">
                {{ t('cloud_db.conflict_remote_ver') }}: {{ conflict.remote_sync_version ?? '-' }}
              </span>
            </div>

            <div class="cloud-conflict-resolve-row">
              <label :for="`conflict-note-${conflict.conflict_id}`" class="sr-only">
                {{ t('cloud_db.conflict_note_label') }}
              </label>
              <input
                :id="`conflict-note-${conflict.conflict_id}`"
                v-model="conflictNotes[conflict.conflict_id]"
                type="text"
                class="p-input cloud-conflict-note-input"
                :data-testid="`conflict-note-${conflict.conflict_id}`"
                :placeholder="t('cloud_db.conflict_note_placeholder')"
              />
              <button
                type="button"
                class="p-btn p-btn-primary cloud-btn-sm"
                :data-testid="`conflict-adopt-${conflict.conflict_id}`"
                :disabled="Boolean(ctx.resolvingConflictIds[conflict.conflict_id])"
                @click="ctx.resolveConflict(conflict, 'adopt_cloud')"
              >
                {{ t('cloud_db.conflict_btn_adopt') }}
              </button>
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                :data-testid="`conflict-force-${conflict.conflict_id}`"
                :disabled="
                  Boolean(ctx.resolvingConflictIds[conflict.conflict_id]) ||
                  !isForceLocalAllowed(conflict)
                "
                :title="
                  isForceLocalAllowed(conflict)
                    ? t('cloud_db.conflict_btn_force')
                    : t('cloud_db.conflict_force_blocked_msg')
                "
                @click="ctx.resolveConflict(conflict, 'force_local')"
              >
                {{ t('cloud_db.conflict_btn_force') }}
              </button>
              <button
                type="button"
                class="p-btn p-btn-outline cloud-btn-sm"
                :data-testid="`conflict-dismiss-${conflict.conflict_id}`"
                :disabled="Boolean(ctx.resolvingConflictIds[conflict.conflict_id])"
                @click="ctx.resolveConflict(conflict, 'dismiss')"
              >
                {{ t('cloud_db.conflict_btn_dismiss') }}
              </button>
            </div>

            <div v-if="!isForceLocalAllowed(conflict)" class="cloud-sync-hint">
              {{ t('cloud_db.conflict_force_blocked_msg') }}
            </div>
          </article>
        </div>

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
              <tr v-for="item in ctx.syncReviewRows.value" :key="item.key">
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
  </div>
</template>

<style scoped src="../cloudDbPanel.css"></style>
