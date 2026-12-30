import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type {
  BiobankConnectorRecord,
  BiobankPluginItem,
  BiobankSyncRun,
  RemoteCatalogPluginEntry,
} from '../../../bridge/domains/biobankConnectors'

const mockBridge = {
  listBiobankPlugins: vi.fn(),
  toggleBiobankPlugin: vi.fn(),
  installBiobankPluginZip: vi.fn(),
  fetchRemotePluginCatalog: vi.fn(),
  installRemoteBiobankPlugin: vi.fn(),
  uninstallBiobankPlugin: vi.fn(),
  installBiobankPluginDeps: vi.fn(),
  listBiobankConnectors: vi.fn(),
  createBiobankConnector: vi.fn(),
  updateBiobankConnector: vi.fn(),
  deleteBiobankConnector: vi.fn(),
  testBiobankConnector: vi.fn(),
  buildConnectorOAuthUrl: vi.fn(),
  exchangeConnectorOAuthCode: vi.fn(),
  listConnectorSheets: vi.fn(),
  updateConnectorAutoSync: vi.fn(),
  checkConnectorNow: vi.fn(),
  pushMatchingToConnector: vi.fn(),
  pushStrainRecordsToConnector: vi.fn(),
  getBiobankSyncSchedulerStatus: vi.fn(),
  pauseBiobankSyncScheduler: vi.fn(),
  resumeBiobankSyncScheduler: vi.fn(),
  parseOnlineDocUrl: vi.fn(),
  getBrowserLoginStatus: vi.fn(),
  openBrowserLogin: vi.fn(),
  previewBiobankSync: vi.fn(),
  commitBiobankSync: vi.fn(),
  listBiobankSyncRuns: vi.fn(),
  getBiobankSyncSnapshot: vi.fn(),
  deleteBiobankSyncRun: vi.fn(),
  cleanupBiobankSyncRuns: vi.fn(),
  listMatchingPanels: vi.fn(),
  db_load_freezers: vi.fn().mockResolvedValue([]),
  db_load_all_records: vi.fn().mockResolvedValue([]),
  sync_event: { connect: vi.fn() },
}

const mockInitFromDatabase = vi.fn().mockResolvedValue(undefined)
const mockShowNotification = vi.fn()
const mockConfirm = vi.fn().mockResolvedValue(true)

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
  getClientId: () => 'test-client-w2c',
}))

vi.mock('../../../stores/app', () => ({
  useAppStore: () => ({
    locale: 'zh_CN',
    translations: {},
    translationsLocale: null,
    showNotification: mockShowNotification,
  }),
}))

vi.mock('../../../stores/strain', () => ({
  useStrainStore: () => ({
    initFromDatabase: mockInitFromDatabase,
  }),
}))

vi.mock('../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: mockConfirm,
  }),
}))

import ConnectorsModule from '../modules/connectors/ConnectorsModule.vue'
import ConnectorConfigModal from '../modules/connectors/components/ConnectorConfigModal.vue'
import PluginCatalogPanel from '../modules/connectors/components/PluginCatalogPanel.vue'
import SyncPreviewDrawer from '../modules/connectors/components/SyncPreviewDrawer.vue'

function makeBuiltinPlugins(): BiobankPluginItem[] {
  return [
    {
      plugin_id: 'tencent_docs_browser',
      enabled: true,
      installed: true,
      missing_dependencies: [],
      source_kind: 'builtin',
      manifest: {
        plugin_id: 'tencent_docs_browser',
        name: '腾讯文档扫码直连 (个人/企业版)',
        version: '1.0.0',
        description: '打开内置浏览器由用户微信/企业微信扫码登录读取在线表格',
        auth_type: 'none',
        capabilities: ['test_connection', 'list_sheets', 'fetch_sheet', 'browser_login'],
        optional_dependencies: ['openpyxl'],
        source_kind: 'builtin',
        config_schema: [
          { key: 'doc_url', label: '腾讯文档链接', field_type: 'url', required: true },
          { key: 'file_id', label: '文档 File ID', field_type: 'text', required: false },
          { key: 'profile_name', label: '浏览器会话档案名', field_type: 'text', required: false, advanced: true, default: 'default' },
        ],
      },
    },
    {
      plugin_id: 'tencent_docs_openapi',
      enabled: true,
      installed: true,
      missing_dependencies: [],
      source_kind: 'builtin',
      manifest: {
        plugin_id: 'tencent_docs_openapi',
        name: '腾讯文档 OpenAPI V2',
        version: '1.0.0',
        description: '基于 OAuth2 读取在线表格与智能表格',
        auth_type: 'oauth2',
        capabilities: ['test_connection', 'list_sheets', 'fetch_sheet', 'oauth2'],
        optional_dependencies: [],
        source_kind: 'builtin',
        config_schema: [
          { key: 'client_id', label: 'Client ID', field_type: 'text', required: true },
          { key: 'client_secret', label: 'Client Secret', field_type: 'password', required: true },
          { key: 'file_id', label: '文档 File ID', field_type: 'text', required: true },
          { key: 'redirect_uri', label: 'OAuth2 回调地址', field_type: 'url', required: false, advanced: true, default: 'http://127.0.0.1:8765/api/biobank/oauth/callback' },
          {
            key: 'doc_type',
            label: '文档类型',
            field_type: 'select',
            default: 'sheet',
            options: [
              { label: '在线表格', value: 'sheet' },
              { label: '智能表格', value: 'smartsheet' },
            ],
          },
        ],
      },
    },
    {
      plugin_id: 'clipboard_tabular',
      enabled: true,
      installed: true,
      missing_dependencies: [],
      source_kind: 'builtin',
      manifest: {
        plugin_id: 'clipboard_tabular',
        name: '剪贴板表格粘贴',
        version: '1.0.0',
        description: '解析从腾讯文档/WPS/Excel 复制的表格',
        auth_type: 'none',
        capabilities: ['test_connection', 'list_sheets', 'fetch_sheet'],
        optional_dependencies: [],
        source_kind: 'builtin',
        config_schema: [
          { key: 'source_doc_url', label: '源文档链接', field_type: 'url', required: false },
          { key: 'cached_text', label: '默认缓存文本', field_type: 'textarea', required: false },
        ],
      },
    },
    {
      plugin_id: 'local_file_sync',
      enabled: true,
      installed: true,
      missing_dependencies: ['openpyxl'],
      source_kind: 'builtin',
      manifest: {
        plugin_id: 'local_file_sync',
        name: '本地文件/目录同步',
        version: '1.0.0',
        description: '读取本地 xlsx/csv/tsv/json 文件或目录',
        auth_type: 'local',
        capabilities: ['test_connection', 'list_sheets', 'fetch_sheet'],
        optional_dependencies: ['openpyxl'],
        source_kind: 'builtin',
        config_schema: [
          { key: 'path', label: '本地路径', field_type: 'path', required: true },
          { key: 'watch_enabled', label: '启用增量检测', field_type: 'boolean', default: false },
        ],
      },
    },
    {
      plugin_id: 'feishu_bitable',
      enabled: false,
      installed: true,
      missing_dependencies: [],
      source_kind: 'builtin',
      manifest: {
        plugin_id: 'feishu_bitable',
        name: '飞书多维表格',
        version: '1.0.0',
        description: '飞书开放平台多维表格连接器',
        auth_type: 'app_secret',
        capabilities: ['test_connection', 'list_sheets', 'fetch_sheet'],
        optional_dependencies: [],
        source_kind: 'builtin',
        config_schema: [
          { key: 'app_id', label: 'App ID', field_type: 'text', required: true },
          { key: 'app_secret', label: 'App Secret', field_type: 'password', required: true },
        ],
      },
    },
    {
      plugin_id: 'ext_lab_lims',
      enabled: true,
      installed: true,
      missing_dependencies: [],
      source_kind: 'local_zip',
      manifest: {
        plugin_id: 'ext_lab_lims',
        name: '实验室 LIMS 扩展',
        version: '0.4.2',
        description: '第三方扩展连接器',
        auth_type: 'app_secret',
        capabilities: ['fetch_sheet'],
        optional_dependencies: [],
        source_kind: 'local_zip',
        config_schema: [],
      },
    },
  ]
}

function makeSampleConnectors(): BiobankConnectorRecord[] {
  return [
    {
      id: 'conn_qq_01',
      plugin_id: 'tencent_docs_openapi',
      name: '实验室噬菌体配型总表',
      enabled: true,
      target_type: 'matching_assays',
      config: { client_id: 'app_12345', file_id: 'doc_abc', doc_type: 'sheet' },
      masked_secrets: { client_secret: 'ab****yz' },
      mapping_profile: {},
      last_sync_status: 'completed',
      last_sync_at: '2026-12-01T09:00:00Z',
      last_error: null,
      created_at: '2026-11-30T08:00:00Z',
      updated_at: '2026-12-01T09:00:00Z',
    },
    {
      id: 'conn_clip_01',
      plugin_id: 'clipboard_tabular',
      name: '剪贴板快速粘贴同步',
      enabled: true,
      target_type: 'matching_assays',
      config: {},
      masked_secrets: {},
      mapping_profile: {},
      last_sync_status: null,
      last_sync_at: null,
      last_error: null,
      created_at: '2026-12-01T08:00:00Z',
      updated_at: '2026-12-01T08:00:00Z',
    },
  ]
}

function makeSampleRuns(): BiobankSyncRun[] {
  return [
    {
      id: 'run_001',
      connector_id: 'conn_qq_01',
      target_type: 'matching_assays',
      panel_id: 'panel_01',
      status: 'completed',
      total_rows: 12,
      inserted_count: 10,
      updated_count: 2,
      conflict_count: 0,
      skipped_count: 0,
      snapshot_rel_path: 'storage/biobank/snapshots/conn_qq_01/run_001.json',
      diff_summary: { strategy: 'overwrite_remote' },
      error_message: null,
      started_at: '2026-12-01T09:00:00Z',
      finished_at: '2026-12-01T09:00:03Z',
    },
  ]
}

describe('W2-C 在线文档与数据插件子工作台', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockBridge.listBiobankPlugins.mockResolvedValue({ plugins: makeBuiltinPlugins() })
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: makeSampleConnectors() })
    mockBridge.listBiobankSyncRuns.mockResolvedValue({ runs: makeSampleRuns() })
    mockBridge.getBrowserLoginStatus.mockResolvedValue({ ok: true, status: { logged_in: false } })
    mockBridge.getBiobankSyncSchedulerStatus.mockResolvedValue({
      running: true,
      paused: false,
      active_connector_id: null,
      tick_interval_sec: 30,
      scheduled_connectors: [],
    })
    mockBridge.pauseBiobankSyncScheduler.mockResolvedValue({
      running: true,
      paused: true,
      active_connector_id: null,
      tick_interval_sec: 30,
      scheduled_connectors: [],
    })
    mockBridge.resumeBiobankSyncScheduler.mockResolvedValue({
      running: true,
      paused: false,
      active_connector_id: null,
      tick_interval_sec: 30,
      scheduled_connectors: [],
    })
    mockBridge.updateConnectorAutoSync.mockResolvedValue({
      connector: {
        ...makeSampleConnectors()[0]!,
        auto_sync_enabled: true,
        sync_interval_minutes: 15,
      },
    })
    mockBridge.checkConnectorNow.mockResolvedValue({
      ok: true,
      connector_id: 'conn_qq_01',
      changed: false,
      status: 'unchanged',
      total_rows: 12,
      run: null,
    })
    mockBridge.listMatchingPanels.mockResolvedValue({
      items: [
        {
          id: 'panel_01',
          name: '铜绿假单胞菌配型面板',
          description: '',
          assay_method: 'spot',
          default_metric: 'lysis_score',
          default_conditions: {},
          connector_id: null,
          last_synced_at: null,
          is_local_archived: false,
          created_at: null,
          updated_at: null,
        },
      ],
    })
  })

  afterEach(() => {
    delete (window as unknown as { electronAPI?: unknown }).electronAPI
  })

  it('工程规范守卫：无 any、无 console.*、无 Emoji、非提交按钮显式 type=button、原生 dialog 不含冗余角色属性', () => {
    const files = [
      resolve(__dirname, '../modules/connectors/ConnectorsModule.vue'),
      resolve(__dirname, '../modules/connectors/composables/useConnectorsWorkspace.ts'),
      resolve(__dirname, '../modules/connectors/components/ConnectorConfigModal.vue'),
      resolve(__dirname, '../modules/connectors/components/ConfigFieldRow.vue'),
      resolve(__dirname, '../modules/connectors/components/SyncPreviewDrawer.vue'),
      resolve(__dirname, '../modules/connectors/components/PluginCatalogPanel.vue'),
    ]
    const emojiPattern = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u
    for (const filePath of files) {
      const src = readFileSync(filePath, 'utf-8')
      expect(src).not.toMatch(/\bconsole\.(log|info|warn|error|debug)\b/)
      expect(src).not.toMatch(/:\s*any\b|as\s+any\b|<any>/)
      expect(emojiPattern.test(src)).toBe(false)
      if (filePath.endsWith('.vue')) {
        const buttonTags = src.match(/<button\b[^>]*>/g) ?? []
        for (const tag of buttonTags) {
          if (!/type\s*=\s*["']submit["']/.test(tag)) {
            expect(tag).toMatch(/type\s*=\s*["']button["']/)
          }
        }
        const dialogTags = src.match(/<dialog\b[^>]*>/g) ?? []
        for (const tag of dialogTags) {
          expect(tag).not.toMatch(/role\s*=\s*["']dialog["']/)
          expect(tag).not.toMatch(/aria-modal/)
        }
      }
    }
  })

  it('主工作台初始化加载插件/连接器/同步记录并渲染连接器卡片与引导空态', async () => {
    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    expect(mockBridge.listBiobankPlugins).toHaveBeenCalledTimes(1)
    expect(mockBridge.listBiobankConnectors).toHaveBeenCalledTimes(1)
    expect(mockBridge.listBiobankSyncRuns).toHaveBeenCalledTimes(1)

    expect(wrapper.text()).toContain('实验室噬菌体配型总表')
    expect(wrapper.text()).toContain('腾讯文档 OpenAPI V2')
    expect(wrapper.text()).toContain('配型谱')
    expect(wrapper.text()).toContain('ab****yz')

    mockBridge.testBiobankConnector.mockResolvedValue({ ok: true, message: '连通正常' })
    const testBtn = wrapper.find('[data-testid="connector-test-conn_qq_01"]')
    await testBtn.trigger('click')
    await flushPromises()
    expect(mockBridge.testBiobankConnector).toHaveBeenCalledWith('conn_qq_01')

    // 空态测试
    mockBridge.listBiobankConnectors.mockResolvedValueOnce({ connectors: [] })
    const refreshBtn = wrapper.find('[data-testid="connectors-refresh-btn"]')
    await refreshBtn.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="connectors-empty-state"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('腾讯文档')
    expect(wrapper.text()).toContain('飞书多维表格')
  })

  it('ConnectorConfigModal 动态表单渲染、密钥脱敏、Electron 路径选择与腾讯文档 OAuth2 引导交换', async () => {
    const openExternal = vi.fn().mockResolvedValue(undefined)
    const openFileDialog = vi.fn().mockResolvedValue(['/data/lab/assays.xlsx'])
    ;(window as unknown as { electronAPI?: unknown }).electronAPI = {
      openExternal,
      openFileDialog,
    }

    mockBridge.buildConnectorOAuthUrl.mockResolvedValue({
      authorize_url: 'https://docs.qq.com/oauth/v2/authorize?client_id=app_12345',
    })
    mockBridge.exchangeConnectorOAuthCode.mockResolvedValue({
      ok: true,
      message: '授权成功',
    })
    mockBridge.updateBiobankConnector.mockResolvedValue({
      connector: makeSampleConnectors()[0],
    })
    mockBridge.testBiobankConnector.mockResolvedValue({ ok: true, message: 'OK' })

    const wrapper = mount(ConnectorConfigModal, {
      props: {
        open: true,
        plugins: makeBuiltinPlugins(),
        connector: makeSampleConnectors()[0]!,
      },
    })
    await flushPromises()

    // 密钥输入框必须脱敏：值为空，placeholder 含掩码
    const secretInput = wrapper.find('[data-testid="config-field-client_secret"]')
    expect((secretInput.element as HTMLInputElement).value).toBe('')
    expect(secretInput.attributes('placeholder')).toContain('ab****yz')

    // OAuth2 引导区：打开授权页 + IME 守卫 + Code 交换
    const authBtn = wrapper.find('[data-testid="oauth-open-btn"]')
    await authBtn.trigger('click')
    await flushPromises()
    expect(mockBridge.buildConnectorOAuthUrl).toHaveBeenCalledWith('conn_qq_01')
    expect(openExternal).toHaveBeenCalledWith('https://docs.qq.com/oauth/v2/authorize?client_id=app_12345')

    const codeInput = wrapper.find('[data-testid="oauth-code-input"]')
    await codeInput.setValue('auth_code_999')
    // IME 组字态按 Enter 不得触发交换
    await codeInput.trigger('keydown', { key: 'Enter', isComposing: true, keyCode: 229 })
    expect(mockBridge.exchangeConnectorOAuthCode).not.toHaveBeenCalled()

    await codeInput.trigger('keydown', { key: 'Enter', isComposing: false })
    await flushPromises()
    expect(mockBridge.exchangeConnectorOAuthCode).toHaveBeenCalledWith('conn_qq_01', 'auth_code_999')

    // 保存并测试连通：未填密钥时不应传入空字符串覆盖原密钥
    const saveTestBtn = wrapper.find('[data-testid="connector-save-test-btn"]')
    await saveTestBtn.trigger('click')
    await flushPromises()
    expect(mockBridge.updateBiobankConnector).toHaveBeenCalledTimes(1)
    const updatePayload = mockBridge.updateBiobankConnector.mock.calls[0]![1] as Record<string, unknown>
    expect(updatePayload.secrets).toBeUndefined()
    expect(mockBridge.testBiobankConnector).toHaveBeenCalledWith('conn_qq_01')

    // 切换到 local_file_sync 创建模式验证 path 浏览按钮
    const localWrapper = mount(ConnectorConfigModal, {
      props: {
        open: true,
        plugins: makeBuiltinPlugins(),
        connector: null,
        presetPluginId: 'local_file_sync',
      },
    })
    await flushPromises()
    const browseBtn = localWrapper.find('[data-testid="browse-path-path"]')
    await browseBtn.trigger('click')
    await flushPromises()
    expect(openFileDialog).toHaveBeenCalledTimes(1)
    const pathInput = localWrapper.find('[data-testid="config-field-path"]')
    expect((pathInput.element as HTMLInputElement).value).toBe('/data/lab/assays.xlsx')
  })

  it('SyncPreviewDrawer 剪贴板宽表同步差异预览与提交并刷新 strainStore', async () => {
    mockBridge.previewBiobankSync.mockResolvedValue({
      connector_id: 'conn_clip_01',
      target_type: 'matching_assays',
      layout_mode: 'wide_matrix',
      total_rows: 2,
      counts: { new: 1, update: 0, conflict: 1, skip: 0 },
      headers: ['Phage', 'PAO1', 'PA14'],
      normalized_preview: [
        {
          status: 'new',
          matched_id: null,
          phage_name: 'Phage_A',
          host_name: 'PAO1',
          spot_grade: 'CL',
          lysis_score: 4,
          eop: null,
        },
        {
          status: 'conflict',
          matched_id: 'assay_1',
          phage_name: 'Phage_A',
          host_name: 'PA14',
          spot_grade: '++',
          lysis_score: 2,
          eop: 0.25,
        },
      ],
    })
    mockBridge.commitBiobankSync.mockResolvedValue({
      run: {
        ...makeSampleRuns()[0]!,
        id: 'run_new_clip',
        inserted_count: 1,
        updated_count: 1,
      },
    })

    const wrapper = mount(SyncPreviewDrawer, {
      props: {
        open: true,
        connector: makeSampleConnectors()[1]!,
        panels: [
          {
            id: 'panel_01',
            name: '铜绿假单胞菌配型面板',
            description: '',
            assay_method: 'spot',
            default_metric: 'lysis_score',
            default_conditions: {},
            connector_id: null,
            last_synced_at: null,
            is_local_archived: false,
            created_at: null,
            updated_at: null,
          },
        ],
      },
    })
    await flushPromises()

    await wrapper.find('[data-testid="sync-layout-select"]').setValue('wide_matrix')
    await wrapper.find('[data-testid="sync-panel-select"]').setValue('panel_01')
    await wrapper.find('[data-testid="sync-clipboard-textarea"]').setValue('Phage\tPAO1\tPA14\nPhage_A\tCL\t++')

    await wrapper.find('[data-testid="sync-preview-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.previewBiobankSync).toHaveBeenCalledWith(
      expect.objectContaining({
        connector_id: 'conn_clip_01',
        target_type: 'matching_assays',
        layout_mode: 'wide_matrix',
        panel_id: 'panel_01',
        raw_text: 'Phage\tPAO1\tPA14\nPhage_A\tCL\t++',
      })
    )
    expect(wrapper.text()).toContain('Phage_A')
    expect(wrapper.text()).toContain('PAO1')
    expect(wrapper.text()).toContain('PA14')

    await wrapper.find('[data-testid="sync-strategy-select"]').setValue('overwrite_remote')
    await wrapper.find('[data-testid="sync-commit-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.commitBiobankSync).toHaveBeenCalledWith(
      expect.objectContaining({
        connector_id: 'conn_clip_01',
        conflict_strategy: 'overwrite_remote',
      })
    )
    expect(wrapper.emitted('committed')).toBeTruthy()
  })

  it('ConnectorsModule 提交同步后刷新 strainStore 与 syncRuns，并支持查看本地快照', async () => {
    mockBridge.getBiobankSyncSnapshot.mockResolvedValue({
      snapshot: {
        run_id: 'run_001',
        connector_id: 'conn_qq_01',
        dataset: {
          headers: ['phage_name', 'host_name', 'spot_grade'],
          rows: [['Phage_X', 'Host_1', '+++']],
          source_label: 'tencent_docs',
          fetched_at: '2026-12-01T09:00:00Z',
        },
        normalized_rows: [{ phage_name: 'Phage_X', host_name: 'Host_1', spot_grade: '+++' }],
      },
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    // 切换到快照历史 Tab
    await wrapper.find('[data-testid="connectors-tab-snapshots"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('storage/biobank/snapshots/conn_qq_01/run_001.json')
    await wrapper.find('[data-testid="view-snapshot-run_001"]').trigger('click')
    await flushPromises()

    expect(mockBridge.getBiobankSyncSnapshot).toHaveBeenCalledWith('run_001')
    expect(wrapper.text()).toContain('Phage_X')
    expect(wrapper.text()).toContain('Host_1')

    // 触发 SyncPreviewDrawer 的 committed 回调时刷新 strainStore
    await wrapper.find('[data-testid="connectors-tab-sources"]').trigger('click')
    await wrapper.find('[data-testid="connector-sync-conn_qq_01"]').trigger('click')
    await flushPromises()

    const drawer = wrapper.findComponent(SyncPreviewDrawer)
    drawer.vm.$emit('committed')
    await flushPromises()
    expect(mockInitFromDatabase).toHaveBeenCalledWith(true)
  })

  it('PluginCatalogPanel 插件启停、依赖安装、外部插件卸载、本地 ZIP 上传与自定义远程清单拉取安装', async () => {
    const remoteCatalog: RemoteCatalogPluginEntry[] = [
      {
        plugin_id: 'remote_shimo_sync',
        name: '石墨文档同步插件',
        version: '1.2.0',
        description: '通过远程清单 SHA-256 校验安装',
        download_url: 'https://plugins.example.org/shimo-1.2.0.zip',
        sha256: 'a1b2c3d4e5f678901234567890abcdef1234567890abcdef1234567890abcdef',
        dependencies: ['httpx'],
      },
    ]

    mockBridge.toggleBiobankPlugin.mockResolvedValue({ plugin: makeBuiltinPlugins()[3] })
    mockBridge.installBiobankPluginDeps.mockResolvedValue({ ok: true, installed: ['openpyxl'] })
    mockBridge.uninstallBiobankPlugin.mockResolvedValue({ ok: true, plugin_id: 'ext_lab_lims' })
    mockBridge.installBiobankPluginZip.mockResolvedValue({
      plugin: {
        ...makeBuiltinPlugins()[4]!,
        plugin_id: 'zip_custom_plugin',
      },
    })
    mockBridge.fetchRemotePluginCatalog.mockResolvedValue({
      catalog: { plugins: remoteCatalog },
    })
    mockBridge.installRemoteBiobankPlugin.mockResolvedValue({
      plugin: {
        ...makeBuiltinPlugins()[4]!,
        plugin_id: 'remote_shimo_sync',
        source_kind: 'remote_url',
      },
    })

    const wrapper = mount(PluginCatalogPanel, {
      props: {
        plugins: makeBuiltinPlugins(),
        remoteCatalogUrl: '',
        remoteCatalogItems: [],
      },
    })

    // 切换启用状态
    await wrapper.find('[data-testid="plugin-toggle-feishu_bitable"]').trigger('click')
    await flushPromises()
    expect(mockBridge.toggleBiobankPlugin).toHaveBeenCalledWith('feishu_bitable', true)

    // 安装缺失依赖
    await wrapper.find('[data-testid="plugin-deps-local_file_sync"]').trigger('click')
    await flushPromises()
    expect(mockBridge.installBiobankPluginDeps).toHaveBeenCalledWith('local_file_sync')

    // 卸载外部插件
    await wrapper.find('[data-testid="plugin-uninstall-ext_lab_lims"]').trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalled()
    expect(mockBridge.uninstallBiobankPlugin).toHaveBeenCalledWith('ext_lab_lims')

    // 本地 ZIP 上传
    const zipFile = new File([new Uint8Array([80, 75, 3, 4])], 'demo-plugin.zip', {
      type: 'application/zip',
    })
    const fileInput = wrapper.find('[data-testid="plugin-zip-input"]')
    Object.defineProperty(fileInput.element, 'files', {
      value: [zipFile],
      configurable: true,
    })
    await fileInput.trigger('change')
    await flushPromises()
    expect(mockBridge.installBiobankPluginZip).toHaveBeenCalledWith(zipFile)

    // 远程清单 URL 拉取（含 IME 守卫）及 SHA-256 安装
    const urlInput = wrapper.find('[data-testid="remote-catalog-url-input"]')
    await urlInput.setValue('https://plugins.example.org/catalog.json')
    await urlInput.trigger('keydown', { key: 'Enter', isComposing: true, keyCode: 229 })
    expect(mockBridge.fetchRemotePluginCatalog).not.toHaveBeenCalled()

    await urlInput.trigger('keydown', { key: 'Enter', isComposing: false })
    await flushPromises()
    expect(mockBridge.fetchRemotePluginCatalog).toHaveBeenCalledWith('https://plugins.example.org/catalog.json')

    // 更新 props 展示拉取后的远程清单并点击 SHA-256 校验安装
    await wrapper.setProps({
      remoteCatalogUrl: 'https://plugins.example.org/catalog.json',
      remoteCatalogItems: remoteCatalog,
    })
    await flushPromises()
    expect(wrapper.text()).toContain('a1b2c3d4e5f6')
    await wrapper.find('[data-testid="install-remote-remote_shimo_sync"]').trigger('click')
    await flushPromises()
    expect(mockBridge.installRemoteBiobankPlugin).toHaveBeenCalledWith(
      'https://plugins.example.org/catalog.json',
      'remote_shimo_sync'
    )
  })

  it('支持删除连接器、无剪贴板连接器时一键快速粘贴创建并支持长表列映射调整', async () => {
    mockBridge.deleteBiobankConnector.mockResolvedValue({ ok: true, connector_id: 'conn_qq_01' })
    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    await wrapper.find('[data-testid="connector-delete-conn_qq_01"]').trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalled()
    expect(mockBridge.deleteBiobankConnector).toHaveBeenCalledWith('conn_qq_01')

    // 模拟当前无剪贴板连接器，点击顶栏「从剪贴板快速粘贴同步」自动创建并打开向导
    mockBridge.listBiobankConnectors.mockResolvedValue({
      connectors: [
        {
          id: 'conn_clip_auto',
          plugin_id: 'clipboard_tabular',
          name: '剪贴板表格快速同步',
          enabled: true,
          target_type: 'matching_assays',
          config: { delimiter: 'auto' },
          masked_secrets: {},
          mapping_profile: {},
          last_sync_status: null,
          last_sync_at: null,
          last_error: null,
          created_at: null,
          updated_at: null,
        },
      ],
    })
    mockBridge.createBiobankConnector.mockResolvedValue({
      connector: {
        id: 'conn_clip_auto',
        plugin_id: 'clipboard_tabular',
        name: '剪贴板表格快速同步',
        enabled: true,
        target_type: 'matching_assays',
        config: { delimiter: 'auto' },
        masked_secrets: {},
        mapping_profile: {},
        last_sync_status: null,
        last_sync_at: null,
        last_error: null,
        created_at: null,
        updated_at: null,
      },
    })
    await wrapper.find('[data-testid="connectors-refresh-btn"]').trigger('click')
    await flushPromises()

    // 模拟空列表后点击快速粘贴
    mockBridge.listBiobankConnectors.mockResolvedValueOnce({ connectors: [] })
    await wrapper.find('[data-testid="connectors-refresh-btn"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="connectors-quick-clipboard-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.createBiobankConnector).toHaveBeenCalledWith(
      expect.objectContaining({ plugin_id: 'clipboard_tabular' })
    )

    // 长表列映射与 TS 接口形态 preview_items 兼容验证
    mockBridge.previewBiobankSync.mockResolvedValueOnce({
      connector_id: 'conn_clip_auto',
      target_type: 'matching_assays',
      layout_mode: 'long_table',
      detected_headers: ['PhageCol', 'HostCol', 'GradeCol', 'EopCol', 'PlaqueCol'],
      total_rows: 1,
      counts: { insert: 1, update: 0, conflict: 0, skip: 0 },
      preview_items: [
        {
          action: 'insert',
          external_row_key: 'clip::P1::H1',
          summary: 'P1 x H1',
          data: {
            phage_name: 'P1',
            host_name: 'H1',
            spot_grade: '+++',
            eop: 0.8,
            plaque_diameter_mm: 2.5,
            lysis_score: 3,
          },
        },
      ],
    })

    const drawer = wrapper.findComponent(SyncPreviewDrawer)
    await drawer.find('[data-testid="sync-clipboard-textarea"]').setValue('PhageCol\tHostCol\nP1\tH1')
    await drawer.find('[data-testid="sync-preview-btn"]').trigger('click')
    await flushPromises()

    expect(drawer.text()).toContain('PhageCol')
    expect(drawer.text()).toContain('PlaqueCol')
    await drawer.find('#map-phage_name').setValue('PhageCol')
    await drawer.find('#map-plaque_diameter_mm').setValue('PlaqueCol')
    await drawer.find('[data-testid="sync-preview-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.previewBiobankSync).toHaveBeenLastCalledWith(
      expect.objectContaining({
        mapping: expect.objectContaining({
          phage_name: 'PhageCol',
          plaque_diameter_mm: 'PlaqueCol',
        }),
      })
    )
  })

  it('智能粘贴企业版腾讯文档链接预填、高级参数折叠与触发扫码登录', async () => {
    mockBridge.parseOnlineDocUrl.mockResolvedValue({
      ok: true,
      parsed: {
        provider: 'tencent_docs',
        recommended_plugin_id: 'tencent_docs_browser',
        is_enterprise: true,
        doc_type: 'sheet',
        file_id: 'DExampleSheetId0001',
        sheet_id: '',
        table_id: '',
        normalized_url: 'https://saas.docs.qq.com/sheet/DExampleSheetId0001',
        suggested_config: {
          doc_url: 'https://saas.docs.qq.com/sheet/DExampleSheetId0001',
          file_id: 'DExampleSheetId0001',
          doc_type: 'sheet',
        },
        notes: '已识别腾讯文档企业版（sheet），已提取文档 ID：DExampleSheetId0001。',
      },
    })
    mockBridge.createBiobankConnector.mockResolvedValue({
      connector: {
        id: 'conn_browser_01',
        plugin_id: 'tencent_docs_browser',
        name: '腾讯文档企业版-DExample',
        enabled: true,
        target_type: 'matching_assays',
        config: {
          doc_url: 'https://saas.docs.qq.com/sheet/DExampleSheetId0001',
          file_id: 'DExampleSheetId0001',
        },
        masked_secrets: {},
        mapping_profile: {},
        last_sync_status: null,
        last_sync_at: null,
        last_error: null,
        created_at: null,
        updated_at: null,
      },
    })
    mockBridge.openBrowserLogin.mockResolvedValue({
      ok: true,
      logged_in: true,
      message: '已完成扫码登录并保存本地会话',
    })

    // 1. 先打开 OpenAPI 模式验证高级参数折叠与一键切换按钮
    const wrapper = mount(ConnectorConfigModal, {
      props: {
        open: true,
        plugins: makeBuiltinPlugins(),
        connector: null,
        presetPluginId: 'tencent_docs_openapi',
      },
    })
    await flushPromises()

    const advancedDetails = wrapper.find('[data-testid="advanced-fields-details"]')
    expect(advancedDetails.exists()).toBe(true)
    expect(advancedDetails.find('[data-testid="config-field-redirect_uri"]').exists()).toBe(true)

    const switchBtn = wrapper.find('[data-testid="switch-to-browser-plugin-btn"]')
    expect(switchBtn.exists()).toBe(true)
    await switchBtn.trigger('click')
    await flushPromises()
    expect((wrapper.find('[data-testid="connector-plugin-select"]').element as HTMLSelectElement).value).toBe(
      'tencent_docs_browser'
    )

    // 2. 在顶部粘贴腾讯文档企业版 URL 并点击智能识别预填
    const smartInput = wrapper.find('[data-testid="smart-url-input"]')
    await smartInput.setValue('https://saas.docs.qq.com/sheet/DExampleSheetId0001')
    await wrapper.find('[data-testid="smart-url-parse-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.parseOnlineDocUrl).toHaveBeenCalledWith(
      'https://saas.docs.qq.com/sheet/DExampleSheetId0001'
    )
    expect((wrapper.find('[data-testid="config-field-file_id"]').element as HTMLInputElement).value).toBe(
      'DExampleSheetId0001'
    )
    expect(wrapper.find('[data-testid="smart-url-notes"]').text()).toContain('企业版')

    // 3. 点击保存并打开浏览器扫码登录
    await wrapper.find('[data-testid="modal-browser-login-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.createBiobankConnector).toHaveBeenCalledTimes(1)
    expect(mockBridge.openBrowserLogin).toHaveBeenCalledWith(
      'conn_browser_01',
      expect.objectContaining({
        doc_url: 'https://saas.docs.qq.com/sheet/DExampleSheetId0001',
      })
    )
  })

  it('定期变更检测调度条暂停恢复、立即查新同步与多表默认合并选中', async () => {
    const strainConnector: BiobankConnectorRecord = {
      id: 'conn_strain_online',
      plugin_id: 'tencent_docs_browser',
      name: '在线菌株入库总表',
      enabled: true,
      target_type: 'strain_records',
      config: { doc_url: 'https://saas.docs.qq.com/sheet/DExampleSheetId0001', file_id: 'DExampleSheetId0001' },
      masked_secrets: {},
      mapping_profile: {},
      last_sync_status: 'completed',
      last_sync_at: '2026-12-01T10:00:00Z',
      last_error: null,
      auto_sync_enabled: false,
      sync_interval_minutes: 30,
      last_change_status: 'never',
      created_at: '2026-12-01T08:00:00Z',
      updated_at: '2026-12-01T10:00:00Z',
    }
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: [strainConnector] })
    mockBridge.listConnectorSheets.mockResolvedValue({
      sheets: [
        { sheet_id: '__all_strain_sheets__', title: '全部菌株分表合并 (自动跳过编码汇总，共 19 表)', row_count: 503, col_count: 20 },
        { sheet_id: 'sheet_0', title: '编码汇总', row_count: 20, col_count: 5 },
        { sheet_id: 'sheet_1', title: 'HJBV', row_count: 50, col_count: 19 },
      ],
    })
    mockBridge.checkConnectorNow.mockResolvedValueOnce({
      ok: true,
      connector_id: 'conn_strain_online',
      changed: true,
      status: 'synced',
      total_rows: 503,
      run: {
        id: 'run_strain_1',
        connector_id: 'conn_strain_online',
        target_type: 'strain_records',
        panel_id: null,
        status: 'completed',
        total_rows: 503,
        inserted_count: 503,
        updated_count: 0,
        conflict_count: 0,
        skipped_count: 0,
        snapshot_rel_path: 'storage/biobank/snapshots/conn_strain_online/run_strain_1.json',
        diff_summary: null,
        error_message: null,
        started_at: '2026-12-01T10:00:00Z',
        finished_at: '2026-12-01T10:00:02Z',
      },
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    // 1. 调度器状态条暂停切换
    expect(wrapper.find('[data-testid="biobank-scheduler-banner"]').text()).toContain('运行中')
    await wrapper.find('[data-testid="biobank-scheduler-toggle-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.pauseBiobankSyncScheduler).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="biobank-scheduler-banner"]').text()).toContain('已暂停')

    // 2. 开启定期自动检查与更改间隔
    await wrapper.find(`[data-testid="connector-autosync-toggle-${strainConnector.id}"]`).setValue(true)
    await flushPromises()
    expect(mockBridge.updateConnectorAutoSync).toHaveBeenCalledWith(
      strainConnector.id,
      expect.objectContaining({
        auto_sync_enabled: true,
        sync_interval_minutes: 30,
        auto_sync_sheet_id: '__all_strain_sheets__',
      })
    )

    // 3. 点击立即检查并同步，触发建库并刷新全库缓存
    await wrapper.find(`[data-testid="connector-check-now-${strainConnector.id}"]`).trigger('click')
    await flushPromises()
    expect(mockBridge.checkConnectorNow).toHaveBeenCalledWith(strainConnector.id, {
      force_refresh: true,
      force_sync: true,
    })
    expect(mockInitFromDatabase).toHaveBeenCalledWith(true)
    expect(mockShowNotification).toHaveBeenCalledWith(expect.stringContaining('新增 503 条'), 'success')

    // 4. 打开向导抽屉，在 strain_records 模式下自动默认选中 __all_strain_sheets__
    await wrapper.find(`[data-testid="connector-sync-${strainConnector.id}"]`).trigger('click')
    await flushPromises()
    const sheetSelect = wrapper.find('[data-testid="sync-sheet-select"]').element as HTMLSelectElement
    expect(sheetSelect.value).toBe('__all_strain_sheets__')
  })

  it('SyncPreviewDrawer 在 strain_records 模式下支持 country 与 original_code 列映射及预览', async () => {
    mockBridge.previewBiobankSync.mockResolvedValue({
      connector_id: 'conn_clip_01',
      target_type: 'strain_records',
      layout_mode: 'long_table',
      detected_headers: ['菌株编号', '物种', '原编号', '采集地区', '分离来源', '宿主', '入库时间'],
      total_rows: 1,
      counts: { insert: 1, update: 0, conflict: 0, skip: 0 },
      preview_items: [
        {
          action: 'insert',
          external_row_key: 'HJBV0017',
          summary: 'HJBV0017',
          data: {
            sample_code: 'HJBV0017',
            species: '副溶血弧菌',
            strain: 'RAW-07',
            original_code: 'RAW-07',
            sample_type: 'Bacteria',
            country: '山东烟台',
            source: '海水',
            host: '对虾',
            collection_date: '2026-12-01',
            storage_location: 'HJBV-AA-49~51',
          },
        },
      ],
    })

    const wrapper = mount(SyncPreviewDrawer, {
      props: {
        open: true,
        connector: {
          ...makeSampleConnectors()[1]!,
          target_type: 'strain_records',
        },
        panels: [],
      },
    })
    await flushPromises()

    await wrapper.find('[data-testid="sync-clipboard-textarea"]').setValue('菌株编号\t物种\nHJBV0017\t副溶血弧菌')
    await wrapper.find('[data-testid="sync-preview-btn"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('#map-country').exists()).toBe(true)
    expect(wrapper.find('#map-original_code').exists()).toBe(true)
    expect(wrapper.text()).toContain('HJBV0017')
    expect(wrapper.text()).toContain('RAW-07')
    expect(wrapper.text()).toContain('山东烟台')
    expect(wrapper.text()).toContain('对虾')
  })

  it('同步历史与快照支持单条清理、保留最近 5 条与清空全部快照并自动关闭失效快照弹窗', async () => {
    const sampleSixRuns: BiobankSyncRun[] = [
      { ...makeSampleRuns()[0]!, id: 'run_006', started_at: '2026-12-06T09:00:00Z' },
      { ...makeSampleRuns()[0]!, id: 'run_005', started_at: '2026-12-05T09:00:00Z' },
      { ...makeSampleRuns()[0]!, id: 'run_004', started_at: '2026-12-04T09:00:00Z' },
      { ...makeSampleRuns()[0]!, id: 'run_003', started_at: '2026-12-03T09:00:00Z' },
      { ...makeSampleRuns()[0]!, id: 'run_002', started_at: '2026-12-02T09:00:00Z' },
      { ...makeSampleRuns()[0]!, id: 'run_001', started_at: '2026-12-01T09:00:00Z' },
    ]
    mockBridge.listBiobankSyncRuns.mockResolvedValue({ runs: sampleSixRuns })
    mockBridge.getBiobankSyncSnapshot.mockImplementation(async (runId: string) => ({
      snapshot: {
        run_id: runId,
        connector_id: 'conn_qq_01',
        dataset: {
          headers: ['phage_name', 'host_name'],
          rows: [[`Phage_${runId}`, 'Host_1']],
          source_label: 'tencent_docs',
          fetched_at: '2026-12-06T09:00:00Z',
        },
        normalized_rows: [],
      },
    }))
    mockBridge.deleteBiobankSyncRun.mockResolvedValue({
      run_id: 'run_006',
      deleted_runs: 1,
      deleted_files: 1,
    })
    mockBridge.cleanupBiobankSyncRuns.mockImplementation(async (payload: { keep_latest: number }) => {
      if (payload.keep_latest === 5) {
        return { deleted_runs: 1, deleted_files: 1, kept_runs: 5, keep_latest: 5 }
      }
      return { deleted_runs: 5, deleted_files: 5, kept_runs: 0, keep_latest: 0 }
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    await wrapper.find('[data-testid="connectors-tab-snapshots"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="sync-runs-count"]').text()).toContain('共 6 条同步记录')

    // 1. 打开 run_006 的快照弹窗后执行单条清理，应关闭弹窗并刷新列表
    await wrapper.find('[data-testid="view-snapshot-run_006"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('#snapshot-modal-title').text()).toContain('run_006')

    mockBridge.listBiobankSyncRuns.mockResolvedValueOnce({ runs: sampleSixRuns.slice(1) })
    await wrapper.find('[data-testid="delete-sync-run-run_006"]').trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalled()
    expect(mockBridge.deleteBiobankSyncRun).toHaveBeenCalledWith('run_006')
    expect(wrapper.find('#snapshot-modal-title').exists()).toBe(false)
    expect(wrapper.find('[data-testid="sync-runs-count"]').text()).toContain('共 5 条同步记录')
    expect(mockShowNotification).toHaveBeenCalledWith(expect.stringContaining('已清理同步记录'), 'success')

    // 2. 打开最旧的 run_001 快照，触发「保留最近 5 条」并验证淘汰 run_001 后弹窗关闭
    await wrapper.find('[data-testid="view-snapshot-run_001"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('#snapshot-modal-title').text()).toContain('run_001')

    mockBridge.listBiobankSyncRuns.mockResolvedValueOnce({ runs: sampleSixRuns.slice(0, 5) })
    await wrapper.find('[data-testid="cleanup-keep-5-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.cleanupBiobankSyncRuns).toHaveBeenCalledWith({ keep_latest: 5 })
    expect(wrapper.find('#snapshot-modal-title').exists()).toBe(false)
    expect(wrapper.find('[data-testid="sync-runs-count"]').text()).toContain('共 5 条同步记录')

    // 3. 打开 run_005 快照，触发「清空全部快照」后关闭弹窗并展示空态
    await wrapper.find('[data-testid="view-snapshot-run_005"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('#snapshot-modal-title').text()).toContain('run_005')

    mockBridge.listBiobankSyncRuns.mockResolvedValueOnce({ runs: [] })
    await wrapper.find('[data-testid="cleanup-all-runs-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.cleanupBiobankSyncRuns).toHaveBeenCalledWith({ keep_latest: 0 })
    expect(wrapper.find('#snapshot-modal-title').exists()).toBe(false)
    expect(wrapper.text()).toContain('暂无同步记录')
  })

  it('12. 腾讯文档直连卡片展示 8 小时会话剩余时长及过期重新扫码提示', async () => {
    const connectorList: BiobankConnectorRecord[] = [
      {
        id: 'conn_td_valid',
        plugin_id: 'tencent_docs_browser',
        name: '在期直连表',
        enabled: true,
        target_type: 'strain_records',
        config: { doc_url: 'https://docs.qq.com/sheet/DExampleSheetId0001' },
        masked_secrets: {},
        mapping_profile: {},
        auto_sync_enabled: false,
        sync_interval_minutes: 30,
      },
      {
        id: 'conn_td_expired',
        plugin_id: 'tencent_docs_browser',
        name: '过期直连表',
        enabled: true,
        target_type: 'strain_records',
        config: { doc_url: 'https://docs.qq.com/sheet/DExampleSheetId0002' },
        masked_secrets: {},
        mapping_profile: {},
        auto_sync_enabled: false,
        sync_interval_minutes: 30,
      },
    ]
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: connectorList })
    mockBridge.getBrowserLoginStatus.mockImplementation(async (id: string) => {
      if (id === 'conn_td_valid') {
        return {
          ok: true,
          status: {
            logged_in: true,
            expired: false,
            remaining_sec: 7 * 3600 + 30 * 60,
            ttl_sec: 28800,
          },
        }
      }
      return {
        ok: true,
        status: {
          logged_in: false,
          expired: true,
          remaining_sec: 0,
          ttl_sec: 28800,
        },
      }
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    const validChip = wrapper.find('[data-testid="connector-browser-login-chip-conn_td_valid"]')
    expect(validChip.text()).toContain('已扫码就绪（剩余 7 小时 30 分钟）')
    expect(validChip.classes()).toContain('ok')

    const expiredChip = wrapper.find('[data-testid="connector-browser-login-chip-conn_td_expired"]')
    expect(expiredChip.text()).toContain('登录已过期（8小时失效）')
    expect(expiredChip.classes()).toContain('warn')
  })

  it('向导同步透传 force_refresh 并展示远端已删统计与保护保留提示', async () => {
    const conn: BiobankConnectorRecord = {
      ...makeSampleConnectors()[0]!,
      id: 'conn_remote_strain_01',
      plugin_id: 'tencent_docs_browser',
      name: '远端直连菌株表',
      target_type: 'strain_records',
    }
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: [conn] })
    mockBridge.listConnectorSheets.mockResolvedValue({
      sheets: [
        { sheet_id: '__all_strain_sheets__', title: '全部菌株分表', row_count: 10, col_count: 20 },
      ],
    })
    mockBridge.previewBiobankSync.mockResolvedValue({
      connector_id: conn.id,
      target_type: 'strain_records',
      layout_mode: 'long_table',
      detected_headers: ['菌株编号', '物种'],
      total_rows: 1,
      counts: {
        insert: 0,
        update: 1,
        conflict: 0,
        skip: 0,
        deleted: 2,
        missing_protected: 1,
      },
      preview_items: [
        { action: 'update', external_row_key: 'HJBV0001', summary: 'HJBV0001', data: { sample_code: 'HJBV0001', species: '溶藻弧菌' } },
        { action: 'delete', external_row_key: 'HJBV0002', summary: 'HJBV0002', data: { sample_code: 'HJBV0002', species: '副溶血弧菌' } },
      ],
    })
    mockBridge.commitBiobankSync.mockResolvedValue({
      run: {
        ...makeSampleRuns()[0]!,
        id: 'run_del_01',
        inserted_count: 0,
        updated_count: 1,
        skipped_count: 0,
        deleted_count: 2,
        missing_marked_count: 1,
      },
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()
    await wrapper.find(`[data-testid="connector-sync-${conn.id}"]`).trigger('click')
    await flushPromises()
    expect(mockBridge.listConnectorSheets).toHaveBeenCalledWith(conn.id, true)

    await wrapper.find('[data-testid="sync-preview-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.previewBiobankSync).toHaveBeenCalledWith(
      expect.objectContaining({
        connector_id: conn.id,
        force_refresh: true,
      })
    )
    expect(wrapper.text()).toContain('远端已删')
    expect(wrapper.text()).toContain('受保护保留')

    await wrapper.find('[data-testid="sync-commit-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.commitBiobankSync).toHaveBeenCalledWith(
      expect.objectContaining({
        connector_id: conn.id,
        force_refresh: true,
        delete_missing_mode: 'prune_unreferenced',
      })
    )
    expect(mockShowNotification).toHaveBeenCalledWith(
      expect.stringContaining('清理已删 2 条'),
      'warning'
    )
  })

  it('连接器卡片推送配型遇远端冲突时弹窗拦截并确认后强制覆盖', async () => {
    const conn: BiobankConnectorRecord = {
      id: 'conn_matching_card',
      plugin_id: 'tencent_docs_browser',
      name: '腾讯文档企业版-配型谱',
      target_type: 'matching_assays',
      enabled: true,
      config: { doc_url: 'https://docs.qq.com/sheet/DExampleSheetId0001' },
      mapping_profile: { sheet_id: '配型明细' },
      auto_sync_enabled: false,
      auto_sync_interval_min: 360,
      auto_sync_sheet_id: '配型明细',
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    }
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: [conn] })
    mockConfirm.mockResolvedValueOnce(true)
    mockBridge.pushMatchingToConnector
      .mockResolvedValueOnce({
        ok: false,
        conflict: true,
        error_code: 'remote_conflict',
        message: '远端已有未拉取修改',
      })
      .mockResolvedValueOnce({
        ok: true,
        updated_cells: 2,
        message: '已强制覆盖推送 2 个变更单元格',
      })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    await wrapper.find(`[data-testid="connector-push-matching-${conn.id}"]`).trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockBridge.pushMatchingToConnector).toHaveBeenNthCalledWith(1, conn.id, {})
    expect(mockBridge.pushMatchingToConnector).toHaveBeenNthCalledWith(2, conn.id, {
      force_overwrite: true,
    })
    expect(mockShowNotification).toHaveBeenCalledWith(
      expect.stringContaining('2 个变更单元格'),
      'success'
    )
  })

  it('SyncPreviewDrawer 在 matching_assays 模式下优先默认选中 __all_matching_sheets__', async () => {
    const matchingConn: BiobankConnectorRecord = {
      id: 'conn_matching_multi',
      plugin_id: 'tencent_docs_browser',
      name: '腾讯文档-分属配型谱',
      target_type: 'matching_assays',
      enabled: true,
      config: { doc_url: 'https://docs.qq.com/sheet/DMatchingMulti01' },
      masked_secrets: {},
      mapping_profile: {},
      last_sync_status: 'completed',
      last_sync_at: '2026-12-07T06:00:00Z',
      last_error: null,
      created_at: '2026-12-07T05:00:00Z',
      updated_at: '2026-12-07T06:00:00Z',
    }
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: [matchingConn] })
    mockBridge.listConnectorSheets.mockResolvedValue({
      sheets: [
        { sheet_id: '__all_matching_sheets__', title: '全部分属配型明细合并 (自动跳过矩阵页，共 2 表)', row_count: 10, col_count: 17 },
        { sheet_id: 'SMBS-明细', title: 'SMBS-明细', row_count: 6, col_count: 17 },
        { sheet_id: 'HJBV-明细', title: 'HJBV-明细', row_count: 4, col_count: 17 },
      ],
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    await wrapper.find(`[data-testid="connector-sync-${matchingConn.id}"]`).trigger('click')
    await flushPromises()
    const sheetSelect = wrapper.find('[data-testid="sync-sheet-select"]').element as HTMLSelectElement
    expect(sheetSelect.value).toBe('__all_matching_sheets__')
  })

  it('pushMatchingToConnector 当 verified=false 时绝不弹出成功通知并提示核验失败', async () => {
    const conn: BiobankConnectorRecord = {
      id: 'conn_matching_unverified',
      plugin_id: 'tencent_docs_browser',
      name: '腾讯文档-配型校验失败',
      target_type: 'matching_assays',
      enabled: true,
      config: { doc_url: 'https://docs.qq.com/sheet/DMatchingUnverified01' },
      masked_secrets: {},
      mapping_profile: {},
      last_sync_status: 'idle',
      last_sync_at: null,
      last_error: null,
      auto_sync_enabled: false,
      auto_sync_interval_min: 360,
      auto_sync_sheet_id: '__all_matching_sheets__',
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    }
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: [conn] })
    mockBridge.pushMatchingToConnector.mockResolvedValueOnce({
      ok: true,
      verified: false,
      message: '部分单元格未能回读确认落盘',
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    await wrapper.find(`[data-testid="connector-push-matching-${conn.id}"]`).trigger('click')
    await flushPromises()

    expect(mockShowNotification).toHaveBeenCalled()
    expect(mockShowNotification).not.toHaveBeenCalledWith(expect.any(String), 'success')
    expect(mockShowNotification).toHaveBeenCalledWith(
      expect.stringContaining('核验'),
      'warning'
    )
  })

  it('pushStrainRecordsToConnector 遇三方冲突时打开冲突对比弹窗，支持跳过冲突仅推安全项与强制覆盖', async () => {
    const conn: BiobankConnectorRecord = {
      id: 'conn_strain_conflict_01',
      plugin_id: 'tencent_docs_browser',
      name: '腾讯文档-细菌入库表',
      target_type: 'strain_records',
      enabled: true,
      config: { doc_url: 'https://docs.qq.com/sheet/DStrainConflict01' },
      masked_secrets: {},
      mapping_profile: {},
      last_sync_status: 'completed',
      last_sync_at: '2026-12-23T10:00:00Z',
      last_error: null,
      created_at: '2026-12-23T09:00:00Z',
      updated_at: '2026-12-23T10:00:00Z',
    }
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: [conn] })
    mockBridge.pushStrainRecordsToConnector
      .mockResolvedValueOnce({
        ok: false,
        verified: false,
        conflict: true,
        error_code: 'remote_conflict',
        conflict_count: 1,
        safe_push_count: 2,
        remote_newer_skipped_count: 1,
        conflicts: [
          {
            sample_code: 'HJBV0001',
            sheet_name: 'HJBV',
            excel_row: 3,
            field: '最适培养温度',
            baseline: '28℃',
            local: '30℃',
            remote: '37℃',
            reason: 'both_modified',
          },
        ],
        remote_newer_skipped: [
          {
            sample_code: 'HJBV0001',
            sheet_name: 'HJBV',
            excel_row: 3,
            field: '种名',
            baseline: '副溶血弧菌',
            local: '副溶血弧菌',
            remote: '溶藻弧菌',
            reason: 'remote_newer',
          },
        ],
        message: '检测到 1 处字段存在远端冲突',
      })
      .mockResolvedValueOnce({
        ok: true,
        verified: true,
        conflict: false,
        pushed_count: 1,
        checked_count: 1,
        remote_newer_skipped_count: 1,
        message: '已安全回写无冲突字段',
      })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    await wrapper.get(`[data-testid="connector-push-records-${conn.id}"]`).trigger('click')
    await flushPromises()

    const dialog = wrapper.get('[data-testid="sync-conflict-dialog"]')
    expect(dialog.text()).toContain('HJBV0001')
    expect(dialog.text()).toContain('最适培养温度')
    expect(dialog.text()).toContain('30℃')
    expect(dialog.text()).toContain('37℃')

    // 点击「仅推送无冲突项」应以 skip_conflicts: true 重发
    await dialog.get('[data-testid="conflict-skip-push-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.pushStrainRecordsToConnector).toHaveBeenNthCalledWith(1, conn.id, {})
    expect(mockBridge.pushStrainRecordsToConnector).toHaveBeenNthCalledWith(2, conn.id, {
      skip_conflicts: true,
    })
    expect(wrapper.find('[data-testid="sync-conflict-dialog"]').exists()).toBe(false)
  })

  it('checkConnectorNow 拉取检测到本地未推修改冲突时打开冲突弹窗并支持跳转向导同步', async () => {
    const conn: BiobankConnectorRecord = {
      id: 'conn_pull_conflict_01',
      plugin_id: 'tencent_docs_browser',
      name: '腾讯文档-噬菌体入库表',
      target_type: 'strain_records',
      enabled: true,
      config: { doc_url: 'https://docs.qq.com/sheet/DPullConflict01' },
      masked_secrets: {},
      mapping_profile: {},
      last_sync_status: 'completed',
      last_sync_at: '2026-12-23T10:00:00Z',
      last_change_status: 'conflict',
      last_error: null,
      created_at: '2026-12-23T09:00:00Z',
      updated_at: '2026-12-23T10:00:00Z',
    }
    mockBridge.listBiobankConnectors.mockResolvedValue({ connectors: [conn] })
    mockBridge.listConnectorSheets.mockResolvedValue({ sheets: [] })
    mockBridge.checkConnectorNow.mockResolvedValueOnce({
      ok: true,
      connector_id: conn.id,
      changed: true,
      status: 'conflict',
      conflict_count: 1,
      preserved_local_count: 1,
      conflict_details: [
        {
          sample_code: 'HJPV0001',
          field: '最适扩增温度',
          baseline: '28℃',
          local: '32℃',
          remote: '37℃',
          reason: 'both_modified',
        },
      ],
      run: {
        id: 'run_c1',
        connector_id: conn.id,
        target_type: 'strain_records',
        panel_id: null,
        status: 'completed',
        total_rows: 5,
        inserted_count: 0,
        updated_count: 1,
        conflict_count: 1,
        skipped_count: 1,
        preserved_local_count: 1,
        snapshot_rel_path: null,
        diff_summary: {},
        error_message: null,
        started_at: '2026-12-23T10:05:00Z',
        finished_at: '2026-12-23T10:05:02Z',
      },
    })

    const wrapper = mount(ConnectorsModule)
    await flushPromises()

    expect(wrapper.get(`[data-testid="connector-change-status-${conn.id}"]`).text()).toContain('冲突')

    await wrapper.get(`[data-testid="connector-check-now-${conn.id}"]`).trigger('click')
    await flushPromises()

    const dialog = wrapper.get('[data-testid="sync-conflict-dialog"]')
    expect(dialog.text()).toContain('HJPV0001')
    expect(dialog.text()).toContain('最适扩增温度')
    expect(dialog.text()).toContain('32℃')
    expect(dialog.text()).toContain('37℃')

    // 点击「打开向导同步处理」应打开向导且默认选中 safe_merge
    await dialog.get('[data-testid="conflict-open-wizard-btn"]').trigger('click')
    await flushPromises()
    const strategyEl = wrapper.get('[data-testid="sync-strategy-select"]').element as HTMLSelectElement
    expect(strategyEl.value).toBe('safe_merge')
  })
})
