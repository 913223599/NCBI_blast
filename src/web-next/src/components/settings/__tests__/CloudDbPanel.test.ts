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

function createMockProfiles(overrides: Partial<Record<'viral' | 'bacterial', Record<string, unknown>>> = {}) {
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
    ],
  }
}

describe('CloudDbPanel 云端数据库配置与连通性测试面板', () => {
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
  })

  it('渲染双集群配置卡片、空态提示、脱敏密码徽章与 sys 风险提醒', async () => {
    mockGetCloudDbConfigs.mockResolvedValue(createMockProfiles())

    const CloudDbPanel = (await import('../CloudDbPanel.vue')).default
    const wrapper = mount(CloudDbPanel)
    await flushPromises()

    const viralCard = wrapper.find('[data-testid="cloud-db-card-viral"]')
    const bacterialCard = wrapper.find('[data-testid="cloud-db-card-bacterial"]')
    expect(viralCard.exists()).toBe(true)
    expect(bacterialCard.exists()).toBe(true)

    expect(viralCard.text()).toContain('尚未配置连接参数')
    expect(bacterialCard.text()).toContain('Ba******99')

    const dbInput = viralCard.find('input[data-field="database"]')
    await dbInput.setValue('sys')
    expect(viralCard.text()).toContain('biobank_viral')

    expect(typeof registeredEventCb).toBe('function')
  })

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

    // 展开高级参数检查与修改
    const advBtn = bacterialCard.find('[data-testid="toggle-advanced-bacterial"]')
    await advBtn.trigger('click')
    const poolInput = bacterialCard.find('input[data-field="pool_size"]')
    expect(poolInput.exists()).toBe(true)
    await poolInput.setValue('5')

    // 未填新密码直接保存
    const saveBtn = bacterialCard.find('[data-testid="save-btn-bacterial"]')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(mockSaveCloudDbConfig).toHaveBeenCalledTimes(1)
    const [savedPid, savedPayload] = mockSaveCloudDbConfig.mock.calls[0]!
    expect(savedPid).toBe('bacterial')
    expect(savedPayload.pool_size).toBe(5)
    expect(savedPayload.password).toBeUndefined()
    expect(savedPayload.clear_password).toBeUndefined()

    // 测试连接
    const testBtn = bacterialCard.find('[data-testid="test-btn-bacterial"]')
    await testBtn.trigger('click')
    await flushPromises()

    expect(mockTestCloudDbConnection).toHaveBeenCalledTimes(1)
    expect(bacterialCard.text()).toContain('TLSv1.3')
    expect(bacterialCard.text()).toContain('218.4')
    expect(bacterialCard.text()).toContain('8.0.11-TiDB-v8.5.3-serverless')

    // 清空密码（需确认对话框）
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

    // 1. 检查表结构
    const inspectBtn = bacterialCard.find('[data-testid="inspect-schema-btn-bacterial"]')
    expect(inspectBtn.exists()).toBe(true)
    await inspectBtn.trigger('click')
    await flushPromises()

    expect(mockInspectCloudDbSchema).toHaveBeenCalledWith('bacterial')
    expect(bacterialCard.text()).toContain('12 / 12')
    expect(bacterialCard.text()).toContain('20261207_v2_1')

    // 2. Dry-Run 预览
    const dryRunBtn = bacterialCard.find('[data-testid="dry-run-migrate-btn-bacterial"]')
    expect(dryRunBtn.exists()).toBe(true)
    await dryRunBtn.trigger('click')
    await flushPromises()

    expect(mockMigrateCloudDbSchema).toHaveBeenNthCalledWith(1, 'bacterial', {
      dry_run: true,
      run_explain_checks: false,
    })
    expect(bacterialCard.text()).toContain('strains')
    expect(bacterialCard.text()).toContain('strain_aliases')

    // 3. 初始化表结构：取消时不执行
    const migrateBtn = bacterialCard.find('[data-testid="migrate-btn-bacterial"]')
    expect(migrateBtn.exists()).toBe(true)
    mockConfirm.mockResolvedValueOnce(false)
    await migrateBtn.trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockMigrateCloudDbSchema).toHaveBeenCalledTimes(1)

    // 4. 初始化表结构：确认后执行并展示 EXPLAIN Point_Get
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
    expect(auditBtn.exists()).toBe(true)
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

    const syncPanel = wrapper.find('[data-testid="cloud-sync-panel"]')
    expect(syncPanel.exists()).toBe(true)
    expect(syncPanel.text()).toContain('dev-lab-workstation-01')
    expect(syncPanel.text()).toContain('14')
    expect(syncPanel.text()).toContain('82')
    expect(syncPanel.text()).toContain('2')
    expect(syncPanel.text()).toContain('1')
    expect(syncPanel.text()).toContain('已关闭（仅允许影子预演）')

    expect(syncPanel.find('[data-testid="sync-toggle-btn"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-dry-run-bacterial"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-push-bacterial"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-dry-run-viral"]').exists()).toBe(true)
    expect(syncPanel.find('[data-testid="sync-push-viral"]').exists()).toBe(true)
    expect((syncPanel.find('[data-testid="sync-push-bacterial"]').element as HTMLButtonElement).disabled).toBe(true)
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

    const pushBtn = wrapper.find('[data-testid="sync-push-bacterial"]')
    // 未确认时不执行推送
    mockConfirm.mockResolvedValueOnce(false)
    await pushBtn.trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockPushCloudDbOutbox).not.toHaveBeenCalled()

    // 确认后提交 dry_run: false 且刷新 syncStatus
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
          conflict_type: 'version_mismatch',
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

    await wrapper.find('[data-testid="sync-dry-run-viral"]').trigger('click')
    await flushPromises()

    const conflictsPanel = wrapper.find('[data-testid="sync-conflicts-panel"]')
    expect(conflictsPanel.exists()).toBe(true)
    expect(conflictsPanel.text()).toContain('bacterial')
    expect(conflictsPanel.text()).toContain('strains')
    expect(conflictsPanel.text()).toContain('ST-2026-009')
    expect(conflictsPanel.text()).toContain('version_mismatch')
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

    await wrapper.find('[data-testid="sync-dry-run-bacterial"]').trigger('click')
    await flushPromises()

    const summary = wrapper.find('[data-testid="sync-push-summary"]')
    expect(summary.text()).toContain('bacterial_samples')
    expect(summary.text()).toContain('12')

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
})
