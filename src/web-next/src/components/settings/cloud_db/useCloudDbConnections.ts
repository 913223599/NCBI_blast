import { computed, reactive, ref } from 'vue'
import { getBridge } from '../../../bridge'
import type {
  CloudDbAuditCheckItem,
  CloudDbAuditResult,
  CloudDbExplainCheck,
  CloudDbMigrateResult,
  CloudDbProfile,
  CloudDbProfileId,
  CloudDbProvider,
  CloudDbSavePayload,
  CloudDbSchemaInspectResult,
  CloudDbSslMode,
  CloudDbTestResult,
} from '../../../bridge/domains/cloudDb'
import { useConfirmDialog } from '../../../composables/useConfirmDialog'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { createLogger } from '../../../utils/logger'

const logger = createLogger('CloudDbConnections')

export interface CloudDbDraft {
  enabled: boolean
  provider: CloudDbProvider
  host: string
  port: number
  database: string
  username: string
  ssl_mode: CloudDbSslMode
  ssl_ca_path: string
  connect_timeout_sec: number
  read_timeout_sec: number
  write_timeout_sec: number
  pool_size: number
  max_overflow: number
  pool_recycle_sec: number
  pool_pre_ping: boolean
  retry_count: number
  note: string
}

function toDraft(profile: CloudDbProfile): CloudDbDraft {
  return {
    enabled: profile.enabled,
    provider: profile.provider,
    host: profile.host,
    port: profile.port,
    database: profile.database,
    username: profile.username,
    ssl_mode: profile.ssl_mode,
    ssl_ca_path: profile.ssl_ca_path,
    connect_timeout_sec: profile.connect_timeout_sec,
    read_timeout_sec: profile.read_timeout_sec,
    write_timeout_sec: profile.write_timeout_sec,
    pool_size: profile.pool_size,
    max_overflow: profile.max_overflow,
    pool_recycle_sec: profile.pool_recycle_sec,
    pool_pre_ping: profile.pool_pre_ping,
    retry_count: profile.retry_count,
    note: profile.note,
  }
}

function createDefaultAuthProfile(displayName: string): CloudDbProfile {
  return {
    profile_id: 'auth',
    display_name: displayName,
    suggested_database: 'biobank_auth',
    enabled: false,
    provider: 'tidb_cloud',
    host: '',
    port: 4000,
    database: '',
    username: '',
    has_password: false,
    password_masked: '',
    ssl_mode: 'verify_identity',
    ssl_ca_path: '',
    connect_timeout_sec: 15,
    read_timeout_sec: 30,
    write_timeout_sec: 30,
    pool_size: 3,
    max_overflow: 5,
    pool_recycle_sec: 270,
    pool_pre_ping: true,
    retry_count: 3,
    note: '',
    updated_at: '',
    last_test: null,
  }
}

export function countSchemaIssues(
  val?: Array<Record<string, unknown>> | Record<string, string[]> | string[]
): number {
  if (!val) return 0
  if (Array.isArray(val)) return val.length
  return Object.values(val).reduce((sum, items) => sum + (Array.isArray(items) ? items.length : 0), 0)
}

export function getSchemaTableCounts(res: CloudDbSchemaInspectResult): {
  existing: number
  expected: number
} {
  const existing = res.existing_table_count ?? res.existing_tables?.length ?? 0
  const expected = res.expected_table_count ?? existing + (res.missing_tables?.length ?? 0)
  return { existing, expected }
}

export function isSchemaHealthy(res: CloudDbSchemaInspectResult): boolean {
  if (!res.ok) return false
  if (typeof res.schema_ready === 'boolean') return res.schema_ready
  return (
    (res.missing_tables?.length ?? 0) === 0 &&
    countSchemaIssues(res.missing_columns) === 0 &&
    countSchemaIssues(res.missing_indexes) === 0
  )
}

export function normalizeAuditChecks(
  checks?: CloudDbAuditCheckItem[] | Record<string, CloudDbAuditCheckItem>
): Array<{ id: string; label: string; issue_count: number; passed: boolean }> {
  if (!checks) return []
  const list = Array.isArray(checks)
    ? checks
    : Object.entries(checks).map(([key, item]) => ({ ...item, check_id: item.check_id || key }))
  return list.map((item, idx) => ({
    id: item.check_id || item.name || `chk_${idx}`,
    label: item.label || item.description || item.name || item.check_id || `Check #${idx + 1}`,
    issue_count: item.issue_count ?? 0,
    passed: Boolean(item.passed),
  }))
}

export function formatExplainCheck(
  chk: CloudDbExplainCheck,
  idx: number
): {
  key: string
  title: string
  accessType: string
  indexName: string
  passed: boolean
} {
  const title =
    chk.label ||
    chk.name ||
    chk.query_id ||
    (chk.table ? `${chk.table}${chk.column ? `.${chk.column}` : ''}` : `Explain #${idx + 1}`)
  const hasPointGetInRows =
    Array.isArray(chk.plan_rows) &&
    chk.plan_rows.some((row) => typeof row === 'string' && row.includes('Point_Get'))
  const accessType = chk.access_type || (hasPointGetInRows ? 'Point_Get' : '')
  const indexName = chk.index_name || chk.expected_index || ''
  const passed = Boolean(chk.passed || chk.ok || chk.hit_point_get || chk.index_hit)
  return {
    key: `${chk.query_id || chk.name || chk.table || idx}`,
    title,
    accessType,
    indexName,
    passed,
  }
}

export function useCloudDbConnections() {
  const { t } = useI18n()
  const appStore = useAppStore()
  const confirmDialog = useConfirmDialog()

  const loading = ref(false)
  const loadError = ref('')
  const driverAvailable = ref(true)
  const driverName = ref('PyMySQL')
  const secretStoreRel = ref('storage/cloud_db/.cloud_db_secrets.json')
  const profiles = ref<CloudDbProfile[]>([])

  const drafts = reactive<Record<string, CloudDbDraft>>({})
  const passwordInputs = reactive<Record<string, string>>({})
  const showPasswords = reactive<Record<string, boolean>>({})
  const expandedAdvanced = reactive<Record<string, boolean>>({})
  const savingIds = reactive<Record<string, boolean>>({})
  const testingIds = reactive<Record<string, boolean>>({})
  const clearingIds = reactive<Record<string, boolean>>({})
  const inspectingIds = reactive<Record<string, boolean>>({})
  const migratingIds = reactive<Record<string, boolean>>({})
  const schemaStates = reactive<Record<string, CloudDbSchemaInspectResult | null>>({})
  const migrateStates = reactive<Record<string, CloudDbMigrateResult | null>>({})
  const testingAll = ref(false)
  const auditing = ref(false)
  const auditResult = ref<CloudDbAuditResult | null>(null)

  function syncDraftFromProfile(
    profile: CloudDbProfile,
    { resetPassword = false }: { resetPassword?: boolean } = {}
  ): void {
    drafts[profile.profile_id] = toDraft(profile)
    if (resetPassword || passwordInputs[profile.profile_id] === undefined) {
      passwordInputs[profile.profile_id] = ''
    }
  }

  function replaceProfileInList(updated: CloudDbProfile): void {
    const idx = profiles.value.findIndex((p) => p.profile_id === updated.profile_id)
    if (idx >= 0) {
      profiles.value.splice(idx, 1, updated)
    } else {
      profiles.value.push(updated)
    }
  }

  async function loadConfigs(): Promise<void> {
    loading.value = true
    loadError.value = ''
    try {
      const res = await getBridge().get_cloud_db_configs()
      if (!res?.success) {
        loadError.value = res?.error || t('cloud_db.load_failed')
        return
      }
      driverAvailable.value = res.driver_available
      driverName.value = res.driver_name || 'PyMySQL'
      secretStoreRel.value = res.secret_store_rel || 'storage/cloud_db/.cloud_db_secrets.json'
      const rawProfiles = [...(res.profiles || [])]
      if (!rawProfiles.some((p) => p.profile_id === 'auth')) {
        rawProfiles.push(createDefaultAuthProfile(t('cloud_db.auth_profile_display_name')))
      }
      profiles.value = rawProfiles
      for (const prof of profiles.value) {
        syncDraftFromProfile(prof, { resetPassword: true })
      }
    } catch (err) {
      logger.error('加载云端数据库配置失败:', err)
      loadError.value = err instanceof Error ? err.message : t('cloud_db.load_failed')
    } finally {
      loading.value = false
    }
  }

  function isDirty(profileId: CloudDbProfileId): boolean {
    const base = profiles.value.find((p) => p.profile_id === profileId)
    const draft = drafts[profileId]
    if (!base || !draft) return false
    if ((passwordInputs[profileId] || '').length > 0) return true
    const snapshot = toDraft(base)
    return (Object.keys(snapshot) as Array<keyof CloudDbDraft>).some(
      (k) => draft[k] !== snapshot[k]
    )
  }

  function resetDraft(profileId: CloudDbProfileId): void {
    const base = profiles.value.find((p) => p.profile_id === profileId)
    if (!base) return
    syncDraftFromProfile(base, { resetPassword: true })
  }

  function handleProviderChange(profileId: CloudDbProfileId, nextProvider: CloudDbProvider): void {
    const draft = drafts[profileId]
    if (!draft) return
    draft.provider = nextProvider
    if (nextProvider === 'tidb_cloud' && Number(draft.port) === 3306) {
      draft.port = 4000
    } else if (nextProvider === 'mysql' && Number(draft.port) === 4000) {
      draft.port = 3306
    }
  }

  function applySuggestedDatabase(profile: CloudDbProfile): void {
    const draft = drafts[profile.profile_id]
    if (!draft) return
    draft.database = profile.suggested_database
  }

  function isSysDatabaseSelected(profileId: CloudDbProfileId): boolean {
    const draft = drafts[profileId]
    return Boolean(draft && draft.database.trim().toLowerCase() === 'sys')
  }

  function isUnconfiguredProfile(profile: CloudDbProfile): boolean {
    const draft = drafts[profile.profile_id]
    if (!draft) return true
    return (
      !draft.host.trim() &&
      !draft.database.trim() &&
      !draft.username.trim() &&
      !profile.has_password
    )
  }

  function buildPayload(profileId: CloudDbProfileId, includeBlankSkip = true): CloudDbSavePayload {
    const draft = drafts[profileId]
    if (!draft) return {}
    const payload: CloudDbSavePayload = {
      enabled: Boolean(draft.enabled),
      provider: draft.provider,
      host: draft.host.trim(),
      port: Number(draft.port) || 4000,
      database: draft.database.trim(),
      username: draft.username.trim(),
      ssl_mode: draft.ssl_mode,
      ssl_ca_path: draft.ssl_ca_path.trim(),
      connect_timeout_sec: Number(draft.connect_timeout_sec) || 15,
      read_timeout_sec: Number(draft.read_timeout_sec) || 30,
      write_timeout_sec: Number(draft.write_timeout_sec) || 30,
      pool_size: Number(draft.pool_size) || 3,
      max_overflow: Number(draft.max_overflow) || 0,
      pool_recycle_sec: Number(draft.pool_recycle_sec) || 270,
      pool_pre_ping: Boolean(draft.pool_pre_ping),
      retry_count: Number(draft.retry_count) || 0,
      note: draft.note.trim(),
    }
    const rawPassword = passwordInputs[profileId] ?? ''
    if (rawPassword.length > 0) {
      payload.password = rawPassword
    } else if (!includeBlankSkip) {
      delete payload.password
    }
    return payload
  }

  async function saveProfile(profile: CloudDbProfile): Promise<void> {
    const pid = profile.profile_id
    savingIds[pid] = true
    try {
      const payload = buildPayload(pid)
      const res = await getBridge().save_cloud_db_config(pid, payload)
      if (res?.success && res.profile) {
        replaceProfileInList(res.profile)
        syncDraftFromProfile(res.profile, { resetPassword: true })
        appStore.showNotification(
          t('cloud_db.save_success', { name: profile.display_name }),
          'success'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.save_failed', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('保存云端数据库配置异常:', err)
      appStore.showNotification(
        t('cloud_db.save_failed', { reason: err instanceof Error ? err.message : String(err) }),
        'error'
      )
    } finally {
      savingIds[pid] = false
    }
  }

  async function testProfile(profile: CloudDbProfile): Promise<CloudDbTestResult | null> {
    const pid = profile.profile_id
    testingIds[pid] = true
    try {
      const payload = buildPayload(pid)
      const res = await getBridge().test_cloud_db_connection(pid, payload)
      const idx = profiles.value.findIndex((p) => p.profile_id === pid)
      if (idx >= 0) {
        const current = profiles.value[idx]!
        profiles.value.splice(idx, 1, { ...current, last_test: res })
      }
      if (res?.ok) {
        appStore.showNotification(
          t('cloud_db.test_success_msg', {
            name: profile.display_name,
            connect: res.connect_ms ?? '-',
            query: res.query_ms ?? '-',
          }),
          'success'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.test_failed_msg', {
            name: profile.display_name,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res
    } catch (err) {
      logger.error('测试云端数据库连接异常:', err)
      appStore.showNotification(
        t('cloud_db.test_failed_msg', {
          name: profile.display_name,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      testingIds[pid] = false
    }
  }

  async function testAllEnabled(): Promise<void> {
    const targets = profiles.value.filter((prof) => drafts[prof.profile_id]?.enabled)
    if (targets.length === 0) {
      appStore.showNotification(t('cloud_db.no_enabled_profiles'), 'info')
      return
    }
    testingAll.value = true
    try {
      for (const prof of targets) {
        await testProfile(prof)
      }
    } finally {
      testingAll.value = false
    }
  }

  async function clearSecret(profile: CloudDbProfile): Promise<void> {
    const pid = profile.profile_id
    const confirmed = await confirmDialog.confirm({
      title: t('cloud_db.confirm_clear_title'),
      message: t('cloud_db.confirm_clear_msg', { name: profile.display_name }),
      danger: true,
    })
    if (!confirmed) return

    clearingIds[pid] = true
    try {
      const res = await getBridge().clear_cloud_db_secret(pid)
      if (res?.success && res.profile) {
        replaceProfileInList(res.profile)
        passwordInputs[pid] = ''
        appStore.showNotification(
          t('cloud_db.clear_success', { name: profile.display_name }),
          'success'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.clear_failed', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
    } catch (err) {
      logger.error('清空云端数据库密码异常:', err)
      appStore.showNotification(
        t('cloud_db.clear_failed', { reason: err instanceof Error ? err.message : String(err) }),
        'error'
      )
    } finally {
      clearingIds[pid] = false
    }
  }

  function togglePasswordVisible(profileId: CloudDbProfileId): void {
    showPasswords[profileId] = !showPasswords[profileId]
  }

  function toggleAdvanced(profileId: CloudDbProfileId): void {
    expandedAdvanced[profileId] = !expandedAdvanced[profileId]
  }

  async function inspectSchemaSilent(
    profileId: CloudDbProfileId
  ): Promise<CloudDbSchemaInspectResult | null> {
    try {
      const res = await getBridge().inspect_cloud_db_schema(profileId)
      if (res) {
        schemaStates[profileId] = res
      }
      return res ?? null
    } catch (err) {
      logger.error('静默刷新表结构状态失败:', err)
      return null
    }
  }

  async function inspectSchema(profile: CloudDbProfile): Promise<CloudDbSchemaInspectResult | null> {
    const pid = profile.profile_id
    inspectingIds[pid] = true
    try {
      const res = await getBridge().inspect_cloud_db_schema(pid)
      schemaStates[pid] = res
      if (res?.ok) {
        const counts = getSchemaTableCounts(res)
        appStore.showNotification(
          t('cloud_db.schema_inspect_ok', {
            name: profile.display_name,
            existing: counts.existing,
            expected: counts.expected,
          }),
          'success'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.schema_inspect_fail', {
            name: profile.display_name,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res
    } catch (err) {
      logger.error('检查云库表结构异常:', err)
      appStore.showNotification(
        t('cloud_db.schema_inspect_fail', {
          name: profile.display_name,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      inspectingIds[pid] = false
    }
  }

  async function dryRunMigrate(profile: CloudDbProfile): Promise<CloudDbMigrateResult | null> {
    const pid = profile.profile_id
    migratingIds[pid] = true
    try {
      const res = await getBridge().migrate_cloud_db_schema(pid, {
        dry_run: true,
        run_explain_checks: false,
      })
      migrateStates[pid] = res
      if (res?.ok) {
        appStore.showNotification(
          t('cloud_db.dry_run_ok', {
            name: profile.display_name,
            count: res.planned_tables?.length ?? 0,
          }),
          'info'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.migrate_failed', {
            name: profile.display_name,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res
    } catch (err) {
      logger.error('Dry-Run 预览迁移异常:', err)
      appStore.showNotification(
        t('cloud_db.migrate_failed', {
          name: profile.display_name,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      migratingIds[pid] = false
    }
  }

  async function applyMigrate(profile: CloudDbProfile): Promise<CloudDbMigrateResult | null> {
    const pid = profile.profile_id
    const targetDb =
      drafts[pid]?.database?.trim() || profile.database || profile.suggested_database
    const confirmed = await confirmDialog.confirm({
      title: t('cloud_db.confirm_migrate_title'),
      message: t('cloud_db.confirm_migrate_msg', {
        name: profile.display_name,
        database: targetDb,
      }),
    })
    if (!confirmed) return null

    migratingIds[pid] = true
    try {
      const res = await getBridge().migrate_cloud_db_schema(pid, {
        dry_run: false,
        run_explain_checks: true,
      })
      migrateStates[pid] = res
      if (res?.ok) {
        appStore.showNotification(
          t('cloud_db.migrate_success', { name: profile.display_name }),
          'success'
        )
      } else {
        appStore.showNotification(
          t('cloud_db.migrate_failed', {
            name: profile.display_name,
            reason: res?.error || 'unknown error',
          }),
          'error'
        )
      }
      return res
    } catch (err) {
      logger.error('执行幂等表结构初始化异常:', err)
      appStore.showNotification(
        t('cloud_db.migrate_failed', {
          name: profile.display_name,
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      migratingIds[pid] = false
    }
  }

  function resolveAuditProfileId(): CloudDbProfileId {
    const bact = profiles.value.find((p) => p.profile_id === 'bacterial')
    if (bact && (drafts.bacterial?.enabled || bact.enabled)) return 'bacterial'
    const viral = profiles.value.find((p) => p.profile_id === 'viral')
    if (viral && (drafts.viral?.enabled || viral.enabled)) return 'viral'
    return bact ? 'bacterial' : 'viral'
  }

  async function runConsistencyAudit(): Promise<CloudDbAuditResult | null> {
    const profileId = resolveAuditProfileId()
    const bacterialDb =
      drafts.bacterial?.database?.trim() ||
      profiles.value.find((p) => p.profile_id === 'bacterial')?.database ||
      'biobank_bacterial'
    const viralDb =
      drafts.viral?.database?.trim() ||
      profiles.value.find((p) => p.profile_id === 'viral')?.database ||
      'biobank_viral'

    auditing.value = true
    try {
      const res = await getBridge().audit_cloud_db_consistency(profileId, {
        bacterial_db: bacterialDb,
        viral_db: viralDb,
      })
      auditResult.value = res
      if (res?.success && res?.passed) {
        appStore.showNotification(t('cloud_db.audit_passed_msg'), 'success')
      } else if (res?.success) {
        appStore.showNotification(
          t('cloud_db.audit_issues_msg', { count: res.total_issues ?? 0 }),
          'warning'
        )
      } else if (res?.error_code === 'schema_not_initialized') {
        appStore.showNotification(t('cloud_db.audit_not_initialized_title'), 'info')
      } else {
        appStore.showNotification(
          t('cloud_db.audit_failed_msg', { reason: res?.error || 'unknown error' }),
          'error'
        )
      }
      return res
    } catch (err) {
      logger.error('双库一致性巡检异常:', err)
      appStore.showNotification(
        t('cloud_db.audit_failed_msg', {
          reason: err instanceof Error ? err.message : String(err),
        }),
        'error'
      )
      return null
    } finally {
      auditing.value = false
    }
  }

  const authProfileConfigured = computed(() => {
    const authProf = profiles.value.find((p) => p.profile_id === 'auth')
    if (!authProf) return false
    const draft = drafts.auth
    const host = draft?.host?.trim() || authProf.host.trim()
    const db = draft?.database?.trim() || authProf.database.trim()
    return Boolean(host && db && (draft?.enabled ?? authProf.enabled))
  })

  const authSchemaReady = computed(() => {
    const state = schemaStates.auth
    return Boolean(state && isSchemaHealthy(state))
  })

  function handleConnectionEvent(eventType: string, data: unknown): void {
    if (eventType !== 'data_updated' || !data || typeof data !== 'object') return
    const payload = data as Record<string, unknown>
    if (payload.module === 'cloud_db_config') {
      const hasAnyDirty = profiles.value.some((prof) => isDirty(prof.profile_id))
      if (!hasAnyDirty) {
        void loadConfigs()
      }
    } else if (payload.module === 'cloud_db_schema') {
      for (const prof of profiles.value) {
        if (schemaStates[prof.profile_id]) {
          void inspectSchemaSilent(prof.profile_id)
        }
      }
    }
  }

  return {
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
    authProfileConfigured,
    authSchemaReady,
    loadConfigs,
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
    handleConnectionEvent,
    countSchemaIssues,
    getSchemaTableCounts,
    isSchemaHealthy,
    normalizeAuditChecks,
    formatExplainCheck,
  }
}
