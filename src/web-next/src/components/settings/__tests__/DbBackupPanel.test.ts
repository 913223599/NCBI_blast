import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

type EventCb = (type: string, data: unknown) => void

let registeredEventCb: EventCb | null = null
const mockGetCatalog = vi.fn()
const mockListBackups = vi.fn()
const mockStartExport = vi.fn()
const mockInspectBackup = vi.fn()
const mockUploadArchive = vi.fn()
const mockStartRestore = vi.fn()
const mockGetJob = vi.fn()
const mockCancelJob = vi.fn()
const mockOpenDir = vi.fn()
const mockDeleteBackup = vi.fn()
const mockSelectDir = vi.fn()
const mockSelectArchive = vi.fn()
const mockConfirm = vi.fn()

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    get_db_backup_catalog: mockGetCatalog,
    list_local_db_backups: mockListBackups,
    start_db_export: mockStartExport,
    inspect_db_backup: mockInspectBackup,
    upload_db_backup_archive: mockUploadArchive,
    start_db_restore: mockStartRestore,
    get_db_backup_job: mockGetJob,
    cancel_db_backup_job: mockCancelJob,
    get_db_backup_download_url: (jobId: string) => `/api/db-backup/jobs/${jobId}/download`,
    open_db_backup_dir: mockOpenDir,
    delete_local_db_backup: mockDeleteBackup,
    select_backup_directory: mockSelectDir,
    select_backup_archive: mockSelectArchive,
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

const sampleCatalog = {
  success: true,
  default_backup_dir: 'F:\\NCBI blast\\storage\\db_backups',
  default_disk_free_bytes: 200 * 1024 ** 3,
  max_zip_export_bytes: 2 * 1024 ** 3,
  active_job: null,
  items: [
    {
      db_id: 'strain',
      name: '菌毒种库与配型主库',
      description: '菌株台账、冻存位置与配型数据',
      kind: 'sqlite',
      group: 'business',
      path: 'F:\\NCBI blast\\database\\strain.db',
      rel_display: 'database/strain.db',
      exists: true,
      size_bytes: 52 * 1024 ** 2,
      file_count: 1,
      last_modified: '2026-12-21 10:00:00',
      has_companion_assets: true,
      has_abs_paths: false,
      locked: false,
      lock_reason: '',
    },
    {
      db_id: 'annotation',
      name: '基因组注释任务库',
      description: '历史注释任务索引',
      kind: 'sqlite',
      group: 'analysis',
      path: 'F:\\NCBI blast\\database\\annotation.db',
      rel_display: 'database/annotation.db',
      exists: true,
      size_bytes: 512 * 1024,
      file_count: 1,
      last_modified: '2026-12-20 12:00:00',
      has_companion_assets: false,
      has_abs_paths: true,
      locked: false,
      lock_reason: '',
    },
    {
      db_id: 'pharokka',
      name: 'Pharokka DB',
      description: '噬菌体注释参考库',
      kind: 'reference',
      group: 'reference',
      path: 'F:\\NCBI blast\\database\\pharokka_db',
      rel_display: 'database/pharokka_db',
      exists: true,
      size_bytes: 3 * 1024 ** 3,
      file_count: 43,
      last_modified: '2026-12-10 09:00:00',
      has_companion_assets: false,
      has_abs_paths: false,
      locked: false,
      lock_reason: '',
    },
  ],
}

const sampleHistory = [
  {
    backup_id: 'bak_001',
    name: 'BioStation_Backup_20261221_100000',
    path: 'F:\\NCBI blast\\storage\\db_backups\\BioStation_Backup_20261221_100000',
    package_mode: 'directory',
    created_at: '2026-12-21T10:00:00Z',
    size_bytes: 52 * 1024 ** 2,
    entry_count: 1,
    db_names: ['菌毒种库与配型主库'],
    is_pre_restore: false,
    note: '日常留底',
  },
  {
    backup_id: 'pre_001',
    name: 'pre_restore_20261221_110000',
    path: 'F:\\NCBI blast\\storage\\db_backups\\pre_restore_20261221_110000',
    package_mode: 'directory',
    created_at: '2026-12-21T11:00:00Z',
    size_bytes: 52 * 1024 ** 2,
    entry_count: 1,
    db_names: ['菌毒种库与配型主库'],
    is_pre_restore: true,
    note: '恢复前自动留底',
  },
]

describe('DbBackupPanel 数据库备份与恢复面板', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    registeredEventCb = null
    vi.clearAllMocks()
    mockConfirm.mockResolvedValue(true)
    mockGetCatalog.mockResolvedValue(sampleCatalog)
    mockListBackups.mockResolvedValue({ success: true, items: sampleHistory })
  })

  afterEach(() => {
    vi.clearAllTimers()
  })

  it('挂载后正确按三组渲染全部数据库及历史快照，并强制非提交 button 声明 type="button"', async () => {
    const DbBackupPanel = (await import('../DbBackupPanel.vue')).default
    const wrapper = mount(DbBackupPanel)
    await flushPromises()

    expect(wrapper.text()).toContain('核心业务库')
    expect(wrapper.text()).toContain('分析任务库')
    expect(wrapper.text()).toContain('生信参考库')
    expect(wrapper.text()).toContain('菌毒种库与配型主库')
    expect(wrapper.text()).toContain('基因组注释任务库')
    expect(wrapper.text()).toContain('Pharokka DB')
    expect(wrapper.text()).toContain('恢复前自动留底')

    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }
  })

  it('选中超过 2 GiB 的参考库时自动切回文件夹包并禁止单文件压缩包模式', async () => {
    const DbBackupPanel = (await import('../DbBackupPanel.vue')).default
    const wrapper = mount(DbBackupPanel)
    await flushPromises()

    const zipRadio = wrapper.find('[data-testid="mode-zip"]')
    await zipRadio.setValue(true)
    expect((zipRadio.element as HTMLInputElement).checked).toBe(true)

    const pharokkaCheckbox = wrapper.find('[data-testid="export-check-pharokka"]')
    await pharokkaCheckbox.setValue(true)
    await flushPromises()

    expect((wrapper.find('[data-testid="mode-dir"]').element as HTMLInputElement).checked).toBe(true)
    expect((wrapper.find('[data-testid="mode-zip"]').element as HTMLInputElement).disabled).toBe(true)
    expect(wrapper.text()).toContain('文件夹包')
  })

  it('支持单库快捷备份并响应 WS 进度推送与取消按钮', async () => {
    mockStartExport.mockResolvedValue({
      success: true,
      job_id: 'job_1',
      job: {
        job_id: 'job_1',
        kind: 'export',
        status: 'running',
        progress: 10,
        message: '正在导出 菌毒种库与配型主库...',
        current_db: 'strain',
        processed_bytes: 5 * 1024 ** 2,
        total_bytes: 52 * 1024 ** 2,
      },
    })
    mockCancelJob.mockResolvedValue({ success: true })

    const DbBackupPanel = (await import('../DbBackupPanel.vue')).default
    const wrapper = mount(DbBackupPanel)
    await flushPromises()

    await wrapper.find('[data-testid="quick-export-strain"]').trigger('click')
    await flushPromises()
    expect(mockStartExport).toHaveBeenCalledWith(
      expect.objectContaining({
        db_ids: ['strain'],
        package_mode: 'directory',
      })
    )

    registeredEventCb?.('db_backup_event', {
      job_id: 'job_1',
      kind: 'export',
      status: 'running',
      progress: 64,
      message: '正在校验一致性...',
      current_db: 'strain',
      processed_bytes: 33 * 1024 ** 2,
      total_bytes: 52 * 1024 ** 2,
    })
    await flushPromises()
    expect(wrapper.text()).toContain('64%')
    expect(wrapper.text()).toContain('正在校验一致性')

    await wrapper.find('[data-testid="cancel-backup-job"]').trigger('click')
    await flushPromises()
    expect(mockCancelJob).toHaveBeenCalledWith('job_1')
  })

  it('校验并恢复支持单库勾选、二次确认与历史快照一键载入/打开/删除', async () => {
    mockInspectBackup.mockResolvedValue({
      success: true,
      valid: true,
      backup_id: 'bak_001',
      package_mode: 'directory',
      created_at: '2026-12-21T10:00:00Z',
      app_version: '0.9.34',
      source_project_root: 'X:\\Old\\NCBI blast',
      source_data_root: 'X:\\Old\\NCBI blast',
      path_mismatch: true,
      source_path: 'F:\\NCBI blast\\storage\\db_backups\\BioStation_Backup_20261221_100000',
      entries: [
        {
          db_id: 'strain',
          name: '菌毒种库与配型主库',
          kind: 'sqlite',
          group: 'business',
          size_bytes: 52 * 1024 ** 2,
          file_count: 1,
          table_counts: { records: 690 },
          valid: true,
          issues: [],
          current_exists: true,
          current_size_bytes: 52 * 1024 ** 2,
          current_locked: false,
          lock_reason: '',
          has_companion_assets: true,
          supports_path_rewrite: false,
        },
        {
          db_id: 'annotation',
          name: '基因组注释任务库',
          kind: 'sqlite',
          group: 'analysis',
          size_bytes: 512 * 1024,
          file_count: 1,
          table_counts: { annotation_tasks: 10 },
          valid: true,
          issues: [],
          current_exists: true,
          current_size_bytes: 512 * 1024,
          current_locked: false,
          lock_reason: '',
          has_companion_assets: false,
          supports_path_rewrite: true,
        },
      ],
    })
    mockStartRestore.mockResolvedValue({
      success: true,
      job_id: 'restore_1',
      job: {
        job_id: 'restore_1',
        kind: 'restore',
        status: 'running',
        progress: 10,
        message: '正在恢复所选数据库...',
      },
    })
    mockDeleteBackup.mockResolvedValue({ success: true })

    const DbBackupPanel = (await import('../DbBackupPanel.vue')).default
    const wrapper = mount(DbBackupPanel)
    await flushPromises()

    // 从历史列表一键载入恢复（自动切换到恢复页并校验）
    await wrapper.find('[data-testid="load-history-bak_001"]').trigger('click')
    await flushPromises()
    expect(mockInspectBackup).toHaveBeenCalledWith(sampleHistory[0].path)
    expect(wrapper.text()).toContain('菌毒种库与配型主库')
    expect(wrapper.text()).toContain('基因组注释任务库')

    // 取消勾选 strain，只恢复 annotation
    await wrapper.find('[data-testid="restore-check-strain"]').setValue(false)
    await wrapper.find('[data-testid="start-restore-btn"]').trigger('click')
    await flushPromises()
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockStartRestore).toHaveBeenCalledWith(
      expect.objectContaining({
        source_path: sampleHistory[0].path,
        db_ids: ['annotation'],
        rewrite_abs_paths: true,
      })
    )

    // 打开目录与删除历史快照
    await wrapper.find('[data-testid="open-history-bak_001"]').trigger('click')
    expect(mockOpenDir).toHaveBeenCalledWith(sampleHistory[0].path)

    await wrapper.find('[data-testid="delete-history-bak_001"]').trigger('click')
    await flushPromises()
    expect(mockDeleteBackup).toHaveBeenCalledWith(sampleHistory[0].path)
  })

  it('WS 终态早于 HTTP 响应返回时不会被滞后的 running 快照覆盖', async () => {
    mockStartExport.mockImplementation(async () => {
      registeredEventCb?.('db_backup_event', {
        job_id: 'fast_1',
        kind: 'export',
        status: 'success',
        progress: 100,
        message: '导出完成，共备份 1 个数据库',
        processed_bytes: 52 * 1024 ** 2,
        total_bytes: 52 * 1024 ** 2,
        output_path: 'F:\\NCBI blast\\storage\\db_backups\\fast_1',
      })
      return {
        success: true,
        job_id: 'fast_1',
        job: {
          job_id: 'fast_1',
          kind: 'export',
          status: 'running',
          progress: 5,
          message: '正在准备任务...',
        },
      }
    })

    const DbBackupPanel = (await import('../DbBackupPanel.vue')).default
    const wrapper = mount(DbBackupPanel)
    await flushPromises()

    await wrapper.find('[data-testid="quick-export-strain"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已完成')
    expect(wrapper.text()).toContain('导出完成，共备份 1 个数据库')
    expect(wrapper.find('[data-testid="cancel-backup-job"]').exists()).toBe(false)
  })
})
