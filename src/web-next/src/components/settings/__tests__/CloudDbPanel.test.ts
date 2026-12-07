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
    mockConfirm.mockReset()
    mockConfirm.mockResolvedValue(true)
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
})
