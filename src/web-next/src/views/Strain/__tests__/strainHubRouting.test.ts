import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const {
  mockApiGet,
  mockApiPost,
  mockApiDelete,
  mockOnEvent,
  mockGetMatchingCoverage,
  mockGetMatchingGenomicBridge,
} = vi.hoisted(() => ({
  mockApiGet: vi.fn(),
  mockApiPost: vi.fn(),
  mockApiDelete: vi.fn(),
  mockOnEvent: vi.fn(() => () => {}),
  mockGetMatchingCoverage: vi.fn(),
  mockGetMatchingGenomicBridge: vi.fn(),
}))

vi.mock('../../../bridge/httpClient', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: (...args: unknown[]) => mockApiGet(...args),
  apiPost: (...args: unknown[]) => mockApiPost(...args),
  apiDelete: (...args: unknown[]) => mockApiDelete(...args),
  getClientId: () => 'test-client',
}))

vi.mock('../../../bridge/electron-bridge', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: (...args: unknown[]) => mockApiGet(...args),
  apiPost: (...args: unknown[]) => mockApiPost(...args),
  apiDelete: (...args: unknown[]) => mockApiDelete(...args),
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
  getClientId: () => 'test-client',
  getBridge: () => ({
    getMatchingCoverage: mockGetMatchingCoverage,
    getMatchingGenomicBridge: mockGetMatchingGenomicBridge,
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
}))

vi.mock('../../../bridge', () => ({
  setupBridge: vi.fn().mockResolvedValue({
    on_page_ready: vi.fn(),
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
  }),
  getBridge: () => ({
    getMatchingCoverage: mockGetMatchingCoverage,
    getMatchingGenomicBridge: mockGetMatchingGenomicBridge,
    get_ui_translations: vi.fn((cb: (res: string) => void) => cb('null')),
    sync_event: { connect: vi.fn() },
  }),
  getClientId: () => 'test-client',
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
}))

import { routes } from '../../../router'
import { useStrainStore } from '../../../stores/strain'
import type { Freezer, StrainRecord } from '../../../stores/strain'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import StrainView from '../../StrainView.vue'
import StorageModule from '../modules/storage/StorageModule.vue'
import CatalogModule from '../modules/catalog/CatalogModule.vue'
import AnalyticsModule from '../modules/analytics/AnalyticsModule.vue'
import TaxonomyModule from '../modules/taxonomy/TaxonomyModule.vue'
import FreezerDetailPanel from '../../../components/strain/FreezerDetailPanel.vue'

function makeSample(id: string, overrides: Partial<StrainRecord> = {}): StrainRecord {
  return {
    id,
    name: `Sample_${id}`,
    accession: `ACC_${id}`,
    species: 'Escherichia coli',
    strain: 'K-12',
    sampleType: 'Bacteria',
    sequenceType: 'DNA',
    sequence: 'ATGCATGC',
    source: 'Lab',
    host: 'Human',
    country: 'CN',
    collectionDate: '2026-01-01',
    metadata: {},
    addedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

function makeFreezerWithSample(sample: StrainRecord): Freezer {
  return {
    id: 'frz-1',
    name: 'A区-01号冰箱',
    model: 'Thermo U57',
    location: 'Lab-A',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    shelves: [
      {
        id: 'sh-1',
        name: '第1层',
        cabinets: [
          {
            id: 'cab-1',
            name: '第1柜',
            drawers: [
              {
                id: 'drw-1',
                name: '第1抽屉',
                boxes: [
                  {
                    id: 'box-1',
                    name: '盒1',
                    rows: 2,
                    cols: 2,
                    positions: [
                      { row: 0, col: 0, label: 'A1', occupied: true, sampleId: sample.id },
                      { row: 0, col: 1, label: 'A2', occupied: false },
                      { row: 1, col: 0, label: 'B1', occupied: false },
                      { row: 1, col: 1, label: 'B2', occupied: false },
                    ],
                  },
                ],
              },
            ],
          },
        ],
      },
    ],
  }
}

describe('W2-A StrainView 6 卡片工作台与 4 个子模块测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockApiGet.mockResolvedValue([])
    mockApiPost.mockResolvedValue({ success: true })
    mockApiDelete.mockResolvedValue({ success: true })
    mockGetMatchingCoverage.mockResolvedValue({
      panel_id: null,
      total_phages: 0,
      total_hosts: 0,
      total_assays: 0,
      positive_assays: 0,
      phage_stats: [],
      host_stats: [],
      refractory_hosts: [],
      recommended_set: [],
      total_covered: 0,
      coverage_pct: 0,
    })
    mockGetMatchingGenomicBridge.mockResolvedValue({
      panel_id: null,
      phages: [],
      hosts: [],
      summary: {
        total_phages: 0,
        sequenced_phages: 0,
        total_hosts: 0,
        sequenced_hosts: 0,
        both_sequenced_pairs: 0,
        total_assays: 0,
      },
    })
  })

  it('1. 渲染 6 张 WorkbenchHubCard 并双向同步 /strain/* 子路由与 ?tool= 查询参数', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes,
    })
    await router.push('/strain')
    await router.isReady()

    const wrapper = mount(StrainView, {
      global: {
        plugins: [router],
        stubs: {
          StorageModule: { template: '<div data-testid="stub-storage-module" />' },
          CatalogModule: { template: '<div data-testid="stub-catalog-module" />' },
          MatchingModule: { template: '<div data-testid="stub-matching-module" />' },
          ConnectorsModule: { template: '<div data-testid="stub-connectors-module" />' },
          AnalyticsModule: { template: '<div data-testid="stub-analytics-module" />' },
          TaxonomyModule: { template: '<div data-testid="stub-taxonomy-module" />' },
          LabelPrintModule: { template: '<div data-testid="stub-label-print-module" />' },
          SampleDetailDialog: true,
          LabelPrintQuickModal: true,
        },
      },
    })
    await flushPromises()

    const cardIds = [
      'storage',
      'catalog',
      'phage_catalog',
      'matching',
      'connectors',
      'analytics',
      'taxonomy',
      'label_print',
    ]
    for (const id of cardIds) {
      const card = wrapper.find(`[data-testid="strain-hub-card-${id}"]`)
      expect(card.exists()).toBe(true)
      expect(card.attributes('type')).toBe('button')
    }

    // 首页保留批量保藏工作台入口，不再渲染旧快速入库按钮
    expect(wrapper.find('[data-testid="open-preservation-workbench-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="quick-entry-btn"]').exists()).toBe(false)

    // 点击卡片跳转到 /strain/catalog（台账页内已有 + 保藏入库，顶栏不再重复渲染）
    await wrapper.find('[data-testid="strain-hub-card-catalog"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/strain/catalog')
    expect(wrapper.find('[data-testid="stub-catalog-module"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="open-preservation-workbench-btn"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="quick-entry-btn"]').exists()).toBe(false)

    // 返回并点击噬菌体台账卡片跳转到 /strain/phage-catalog
    await wrapper.find('button.back-btn').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="strain-hub-card-phage_catalog"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/strain/phage-catalog')
    expect(wrapper.find('[data-testid="stub-catalog-module"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="open-preservation-workbench-btn"]').exists()).toBe(false)

    // 返回中心视图
    await wrapper.find('button.back-btn').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/strain')
    expect(wrapper.find('[data-testid="strain-hub-card-storage"]').exists()).toBe(true)

    // 直接路由直达 /strain/matching：不渲染无关的入库按钮
    await router.push('/strain/matching')
    await flushPromises()
    expect(wrapper.find('[data-testid="stub-matching-module"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="open-preservation-workbench-btn"]').exists()).toBe(false)

    // ?tool=analytics 查询参数兼容：同样隐藏入库按钮
    await router.push('/strain?tool=analytics')
    await flushPromises()
    expect(wrapper.find('[data-testid="stub-analytics-module"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="open-preservation-workbench-btn"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('2. 消费 workflowBus 与 pendingBlastDraft 并唯一挂载 SampleDetailDialog', async () => {
    const strain = useStrainStore()
    const bus = useWorkflowBusStore()
    const sample = makeSample('S_BUS_1')
    strain.records = [sample]

    bus.dispatchTo(
      'strain',
      {
        kind: 'host_matrix',
        label: 'Host Matrix',
        sourceModule: 'studio_host_matrix',
      },
      { navigate: false }
    )

    const wrapper = mount(StrainView, {
      global: {
        stubs: {
          StorageModule: true,
          CatalogModule: true,
          MatchingModule: { template: '<div data-testid="stub-matching-module" />' },
          ConnectorsModule: { template: '<div data-testid="stub-connectors-module" />' },
          AnalyticsModule: true,
          TaxonomyModule: true,
          LabelPrintModule: true,
          LabelPrintQuickModal: true,
          PreservationWorkbenchModal: {
            props: ['open'],
            template: '<div v-if="open" data-testid="stub-preservation-workbench" />',
          },
          SampleDetailDialog: {
            props: ['record'],
            emits: ['close', 'deleted'],
            template: '<div data-testid="stub-detail-dialog"><button type="button" data-testid="close-detail" @click="$emit(\'close\')" /></div>',
          },
        },
      },
    })
    await flushPromises()

    // host_matrix 负载应自动切到 matching 并消费掉总线消息
    expect(bus.peek('strain')).toBeNull()
    expect(wrapper.find('[data-testid="stub-matching-module"]').exists()).toBe(true)

    // sampleId 匹配负载应切到 catalog 并打开详情弹窗
    bus.dispatchTo(
      'strain',
      {
        kind: 'fasta',
        label: 'Sample_S_BUS_1',
        sourceModule: 'assembly',
        sampleId: 'S_BUS_1',
      },
      { navigate: false }
    )
    await flushPromises()
    expect(bus.peek('strain')).toBeNull()
    expect(strain.activeRecord?.id).toBe('S_BUS_1')
    expect(wrapper.find('[data-testid="stub-detail-dialog"]').exists()).toBe(true)

    // 关闭详情弹窗应同步清空 activeRecord
    await wrapper.find('[data-testid="close-detail"]').trigger('click')
    await flushPromises()
    expect(strain.activeRecord).toBeNull()
    expect(wrapper.find('[data-testid="stub-detail-dialog"]').exists()).toBe(false)

    // pendingBlastDraft 应自动转换为保藏草稿并打开批量保藏工作台
    strain.setPendingBlastDraft({ species: 'Escherichia coli', accession: 'NC_000913' })
    await flushPromises()
    expect(strain.pendingBlastDraft).toBeNull()
    expect(strain.preservationWorkbenchOpen).toBe(true)
    expect(strain.preservationQueue).toHaveLength(1)
    expect(strain.preservationQueue[0]?.source_module).toBe('blast')
    expect(wrapper.find('[data-testid="stub-preservation-workbench"]').exists()).toBe(true)

    wrapper.unmount()
  })

  it('3. FreezerDetailPanel 移除内部重复 SampleDetailDialog，点击样本仅触发 strain.setActiveRecord', async () => {
    const strain = useStrainStore()
    const sample = makeSample('S_FRZ_1', {
      freezerId: 'frz-1',
      shelfId: 'sh-1',
      cabinetId: 'cab-1',
      drawerId: 'drw-1',
      boxId: 'box-1',
      position: 'A1',
    })
    const freezer = makeFreezerWithSample(sample)
    strain.freezers = [freezer]
    strain.records = [sample]
    strain.setActiveFreezer('frz-1')

    const wrapper = mount(FreezerDetailPanel, {
      global: {
        stubs: {
          EditFreezerDialog: true,
          SampleDetailDialog: { template: '<div data-testid="duplicate-detail-dialog" />' },
        },
      },
    })
    await flushPromises()

    // 钻取到 box 层级: shelf -> cabinet -> drawer -> box
    await wrapper.find('.shelf-card').trigger('click')
    await wrapper.find('.cabinet-card').trigger('click')
    await wrapper.find('.drawer-card').trigger('click')
    await flushPromises()

    const occupiedCell = wrapper.find('.position-cell.occupied')
    expect(occupiedCell.exists()).toBe(true)
    await occupiedCell.trigger('click')
    await flushPromises()

    expect(strain.activeRecord?.id).toBe('S_FRZ_1')
    expect(wrapper.find('[data-testid="duplicate-detail-dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('4. StorageModule、CatalogModule、TaxonomyModule 与 AnalyticsModule 独立工作正常且 Analytics 诚实空态可跳配型谱', async () => {
    // 4.1 StorageModule 快捷键与顶部操作
    const storageW = mount(StorageModule, {
      global: {
        stubs: {
          StrainSidebar: true,
          FreezerDetailPanel: true,
          AddFreezerDialog: { template: '<div data-testid="stub-add-freezer" />' },
          KeyboardShortcutsHelp: {
            props: ['visible'],
            template: '<div v-if="visible" data-testid="stub-shortcuts-help" />',
          },
        },
      },
    })
    expect(storageW.find('[data-testid="storage-add-freezer-btn"]').exists()).toBe(false)
    expect(storageW.find('[data-testid="storage-3d-relocate-btn"]').exists()).toBe(false)
    expect(storageW.find('[data-testid="storage-move-boxes-btn"]').exists()).toBe(true)
    expect(storageW.find('[data-testid="stub-add-freezer"]').exists()).toBe(false)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'n', ctrlKey: true }))
    await flushPromises()
    expect(storageW.find('[data-testid="stub-add-freezer"]').exists()).toBe(true)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(storageW.find('[data-testid="stub-add-freezer"]').exists()).toBe(false)
    storageW.unmount()

    // 4.2 CatalogModule 快捷导入下拉菜单切换
    const catalogW = mount(CatalogModule, {
      global: {
        stubs: {
          StrainListContainer: true,
          BatchImportDialog: { template: '<div data-testid="stub-batch-import" />' },
          StrainImportPanel: { template: '<div data-testid="stub-import-panel" />' },
        },
      },
    })
    expect(catalogW.find('[data-testid="stub-import-panel"]').exists()).toBe(false)
    await catalogW.find('[data-testid="catalog-import-menu-btn"]').trigger('click')
    await catalogW.find('[data-testid="catalog-toggle-import-btn"]').trigger('click')
    expect(catalogW.find('[data-testid="stub-import-panel"]').exists()).toBe(true)
    catalogW.unmount()

    // 4.3 TaxonomyModule 直接渲染 GenusRulesPanel 且无冗余悬浮关闭按钮
    const taxonomyW = mount(TaxonomyModule, {
      global: {
        stubs: {
          GenusRulesPanel: { template: '<div class="stub-genus-rules" />' },
        },
      },
    })
    expect(taxonomyW.find('[data-testid="genus-rules-panel"]').exists()).toBe(true)
    expect(taxonomyW.find('.stub-genus-rules').exists()).toBe(true)
    expect(taxonomyW.find('.code-manager-close').exists()).toBe(false)
    taxonomyW.unmount()

    // 4.4 AnalyticsModule 空态诚实展示并引导前往配型谱
    const analyticsEmptyW = mount(AnalyticsModule, {
      global: {
        stubs: { StatisticsPanel: true },
      },
    })
    await flushPromises()
    expect(mockGetMatchingCoverage).toHaveBeenCalled()
    expect(mockGetMatchingGenomicBridge).toHaveBeenCalled()
    expect(analyticsEmptyW.find('[data-testid="analytics-matching-empty"]').exists()).toBe(true)
    await analyticsEmptyW.find('[data-testid="go-matching-btn"]').trigger('click')
    expect(analyticsEmptyW.emitted('open-matching')).toBeTruthy()
    analyticsEmptyW.unmount()

    // 4.5 AnalyticsModule 真实数据展示 4 项核心指标
    mockGetMatchingCoverage.mockResolvedValue({
      panel_id: null,
      total_phages: 6,
      total_hosts: 10,
      total_assays: 20,
      positive_assays: 15,
      phage_stats: [],
      host_stats: [],
      refractory_hosts: [],
      recommended_set: [],
      total_covered: 8,
      coverage_pct: 80,
    })
    mockGetMatchingGenomicBridge.mockResolvedValue({
      panel_id: null,
      phages: [],
      hosts: [],
      summary: {
        total_phages: 6,
        sequenced_phages: 4,
        total_hosts: 10,
        sequenced_hosts: 7,
        both_sequenced_pairs: 12,
        total_assays: 20,
      },
    })
    const analyticsFullW = mount(AnalyticsModule, {
      global: {
        stubs: { StatisticsPanel: true },
      },
    })
    await flushPromises()
    expect(analyticsFullW.find('[data-testid="analytics-matching-empty"]').exists()).toBe(false)
    const overviewText = analyticsFullW.find('[data-testid="analytics-matching-overview"]').text()
    expect(overviewText).toContain('4')
    expect(overviewText).toContain('7')
    expect(overviewText).toContain('75%')
    expect(overviewText).toContain('8')
    analyticsFullW.unmount()

    // 4.6 AnalyticsModule 按宿主种属分类展示及下拉筛选联动覆盖率与测序统计
    vi.clearAllMocks()
    mockGetMatchingCoverage.mockImplementation(async (params?: { host_species?: string | null }) => {
      const sp = params?.host_species
      if (sp === '沙门氏菌') {
        return {
          panel_id: null,
          host_species: '沙门氏菌',
          available_species: ['沙门氏菌', '副溶血弧菌'],
          total_phages: 2,
          total_hosts: 4,
          total_assays: 8,
          positive_assays: 6,
          covered_hosts_count: 3,
          total_covered: 3,
          coverage_pct: 75,
          phage_stats: [],
          host_stats: [],
          refractory_hosts: [],
          recommended_set: [],
          species_breakdown: [
            {
              species: '沙门氏菌',
              total_phages: 2,
              total_hosts: 4,
              covered_hosts_count: 3,
              coverage_pct: 75,
              total_assays: 8,
              positive_assays: 6,
              positive_rate_pct: 75,
            },
            {
              species: '副溶血弧菌',
              total_phages: 2,
              total_hosts: 6,
              covered_hosts_count: 5,
              coverage_pct: 83.33,
              total_assays: 12,
              positive_assays: 9,
              positive_rate_pct: 75,
            },
          ],
        }
      }
      return {
        panel_id: null,
        host_species: null,
        available_species: ['沙门氏菌', '副溶血弧菌'],
        total_phages: 4,
        total_hosts: 10,
        total_assays: 20,
        positive_assays: 15,
        covered_hosts_count: 8,
        total_covered: 8,
        coverage_pct: 80,
        phage_stats: [],
        host_stats: [],
        refractory_hosts: [],
        recommended_set: [],
        species_breakdown: [
          {
            species: '沙门氏菌',
            total_phages: 2,
            total_hosts: 4,
            covered_hosts_count: 3,
            coverage_pct: 75,
            total_assays: 8,
            positive_assays: 6,
            positive_rate_pct: 75,
          },
          {
            species: '副溶血弧菌',
            total_phages: 2,
            total_hosts: 6,
            covered_hosts_count: 5,
            coverage_pct: 83.33,
            total_assays: 12,
            positive_assays: 9,
            positive_rate_pct: 75,
          },
        ],
      }
    })
    mockGetMatchingGenomicBridge.mockResolvedValue({
      panel_id: null,
      phages: [],
      hosts: [],
      summary: {
        total_phages: 4,
        sequenced_phages: 2,
        total_hosts: 10,
        sequenced_hosts: 5,
        both_sequenced_pairs: 6,
        total_assays: 20,
      },
    })

    const analyticsSpeciesW = mount(AnalyticsModule, {
      global: {
        stubs: { StatisticsPanel: true },
      },
    })
    await flushPromises()

    const speciesSelect = analyticsSpeciesW.find('[data-testid="analytics-species-select"]')
    expect(speciesSelect.exists()).toBe(true)
    const breakdownTable = analyticsSpeciesW.find('[data-testid="analytics-species-breakdown"]')
    expect(breakdownTable.exists()).toBe(true)
    expect(breakdownTable.text()).toContain('沙门氏菌')
    expect(breakdownTable.text()).toContain('83.33%')

    await speciesSelect.trigger('click')
    const speciesPanel = analyticsSpeciesW.get('[data-testid="analytics-species-select-panel"]')
    await speciesPanel.get('[data-testid="analytics-species-select-expand-其他"]').trigger('click')
    await speciesPanel.get('[data-testid="analytics-species-select-species-沙门氏菌"]').setValue(true)
    await flushPromises()

    expect(mockGetMatchingCoverage).toHaveBeenCalledWith(
      expect.objectContaining({ host_species: '沙门氏菌' })
    )
    expect(mockGetMatchingGenomicBridge).toHaveBeenCalledWith(null, '沙门氏菌')
    analyticsSpeciesW.unmount()
  })
})
