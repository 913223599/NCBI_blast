import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ExcelJS from 'exceljs'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { routes } from '../../../router'

const { mockAddLogicalRecords } = vi.hoisted(() => ({
  mockAddLogicalRecords: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    db_load: vi.fn().mockResolvedValue({ success: true, records: [], freezers: [] }),
    db_save_records_batch: vi.fn().mockResolvedValue({ success: true }),
    db_delete_records_batch: vi.fn().mockResolvedValue({ success: true }),
    importStrainText: vi.fn(),
    importStrainNcbi: vi.fn(),
    import_sequences_to_strains: vi.fn(),
  }),
  onEvent: () => () => {},
}))

import BatchImportDialog from '../../../components/strain/BatchImportDialog.vue'
import { ImportTemplateManager } from '../../../modules/BioSpatial-Coordinator/core/ImportTemplateManager'
import { useStrainStore, type StrainRecord } from '../../../stores/strain'
import {
  getSampleTypeLabel,
  normalizeSampleType,
  pickDefaultLabelTemplateId,
} from '../../../stores/strain/sampleTypeUtils'
import CatalogModule from '../modules/catalog/CatalogModule.vue'

function makeMixedRecords(): StrainRecord[] {
  return [
    {
      id: 'bac-1',
      name: 'HJBV0001',
      accession: '',
      species: '溶藻弧菌',
      strain: 'ORG-B1',
      sampleType: 'Bacteria',
      sequenceType: 'DNA',
      source: '海水',
      host: '凡纳滨对虾',
      country: '山东青岛',
      collectionDate: '2026-11-01',
      sampleCode: 'HJBV0001',
      boxId: 'HJBV-AA',
      position: 'HJBV-AA-01~03',
      metadata: {
        originalCode: 'ORG-B1',
      },
      addedAt: '2026-11-01T10:00:00Z',
    },
    {
      id: 'phg-1',
      name: 'HJPV0001',
      accession: '',
      species: '副溶血弧菌噬菌体',
      strain: 'HP-001',
      sampleType: 'phage' as unknown as StrainRecord['sampleType'],
      sequenceType: 'DNA',
      source: '近海养殖水样',
      host: 'HJBV0005',
      country: '',
      collectionDate: '2026-11-02',
      sampleCode: 'HJPV0001',
      boxId: 'HJPV-AA',
      position: 'HJPV-AA-01~03',
      metadata: {
        phageOriginalCode: 'HP-001',
        initialHostCode: 'HJBV0001',
        optimalHostCode: 'HJBV0005',
        maxTiter: '2e10',
        lifestyle: '烈性',
        hasDepolymeraseHalo: '是',
        isBaseFormula: '是',
      },
      addedAt: '2026-11-02T10:00:00Z',
    },
    {
      id: 'phg-2',
      name: 'HJPV0002',
      accession: '',
      species: 'Vibrio phage vB_VpaP_2',
      strain: '',
      sampleType: '噬菌体' as unknown as StrainRecord['sampleType'],
      sequenceType: 'DNA',
      source: '虾塘水样',
      host: 'HJBV0008',
      country: '',
      collectionDate: '2026-11-03',
      sampleCode: 'HJPV0002',
      boxId: 'HJPV-AA',
      position: 'HJPV-AA-04~06',
      metadata: {
        phageOriginalCode: 'HP-002',
        optimalHostCode: 'HJBV0008',
        maxTiter: '5e9',
        lifestyle: '温和',
      },
      addedAt: '2026-11-03T10:00:00Z',
    },
  ]
}

describe('菌株与噬菌体分离式台账及多端导入适配测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockAddLogicalRecords.mockResolvedValue(true)
  })

  it('1. sampleTypeUtils 正确归一化大小写/中文类型与默认打印模板推荐', () => {
    expect(normalizeSampleType('phage')).toBe('Phage')
    expect(normalizeSampleType('噬菌体')).toBe('Phage')
    expect(normalizeSampleType('bacteria')).toBe('Bacteria')
    expect(normalizeSampleType('细菌')).toBe('Bacteria')
    expect(getSampleTypeLabel('phage')).toBe('噬菌体')
    expect(pickDefaultLabelTemplateId([{ sample_type: 'Phage', sample_code: 'HJPV0001' }])).toBe(
      'phage_cryovial_2ml_dm',
    )
    expect(pickDefaultLabelTemplateId([{ sample_type: 'Bacteria', sample_code: 'HJBV0001' }])).toBe(
      'cryovial_2ml_dm',
    )
  })

  it('2. CatalogModule 严格隔离菌株/噬菌体视图、展示噬菌体专属列、检索 metadata 并按类推荐打印模板', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes,
    })
    await router.push('/strain/catalog')
    await router.isReady()

    const strain = useStrainStore()
    strain.records = makeMixedRecords()
    strain.applyFilters()

    const wrapper = mount(CatalogModule, {
      props: { initialMode: 'bacteria' },
      global: {
        plugins: [router],
        stubs: {
          SampleEntryDialog: true,
          BatchImportDialog: true,
          StrainImportPanel: true,
          AppIcon: true,
        },
      },
    })
    await flushPromises()

    // 分段切换栏显示菌株 (1) / 噬菌体 (2) / 全部 (3)
    expect(wrapper.find('[data-testid="ledger-tab-bacteria"]').text()).toContain('(1)')
    expect(wrapper.find('[data-testid="ledger-tab-phage"]').text()).toContain('(2)')
    expect(wrapper.find('[data-testid="ledger-tab-all"]').text()).toContain('(3)')

    // 菌株台账视图仅显示细菌行，表头显示菌株编号
    expect(wrapper.text()).toContain('HJBV0001')
    expect(wrapper.text()).not.toContain('HJPV0001')
    expect(wrapper.text()).toContain('菌株编号')

    // 切换到噬菌体台账视图：仅切换工作台内台账模式，不得跳转路由
    await wrapper.find('[data-testid="ledger-tab-phage"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/strain/catalog')
    expect(wrapper.find('[data-testid="ledger-tab-phage"]').classes()).toContain('active')
    expect(wrapper.text()).toContain('噬菌体编号')
    expect(wrapper.text()).toContain('最适宿主菌')
    expect(wrapper.text()).toContain('最高效价')
    expect(wrapper.text()).toContain('HJPV0001')
    expect(wrapper.text()).toContain('HP-002')
    expect(wrapper.text()).toContain('2E+10')
    expect(wrapper.text()).toContain('解聚环')
    expect(wrapper.text()).toContain('基础方')
    expect(wrapper.text()).not.toContain('溶藻弧菌')
    expect(wrapper.findAll('tbody tr')).toHaveLength(2)

    // 元数据关键词检索：搜 HP-002 也能准确命中 HJPV0002
    strain.setSearchFilter('keyword', 'HP-002')
    await flushPromises()
    expect(wrapper.text()).toContain('HJPV0002')
    expect(wrapper.text()).not.toContain('HJPV0001')
    strain.resetFilters()
    await flushPromises()

    // 噬菌体视图单行快捷打印应直接推荐 phage_cryovial_2ml_dm 并展开 3 管
    await wrapper.find('[data-testid="print-sample-btn-phg-1"]').trigger('click')
    expect(strain.labelPrintQuickModalOpen).toBe(true)
    expect(strain.labelPrintContext?.suggestedTemplateId).toBe('phage_cryovial_2ml_dm')
    expect(strain.labelPrintContext?.records).toHaveLength(3)
    expect(strain.labelPrintContext?.records[0]?.host).toBe('HJBV0005')
    expect(strain.labelPrintContext?.records[0]?.titer).toBe('2E+10')

    // 切到「全部」/其他样本视图应汇总展示，同样不得跳转路由、不得丢失检索条件
    strain.setSearchFilter('keyword', 'HP-002')
    await flushPromises()
    await wrapper.find('[data-testid="ledger-tab-all"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/strain/catalog')
    expect(wrapper.find('[data-testid="ledger-tab-all"]').classes()).toContain('active')
    expect(strain.searchFilters.keyword).toBe('HP-002')
    expect(wrapper.text()).toContain('HJPV0002')
    expect(wrapper.text()).not.toContain('HJBV0001')

    strain.resetFilters()
    await flushPromises()
    expect(wrapper.text()).toContain('HJBV0001')
    expect(wrapper.text()).toContain('HJPV0001')
    expect(wrapper.text()).toContain('HJPV0002')

    wrapper.unmount()
  })

  it('3. ImportTemplateManager 含 7 个噬菌体表字段，且 BatchImportDialog 无冰箱时可用逻辑模式入库', async () => {
    const { blob } = await ImportTemplateManager.generateXLSX('Phage', ['自采 (-)'])
    const workbook = new ExcelJS.Workbook()
    await workbook.xlsx.load(await blob.arrayBuffer())
    const sheet = workbook.getWorksheet(1)!
    const headers: string[] = []
    sheet.getRow(1).eachCell((cell) => {
      headers.push(cell.text.trim())
    })
    expect(headers).toEqual(
      expect.arrayContaining([
        'phageOriginalCode',
        'initialHostCode',
        'optimalHostCode',
        'maxTiter',
        'optimalMedium',
        'hasDepolymeraseHalo',
        'isBaseFormula',
      ]),
    )

    const strain = useStrainStore()
    strain.freezers = []
    vi.spyOn(strain, 'addLogicalRecords').mockImplementation(mockAddLogicalRecords)

    const wrapper = mount(BatchImportDialog, {
      props: { defaultSampleType: 'Phage' },
      global: {
        stubs: {
          AllocationReceiptDialog: true,
          AppIcon: true,
        },
      },
    })
    await flushPromises()

    // 无冰箱环境自动选中“逻辑台账入库”，噬菌体模板按钮高亮
    const phageTplBtn = wrapper.find('[data-testid="batch-import-tpl-phage"]')
    expect(phageTplBtn.classes()).toContain('recommended')
    const logicalBtn = wrapper.find('[data-testid="batch-import-mode-logical"]')
    expect(logicalBtn.classes()).toContain('active')

    // 导入 JSON 文件（sampleType 写中文“噬菌体”）不需物理冰箱即可提交并勾选直打
    const fileInput = wrapper.find('input[type="file"]')
    const jsonPayload = JSON.stringify([
      {
        name: 'HJPV0099',
        sampleCode: 'HJPV0099',
        species: '溶藻弧菌噬菌体',
        sampleType: '噬菌体',
        phageOriginalCode: 'HP-99',
        initialHostCode: 'HJBV0001',
        optimalHostCode: 'HJBV0005',
        maxTiter: '1e11',
        optimalMedium: '2XLBS',
        hasDepolymeraseHalo: '是',
        isBaseFormula: '否',
      },
    ])
    const jsonFile = new File([jsonPayload], 'phages.json', { type: 'application/json' })
    Object.defineProperty(jsonFile, 'text', {
      value: () => Promise.resolve(jsonPayload),
    })
    Object.defineProperty(fileInput.element, 'files', {
      value: [jsonFile],
      configurable: true,
    })
    await fileInput.trigger('change')
    await flushPromises()

    await wrapper.find('[data-testid="batch-import-print-after"]').setValue(true)
    const confirmBtn = wrapper.find('[data-testid="batch-import-confirm-btn"]')
    expect((confirmBtn.element as HTMLButtonElement).disabled).toBe(false)
    await confirmBtn.trigger('click')
    await flushPromises()

    expect(mockAddLogicalRecords).toHaveBeenCalledTimes(1)
    const saved = mockAddLogicalRecords.mock.calls[0]?.[0]?.[0]
    expect(saved.sampleType).toBe('Phage')
    expect(saved.host).toBe('HJBV0005')
    expect(saved.strain).toBe('HP-99')
    expect(saved.metadata.phageOriginalCode).toBe('HP-99')
    expect(saved.metadata.maxTiter).toBe('1e11')
    expect(strain.labelPrintQuickModalOpen).toBe(true)
    expect(strain.labelPrintContext?.suggestedTemplateId).toBe('phage_cryovial_2ml_dm')

    wrapper.unmount()
  })

  it('4. 噬菌体台账独立展示最高效价与入库效价，且仅有初始宿主时不串填最适宿主菌', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes,
    })
    await router.push('/strain/catalog')
    await router.isReady()

    const strain = useStrainStore()
    strain.records = [
      {
        id: 'phg-qdpa-1',
        name: 'QDPA0001',
        accession: '',
        species: '',
        strain: 'QP04',
        sampleType: 'Phage',
        sequenceType: 'DNA',
        source: '',
        host: 'QB27',
        country: '',
        collectionDate: '2026-06-29',
        sampleCode: 'QDPA0001',
        boxId: '',
        position: '',
        metadata: {
          phageOriginalCode: 'QP04',
          initialHostCode: 'QB27',
          hostStrain: 'QB27',
          maxTiter: '3.4e11',
          storageTiter: '1.2e11',
        },
        addedAt: '2026-06-29T10:00:00Z',
      },
    ]
    strain.applyFilters()

    const wrapper = mount(CatalogModule, {
      props: { initialMode: 'phage' },
      global: {
        plugins: [router],
        stubs: {
          SampleEntryDialog: true,
          BatchImportDialog: true,
          StrainImportPanel: true,
          AppIcon: true,
        },
      },
    })
    await flushPromises()
    await wrapper.find('[data-testid="ledger-tab-phage"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('最高效价')
    expect(wrapper.text()).toContain('入库效价')
    expect(wrapper.text()).toContain('3.4E+11')
    expect(wrapper.text()).toContain('1.2E+11')

    // 仅有初始宿主 QB27、无 optimalHostCode 时，最适宿主菌列应显示 '-' 而非重复显示 QB27
    const headers = wrapper.findAll('thead th').map((th) => th.text().trim())
    const cells = wrapper.findAll('tbody tr:first-child td').map((td) => td.text().trim())
    const optHostIdx = headers.findIndex((h) => h.includes('最适宿主菌'))
    const initHostIdx = headers.findIndex((h) => h.includes('初始宿主菌'))
    const maxTiterIdx = headers.findIndex((h) => h.includes('最高效价'))
    const storageTiterIdx = headers.findIndex((h) => h.includes('入库效价'))
    expect(optHostIdx).toBeGreaterThan(-1)
    expect(initHostIdx).toBeGreaterThan(-1)
    expect(maxTiterIdx).toBeGreaterThan(-1)
    expect(storageTiterIdx).toBe(maxTiterIdx + 1)
    expect(cells[optHostIdx]).toBe('-')
    expect(cells[initHostIdx]).toBe('QB27')
    expect(cells[maxTiterIdx]).toBe('3.4E+11')
    expect(cells[storageTiterIdx]).toBe('1.2E+11')

    // 标签打印优先取入库效价 1.2E+11
    await wrapper.find('[data-testid="print-sample-btn-phg-qdpa-1"]').trigger('click')
    expect(strain.labelPrintContext?.records[0]?.titer).toBe('1.2E+11')

    wrapper.unmount()
  })
})
