import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

type EventCb = (type: string, data: unknown) => void

let registeredEventCb: EventCb | null = null
const mockGetCloudDbConfigs = vi.fn()
const mockSaveCloudDbConfig = vi.fn()
const mockTestCloudDbConnection = vi.fn()
const mockClearCloudDbSecret = vi.fn()
const mockInspectCloudDbSchema = vi.fn()
const mockMigrateCloudDbSchema = vi.fn()
const mockAuditCloudDbConsistency = vi.fn()
const mockGetCloudDbSyncStatus = vi.fn()
const mockToggleCloudDbSync = vi.fn()
const mockPushCloudDbOutbox = vi.fn()

// Phase 2B / 2C mocks
const mockGetCloudDbPullStatus = vi.fn()
const mockPullCloudDbToLocal = vi.fn()
const mockGetCloudDbSyncPolicy = vi.fn()
const mockUpdateCloudDbSyncPolicy = vi.fn()
const mockGetCloudDbSchedulerStatus = vi.fn()
const mockControlCloudDbScheduler = vi.fn()
const mockReconcileCloudDbHashes = vi.fn()
const mockResolveCloudDbConflict = vi.fn()
const mockPreflightCloudDbMerge = vi.fn()

// Auth mocks
const mockGetAuthStatus = vi.fn()
const mockToggleAuthEnabled = vi.fn()
const mockBootstrapAuthAdmin = vi.fn()
const mockAuthLogin = vi.fn()
const mockAuthLogout = vi.fn()
const mockGetAuthMe = vi.fn()
const mockChangeAuthPassword = vi.fn()
const mockListAuthUsers = vi.fn()
const mockCreateAuthUser = vi.fn()
const mockSetAuthUserActive = vi.fn()

const mockConfirm = vi.fn()

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    get_cloud_db_configs: mockGetCloudDbConfigs,
    save_cloud_db_config: mockSaveCloudDbConfig,
    test_cloud_db_connection: mockTestCloudDbConnection,
    clear_cloud_db_secret: mockClearCloudDbSecret,
    inspect_cloud_db_schema: mockInspectCloudDbSchema,
    migrate_cloud_db_schema: mockMigrateCloudDbSchema,
    audit_cloud_db_consistency: mockAuditCloudDbConsistency,
    get_cloud_db_sync_status: mockGetCloudDbSyncStatus,
    toggle_cloud_db_sync: mockToggleCloudDbSync,
    push_cloud_db_outbox: mockPushCloudDbOutbox,
    get_cloud_db_pull_status: mockGetCloudDbPullStatus,
    pull_cloud_db_to_local: mockPullCloudDbToLocal,
    get_cloud_db_sync_policy: mockGetCloudDbSyncPolicy,
    update_cloud_db_sync_policy: mockUpdateCloudDbSyncPolicy,
    get_cloud_db_scheduler_status: mockGetCloudDbSchedulerStatus,
    control_cloud_db_scheduler: mockControlCloudDbScheduler,
    reconcile_cloud_db_hashes: mockReconcileCloudDbHashes,
    resolve_cloud_db_conflict: mockResolveCloudDbConflict,
    preflight_cloud_db_merge: mockPreflightCloudDbMerge,
    get_auth_status: mockGetAuthStatus,
    toggle_auth_enabled: mockToggleAuthEnabled,
    bootstrap_auth_admin: mockBootstrapAuthAdmin,
    auth_login: mockAuthLogin,
    auth_logout: mockAuthLogout,
    get_auth_me: mockGetAuthMe,
    change_auth_password: mockChangeAuthPassword,
    list_auth_users: mockListAuthUsers,
    create_auth_user: mockCreateAuthUser,
    set_auth_user_active: mockSetAuthUserActive,
  }),
  onEvent: (cb: EventCb) => {
    registeredEventCb = cb
    return () => {
      registeredEventCb = null
    }
  },
}))

vi.mock('../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: mockConfirm,
  }),
}))

function createMockProfiles(
  overrides: Partial<Record<'viral' | 'bacterial' | 'auth', Record<string, unknown>>> = {}
) {
  return {
    success: true,
    driver_available: true,
    driver_name: 'PyMySQL',
    secret_store_rel: 'storage/cloud_db/.cloud_db_secrets.json',
    profiles: [
      {
        profile_id: 'viral',
        display_name: '病毒云数据库',
        suggested_database: 'biobank_viral',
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
        ...(overrides.viral ?? {}),
      },
      {
        profile_id: 'bacterial',
        display_name: '细菌云数据库',
        suggested_database: 'biobank_bacterial',
        enabled: true,
        provider: 'tidb_cloud',
        host: 'bact.example.invalid',
        port: 4000,
        database: 'biobank_bacterial',
        username: 'bact_app',
        has_password: true,
        password_masked: 'Ba******99',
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
        updated_at: '2026-12-07 21:00:00',
        last_test: null,
        ...(overrides.bacterial ?? {}),
      },
      {
        profile_id: 'auth',
        display_name: '用户认证云数据库',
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
        ...(overrides.auth ?? {}),
      },
    ],
  }
}

describe('CloudDbPanel 4-Tab 模块化云端数据库设置面板', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    registeredEventCb = null

    mockGetCloudDbConfigs.mockReset()
    mockSaveCloudDbConfig.mockReset()
    mockTestCloudDbConnection.mockReset()
    mockClearCloudDbSecret.mockReset()
    mockInspectCloudDbSchema.mockReset()
    mockMigrateCloudDbSchema.mockReset()
    mockAuditCloudDbConsistency.mockReset()
    mockGetCloudDbSyncStatus.mockReset()
    mockToggleCloudDbSync.mockReset()
    mockPushCloudDbOutbox.mockReset()

    mockGetCloudDbPullStatus.mockReset()
    mockPullCloudDbToLocal.mockReset()
    mockGetCloudDbSyncPolicy.mockReset()
    mockUpdateCloudDbSyncPolicy.mockReset()
    mockGetCloudDbSchedulerStatus.mockReset()
    mockControlCloudDbScheduler.mockReset()
    mockReconcileCloudDbHashes.mockReset()
    mockResolveCloudDbConflict.mockReset()
    mockPreflightCloudDbMerge.mockReset()

    mockGetAuthStatus.mockReset()
    mockToggleAuthEnabled.mockReset()
    mockBootstrapAuthAdmin.mockReset()
    mockAuthLogin.mockReset()
    mockAuthLogout.mockReset()
    mockGetAuthMe.mockReset()
    mockChangeAuthPassword.mockReset()
    mockListAuthUsers.mockReset()
    mockCreateAuthUser.mockReset()
    mockSetAuthUserActive.mockReset()

    mockConfirm.mockReset()
    mockConfirm.mockResolvedValue(true)

    mockGetCloudDbSyncStatus.mockResolvedValue({
      success: true,
      ok: true,
      sync_enabled: false,
      device_id: 'dev-test-default',
      outbox_counts: {
        pending: 0,
        pushed: 0,
        conflict: 0,
        failed: 0,
        total: 0,
      },
      open_conflict_count: 0,
      conflicts: [],
    })

    mockGetCloudDbPullStatus.mockResolvedValue({
      success: true,
      ok: true,
      device_id: 'dev-test-default',
      cursors: [],
      last_pull_summaries: {},
    })

    mockGetCloudDbSyncPolicy.mockResolvedValue({
      success: true,
      ok: true,
      read_only_mode: false,
      operator_name: '',
      policy: {
        auto_sync_enabled: false,
        push_debounce_sec: 3,
        pull_min_interval_sec: 60,
        pull_max_interval_sec: 300,
        target_mode: 'shadow',
        daily_reconcile_enabled: false,
      },
      scheduler: {
        running: true,
        paused: false,
        current_pull_interval_sec: 60,
        last_push_at: null,
        last_pull_at: null,
        last_reconcile_at: null,
      },
    })

    mockGetCloudDbSchedulerStatus.mockResolvedValue({
      success: true,
      ok: true,
      running: true,
      paused: false,
      current_pull_interval_sec: 60,
      last_push_at: null,
      last_pull_at: null,
      last_reconcile_at: null,
    })

    mockGetAuthStatus.mockResolvedValue({
      success: true,
      ok: true,
      auth_enabled: false,
      admin_exists: false,
      cluster_configured: false,
      schema_ready: false,
      user_count: 0,
    })

    mockListAuthUsers.mockResolvedValue({
      success: true,
      ok: true,
      users: [],
    })
  })

  it('渲染 4-Tab 无障碍标签栏、支持键盘焦点切换，并渲染含 auth 在内的 3 槽位连接卡片', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel, { attachTo: document.body })
    await flushPromises()

    const tablist = wrapper.find('[role="tablist"]')
    const tabBtns = wrapper.findAll('[role="tab"]')
    expect(tablist.exists()).toBe(true)
    expect(tabBtns.length).toBe(4)
    expect(tabBtns[0]!.attributes('aria-selected')).toBe('true')
    expect(wrapper.find('[data-testid="cloud-db-tab-auth-standby"]').text()).toContain('未启用（待机中）')

    // 键盘 ArrowRight / End / Home 切换验证
    await tabBtns[0]!.trigger('keydown', { key: 'ArrowRight' })
    expect(wrapper.find('[data-testid="cloud-db-tab-sync"]').attributes('aria-selected')).toBe('true')
    expect(wrapper.find('#cloud-db-panel-sync').attributes('hidden')).toBeUndefined()
    expect(wrapper.find('#cloud-db-panel-connections').attributes('hidden')).toBeDefined()

    await tabBtns[1]!.trigger('keydown', { key: 'End' })
    expect(wrapper.find('[data-testid="cloud-db-tab-auth"]').attributes('aria-selected')).toBe('true')

    await tabBtns[3]!.trigger('keydown', { key: 'Home' })
    expect(wrapper.find('[data-testid="cloud-db-tab-connections"]').attributes('aria-selected')).toBe('true')

    // 3 槽位（viral, bacterial, auth）全部渲染
    const viralCard = wrapper.find('[data-testid="cloud-db-card-viral"]')
    const bacterialCard = wrapper.find('[data-testid="cloud-db-card-bacterial"]')
    const authCard = wrapper.find('[data-testid="cloud-db-card-auth"]')
    expect(viralCard.exists()).toBe(true)
    expect(bacterialCard.exists()).toBe(true)
    expect(authCard.exists()).toBe(true)

    expect(viralCard.text()).toContain('尚未配置连接参数')
    expect(bacterialCard.text()).toContain('Ba******99')

    const dbInput = viralCard.find('input[data-field="database"]')
    await dbInput.setValue('sys')
    expect(viralCard.text()).toContain('biobank_viral')

    expect(typeof registeredEventCb).toBe('function')
    wrapper.unmount()
  }, 15000)

  it('保存时留空密码不清除已存密钥，测试连接展示诊断结果并支持二次确认清空密码', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockSaveCloudDbConfig.mockResolvedValue({
      success: true,
      profile: createMockProfiles().profiles[1],
    })
    mockTestCloudDbConnection.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      connect_ms: 1420.5,
      query_ms: 218.4,
      server_version: '8.0.11-TiDB-v8.5.3-serverless',
      current_user: 'bact_app@%',
      current_database: 'biobank_bacterial',
      ssl_version: 'TLSv1.3',
      ssl_cipher: 'TLS_AES_128_GCM_SHA256',
      wait_timeout: '28800',
      resolved_ips: ['8.222.144.67'],
      is_fake_ip: false,
      tested_at: '2026-12-07 21:25:00',
    })
    mockClearCloudDbSecret.mockResolvedValue({
      success: true,
      profile: {
        ...createMockProfiles().profiles[1],
        has_password: false,
        password_masked: '',
      },
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    const bacterialCard = wrapper.find('[data-testid="cloud-db-card-bacterial"]')

    const advBtn = bacterialCard.find('[data-testid="toggle-advanced-bacterial"]')
    await advBtn.trigger('click')
    const poolInput = bacterialCard.find('input[data-field="pool_size"]')
    expect(poolInput.exists()).toBe(true)
    await poolInput.setValue('5')

    const saveBtn = bacterialCard.find('[data-testid="save-btn-bacterial"]')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(mockSaveCloudDbConfig).toHaveBeenCalledTimes(1)
    const [savedPid, savedPayload] = mockSaveCloudDbConfig.mock.calls[0]!
    expect(savedPid).toBe('bacterial')
    expect(savedPayload.pool_size).toBe(5)
    expect(savedPayload.password).toBeUndefined()
    expect(savedPayload.clear_password).toBeUndefined()

    const testBtn = bacterialCard.find('[data-testid="test-btn-bacterial"]')
    await testBtn.trigger('click')
    await flushPromises()

    expect(mockTestCloudDbConnection).toHaveBeenCalledTimes(1)
    expect(bacterialCard.text()).toContain('TLSv1.3')
    expect(bacterialCard.text()).toContain('218.4')
    expect(bacterialCard.text()).toContain('8.0.11-TiDB-v8.5.3-serverless')

    const clearBtn = bacterialCard.find('[data-testid="clear-secret-btn-bacterial"]')
    await clearBtn.trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockClearCloudDbSecret).toHaveBeenCalledWith('bacterial')
    expect(bacterialCard.text()).not.toContain('Ba******99')
  })

  it('Phase 1 支持表结构检查、Dry-Run 预览、确认后幂等初始化及 EXPLAIN Point_Get 展示', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockInspectCloudDbSchema.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      database: 'biobank_bacterial',
      engine_version: '8.0.11-TiDB-v8.5.3-serverless',
      is_tidb: true,
      schema_version: '20261207_v2_1',
      schema_checksum: 'sha256:abc123',
      applied_versions: ['20261207_v2_1'],
      expected_table_count: 12,
      existing_table_count: 12,
      missing_tables: [],
      missing_columns: [],
      missing_indexes: [],
      checked_at: '2026-12-07 22:00:00',
      error_code: '',
      error: '',
    })
    mockMigrateCloudDbSchema
      .mockResolvedValueOnce({
        success: true,
        ok: true,
        profile_id: 'bacterial',
        database: 'biobank_bacterial',
        dry_run: true,
        schema_version: '20261207_v2_1',
        schema_checksum: 'sha256:abc123',
        applied_tables: [],
        planned_tables: ['strains', 'strain_aliases'],
        planned_statements: ['CREATE TABLE IF NOT EXISTS `strains` (id BIGINT PRIMARY KEY)'],
        explain_checks: [],
        checked_at: '2026-12-07 22:01:00',
        error_code: '',
        error: '',
      })
      .mockResolvedValueOnce({
        success: true,
        ok: true,
        profile_id: 'bacterial',
        database: 'biobank_bacterial',
        dry_run: false,
        schema_version: '20261207_v2_1',
        schema_checksum: 'sha256:abc123',
        applied_tables: ['strains', 'strain_aliases'],
        planned_tables: [],
        planned_statements: [],
        explain_checks: [
          {
            name: 'strains_pk_lookup',
            label: '菌株主键点查',
            access_type: 'Point_Get',
            index_name: 'PRIMARY',
            rows: 1,
            passed: true,
          },
        ],
        checked_at: '2026-12-07 22:02:00',
        error_code: '',
        error: '',
      })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    const bacterialCard = wrapper.find('[data-testid="cloud-db-card-bacterial"]')

    const inspectBtn = bacterialCard.find('[data-testid="inspect-schema-btn-bacterial"]')
    await inspectBtn.trigger('click')
    await flushPromises()

    expect(mockInspectCloudDbSchema).toHaveBeenCalledWith('bacterial')
    expect(bacterialCard.text()).toContain('12 / 12')
    expect(bacterialCard.text()).toContain('20261207_v2_1')

    const dryRunBtn = bacterialCard.find('[data-testid="dry-run-migrate-btn-bacterial"]')
    await dryRunBtn.trigger('click')
    await flushPromises()

    expect(mockMigrateCloudDbSchema).toHaveBeenNthCalledWith(1, 'bacterial', {
      dry_run: true,
      run_explain_checks: false,
    })
    expect(bacterialCard.text()).toContain('strains')
    expect(bacterialCard.text()).toContain('strain_aliases')

    const migrateBtn = bacterialCard.find('[data-testid="migrate-btn-bacterial"]')
    mockConfirm.mockResolvedValueOnce(false)
    await migrateBtn.trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockMigrateCloudDbSchema).toHaveBeenCalledTimes(1)

    mockConfirm.mockResolvedValueOnce(true)
    await migrateBtn.trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledTimes(2)
    expect(mockMigrateCloudDbSchema).toHaveBeenNthCalledWith(2, 'bacterial', {
      dry_run: false,
      run_explain_checks: true,
    })
    expect(bacterialCard.text()).toContain('Point_Get')
    expect(bacterialCard.text()).toContain('PRIMARY')
  })

  it('Phase 1 支持顶部触发双库一致性巡检并展示巡检全通过结果', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockAuditCloudDbConsistency.mockResolvedValue({
      success: true,
      passed: true,
      profile_id: 'bacterial',
      bacterial_db: 'biobank_bacterial',
      viral_db: 'biobank_viral',
      total_issues: 0,
      checks: [
        {
          check_id: 'cross_db_host_link',
          label: '宿主菌株关联完整性',
          issue_count: 0,
          sample_rows: [],
          passed: true,
        },
        {
          check_id: 'phage_host_code_sync',
          label: '噬菌体宿主编号一致性',
          issue_count: 0,
          sample_rows: [],
          passed: true,
        },
      ],
      checked_at: '2026-12-07 22:05:00',
      error_code: '',
      error: '',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    const auditBtn = wrapper.find('[data-testid="run-audit-btn"]')
    await auditBtn.trigger('click')
    await flushPromises()

    expect(mockAuditCloudDbConsistency).toHaveBeenCalledTimes(1)
    const auditPanel = wrapper.find('[data-testid="cloud-audit-panel"]')
    expect(auditPanel.exists()).toBe(true)
    expect(auditPanel.text()).toContain('宿主菌株关联完整性')
    expect(auditPanel.text()).toContain('噬菌体宿主编号一致性')
    expect(auditPanel.text()).toContain('0')
  })

  it('Phase 2A 渲染同步总开关、Outbox 统计与细菌/病毒推送操作区', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockGetCloudDbSyncStatus.mockResolvedValue({
      success: true,
      ok: true,
      sync_enabled: false,
      device_id: 'dev-lab-workstation-01',
      outbox_counts: {
        pending: 14,
        pushed: 82,
        conflict: 2,
        failed: 1,
        total: 99,
      },
      open_conflict_count: 2,
      conflicts: [],
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')

    const syncPanel = wrapper.find('[data-testid="cloud-sync-panel"]')
    expect(syncPanel.exists()).toBe(true)
    expect(syncPanel.text()).toContain('dev-lab-workstation-01')
    expect(syncPanel.text()).toContain('已关闭（仅允许预览与对比）')
    expect(syncPanel.find('[data-testid="sync-toggle-btn"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-dry-run-bacterial"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-push-bacterial"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-dry-run-viral"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-push-viral"]').exists()).toBe(true)
    expect((syncPanel.find('[data-testid="sync-push-bacterial"]').element as HTMLButtonElement).disabled).toBe(true)

    await wrapper.find('[data-testid="cloud-db-tab-conflicts"]').trigger('click')
    const conflictsTab = wrapper.find('#cloud-db-panel-conflicts')
    expect(conflictsTab.text()).toContain('14')
    expect(conflictsTab.text()).toContain('82')
    expect(conflictsTab.text()).toContain('2')
    expect(conflictsTab.text()).toContain('1')
  })

  it('Phase 2A 切换全局同步总开关调用 toggle_cloud_db_sync 并更新状态', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockGetCloudDbSyncStatus
      .mockResolvedValueOnce({
        success: true,
        ok: true,
        sync_enabled: false,
        device_id: 'dev-01',
        outbox_counts: { pending: 3, pushed: 0, conflict: 0, failed: 0, total: 3 },
        open_conflict_count: 0,
        conflicts: [],
      })
      .mockResolvedValueOnce({
        success: true,
        ok: true,
        sync_enabled: true,
        device_id: 'dev-01',
        outbox_counts: { pending: 3, pushed: 0, conflict: 0, failed: 0, total: 3 },
        open_conflict_count: 0,
        conflicts: [],
      })
    mockToggleCloudDbSync.mockResolvedValue({
      success: true,
      ok: true,
      sync_enabled: true,
      device_id: 'dev-01',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')
    const toggleBtn = wrapper.find('[data-testid="sync-toggle-btn"]')
    await toggleBtn.trigger('click')
    await flushPromises()

    expect(mockToggleCloudDbSync).toHaveBeenCalledWith(true)
    const syncPanel = wrapper.find('[data-testid="cloud-sync-panel"]')
    expect(syncPanel.text()).toContain('已开启（允许正式推送）')
    expect((syncPanel.find('[data-testid="sync-push-bacterial"]').element as HTMLButtonElement).disabled).toBe(false)
  })

  it('Phase 2A 点击影子预演调用 push_cloud_db_outbox(dry_run=true) 并展示摘要', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockPushCloudDbOutbox.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      dry_run: true,
      planned_count: 25,
      pushed_count: 0,
      idempotent_count: 4,
      conflict_count: 1,
      degraded_sequences: 2,
      blocked_count: 1,
      reconnect_count: 0,
      table_breakdown: {
        strains: { planned_count: 20, pushed_count: 0, conflict_count: 1 },
        freezers: { planned_count: 5, pushed_count: 0, conflict_count: 0 },
      },
      checked_at: '2026-12-07 23:10:00',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')
    await wrapper.find('[data-testid="sync-dry-run-bacterial"]').trigger('click')
    await flushPromises()

    expect(mockPushCloudDbOutbox).toHaveBeenCalledWith('bacterial', {
      dry_run: true,
      bootstrap_snapshot: true,
    })

    const summary = wrapper.find('[data-testid="sync-push-summary"]')
    expect(summary.exists()).toBe(true)
    expect(summary.text()).toContain('25')
    expect(summary.text()).toContain('strains')
    expect(summary.text()).toContain('freezers')
  })

  it('Phase 2A 开启总开关后点击扫描并推送弹出二次确认并提交 dry_run=false', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockGetCloudDbSyncStatus.mockResolvedValue({
      success: true,
      ok: true,
      sync_enabled: true,
      device_id: 'dev-02',
      outbox_counts: { pending: 6, pushed: 10, conflict: 0, failed: 0, total: 16 },
      open_conflict_count: 0,
      conflicts: [],
    })
    mockPushCloudDbOutbox.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      dry_run: false,
      planned_count: 6,
      pushed_count: 5,
      idempotent_count: 1,
      conflict_count: 0,
      degraded_sequences: 0,
      blocked_count: 0,
      reconnect_count: 1,
      checked_at: '2026-12-07 23:12:00',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')
    const pushBtn = wrapper.find('[data-testid="sync-push-bacterial"]')

    mockConfirm.mockResolvedValueOnce(false)
    await pushBtn.trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockPushCloudDbOutbox).not.toHaveBeenCalled()

    mockConfirm.mockResolvedValueOnce(true)
    await pushBtn.trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledTimes(2)
    expect(mockPushCloudDbOutbox).toHaveBeenCalledWith('bacterial', {
      dry_run: false,
      bootstrap_snapshot: true,
    })
    expect(mockGetCloudDbSyncStatus).toHaveBeenCalledTimes(2)
  })

  it('Phase 2A 一致性巡检返回 schema_not_initialized 时显示友好初始化引导并列出缺失表', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockAuditCloudDbConsistency.mockResolvedValue({
      success: false,
      ok: false,
      passed: false,
      profile_id: 'bacterial',
      bacterial_db: 'biobank_bacterial',
      viral_db: 'biobank_viral',
      total_issues: 0,
      missing_tables: ['strains', 'phages', 'host_phage_links'],
      error_code: 'schema_not_initialized',
      error: '目标云库尚未完成建表初始化',
      checked_at: '2026-12-07 23:15:00',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="run-audit-btn"]').trigger('click')
    await flushPromises()

    const guideBanner = wrapper.find('[data-testid="audit-not-initialized-banner"]')
    expect(guideBanner.exists()).toBe(true)
    expect(guideBanner.text()).toContain('strains')
    expect(guideBanner.text()).toContain('phages')
    expect(guideBanner.text()).toContain('host_phage_links')
    expect(guideBanner.text()).toContain('初始化表结构')
  })

  it('Phase 2A 存在同步冲突或预演阻断时渲染冲突明细列表', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockGetCloudDbSyncStatus.mockResolvedValue({
      success: true,
      ok: true,
      sync_enabled: false,
      device_id: 'dev-03',
      outbox_counts: { pending: 2, pushed: 5, conflict: 1, failed: 0, total: 8 },
      open_conflict_count: 1,
      conflicts: [
        {
          conflict_id: 'cnf-101',
          db_target: 'bacterial',
          table_name: 'strains',
          entity_id: 'ST-2026-009',
          conflict_type: 'version_conflict',
          message: '云端版本高于本地基线，已阻断覆盖',
          local_sync_version: 1,
          remote_sync_version: 4,
          status: 'open',
          created_at: '2026-12-07 23:20:00',
        },
      ],
    })
    mockPushCloudDbOutbox.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'viral',
      dry_run: true,
      planned_count: 3,
      blocked_count: 1,
      conflict_count: 0,
      previews: [
        {
          table_name: 'phages',
          entity_id: 'PH-007',
          op: 'upsert',
          blocked: true,
          reason: '宿主菌株未在云端就绪，已暂存阻断',
        },
      ],
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')
    await wrapper.find('[data-testid="sync-dry-run-viral"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-conflicts"]').trigger('click')
    const conflictsPanel = wrapper.find('[data-testid="sync-conflicts-panel"]')
    expect(conflictsPanel.exists()).toBe(true)
    expect(conflictsPanel.text()).toContain('bacterial')
    expect(conflictsPanel.text()).toContain('strains')
    expect(conflictsPanel.text()).toContain('ST-2026-009')
    expect(conflictsPanel.text()).toContain('version_conflict')
    expect(conflictsPanel.text()).toContain('云端版本高于本地基线，已阻断覆盖')
    expect(conflictsPanel.text()).toContain('PH-007')
    expect(conflictsPanel.text()).toContain('宿主菌株未在云端就绪，已暂存阻断')
  })

  it('Phase 2A 兼容后端短字段 table_breakdown 与 blocked_previews 阻断列表展示', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockPushCloudDbOutbox.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      dry_run: true,
      planned_count: 12,
      valid_count: 11,
      blocked_count: 1,
      degraded_sequences: 1,
      table_breakdown: {
        bacterial_samples: { planned: 12, pushed: 0, blocked: 1, conflict: 0 },
      },
      blocked_previews: [
        {
          table_name: 'bacterial_samples',
          entity_id: 'smp-tmp-01',
          error_code: 'temp_sample_code_blocked',
          message: '检测到离线临时编号 TMP-A1-0001，请先转正后再推送',
        },
      ],
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')
    await wrapper.find('[data-testid="sync-dry-run-bacterial"]').trigger('click')
    await flushPromises()

    const summary = wrapper.find('[data-testid="sync-push-summary"]')
    expect(summary.text()).toContain('bacterial_samples')
    expect(summary.text()).toContain('12')

    await wrapper.find('[data-testid="cloud-db-tab-conflicts"]').trigger('click')
    const conflictsPanel = wrapper.find('[data-testid="sync-conflicts-panel"]')
    expect(conflictsPanel.exists()).toBe(true)
    expect(conflictsPanel.text()).toContain('smp-tmp-01')
    expect(conflictsPanel.text()).toContain('temp_sample_code_blocked')
    expect(conflictsPanel.text()).toContain('TMP-A1-0001')
  })

  it('Phase 2A 接收 cloud_db_push_progress 事件时渲染实时推送进度条', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')
    expect(registeredEventCb).not.toBeNull()
    registeredEventCb?.('cloud_db_push_progress', {
      profile_id: 'bacterial',
      dry_run: false,
      stage: 'pushing',
      current_table: 'bacterial_samples',
      processed_rows: 240,
      total_rows: 484,
      percent: 50,
      pushed_count: 240,
      conflict_count: 0,
      failed_count: 0,
      elapsed_sec: 3.4,
    })
    await flushPromises()

    const progressBox = wrapper.find('[data-testid="sync-push-progress"]')
    expect(progressBox.exists()).toBe(true)
    expect(progressBox.text()).toContain('bacterial_samples')
    expect(progressBox.text()).toContain('50%')
    expect(progressBox.text()).toContain('240 / 484')
  })

  it('Phase 2A 推送等待批次期间本地计时器平滑递增已用耗时并显示进行中动效', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())

    let resolvePush!: (val: Record<string, unknown>) => void
    mockPushCloudDbOutbox.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePush = resolve
        })
    )

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')

    vi.useFakeTimers()
    try {
      await wrapper.find('[data-testid="sync-dry-run-bacterial"]').trigger('click')
      await flushPromises()

      const progressBox = wrapper.find('[data-testid="sync-push-progress"]')
      expect(progressBox.exists()).toBe(true)
      expect(progressBox.find('.cloud-sync-progress-track.is-active').exists()).toBe(true)
      expect(progressBox.find('.cloud-sync-progress-bar.is-active').exists()).toBe(true)
      expect(progressBox.text()).toContain('0.0s')

      vi.advanceTimersByTime(1500)
      await flushPromises()

      const elapsedMatch = progressBox.text().match(/(\d+\.\d)s/)
      expect(elapsedMatch).not.toBeNull()
      expect(Number(elapsedMatch?.[1] ?? '0')).toBeGreaterThanOrEqual(1.0)

      resolvePush({
        success: true,
        ok: true,
        profile_id: 'bacterial',
        dry_run: true,
        planned_count: 3,
      })
      await flushPromises()

      expect(wrapper.find('[data-testid="sync-push-progress"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="sync-push-summary"]').exists()).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it('Phase 2B/2C Tab 2 支持只读保护切换、操作员保存、策略与调度器控制、影子拉取、哈希对账与合库预检', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockUpdateCloudDbSyncPolicy.mockImplementation(async (payload: Record<string, unknown>) => ({
      success: true,
      ok: true,
      read_only_mode: typeof payload.read_only_mode === 'boolean' ? payload.read_only_mode : false,
      operator_name: typeof payload.operator_name === 'string' ? payload.operator_name : 'LabOperatorA',
      policy: {
        auto_sync_enabled: true,
        push_debounce_sec: 5,
        pull_min_interval_sec: 60,
        pull_max_interval_sec: 300,
        target_mode: 'shadow',
        daily_reconcile_enabled: true,
      },
      scheduler: {
        running: true,
        paused: false,
        current_pull_interval_sec: 60,
      },
    }))
    mockControlCloudDbScheduler.mockResolvedValue({
      success: true,
      ok: true,
      action: 'trigger_now',
      total_pushed: 3,
      total_pulled: 5,
      scheduler: {
        running: true,
        paused: false,
        current_pull_interval_sec: 60,
      },
    })
    mockPullCloudDbToLocal.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      target_mode: 'shadow',
      compare_mode: 'three_tier_indexed',
      upper_bound_ts: '2026-12-08 02:00:00.000',
      pulled_count: 12,
      deleted_count: 1,
      reconnect_count: 0,
      shadow_comparison: {
        matched: true,
        compare_mode: 'three_tier_indexed',
        tables: {
          bacterial_samples: {
            matched: true,
            shadow_count: 12,
            prod_count: 12,
            compare_method: 'watermark_fast_path',
          },
        },
      },
    })
    mockReconcileCloudDbHashes.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      target_mode: 'shadow',
      total_cloud_rows: 100,
      total_local_rows: 99,
      drift_count: 1,
      healed_count: 1,
      checked_at: '2026-12-08T02:01:00Z',
    })
    mockPreflightCloudDbMerge.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      local_sample_count: 50,
      cloud_active_sample_count: 52,
      only_local_count: 2,
      only_cloud_count: 4,
      both_count: 48,
      same_code_diff_id_conflicts: [
        { sample_code: 'EC-26-0001', local_id: 'loc-1', cloud_id: 'cld-9' },
      ],
      recommended_action: 'resolve_duplicate_codes_before_sync',
      recommendation_reason: '发现 1 组同编号不同 UUID 的样本冲突',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')

    // 操作员保存与只读开关
    await wrapper.find('[data-testid="sync-operator-input"]').setValue('LabOperatorA')
    await wrapper.find('[data-testid="sync-operator-save-btn"]').trigger('click')
    await flushPromises()
    expect(mockUpdateCloudDbSyncPolicy).toHaveBeenCalledWith({ operator_name: 'LabOperatorA' })

    await wrapper.find('[data-testid="sync-readonly-toggle-btn"]').trigger('click')
    await flushPromises()
    expect(mockUpdateCloudDbSyncPolicy).toHaveBeenCalledWith({ read_only_mode: true })
    expect(wrapper.find('[data-testid="sync-readonly-banner"]').exists()).toBe(true)
    expect(
      (wrapper.find('[data-testid="sync-push-bacterial"]').element as HTMLButtonElement).disabled
    ).toBe(true)

    // 策略与调度器控制
    await wrapper.find('[data-testid="policy-auto-sync-checkbox"]').setValue(true)
    await wrapper.find('[data-testid="sync-policy-save-btn"]').trigger('click')
    await flushPromises()
    expect(mockUpdateCloudDbSyncPolicy).toHaveBeenLastCalledWith(
      expect.objectContaining({
        policy: expect.objectContaining({ auto_sync_enabled: true }),
      })
    )

    await wrapper.find('[data-testid="scheduler-trigger-btn"]').trigger('click')
    await flushPromises()
    expect(mockControlCloudDbScheduler).toHaveBeenCalledWith({
      action: 'trigger_now',
      direction: 'both',
      profiles: ['bacterial', 'viral'],
    })

    // 影子拉取对比与实时 pull 进度事件
    registeredEventCb?.('cloud_db_pull_progress', {
      profile_id: 'bacterial',
      target_mode: 'shadow',
      stage: 'pulling',
      current_table: 'bacterial_samples',
      completed_tables: 3,
      total_tables: 10,
      pulled_count: 10,
      deleted_count: 0,
      percent: 30,
      elapsed_sec: 1.2,
    })
    await flushPromises()
    expect(wrapper.find('[data-testid="sync-pull-progress"]').text()).toContain('30%')

    await wrapper.find('[data-testid="sync-pull-shadow-bacterial"]').trigger('click')
    await flushPromises()
    expect(mockPullCloudDbToLocal).toHaveBeenCalledWith('bacterial', {
      target_mode: 'shadow',
      page_size: 200,
      reset_cursors: false,
    })
    expect(wrapper.find('[data-testid="sync-pull-summary"]').text()).toContain('12')
    expect(wrapper.find('[data-testid="sync-pull-summary"]').text()).toContain('快速校验一致')

    // 哈希对账
    await wrapper.find('[data-testid="sync-reconcile-bacterial"]').trigger('click')
    await flushPromises()
    expect(mockReconcileCloudDbHashes).toHaveBeenCalledWith('bacterial', {
      target_mode: 'shadow',
      auto_heal: true,
    })
    expect(wrapper.find('[data-testid="sync-reconcile-summary"]').text()).toContain('100')

    // 合库预检
    await wrapper.find('[data-testid="sync-preflight-bacterial"]').trigger('click')
    await flushPromises()
    expect(mockPreflightCloudDbMerge).toHaveBeenCalledWith('bacterial')
    expect(wrapper.find('[data-testid="sync-preflight-summary"]').text()).toContain('EC-26-0001')
  })

  it('云库同步卡片主操作区仅保留上传与正式拉取，诊断工具默认折叠并在发现差异时提供快捷修复', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockPullCloudDbToLocal
      .mockResolvedValueOnce({
        success: true,
        ok: true,
        profile_id: 'bacterial',
        target_mode: 'production',
        upper_bound_ts: '2026-12-15 10:30:00.000',
        pulled_count: 5,
        deleted_count: 1,
        reconnect_count: 0,
      })
      .mockResolvedValueOnce({
        success: true,
        ok: true,
        profile_id: 'bacterial',
        target_mode: 'shadow',
        compare_mode: 'three_tier_indexed',
        upper_bound_ts: '2026-12-15 10:31:00.000',
        pulled_count: 2,
        deleted_count: 0,
        reconnect_count: 0,
        shadow_comparison: {
          matched: false,
          compare_mode: 'three_tier_indexed',
          tables: {
            freezers: {
              matched: false,
              shadow_count: 3,
              prod_count: 1,
              compare_method: 'pk_range_diff',
            },
          },
        },
      })
    mockReconcileCloudDbHashes.mockResolvedValue({
      success: true,
      ok: true,
      profile_id: 'bacterial',
      target_mode: 'production',
      total_cloud_rows: 3,
      total_local_rows: 1,
      drift_count: 2,
      healed_count: 2,
      checked_at: '2026-12-15T10:32:00Z',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()
    await wrapper.find('[data-testid="cloud-db-tab-sync"]').trigger('click')

    // 1. 原生 details 诊断工具区默认折叠
    const detailsEl = wrapper.find('[data-testid="sync-tools-details-bacterial"]')
    expect(detailsEl.exists()).toBe(true)
    expect((detailsEl.element as HTMLDetailsElement).open).toBe(false)

    // 2. 主操作区「从云端拉取」触发确认后拉取到正式库
    const pullProdBtn = wrapper.find('[data-testid="sync-pull-prod-bacterial"]')
    expect(pullProdBtn.exists()).toBe(true)
    await pullProdBtn.trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockPullCloudDbToLocal).toHaveBeenNthCalledWith(1, 'bacterial', {
      target_mode: 'production',
      page_size: 200,
      reset_cursors: false,
    })

    // 3. 只读对比发现差异后，差异摘要卡直接渲染快捷「从云端补拉修复」按钮
    await wrapper.find('[data-testid="sync-pull-shadow-bacterial"]').trigger('click')
    await flushPromises()
    const healBtn = wrapper.find('[data-testid="sync-diff-heal-btn"]')
    expect(healBtn.exists()).toBe(true)
    await healBtn.trigger('click')
    await flushPromises()
    expect(mockReconcileCloudDbHashes).toHaveBeenCalledWith('bacterial', {
      target_mode: 'shadow',
      auto_heal: true,
    })
  })

  it('Phase 2C Tab 3 展示拉取游标并支持人工冲突处置与唯一键强覆禁用守卫', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockGetCloudDbPullStatus.mockResolvedValue({
      success: true,
      ok: true,
      device_id: 'dev-03',
      cursors: [
        {
          db_target: 'bacterial',
          table_name: 'bacterial_samples',
          last_cursor_ts: '2026-12-08 01:00:00.000',
          last_cursor_pk: 'smp-100',
          in_flight_active: false,
          last_pulled_rows: 484,
        },
      ],
    })
    mockGetCloudDbSyncStatus.mockResolvedValue({
      success: true,
      ok: true,
      sync_enabled: true,
      device_id: 'dev-03',
      outbox_counts: { pending: 1, pushed: 50, conflict: 2, failed: 0, total: 53 },
      by_target: {
        bacterial: { pending: 1, pushed: 20, conflict: 2, failed: 0, total: 23 },
        viral: { pending: 0, pushed: 30, conflict: 0, failed: 0, total: 30 },
      },
      open_conflict_count: 2,
      conflicts: [
        {
          conflict_id: 'cnf-ver-1',
          db_target: 'bacterial',
          table_name: 'bacterial_samples',
          entity_id: 'smp-1',
          conflict_type: 'version_conflict',
          message: '版本号滞后',
          local_sync_version: 2,
          remote_sync_version: 5,
          status: 'open',
          created_at: '2026-12-08 01:10:00',
        },
        {
          conflict_id: 'cnf-uniq-2',
          db_target: 'bacterial',
          table_name: 'bacterial_samples',
          entity_id: 'smp-2',
          conflict_type: 'unique_key_conflict',
          message: '编号唯一键冲突',
          local_sync_version: 1,
          remote_sync_version: 2,
          status: 'open',
          created_at: '2026-12-08 01:12:00',
        },
      ],
    })
    mockResolveCloudDbConflict.mockResolvedValue({
      success: true,
      ok: true,
      conflict_id: 'cnf-ver-1',
      resolution: 'adopt_cloud',
      status: 'resolved',
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    expect(wrapper.find('[data-testid="cloud-db-tab-conflicts-badge"]').text()).toBe('2')
    await wrapper.find('[data-testid="cloud-db-tab-conflicts"]').trigger('click')

    expect(wrapper.find('[data-testid="outbox-split-pending"]').text()).toContain('1')
    expect(wrapper.find('[data-testid="outbox-split-pending"]').text()).toContain('0')
    expect(wrapper.find('[data-testid="outbox-split-pushed"]').text()).toContain('20')
    expect(wrapper.find('[data-testid="outbox-split-pushed"]').text()).toContain('30')

    const cursorsTable = wrapper.find('[data-testid="pull-cursors-table"]')
    expect(cursorsTable.exists()).toBe(true)
    expect(cursorsTable.text()).toContain('bacterial_samples')
    expect(cursorsTable.text()).toContain('smp-100')

    // unique_key_conflict 禁止 force_local
    const forceBlockedBtn = wrapper.find('[data-testid="conflict-force-cnf-uniq-2"]')
    expect((forceBlockedBtn.element as HTMLButtonElement).disabled).toBe(true)

    // 填写备注并执行 adopt_cloud
    await wrapper.find('[data-testid="conflict-note-cnf-ver-1"]').setValue('以云端主库为准')
    await wrapper.find('[data-testid="conflict-adopt-cnf-ver-1"]').trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockResolveCloudDbConflict).toHaveBeenCalledWith('cnf-ver-1', {
      resolution: 'adopt_cloud',
      resolution_note: '以云端主库为准',
      target_mode: 'production',
    })
  })

  it('Phase 4 Tab 4 默认展示未启用待机横幅并支持初始化管理员、试登录与全局开关确认', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    mockBootstrapAuthAdmin.mockResolvedValue({
      success: true,
      ok: true,
      token: 'tok-admin-1',
      user: {
        user_id: 'u-1',
        username: 'lab_admin',
        display_name: '实验室管理员',
        role: 'admin',
        is_active: true,
      },
    })
    mockAuthLogin.mockResolvedValue({
      success: true,
      ok: true,
      token: 'tok-session-2',
      user: {
        user_id: 'u-1',
        username: 'lab_admin',
        display_name: '实验室管理员',
        role: 'admin',
        is_active: true,
      },
    })
    mockAuthLogout.mockResolvedValue({ success: true, ok: true })
    mockToggleAuthEnabled.mockResolvedValue({
      success: true,
      ok: true,
      auth_enabled: true,
    })

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    await wrapper.find('[data-testid="cloud-db-tab-auth"]').trigger('click')

    const standbyBanner = wrapper.find('[data-testid="auth-standby-banner"]')
    expect(standbyBanner.exists()).toBe(true)
    expect(standbyBanner.text()).toContain('未启用（待机中）')
    expect(standbyBanner.text()).toContain('免登录正常运行')

    // 初始化管理员表单校验与提交
    const initForm = wrapper.find('[data-testid="auth-bootstrap-form"]')
    expect(initForm.find('input#auth-init-username').attributes('autocomplete')).toBe('username')
    expect(initForm.find('input#auth-init-password').attributes('autocomplete')).toBe('new-password')

    await initForm.find('input#auth-init-username').setValue('lab_admin')
    await initForm.find('input#auth-init-display-name').setValue('实验室管理员')
    await initForm.find('input#auth-init-password').setValue('StrongPass123!')
    await initForm.trigger('submit')
    await flushPromises()

    expect(mockBootstrapAuthAdmin).toHaveBeenCalledWith({
      username: 'lab_admin',
      display_name: '实验室管理员',
      password: 'StrongPass123!',
    })

    // 账户试登录表单
    const loginForm = wrapper.find('[data-testid="auth-login-form"]')
    expect(loginForm.find('input#auth-login-username').attributes('autocomplete')).toBe('username')
    expect(loginForm.find('input#auth-login-password').attributes('autocomplete')).toBe('current-password')

    await loginForm.find('input#auth-login-username').setValue('lab_admin')
    await loginForm.find('input#auth-login-password').setValue('StrongPass123!')
    await loginForm.trigger('submit')
    await flushPromises()

    expect(mockAuthLogin).toHaveBeenCalledWith({
      username: 'lab_admin',
      password: 'StrongPass123!',
    })
    expect(wrapper.find('[data-testid="auth-current-session"]').text()).toContain('lab_admin')

    // 退出试登录
    await wrapper.find('[data-testid="auth-logout-btn"]').trigger('click')
    await flushPromises()
    expect(mockAuthLogout).toHaveBeenCalledWith('tok-session-2')

    // 启用全局认证开关需经过二次确认
    await wrapper.find('[data-testid="auth-toggle-btn"]').trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockToggleAuthEnabled).toHaveBeenCalledWith(true)
  })

  it('连接与表结构卡片支持单卡收起与展开，紧凑展示核心连接参数', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())
    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    const viralCard = wrapper.find('[data-testid="cloud-db-card-viral"]')
    expect(viralCard.exists()).toBe(true)
    expect(viralCard.classes()).not.toContain('is-collapsed')

    await wrapper.find('[data-testid="toggle-card-viral"]').trigger('click')
    expect(viralCard.classes()).toContain('is-collapsed')

    await wrapper.find('[data-testid="toggle-card-viral"]').trigger('click')
    expect(viralCard.classes()).not.toContain('is-collapsed')
  })
})
