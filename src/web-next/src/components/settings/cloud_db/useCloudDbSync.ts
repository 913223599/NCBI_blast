import { computed, reactive, ref, type Ref } from 'vue'
import { getBridge } from '../../../bridge'
import type {
  CloudDbAutoSyncPolicy,
  CloudDbConflictResolution,
  CloudDbPreflightMergeResult,
  CloudDbProfile,
  CloudDbProfileId,
  CloudDbPullPayload,
  CloudDbPullProgressEvent,
  CloudDbPullResult,
  CloudDbPullStatusResult,
  CloudDbPushProgressEvent,
  CloudDbPushResult,
  CloudDbReconcileResult,
  CloudDbSchedulerControlAction,
  CloudDbSchedulerStatus,
  CloudDbSyncConflictItem,
  CloudDbSyncStatusResult,
  CloudDbTargetMode,
} from '../../../bridge/domains/cloudDb'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { createLogger } from '../../../utils/logger'

const logger = createLogger('CloudDbSync')

export interface NormalizedPushBreakdownRow {
  tableName: string
  planned: number
  pushed: number
  idempotent: number
  conflict: number
  blocked: number
}

export interface SyncReviewRow {
  key: string
  dbTarget: string
  tableName: string
  entityId: string
  type: string
  reason: string
}

const DEFAULT_POLICY: CloudDbAutoSyncPolicy = {
  auto_sync_enabled: false,
  push_debounce_sec: 3,
  pull_min_interval_sec: 60,
  pull_max_interval_sec: 300,
  target_mode: 'shadow',
  daily_reconcile_enabled: false,
}

const FORCE_LOCAL_BLOCKED_TYPES = new Set([
  'unique_key_conflict',
  'temp_sample_code_blocked',
  'row_payload_too_large',
])

export function normalizePushBreakdown(
  result: CloudDbPushResult | null
): NormalizedPushBreakdownRow[] {
  const raw = result?.table_breakdown
  if (!raw) return []
  if (Array.isArray(raw)) {
    return raw.map((item, idx) => ({
      tableName: item.table_name || `table_${idx}`,
      planned: item.planned_count ?? item.planned ?? 0,
      pushed: item.pushed_count ?? item.pushed ?? 0,
      idempotent: item.idempotent_count ?? item.idempotent ?? 0,
      conflict: item.conflict_count ?? item.conflict ?? 0,
      blocked: item.blocked_count ?? item.blocked ?? 0,
    }))
  }
  return Object.entries(raw).map(([tableName, val]) => {
    if (typeof val === 'number') {
      return { tableName, planned: val, pushed: 0, idempotent: 0, conflict: 0, blocked: 0 }
    }
    return {
      tableName: val.table_name || tableName,
      planned: val.planned_count ?? val.planned ?? 0,
      pushed: val.pushed_count ?? val.pushed ?? 0,
      idempotent: val.idempotent_count ?? val.idempotent ?? 0,
      conflict: val.conflict_count ?? val.conflict ?? 0,
      blocked: val.blocked_count ?? val.blocked ?? 0,
    }
  })
}

export function isForceLocalAllowed(conflict: CloudDbSyncConflictItem): boolean {
  const ctype = String(conflict.conflict_type || '').trim()
  if (FORCE_LOCAL_BLOCKED_TYPES.has(ctype)) return false
  return ctype === 'version_conflict'
}

export function useCloudDbSync(profilesRef: Ref<CloudDbProfile[]>) {
  const { t } = useI18n()
  const appStore = useAppStore()
  const confirmDialog = useConfirmDialog()

  const syncLoading = ref(false)
  const syncToggling = ref(false)
  const syncStatus = ref<CloudDbSyncStatusResult | null>(null)

  const policyLoading = ref(false)
  const policySaving = ref(false)
  const readOnlyMode = ref(false)
  const operatorName = ref('')
  const policyDraft = reactive<CloudDbAutoSyncPolicy>({ ...DEFAULT_POLICY })

  const schedulerStatus = ref<CloudDbSchedulerStatus | null>(null)
  const schedulerControlling = ref(false)

  const pushingIds = reactive<Record<string, boolean>>({})
  const pushProgress = ref<CloudDbPushProgressEvent | null>(null)
  const lastPushResult = ref<CloudDbPushResult | null>(null)

  const pullingIds = reactive<Record<string, boolean>>({})
  const pullProgress = ref<CloudDbPullProgressEvent | null>(null)
  const lastPullResult = ref<CloudDbPullResult | null>(null)
  const pullStatus = ref<CloudDbPullStatusResult | null>(null)

  const reconcilingIds = reactive<Record<string, boolean>>({})
  const lastReconcileResult = ref<CloudDbReconcileResult | null>(null)

  const preflightingIds = reactive<Record<string, boolean>>({})
  const lastPreflightResult = ref<CloudDbPreflightMergeResult | null>(null)

  const resolvingConflictIds = reactive<Record<string, boolean>>({})
  const conflictNotes = reactive<Record<string, string>>({})

  let pushElapsedTimer: ReturnType<typeof setInterval> | null = null
  let pushStartedAtMs = 0
  let pullElapsedTimer: ReturnType<typeof setInterval> | null = null
  let pullStartedAtMs = 0

  function stopPushElapsedTimer(): void {
    if (pushElapsedTimer !== null) {
      clearInterval(pushElapsedTimer)
      pushElapsedTimer = null
    }
    pushStartedAtMs = 0
  }

  function startPushElapsedTimer(profileId: CloudDbProfileId): void {
    stopPushElapsedTimer()
    pushStartedAtMs = Date.now()
    pushElapsedTimer = setInterval(() => {
      const current = pushProgress.value
      if (!current || current.profile_id !== profileId) return
      if (current.stage !== 'scanning' && current.stage !== 'pushing') return
      const localElapsed = Number(((Date.now() - pushStartedAtMs) / 1000).toFixed(1))
      if (localElapsed > current.elapsed_sec) {
        pushProgress.value = { ...current, elapsed_sec: localElapsed }
      }
    }, 250)
  }

  function stopPullElapsedTimer(): void {
    if (pullElapsedTimer !== null) {
      clearInterval(pullElapsedTimer)
      pullElapsedTimer = null
    }
    pullStartedAtMs = 0
  }

  function startPullElapsedTimer(profileId: CloudDbProfileId): void {
    stopPullElapsedTimer()
    pullStartedAtMs = Date.now()
    pullElapsedTimer = setInterval(() => {
      const current = pullProgress.value
      if (!current || current.profile_id !== profileId) return
      if (current.stage !== 'scanning' && current.stage !== 'pulling') return
      const localElapsed = Number(((Date.now() - pullStartedAtMs) / 1000).toFixed(1))
      if (localElapsed > current.elapsed_sec) {
        pullProgress.value = { ...current, elapsed_sec: localElapsed }
      }
    }, 250)
  }

  function cleanupTimers(): void {
    stopPushElapsedTimer()
    stopPullElapsedTimer()
  }

  function resolveProfileLabel(profileId: CloudDbProfileId): string {
    const matched = profilesRef.value.find((p) => p.profile_id === profileId)
    if (matched?.display_name) return matched.display_name
    return profileId === 'bacterial'
      ? t('cloud_db.sync_target_bacterial')
      : t('cloud_db.sync_target_viral')
  }

  async function loadSyncStatus(silent = false): Promise<CloudDbSyncStatusResult | null> {
    syncLoading.value = true
    try {
      const res = await getBridge().get_cloud_db_sync_status()
      if (res && typeof res === 'object' && 'sync_enabled' in res) {
        syncStatus.value = res
      }
      if (res && !res.success && !silent) {
        appStore.showNotification(
          t('cloud_db.sync_status_failed_msg', { reason: res.error || 'unknown error' }),
          'error'
        )
      }
      return res ?? null
    } catch (err) {
      logger.error('读取云端同步状态失败:', err)
      if (!silent) {
        appStore.showNotification(
          t('cloud_db.sync_status_failed_msg', {
            reason: err instanceof Error ? err.message : String(err),
          }),
          'error'
        )
      }
      return null
    } finally {
      syncLoading.value = false
    }
  }

  async function loadPullStatus(): Promise<CloudDbPullStatusResult | null> {
    try {
      const res = await getBridge().get_cloud_db_pull_status?.()
      if (res && typeof res === 'object' && res.success) {
        pullStatus.value = res
      }
      return res ?? null
    } catch (err) {
      logger.error('读取云端拉取游标状态失败:', err)
      return null
    }
  }

  function applyPolicyResponse(res: {
    read_only_mode?: boolean
    operator_name?: string
    policy?: Partial<CloudDbAutoSyncPolicy>
    scheduler?: CloudDbSchedulerStatus
  }): void {
    if (typeof res.read_only_mode === 'boolean') {
      readOnlyMode.value = res.read_only_mode
    }
    if (typeof res.operator_name === 'string') {
      operatorName.value = res.operator_name
    }
    if (res.policy) {
      Object.assign(policyDraft, { ...DEFAULT_POLICY, ...res.policy })
    }
    if (res.scheduler) {
      schedulerStatus.value = res.scheduler
    }
  }

  async function loadSyncPolicy(): Promise<void> {
    policyLoading.value = true
    try {
      const res = await getBridge().get_cloud_db_sync_policy?.()
      if (res && typeof res === 'object' && res.success) {
        applyPolicyResponse(res)
      }
    } catch (err) {
      logger.error('加载云端同步策略失败:', err)
    } finally {
      policyLoading.value = false
    }
  }

  async function loadSchedulerStatus(): Promise<void> {
    try {
      const res = await getBridge().get_cloud_db_scheduler_status?.()
      if (res && typeof res === 'object' && 'running' in res) {
        schedulerStatus.value = res
      }
    } catch (err) {
      logger.error('读取后台调度器状态失败:', err)
    }
  }

  async function refreshAllSyncState(silent = false): Promise<void> {
    await Promise.all([
      loadSyncStatus(silent),
      loadSyncPolicy(),
      loadPullStatus(),
      loadSchedulerStatus(),
    ])
  }

  async function toggleSyncEnabled(): Promise<void> {
    const nextEnabled = !(syncStatus.value?.sync_enabled ?? false)
    syncToggling.value = true
    try {
      const res = await getBridge().toggle_cloud_db_sync(nextEnabled)
      if (res?.success && res?.ok) {
        if (syncStatus.value) {
          syncStatus.value = {
            ...syncStatus.value,
            sync_enabled: res.sync_enabled,
            device_id: res.device_id || syncStatus.value.device_id,
          }
        }
        await loadSyncStatus(true)
        appStore.showNotification(
          res.sync_enabled ? t('cloud_db.sync_toggle_on_msg') : t('cloud_db.sync_toggle_off_msg'),
          'info'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.sync_toggle_failed_msg', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('切换全局同步总开关失败:', err)
      appStore.showNotification(
        t('cloud_db.sync_toggle_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      syncToggling.value = false
    }
  }

  async function toggleReadOnlyMode(): Promise<void> {
    const nextMode = !readOnlyMode.value
    policySaving.value = true
    try {
      const res = await getBridge().update_cloud_db_sync_policy({ read_only_mode: nextMode })
      if (res?.success) {
        applyPolicyResponse(res)
        appStore.showNotification(
          nextMode ? t('cloud_db.readonly_on_msg') : t('cloud_db.readonly_off_msg'),
          'info'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.policy_save_failed', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('切换只读保护开关失败:', err)
      appStore.showNotification(
        t('cloud_db.policy_save_failed', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      policySaving.value = false
    }
  }

  async function saveOperatorName(): Promise<void> {
    policySaving.value = true
    try {
      const res = await getBridge().update_cloud_db_sync_policy({
        operator_name: operatorName.value.trim(),
      })
      if (res?.success) {
        applyPolicyResponse(res)
        appStore.showNotification(t('cloud_db.operator_saved_msg'), 'success')
      } else {
        appStore.showNotification(
          t('cloud_db.policy_save_failed', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('保存操作员名称失败:', err)
      appStore.showNotification(
        t('cloud_db.policy_save_failed', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      policySaving.value = false
    }
  }

  async function saveSyncPolicy(): Promise<void> {
    policySaving.value = true
    try {
      const res = await getBridge().update_cloud_db_sync_policy({
        policy: { ...policyDraft },
      })
      if (res?.success) {
        applyPolicyResponse(res)
        appStore.showNotification(t('cloud_db.policy_saved_msg'), 'success')
      } else {
        appStore.showNotification(
          t('cloud_db.policy_save_failed', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('保存自动同步策略失败:', err)
      appStore.showNotification(
        t('cloud_db.policy_save_failed', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      policySaving.value = false
    }
  }

  async function controlScheduler(action: CloudDbSchedulerControlAction): Promise<void> {
    schedulerControlling.value = true
    try {
      const payload =
        action === 'trigger_now'
          ? { action, direction: 'both' as const, profiles: ['bacterial', 'viral'] }
          : { action }
      const res = await getBridge().control_cloud_db_scheduler(payload)
      if (res?.scheduler) {
        schedulerStatus.value = res.scheduler
      } else {
        await loadSchedulerStatus()
      }
      if (res?.success) {
        if (action === 'trigger_now') {
          appStore.showNotification(
            t('cloud_db.scheduler_trigger_done_msg', {
              pushed: res.total_pushed ?? 0,
              pulled: res.total_pulled ?? 0,
            }),
            'success'
          )
          await Promise.all([loadSyncStatus(true), loadPullStatus()])
        } else if (action === 'pause') {
          appStore.showNotification(t('cloud_db.scheduler_paused_msg'), 'info')
        } else {
          appStore.showNotification(t('cloud_db.scheduler_resumed_msg'), 'info')
        }
      } else {
        appStore.showNotification(
          t('cloud_db.scheduler_control_failed', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('控制后台同步调度器失败:', err)
      appStore.showNotification(
        t('cloud_db.scheduler_control_failed', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      schedulerControlling.value = false
    }
  }

  async function pushOutbox(
    profileId: CloudDbProfileId,
    dryRun: boolean
  ): Promise<CloudDbPushResult | null> {
    const targetName = resolveProfileLabel(profileId)
    if (!dryRun) {
      if (readOnlyMode.value) {
        appStore.showNotification(t('cloud_db.readonly_push_blocked_hint'), 'warning')
        return null
      }
      if (!syncStatus.value?.sync_enabled) {
        appStore.showNotification(t('cloud_db.sync_push_disabled_hint'), 'warning')
        return null
      }
      const confirmed = await confirmDialog.confirm({
        title: t('cloud_db.sync_confirm_push_title'),
        message: t('cloud_db.sync_confirm_push_msg', { name: targetName }),
      })
      if (!confirmed) return null
    }

    pushingIds[profileId] = true
    pushProgress.value = {
      profile_id: profileId,
      dry_run: dryRun,
      stage: 'scanning',
      current_table: '',
      processed_rows: 0,
      total_rows: 0,
      percent: 0,
      pushed_count: 0,
      conflict_count: 0,
      failed_count: 0,
      elapsed_sec: 0,
    }
    startPushElapsedTimer(profileId)
    try {
      const res = await getBridge().push_cloud_db_outbox(profileId, {
        dry_run: dryRun,
        bootstrap_snapshot: true,
      })
      if (res) {
        lastPushResult.value = res
      }
      if (res?.success && res?.ok) {
        pushProgress.value = {
          profile_id: profileId,
          dry_run: dryRun,
          stage: 'done',
          current_table: '',
          processed_rows: res.planned_count ?? 0,
          total_rows: res.planned_count ?? 0,
          percent: 100,
          pushed_count: res.pushed_count ?? 0,
          conflict_count: res.conflict_count ?? 0,
          failed_count: res.failed_count ?? 0,
          elapsed_sec: pushProgress.value?.elapsed_sec ?? 0,
        }
        if (dryRun) {
          appStore.showNotification(
            t('cloud_db.sync_dry_run_done_msg', {
              name: targetName,
              planned: res.planned_count ?? 0,
              conflict: (res.conflict_count ?? 0) + (res.blocked_count ?? 0),
            }),
            'info'
          )
        } else {
          appStore.showNotification(
            t('cloud_db.sync_push_done_msg', {
              name: targetName,
              pushed: res.pushed_count ?? 0,
              idempotent: res.idempotent_count ?? 0,
              conflict: res.conflict_count ?? 0,
            }),
            'success'
          )
          await loadSyncStatus(true)
        }
      } else {
        if (pushProgress.value?.profile_id === profileId) {
          pushProgress.value = { ...pushProgress.value, stage: 'error' }
        }
        appStore.showNotification(
          t('cloud_db.sync_push_failed_msg', {
            name: targetName,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res ?? null
    } catch (err) {
      logger.error('执行 Outbox 推送异常:', err)
      if (pushProgress.value?.profile_id === profileId) {
        pushProgress.value = { ...pushProgress.value, stage: 'error' }
      }
      appStore.showNotification(
        t('cloud_db.sync_push_failed_msg', {
          name: targetName,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      stopPushElapsedTimer()
      pushingIds[profileId] = false
    }
  }

  async function pullToLocal(
    profileId: CloudDbProfileId,
    options: CloudDbPullPayload = {}
  ): Promise<CloudDbPullResult | null> {
    const targetName = resolveProfileLabel(profileId)
    const mode: CloudDbTargetMode = options.target_mode || 'shadow'
    if (mode === 'production') {
      const confirmed = await confirmDialog.confirm({
        title: t('cloud_db.pull_confirm_prod_title'),
        message: t('cloud_db.pull_confirm_prod_msg', { name: targetName }),
      })
      if (!confirmed) return null
    }

    pullingIds[profileId] = true
    pullProgress.value = {
      profile_id: profileId,
      target_mode: mode,
      stage: 'scanning',
      current_table: '',
      completed_tables: 0,
      total_tables: 0,
      pulled_count: 0,
      deleted_count: 0,
      percent: 0,
      elapsed_sec: 0,
    }
    startPullElapsedTimer(profileId)

    try {
      const res = await getBridge().pull_cloud_db_to_local(profileId, {
        target_mode: mode,
        page_size: options.page_size ?? 200,
        reset_cursors: options.reset_cursors ?? false,
        compare_with_local: options.compare_with_local ?? mode === 'shadow',
        ...(options.compare_mode ? { compare_mode: options.compare_mode } : {}),
      })
      if (res) {
        lastPullResult.value = res
      }
      if (res?.success && res?.ok) {
        pullProgress.value = {
          profile_id: profileId,
          target_mode: mode,
          stage: 'done',
          current_table: '',
          completed_tables: Object.keys(res.table_breakdown ?? {}).length,
          total_tables: Object.keys(res.table_breakdown ?? {}).length,
          pulled_count: res.pulled_count ?? 0,
          deleted_count: res.deleted_count ?? 0,
          percent: 100,
          elapsed_sec: pullProgress.value?.elapsed_sec ?? 0,
        }
        appStore.showNotification(
          t('cloud_db.pull_done_msg', {
            name: targetName,
            pulled: res.pulled_count ?? 0,
            deleted: res.deleted_count ?? 0,
          }),
          'success'
        )
        await loadPullStatus()
      } else {
        if (pullProgress.value?.profile_id === profileId) {
          pullProgress.value = { ...pullProgress.value, stage: 'error' }
        }
        appStore.showNotification(
          t('cloud_db.pull_failed_msg', {
            name: targetName,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res ?? null
    } catch (err) {
      logger.error('执行云端拉取异常:', err)
      if (pullProgress.value?.profile_id === profileId) {
        pullProgress.value = { ...pullProgress.value, stage: 'error' }
      }
      appStore.showNotification(
        t('cloud_db.pull_failed_msg', {
          name: targetName,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      stopPullElapsedTimer()
      pullingIds[profileId] = false
    }
  }

  async function reconcileHashes(
    profileId: CloudDbProfileId,
    targetMode?: CloudDbTargetMode
  ): Promise<CloudDbReconcileResult | null> {
    const targetName = resolveProfileLabel(profileId)
    reconcilingIds[profileId] = true
    try {
      const res = await getBridge().reconcile_cloud_db_hashes(profileId, {
        target_mode: targetMode ?? policyDraft.target_mode,
        auto_heal: true,
      })
      if (res) {
        lastReconcileResult.value = res
      }
      if (res?.success && res?.ok) {
        appStore.showNotification(
          t('cloud_db.reconcile_done_msg', {
            name: targetName,
            drift: res.drift_count ?? 0,
            healed: res.healed_count ?? 0,
          }),
          (res.drift_count ?? 0) > 0 && (res.healed_count ?? 0) === 0 ? 'warning' : 'success'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.reconcile_failed_msg', {
            name: targetName,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res ?? null
    } catch (err) {
      logger.error('执行哈希对账异常:', err)
      appStore.showNotification(
        t('cloud_db.reconcile_failed_msg', {
          name: targetName,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      reconcilingIds[profileId] = false
    }
  }

  async function preflightMerge(
    profileId: CloudDbProfileId
  ): Promise<CloudDbPreflightMergeResult | null> {
    const targetName = resolveProfileLabel(profileId)
    preflightingIds[profileId] = true
    try {
      const res = await getBridge().preflight_cloud_db_merge(profileId)
      if (res) {
        lastPreflightResult.value = res
      }
      if (res?.success && res?.ok) {
        const conflictCount = res.same_code_diff_id_conflicts?.length ?? 0
        appStore.showNotification(
          t('cloud_db.preflight_done_msg', {
            name: targetName,
            conflicts: conflictCount,
          }),
          conflictCount > 0 ? 'warning' : 'success'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.preflight_failed_msg', {
            name: targetName,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res ?? null
    } catch (err) {
      logger.error('执行合库预检异常:', err)
      appStore.showNotification(
        t('cloud_db.preflight_failed_msg', {
          name: targetName,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      preflightingIds[profileId] = false
    }
  }

  async function resolveConflict(
    conflict: CloudDbSyncConflictItem,
    resolution: CloudDbConflictResolution
  ): Promise<void> {
    if (resolution === 'force_local' && !isForceLocalAllowed(conflict)) {
      appStore.showNotification(t('cloud_db.conflict_force_blocked_msg'), 'warning')
      return
    }
    const actionLabel =
      resolution === 'adopt_cloud'
        ? t('cloud_db.conflict_action_adopt')
        : resolution === 'force_local'
          ? t('cloud_db.conflict_action_force')
          : t('cloud_db.conflict_action_dismiss')
    const confirmed = await confirmDialog.confirm({
      title: t('cloud_db.conflict_confirm_title'),
      message: t('cloud_db.conflict_confirm_msg', {
        action: actionLabel,
        table: conflict.table_name,
        entity: conflict.entity_id,
      }),
      danger: resolution === 'force_local',
    })
    if (!confirmed) return

    resolvingConflictIds[conflict.conflict_id] = true
    try {
      const note = (conflictNotes[conflict.conflict_id] || '').trim()
      const res = await getBridge().resolve_cloud_db_conflict(conflict.conflict_id, {
        resolution,
        resolution_note: note,
        target_mode: 'production',
      })
      if (res?.success && res?.ok) {
        delete conflictNotes[conflict.conflict_id]
        appStore.showNotification(
          t('cloud_db.conflict_resolved_msg', { id: conflict.entity_id, action: actionLabel }),
          'success'
        )
        await loadSyncStatus(true)
      } else {
        appStore.showNotification(
          t('cloud_db.conflict_resolve_failed_msg', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('人工处置冲突异常:', err)
      appStore.showNotification(
        t('cloud_db.conflict_resolve_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
    } finally {
      resolvingConflictIds[conflict.conflict_id] = false
    }
  }

  const openConflicts = computed<CloudDbSyncConflictItem[]>(() => {
    const seen = new Set<string>()
    const merged: CloudDbSyncConflictItem[] = []
    const statusConflicts = syncStatus.value?.conflicts ?? []
    const pushConflicts = lastPushResult.value?.conflicts ?? []
    for (const c of [...statusConflicts, ...pushConflicts]) {
      const key = c.conflict_id || `${c.db_target}:${c.table_name}:${c.entity_id}`
      if (seen.has(key)) continue
      seen.add(key)
      merged.push(c)
    }
    return merged
  })

  const openConflictCount = computed(
    () => syncStatus.value?.open_conflict_count ?? openConflicts.value.length
  )

  const syncReviewRows = computed<SyncReviewRow[]>(() => {
    const rows: SyncReviewRow[] = openConflicts.value.map((c) => ({
      key: `cnf-${c.conflict_id || `${c.db_target}:${c.table_name}:${c.entity_id}`}`,
      dbTarget: c.db_target || '-',
      tableName: c.table_name || '-',
      entityId: c.entity_id || '-',
      type: c.conflict_type || 'conflict',
      reason: c.message || '-',
    }))

    const pushTarget = String(lastPushResult.value?.profile_id || '-')
    const previews = lastPushResult.value?.previews ?? []
    previews.forEach((p, idx) => {
      if (!p.blocked) return
      rows.push({
        key: `blk-${pushTarget}-${p.table_name || 'tbl'}-${p.entity_id || idx}`,
        dbTarget: pushTarget,
        tableName: p.table_name || '-',
        entityId: p.entity_id || '-',
        type: t('cloud_db.sync_blocked_type'),
        reason: p.reason || '-',
      })
    })
    const blockedPreviews = lastPushResult.value?.blocked_previews ?? []
    blockedPreviews.forEach((b, idx) => {
      rows.push({
        key: `blk-prev-${pushTarget}-${b.table_name || 'tbl'}-${b.entity_id || idx}`,
        dbTarget: pushTarget,
        tableName: b.table_name || '-',
        entityId: b.entity_id || '-',
        type: b.error_code || t('cloud_db.sync_blocked_type'),
        reason: b.message || '-',
      })
    })
    return rows
  })

  function handleSyncEvent(eventType: string, data: unknown): void {
    if (!data || typeof data !== 'object') return
    if (eventType === 'cloud_db_push_progress') {
      const prog = data as Partial<CloudDbPushProgressEvent>
      if (!prog.profile_id) return
      const pid = String(prog.profile_id)
      const serverElapsed = Number(prog.elapsed_sec ?? 0)
      const localElapsed =
        pushingIds[pid] && pushStartedAtMs > 0
          ? Number(((Date.now() - pushStartedAtMs) / 1000).toFixed(1))
          : 0
      pushProgress.value = {
        profile_id: pid,
        dry_run: Boolean(prog.dry_run),
        stage: String(prog.stage || 'pushing'),
        current_table: String(prog.current_table || ''),
        processed_rows: Number(prog.processed_rows ?? 0),
        total_rows: Number(prog.total_rows ?? 0),
        percent: Number(prog.percent ?? 0),
        pushed_count: Number(prog.pushed_count ?? 0),
        conflict_count: Number(prog.conflict_count ?? 0),
        failed_count: Number(prog.failed_count ?? 0),
        elapsed_sec: Math.max(serverElapsed, localElapsed),
      }
      return
    }
    if (eventType === 'cloud_db_pull_progress') {
      const prog = data as Partial<CloudDbPullProgressEvent>
      if (!prog.profile_id) return
      const pid = String(prog.profile_id)
      const serverElapsed = Number(prog.elapsed_sec ?? 0)
      const localElapsed =
        pullingIds[pid] && pullStartedAtMs > 0
          ? Number(((Date.now() - pullStartedAtMs) / 1000).toFixed(1))
          : 0
      pullProgress.value = {
        profile_id: pid,
        target_mode: String(prog.target_mode || 'shadow'),
        stage: String(prog.stage || 'pulling'),
        current_table: String(prog.current_table || ''),
        completed_tables: Number(prog.completed_tables ?? 0),
        total_tables: Number(prog.total_tables ?? 0),
        pulled_count: Number(prog.pulled_count ?? 0),
        deleted_count: Number(prog.deleted_count ?? 0),
        percent: Number(prog.percent ?? 0),
        elapsed_sec: Math.max(serverElapsed, localElapsed),
      }
      return
    }
    if (eventType === 'data_updated') {
      const payload = data as Record<string, unknown>
      if (payload.module === 'cloud_db_sync') {
        void loadSyncStatus(true)
        void loadPullStatus()
        void loadSchedulerStatus()
      }
    }
  }

  return {
    syncLoading,
    syncToggling,
    syncStatus,
    policyLoading,
    policySaving,
    readOnlyMode,
    operatorName,
    policyDraft,
    schedulerStatus,
    schedulerControlling,
    pushingIds,
    pushProgress,
    lastPushResult,
    pullingIds,
    pullProgress,
    lastPullResult,
    pullStatus,
    reconcilingIds,
    lastReconcileResult,
    preflightingIds,
    lastPreflightResult,
    resolvingConflictIds,
    conflictNotes,
    openConflicts,
    openConflictCount,
    syncReviewRows,
    loadSyncStatus,
    loadPullStatus,
    loadSyncPolicy,
    loadSchedulerStatus,
    refreshAllSyncState,
    toggleSyncEnabled,
    toggleReadOnlyMode,
    saveOperatorName,
    saveSyncPolicy,
    controlScheduler,
    pushOutbox,
    pullToLocal,
    reconcileHashes,
    preflightMerge,
    resolveConflict,
    handleSyncEvent,
    cleanupTimers,
    normalizePushBreakdown,
    isForceLocalAllowed,
  }
}
