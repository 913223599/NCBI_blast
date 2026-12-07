import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const {
  mockListLabelPrinters,
  mockListLabelTemplates,
  mockSaveLabelTemplate,
  mockPrintLabelBatchRecords,
  mockPrintLabelTestPage,
  mockResolveLabelLatinNames,
  mockUpdatePreservationBatchPassage,
  mockBackfillStrainPassage,
  mockUpdatePreservationBatchLabelInfo,
  mockBackfillStrainLabelInfo,
} = vi.hoisted(() => ({
  mockListLabelPrinters: vi.fn(),
  mockListLabelTemplates: vi.fn(),
  mockSaveLabelTemplate: vi.fn(),
  mockPrintLabelBatchRecords: vi.fn(),
  mockPrintLabelTestPage: vi.fn(),
  mockResolveLabelLatinNames: vi.fn(),
  mockUpdatePreservationBatchPassage: vi.fn(),
  mockBackfillStrainPassage: vi.fn(),
  mockUpdatePreservationBatchLabelInfo: vi.fn(),
  mockBackfillStrainLabelInfo: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    listLabelPrinters: mockListLabelPrinters,
    listLabelTemplates: mockListLabelTemplates,
    saveLabelTemplate: mockSaveLabelTemplate,
    deleteLabelTemplate: vi.fn(),
    printLabelBatchRecords: mockPrintLabelBatchRecords,
    printLabelTestPage: mockPrintLabelTestPage,
    resolveLabelLatinNames: mockResolveLabelLatinNames,
    updatePreservationBatchPassage: mockUpdatePreservationBatchPassage,
    backfillStrainPassage: mockBackfillStrainPassage,
    updatePreservationBatchLabelInfo: mockUpdatePreservationBatchLabelInfo,
    backfillStrainLabelInfo: mockBackfillStrainLabelInfo,
    calibrateLabelPrinter: vi.fn(),
    getLabelSampleFileUrl: vi.fn(() => 'http://127.0.0.1:8765/sample.xlsx'),
    parseLabelImportFile: vi.fn(),
  }),
  onEvent: () => () => {},
}))

import LabelPrintQuickModal from '../../../components/strain/LabelPrintQuickModal.vue'
import { useStrainStore } from '../../../stores/strain'
import LabelPrintModule from '../modules/labelPrint/LabelPrintModule.vue'
import { interpolateLabelText } from '../modules/labelPrint/engine/canvasRenderer'
import { BUILTIN_MEDIA_SPECS, computeLabelSpecDots } from '../modules/labelPrint/engine/mediaSpecs'
import {
  expandLabelCopies,
  pairLabelRecords,
  preservationPayloadToLabelRecords,
  strainRecordsToLabelRecords,
} from '../modules/labelPrint/engine/recordMapper'

describe('斑马标签打印系统与入库打通前端单元测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()

    mockListLabelPrinters.mockResolvedValue({
      status: 'success',
      printers: [
        {
          name: 'ZDesigner GT820 (ZPL)',
          description: 'Zebra GT820',
          is_default: true,
          is_zebra: true,
          is_virtual: false,
        },
      ],
    })

    mockListLabelTemplates.mockResolvedValue({
      status: 'success',
      data: [
        {
          id: 'cryovial_2ml_dm',
          name: '2mL 冷冻管模板 (30x15mm · DM 码)',
          is_custom: false,
          media_spec_id: 'dual_30x15_g2',
          fields: [
            { key: 'name', label: '菌株名称', default: '大肠杆菌 DH5α' },
            { key: 'latin_name', label: '学名', default: 'E. coli DH5α' },
            { key: 'vial_id', label: '冻存编号', default: 'HJBV0001' },
            { key: 'location', label: '盒位', default: 'HJBV-AA-01' },
            { key: 'date', label: '日期', default: '2026-12-02' },
            { key: 'passage', label: '代数', default: 'P1' },
            { key: 'tube_order', label: '管序', default: '1/3' },
          ],
          elements: [
            { type: 'rect', x: 7, y: 4, w: 226, h: 110, thickness: 2, corner_radius: 8 },
            { type: 'text', x: 17, y: 8, size: 16, content: '{name}' },
            { type: 'text', x: 227, y: 10, size: 16, align: 'right', content: '{passage}' },
            { type: 'text', x: 223, y: 35, size: 11, align: 'right', invert: true, content: '{tube_order}' },
            { type: 'datamatrix', x: 170, y: 53, size: 57, content: '{vial_id}' },
          ],
        },
        {
          id: 'phage_cryovial_2ml_dm',
          name: '2mL 噬菌体冷冻管模板 (30x15mm · DM 码)',
          is_custom: false,
          media_spec_id: 'dual_30x15_g2',
          fields: [
            { key: 'name', label: '噬菌体名称', default: '副溶血弧菌噬菌体' },
            { key: 'vial_id', label: '噬菌体编号', default: 'HJPV0001' },
            { key: 'host', label: '宿主菌编号', default: 'HJBV0008' },
            { key: 'titer', label: '效价', default: '2e10' },
            { key: 'passage', label: '代数', default: 'P1' },
            { key: 'tube_order', label: '管序', default: '1/3' },
          ],
          elements: [
            { type: 'rect', x: 7, y: 4, w: 226, h: 110, thickness: 2, corner_radius: 8 },
            { type: 'text', x: 15, y: 8, size: 15, content: '{name}' },
            { type: 'text', x: 227, y: 9, size: 15, align: 'right', content: '{passage}' },
            { type: 'text', x: 223, y: 35, size: 11, align: 'right', invert: true, content: '{tube_order}' },
            { type: 'text', x: 15, y: 53, size: 13, content: 'H:{host}' },
            { type: 'datamatrix', x: 170, y: 53, size: 57, content: '{vial_id}' },
          ],
        },
      ],
    })

    mockSaveLabelTemplate.mockResolvedValue({
      status: 'success',
      data: {
        id: 'tpl_custom_test_01',
        name: '2mL 定制模板',
        is_custom: true,
        fields: [{ key: 'name', label: '菌株名称', default: '大肠杆菌' }],
        elements: [{ type: 'text', x: 20, y: 16, size: 14, content: '{name}' }],
      },
    })

    mockPrintLabelBatchRecords.mockResolvedValue({
      status: 'success',
      task_id: 'task_lp_01',
      total_labels: 3,
      preservation_batch_marked: true,
      result: { success: true, message: '打印任务发送成功，任务号: 101', bytes_sent: 1024 },
    })

    mockPrintLabelTestPage.mockResolvedValue({
      status: 'success',
      result: { success: true, message: '测试页发送成功' },
    })
  })

  it('1. recordMapper 正确展开一株三管孔位、重复调度与双列配对', () => {
    const records = preservationPayloadToLabelRecords(
      {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_101',
        source_module: 'blast',
        created_at: '2026-12-02T12:00:00Z',
        print_status: 'pending',
        jobs: [
          {
            sample_code: 'HJBV0001',
            source_flag: '-',
            species_cn: '溶藻弧菌',
            species_latin: 'Vibrio alginolyticus',
            box_id: 'HJBV-AA',
            position: 'HJBV-AA-01~03',
            tube_slots: ['01', '02', '03'],
            tube_count: 3,
            storage_date: '2026-12-02',
            original_code: 'ORG-1',
          },
        ],
      },
      true
    )
    expect(records).toHaveLength(3)
    expect(records.map((r) => r.location)).toEqual(['HJBV-AA-01', 'HJBV-AA-02', 'HJBV-AA-03'])
    expect(records.map((r) => r.passage)).toEqual(['', '', ''])
    expect(records.map((r) => r.tube_order)).toEqual(['1/3', '2/3', '3/3'])

    const withPassageRecords = preservationPayloadToLabelRecords(
      {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_102',
        source_module: 'blast',
        created_at: '2026-12-02T12:00:00Z',
        print_status: 'pending',
        jobs: [
          {
            sample_code: 'HJBV0001',
            source_flag: '-',
            species_cn: '溶藻弧菌',
            species_latin: 'Vibrio alginolyticus',
            box_id: 'HJBV-AA',
            position: 'HJBV-AA-01~03',
            tube_slots: ['01', '02', '03'],
            tube_count: 3,
            storage_date: '2026-12-02',
            original_code: 'ORG-1',
            passage: '1',
          },
        ],
      },
      true
    )
    expect(withPassageRecords.map((r) => r.passage)).toEqual(['P1', 'P1', 'P1'])
    expect(withPassageRecords.map((r) => r.tube_order)).toEqual(['1/3', '2/3', '3/3'])

    const expandedSet = expandLabelCopies(records.slice(0, 2), 2, 'set_first')
    expect(expandedSet.map((r) => r.location)).toEqual([
      'HJBV-AA-01',
      'HJBV-AA-02',
      'HJBV-AA-01',
      'HJBV-AA-02',
    ])

    const pairs = pairLabelRecords(records, 'dual_sequential', 2)
    expect(pairs).toHaveLength(2)
    expect(pairs[1]?.left?.location).toBe('HJBV-AA-03')
    expect(pairs[1]?.right).toBeNull()

    const strainMapped = strainRecordsToLabelRecords(
      [
        {
          id: 'rec-1',
          name: 'HJBV0002',
          accession: '',
          species: '副溶血弧菌 (Vibrio parahaemolyticus)',
          strain: 'S-2',
          sampleType: 'Bacteria',
          sequenceType: 'DNA',
          source: '海水',
          host: '对虾',
          country: '青岛',
          collectionDate: '2026-12-02',
          sampleCode: 'HJBV0002',
          boxId: 'HJBV-AA',
          position: 'HJBV-AA-04~06',
          codePassage: 2,
          metadata: {},
          addedAt: '2026-12-02T12:00:00Z',
        },
        {
          id: 'rec-2',
          name: 'HJBV0003',
          accession: '',
          species: '溶藻弧菌 (Vibrio alginolyticus)',
          strain: 'S-3',
          sampleType: 'Bacteria',
          sequenceType: 'DNA',
          source: '海水',
          host: '',
          country: '青岛',
          collectionDate: '2026-12-02',
          sampleCode: 'HJBV0003',
          boxId: 'HJBV-AA',
          position: 'HJBV-AA-07',
          codePassage: 0,
          metadata: { passageNumber: 'p3' },
          addedAt: '2026-12-02T12:00:00Z',
        },
      ],
      true
    )
    expect(strainMapped).toHaveLength(4)
    expect(strainMapped[0]?.name).toBe('副溶血弧菌')
    expect(strainMapped[0]?.latin_name).toBe('Vibrio parahaemolyticus')
    expect(strainMapped.slice(0, 3).map((r) => r.passage)).toEqual(['P2', 'P2', 'P2'])
    expect(strainMapped.slice(0, 3).map((r) => r.tube_order)).toEqual(['1/3', '2/3', '3/3'])
    expect(strainMapped[3]?.passage).toBe('P3')
    expect(strainMapped[3]?.tube_order).toBe('1/1')
  })

  it('2. mediaSpecs 与 interpolateLabelText 正确换算点阵与动态宏', () => {
    const spec = computeLabelSpecDots(BUILTIN_MEDIA_SPECS[0]!, { offsetX: 4, offsetY: -2 })
    expect(spec.label_width_dots).toBe(240)
    expect(spec.label_height_dots).toBe(120)
    expect(spec.col2_x_offset_dots).toBe(256)
    expect(spec.offset_x_dots).toBe(4)

    const out = interpolateLabelText('{name} | {vial_id} | {inspector}', {
      name: '溶藻弧菌',
      vial_id: 'HJBV0001',
    })
    expect(out).toBe('溶藻弧菌 | HJBV0001 | QC-01')
    expect(interpolateLabelText('{passage} {tube_order}', {})).toBe(' ')
  })

  it('3. LabelPrintQuickModal 支持三管开关切换、分页预览与确认下发打印', async () => {
    const strainStore = useStrainStore()
    const payload = {
      schema_version: 'biobank.label_print.v1',
      batch_id: 'pres_999',
      source_module: 'manual',
      created_at: '2026-12-02T12:00:00Z',
      print_status: 'pending',
      jobs: [
        {
          sample_code: 'HJBV0010',
          source_flag: '-',
          species_cn: '溶藻弧菌',
          species_latin: 'Vibrio alginolyticus',
          box_id: 'HJBV-AA',
          position: 'HJBV-AA-28~30',
          tube_slots: ['28', '29', '30'],
          tube_count: 3,
          storage_date: '2026-12-02',
          original_code: 'V10',
        },
      ],
    }
    strainStore.openLabelPrintModal({
      title: '保藏批次 pres_999',
      preservationBatchId: 'pres_999',
      preservationPayload: payload,
      records: preservationPayloadToLabelRecords(payload, true),
      suggestedTemplateId: 'cryovial_2ml_dm',
      expandTubes: true,
    })

    const wrapper = mount(LabelPrintQuickModal)
    await flushPromises()

    expect(mockListLabelPrinters).toHaveBeenCalled()
    expect(mockListLabelTemplates).toHaveBeenCalled()
    expect(wrapper.find('[data-testid="qp-page-indicator"]').text()).toContain('1 / 2 组')

    await wrapper.find('[data-testid="qp-next-page-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="qp-page-indicator"]').text()).toContain('2 / 2 组')

    // 取消一株三管展开后应变为 1 张（1 组）
    await wrapper.find('[data-testid="qp-expand-tubes-check"]').setValue(false)
    await flushPromises()
    expect(wrapper.find('[data-testid="qp-page-indicator"]').text()).toContain('1 / 1 组')

    // 恢复展开并确认发送打印
    await wrapper.find('[data-testid="qp-expand-tubes-check"]').setValue(true)
    await flushPromises()
    await wrapper.find('[data-testid="qp-confirm-print-btn"]').trigger('click')
    await flushPromises()

    expect(mockPrintLabelBatchRecords).toHaveBeenCalledWith(
      expect.objectContaining({
        printer_name: 'ZDesigner GT820 (ZPL)',
        template_id: 'cryovial_2ml_dm',
        preservation_batch_id: 'pres_999',
      })
    )
    expect(mockPrintLabelBatchRecords.mock.calls[0]?.[0]?.records).toHaveLength(3)
    wrapper.unmount()
  })

  it('4. LabelPrintModule 可在设计画布插入元素、保存模板并拉起预览弹窗', async () => {
    const wrapper = mount(LabelPrintModule)
    await flushPromises()

    expect(wrapper.find('[data-testid="lp-template-name-input"]').exists()).toBe(true)
    await wrapper.find('[data-testid="designer-add-text"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="lp-save-template-btn"]').trigger('click')
    await flushPromises()
    expect(mockSaveLabelTemplate).toHaveBeenCalled()

    await wrapper.find('[data-testid="lp-open-print-preview-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="lp-confirm-send-print-btn"]').exists()).toBe(true)

    wrapper.unmount()
  })

  it('5. 噬菌体记录映射避免纯英文重复、消隐空占位符并自动选中噬菌体模板', async () => {
    const mappedPhage = strainRecordsToLabelRecords(
      [
        {
          id: 'phg-rec-1',
          name: 'HJPV0003',
          accession: '',
          species: 'Vibrio phage vB_VpaP_3',
          strain: '',
          sampleType: 'Phage',
          sequenceType: 'DNA',
          source: '海水',
          host: 'HJBV0009',
          country: '',
          collectionDate: '2026-12-02',
          sampleCode: 'HJPV0003',
          boxId: 'HJPV-AA',
          position: 'HJPV-AA-07~09',
          metadata: {
            phageOriginalCode: 'HP-03',
            optimalHostCode: 'HJBV0009',
            maxTiter: '3e10',
          },
          addedAt: '2026-12-02T12:00:00Z',
        },
      ],
      true,
    )
    expect(mappedPhage).toHaveLength(3)
    expect(mappedPhage[0]?.name).toBe('Vibrio phage vB_VpaP_3')
    expect(mappedPhage[0]?.original_code).toBe('HP-03')
    expect(mappedPhage[0]?.host).toBe('HJBV0009')
    expect(mappedPhage[0]?.titer).toBe('3E+10')
    expect(mappedPhage[0]?.latin_name).not.toBe('Vibrio phage vB_VpaP_3')
    expect(interpolateLabelText('H:{host} T:{titer}', {})).toBe('H: T:')

    const strainStore = useStrainStore()
    strainStore.openLabelPrintModal({
      title: '噬菌体测试打印',
      records: mappedPhage,
      expandTubes: true,
    })

    const wrapper = mount(LabelPrintQuickModal)
    await flushPromises()

    await wrapper.find('[data-testid="qp-confirm-print-btn"]').trigger('click')
    await flushPromises()

    expect(mockPrintLabelBatchRecords).toHaveBeenCalledWith(
      expect.objectContaining({
        template_id: 'phage_cryovial_2ml_dm',
      }),
    )
    wrapper.unmount()
  })

  it('6. LabelPrintQuickModal 打开仅含中文种名记录时自动调用词典接口补全拉丁学名', async () => {
    mockResolveLabelLatinNames.mockResolvedValue({
      status: 'success',
      mapping: { 溶藻弧菌: 'Vibrio alginolyticus' },
    })

    const strainStore = useStrainStore()
    const mapped = strainRecordsToLabelRecords(
      [
        {
          id: 'bact-dict-1',
          name: 'HJBV0052',
          accession: '',
          species: '溶藻弧菌',
          strain: 'S-52',
          sampleType: 'Bacteria',
          sequenceType: 'DNA',
          source: '海水',
          host: '对虾',
          country: '青岛',
          collectionDate: '2026-09-15',
          sampleCode: 'HJBV0052',
          boxId: 'HJBV-AB',
          position: 'HJBV-AB-55~57',
          metadata: {},
          addedAt: '2026-09-15T00:00:00Z',
        },
      ],
      true
    )
    expect(mapped[0]?.latin_name).toBe('')

    strainStore.openLabelPrintModal({
      title: 'HJBV0052 标签打印',
      records: mapped,
      expandTubes: true,
    })

    const wrapper = mount(LabelPrintQuickModal)
    await flushPromises()

    expect(mockResolveLabelLatinNames).toHaveBeenCalledWith(['溶藻弧菌'])
    await wrapper.find('[data-testid="qp-confirm-print-btn"]').trigger('click')
    await flushPromises()

    const sentRecords = mockPrintLabelBatchRecords.mock.calls.at(-1)?.[0]?.records as Array<{
      latin_name?: string
    }>
    expect(sentRecords).toHaveLength(3)
    expect(sentRecords[0]?.latin_name).toBe('Vibrio alginolyticus')
    wrapper.unmount()
  })

  it('7. LabelPrintQuickModal 支持在打印前检测缺失标签信息并补填代数、学名与日期后持久化写回', async () => {
    const legacyPayload = {
      schema_version: 'biobank.label_print.v1',
      batch_id: 'pres_legacy_qp_01',
      source_module: 'sangon_16s',
      created_at: '2026-12-07T11:02:02Z',
      print_status: 'pending',
      jobs: [
        {
          sample_code: 'QDBA0153',
          sample_type: 'Bacteria',
          source_flag: '-',
          species_cn: '维氏气单胞菌',
          species_latin: '',
          box_id: 'QDBA-AE',
          position: 'QDBA-AE-61~63',
          tube_slots: ['61', '62', '63'],
          tube_count: 3,
          storage_date: '',
          original_code: '2701-3',
          passage: '',
        },
      ],
    }
    const updatedPayload = {
      ...legacyPayload,
      jobs: [
        {
          ...legacyPayload.jobs[0]!,
          passage: 'P1',
          species_latin: 'Aeromonas veronii',
          storage_date: '2026-12-08',
        },
      ],
    }
    mockUpdatePreservationBatchLabelInfo.mockResolvedValue({
      ok: true,
      batch_id: 'pres_legacy_qp_01',
      updated_items: 1,
      updated_records: 1,
      label_print_payload: updatedPayload,
    })
    mockPrintLabelBatchRecords.mockResolvedValue({
      status: 'success',
      result: { message: '已打印 3 张' },
    })

    const strainStore = useStrainStore()
    strainStore.initFromDatabase = vi.fn().mockResolvedValue(undefined)
    strainStore.openLabelPrintModal({
      title: '保藏批次 pres_legacy_qp_01',
      preservationBatchId: 'pres_legacy_qp_01',
      preservationPayload: legacyPayload,
      records: preservationPayloadToLabelRecords(legacyPayload, true),
      expandTubes: true,
    })

    const wrapper = mount(LabelPrintQuickModal)
    await flushPromises()

    const bar = wrapper.find('[data-testid="qp-passage-backfill-bar"]')
    expect(bar.exists()).toBe(true)
    expect(bar.text()).toContain('缺少标签信息')
    expect(bar.text()).toContain('代数')
    expect(bar.text()).toContain('学名')
    expect(bar.text()).toContain('日期')

    await wrapper.find('[data-testid="qp-batch-passage-input"]').setValue('1')
    await wrapper.find('[data-testid="qp-apply-missing-passage-btn"]').trigger('click')
    await flushPromises()

    expect(mockUpdatePreservationBatchLabelInfo).toHaveBeenCalledWith('pres_legacy_qp_01', {
      fields: { passage: 'P1' },
      only_missing: true,
    })

    // 点击「逐条补填遗漏信息」展开明细表并补充学名与日期
    await wrapper.find('[data-testid="qp-toggle-edit-details-btn"]').trigger('click')
    await flushPromises()

    const latinInput = wrapper.find('[data-testid="qp-row-latin-0"]')
    await latinInput.setValue('Aeromonas veronii')
    await latinInput.trigger('change')
    await flushPromises()
    expect(mockUpdatePreservationBatchLabelInfo).toHaveBeenCalledWith('pres_legacy_qp_01', {
      only_missing: false,
      item_updates: { QDBA0153: { species_latin: 'Aeromonas veronii' } },
    })

    const dateInput = wrapper.find('[data-testid="qp-row-date-0"]')
    await dateInput.setValue('2026-12-08')
    await dateInput.trigger('change')
    await flushPromises()
    expect(mockUpdatePreservationBatchLabelInfo).toHaveBeenLastCalledWith('pres_legacy_qp_01', {
      only_missing: false,
      item_updates: { QDBA0153: { storage_date: '2026-12-08' } },
    })

    await wrapper.find('[data-testid="qp-confirm-print-btn"]').trigger('click')
    await flushPromises()
    const printedRecords = mockPrintLabelBatchRecords.mock.calls.at(-1)?.[0]?.records as Array<{
      passage?: string
      latin_name?: string
      date?: string
    }>
    expect(printedRecords.map((r) => r.passage)).toEqual(['P1', 'P1', 'P1'])
    expect(printedRecords.map((r) => r.latin_name)).toEqual([
      'Aeromonas veronii',
      'Aeromonas veronii',
      'Aeromonas veronii',
    ])
    expect(printedRecords.map((r) => r.date)).toEqual(['2026-12-08', '2026-12-08', '2026-12-08'])
    wrapper.unmount()
  })
})
