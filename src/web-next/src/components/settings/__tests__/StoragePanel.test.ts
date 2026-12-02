import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type {
  StorageOverviewResponse,
  StorageCategoryItemsResponse,
  StorageCleanResult,
} from '../../../bridge/domains/storage'

const mockGetOverview = vi.fn<() => Promise<StorageOverviewResponse>>()
const mockGetCategoryItems = vi.fn<() => Promise<StorageCategoryItemsResponse>>()
const mockDeleteItems = vi.fn<(paths: string[]) => Promise<StorageCleanResult>>()
const mockCleanCache = vi.fn<() => Promise<StorageCleanResult>>()
const mockOpenDir = vi.fn<(relPath: string) => Promise<{ success: boolean; opened_path: string }>>()
const mockConfirm = vi.fn<() => Promise<boolean>>()
const mockShowNotification = vi.fn()

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    get_storage_overview: mockGetOverview,
    get_storage_category_items: mockGetCategoryItems,
    delete_storage_items: mockDeleteItems,
    clean_storage_cache: mockCleanCache,
    open_storage_dir: mockOpenDir,
  }),
  onEvent: () => () => {},
}))

vi.mock('../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: mockConfirm,
  }),
}))

vi.mock('../../../stores/app', () => ({
  useAppStore: () => ({
    locale: 'zh_CN',
    translationsLocale: 'zh_CN',
    translations: {},
    showNotification: mockShowNotification,
  }),
}))

function makeMockOverview(): StorageOverviewResponse {
  return {
    success: true,
    project_root_name: 'NCBI blast',
    scanned_at: 1796218470,
    scan_duration_ms: 42.5,
    disk_total_bytes: 100 * 1024 * 1024 * 1024,
    disk_used_bytes: 60 * 1024 * 1024 * 1024,
    disk_free_bytes: 40 * 1024 * 1024 * 1024,
    workspace_used_bytes: 6 * 1024 * 1024 * 1024,
    reference_db_bytes: 94 * 1024 * 1024 * 1024,
    runtime_bytes: 5 * 1024 * 1024 * 1024,
    total_used_bytes: 105 * 1024 * 1024 * 1024,
    total_file_count: 150000,
    cleanable_cache_bytes: 150 * 1024 * 1024,
    cleanable_workspace_bytes: 5 * 1024 * 1024 * 1024 + 150 * 1024 * 1024,
    cleanable_total_bytes: 99 * 1024 * 1024 * 1024 + 150 * 1024 * 1024,
    protected_bytes: 6 * 1024 * 1024 * 1024,
    groups: [
      { id: 'reference_dbs', name: '参考生物库与模型', color: '#0ea5e9', sort_order: 1, size_bytes: 94 * 1024 * 1024 * 1024, file_count: 69000, item_count: 25 },
      { id: 'cache', name: '缓存与临时文件', color: '#f59e0b', sort_order: 6, size_bytes: 150 * 1024 * 1024, file_count: 12, item_count: 3 },
      { id: 'assembly', name: '基因组拼接结果', color: '#3b82f6', sort_order: 2, size_bytes: 5 * 1024 * 1024 * 1024, file_count: 800, item_count: 2 },
      { id: 'protected', name: '核心数据与程序环境', color: '#64748b', sort_order: 7, size_bytes: 6 * 1024 * 1024 * 1024, file_count: 80188, item_count: 10 },
    ],
    categories: [
      {
        id: 'results_cache',
        group_id: 'cache',
        name: '分析工具缓存',
        description: 'CheckV 等工具运行生成的中间缓存文件。',
        rel_roots: ['results/cache'],
        size_bytes: 150 * 1024 * 1024,
        item_count: 3,
        file_count: 12,
        last_modified: 1796200000,
        cleanable: true,
        cleanable_safe: true,
        is_reference_db: false,
      },
      {
        id: 'results_assembly',
        group_id: 'assembly',
        name: '基因组拼接组装结果',
        description: 'Unicycler / Flye / NGCS 拼接产物。',
        rel_roots: ['results/assembly'],
        size_bytes: 5 * 1024 * 1024 * 1024,
        item_count: 2,
        file_count: 800,
        last_modified: 1796200000,
        cleanable: true,
        cleanable_safe: false,
        is_reference_db: false,
      },
      {
        id: 'bio_reference_dbs',
        group_id: 'reference_dbs',
        name: '参考生物库与模型权重',
        description: '大型生信索引库，可按需卸载或前往本地数据库重装。',
        rel_roots: ['database', 'models'],
        size_bytes: 94 * 1024 * 1024 * 1024,
        item_count: 25,
        file_count: 69000,
        last_modified: 1796100000,
        cleanable: true,
        cleanable_safe: false,
        is_reference_db: true,
      },
      {
        id: 'app_runtime',
        group_id: 'protected',
        name: '程序本体、工具链与运行环境',
        description: '内置工具链与运行时文件，受系统保护。',
        rel_roots: ['.'],
        size_bytes: 5 * 1024 * 1024 * 1024,
        item_count: 8,
        file_count: 80000,
        last_modified: 1796100000,
        cleanable: false,
        cleanable_safe: false,
        is_reference_db: false,
      },
    ],
  }
}

function makeMockItems(): StorageCategoryItemsResponse {
  return {
    success: true,
    category: {
      id: 'results_assembly',
      group_id: 'assembly',
      group_name: '基因组拼接结果',
      group_color: '#3b82f6',
      name: '基因组拼接组装结果',
      description: 'Unicycler / Flye / NGCS 拼接产物。',
      rel_roots: ['results/assembly'],
      cleanable: true,
      cleanable_safe: false,
    },
    total_bytes: 5 * 1024 * 1024 * 1024,
    total_count: 2,
    items: [
      {
        name: 'Assembly_Running_Job',
        rel_path: 'results/assembly/Assembly_Running_Job',
        is_dir: true,
        size_bytes: 2 * 1024 * 1024 * 1024,
        file_count: 300,
        mtime: 1796218000,
        locked: true,
        lock_reason: '基因组拼接任务正在运行或排队中',
      },
      {
        name: 'Assembly_Old_Job',
        rel_path: 'results/assembly/Assembly_Old_Job',
        is_dir: true,
        size_bytes: 3 * 1024 * 1024 * 1024,
        file_count: 500,
        mtime: 1793000000,
        locked: false,
        lock_reason: '',
      },
    ],
  }
}

describe('StoragePanel 存储空间管理维护面板', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockGetOverview.mockResolvedValue(makeMockOverview())
    mockGetCategoryItems.mockResolvedValue(makeMockItems())
    mockConfirm.mockResolvedValue(true)
    mockCleanCache.mockResolvedValue({
      success: true,
      deleted_count: 3,
      freed_bytes: 150 * 1024 * 1024,
      deleted_items: [],
      skipped_items: [],
      failed_items: [],
    })
    mockDeleteItems.mockResolvedValue({
      success: true,
      deleted_count: 1,
      freed_bytes: 3 * 1024 * 1024 * 1024,
      deleted_items: [{ rel_path: 'results/assembly/Assembly_Old_Job', freed_bytes: 3 * 1024 * 1024 * 1024 }],
      skipped_items: [],
      failed_items: [],
      db_sync: {
        db_records_cleaned: 1,
        links_cleaned: 1,
        synced_modules: ['assembly'],
        warnings: [],
      },
    })
    mockOpenDir.mockResolvedValue({ success: true, opened_path: 'results/assembly' })
  })

  it('加载概览后默认展示工作站全景总占用、可清理参考生物库、受保护程序环境，且视图可切换', async () => {
    const StoragePanel = (await import('../StoragePanel.vue')).default
    const wrapper = mount(StoragePanel)
    await flushPromises()

    expect(mockGetOverview).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('105.00 GB')
    expect(wrapper.find('.storage-stacked-bar').exists()).toBe(true)
    expect(wrapper.text()).toContain('150.00 MB')
    expect(wrapper.text()).toContain('基因组拼接组装结果')
    expect(wrapper.text()).toContain('参考生物库与模型权重')
    expect(wrapper.text()).toContain('程序本体、工具链与运行环境')
    expect(wrapper.find('[data-testid="manage-cat-bio_reference_dbs"]').exists()).toBe(true)

    // 切换仅看结果与缓存视图
    const viewToggleWs = wrapper.find('[data-testid="view-mode-workspace"]')
    expect(viewToggleWs.exists()).toBe(true)
    await viewToggleWs.trigger('click')
    expect(wrapper.text()).toContain('5.15 GB')

    // 全部 <button> 必须显式带有 type="button"
    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }
  })

  it('点击一键清理缓存应弹出确认框并在确认后触发后端清理与重扫', async () => {
    const StoragePanel = (await import('../StoragePanel.vue')).default
    const wrapper = mount(StoragePanel)
    await flushPromises()

    const cleanBtn = wrapper.find('[data-testid="clean-cache-btn"]')
    expect(cleanBtn.exists()).toBe(true)
    await cleanBtn.trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(mockCleanCache).toHaveBeenCalledTimes(1)
    expect(mockGetOverview).toHaveBeenCalledTimes(2)
  })

  it('下钻明细后应保护锁定条目不可勾选，选中可清理项后应确认并删除', async () => {
    const StoragePanel = (await import('../StoragePanel.vue')).default
    const wrapper = mount(StoragePanel)
    await flushPromises()

    const manageBtn = wrapper.find('[data-testid="manage-cat-results_assembly"]')
    expect(manageBtn.exists()).toBe(true)
    await manageBtn.trigger('click')
    await flushPromises()

    expect(mockGetCategoryItems).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('Assembly_Running_Job')
    expect(wrapper.text()).toContain('Assembly_Old_Job')

    const lockedCheckbox = wrapper.find('input[data-rel-path="results/assembly/Assembly_Running_Job"]')
    const freeCheckbox = wrapper.find('input[data-rel-path="results/assembly/Assembly_Old_Job"]')
    expect((lockedCheckbox.element as HTMLInputElement).disabled).toBe(true)
    expect((freeCheckbox.element as HTMLInputElement).disabled).toBe(false)

    // 全选不应选中锁定项
    const selectAll = wrapper.find('[data-testid="select-all-checkbox"]')
    await selectAll.setValue(true)
    expect((lockedCheckbox.element as HTMLInputElement).checked).toBe(false)
    expect((freeCheckbox.element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.text()).toContain('3.00 GB')

    const deleteBtn = wrapper.find('[data-testid="delete-selected-btn"]')
    await deleteBtn.trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledWith(expect.objectContaining({ danger: true }))
    expect(mockDeleteItems).toHaveBeenCalledWith(['results/assembly/Assembly_Old_Job'])
    expect(mockShowNotification).toHaveBeenCalledWith(
      expect.stringContaining('同步清理 2 条数据库记录'),
      'success'
    )
  })

  it('点击前往本地数据库按钮应触发 navigate-panel 事件', async () => {
    const StoragePanel = (await import('../StoragePanel.vue')).default
    const wrapper = mount(StoragePanel)
    await flushPromises()

    const gotoBtn = wrapper.find('[data-testid="goto-local-db-btn"]')
    expect(gotoBtn.exists()).toBe(true)
    await gotoBtn.trigger('click')

    expect(wrapper.emitted('navigate-panel')).toEqual([['local-db']])
  })
})
