import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h } from 'vue'
import ExcelJS from 'exceljs'

const mockBridge = vi.hoisted(() => ({
  db_load_all: vi.fn((cb?: (res: Record<string, unknown>) => void) => {
    cb?.({ freezers: [], records: [], total_count: 0, codeLookup: { entries: [], sources: [], counters: [] } })
    return Promise.resolve()
  }),
  db_save_record: vi.fn((_r: unknown, cb?: (ok: boolean) => void) => cb?.(true)),
  db_save_records_batch: vi.fn((_r: unknown[], cb?: (ok: boolean) => void) => cb?.(true)),
  db_delete_record: vi.fn((_id: string, cb?: (ok: boolean) => void) => cb?.(true)),
  db_save_code_lookup: vi.fn((_d: unknown, cb?: (ok: boolean) => void) => cb?.(true)),
  db_load_code_lookup: vi.fn((cb?: (res: null) => void) => cb?.(null)),
  db_save_sequence: vi.fn((_s: string, cb?: (ok: boolean) => void) => cb?.(true)),
  db_load_sequences_by_sample: vi.fn((_id: string, cb?: (res: string) => void) => cb?.('[]')),
  getStrainRecord: vi.fn(),
  listHostAssays: vi.fn(),
  saveHostAssay: vi.fn(),
  deleteHostAssay: vi.fn(),
  getHostAssayMatrix: vi.fn(),
  listAnalysisLinks: vi.fn(),
  saveAnalysisLink: vi.fn(),
  deleteAnalysisLink: vi.fn(),
  listSampleBatches: vi.fn(),
  saveSampleBatch: vi.fn(),
  deleteSampleBatch: vi.fn(),
  importStrainText: vi.fn(),
  importStrainNcbi: vi.fn(),
  import_sequences_to_strains: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
}))

vi.mock('../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: vi.fn().mockResolvedValue(true),
  }),
}))

import PhageForm from '../forms/PhageForm.vue'
import SampleEntryDialog from '../SampleEntryDialog.vue'
import StrainImportPanel from '../StrainImportPanel.vue'
import SampleDetailDialog from '../SampleDetailDialog.vue'
import StrainListContainer from '../list/StrainListContainer.vue'
import StatisticsPanel from '../StatisticsPanel.vue'
import StrainSidebar from '../StrainSidebar.vue'
import HostMatrixTool from '../../../modules/figure_studio/components/HostMatrixTool.vue'
import StrainView from '../../../views/StrainView.vue'
import {
  detectSampleTypeFromHeaders,
  normalizeImportRowToDraftFields,
  parseCSVContent,
  resolveStandardSourceMapping,
} from '../useBatchImport'
import { TopologyScanner } from '../../../modules/BioSpatial-Coordinator/core/TopologyScanner'
import { ImportTemplateManager } from '../../../modules/BioSpatial-Coordinator/core/ImportTemplateManager'
import { useStrainStore } from '../../../stores/strain'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { useAppStore } from '../../../stores/app'

describe('Phase 3 W3.3 样本资产库前端升级与 HostMatrixTool 联动验证', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()

    mockBridge.getStrainRecord.mockResolvedValue({
      id: 'phage-1',
      name: 'Phage_T4',
      accession: 'NC_000866',
      species: 'Escherichia phage T4',
      strain: 'T4',
      sampleType: 'Phage',
      sequenceType: 'DNA',
      source: 'Lab',
      host: 'E. coli B',
      country: 'China',
      collectionDate: '2026-01-01',
      metadata: { lifestyle: 'Lytic', morphology: 'Myovirus', titer: '1e10' },
      sequence: 'ATGGCTAGCGTAGCTAGCTAG',
      sequences: [{ id: 'seq-1', sequence: 'ATGGCTAGCGTAGCTAGCTAG', seqType: 'WGS', title: 'T4 WGS', seqLen: 21 }],
      addedAt: '2026-01-01T00:00:00Z',
    })
    mockBridge.listHostAssays.mockResolvedValue({ items: [], total: 0 })
    mockBridge.saveHostAssay.mockImplementation(async (payload: Record<string, unknown>) => ({
      success: true,
      item: {
        id: 'assay-1',
        phage_sample_id: String(payload.phage_sample_id || ''),
        host_name: String(payload.host_name || ''),
        host_species: (payload.host_species as string | null) ?? null,
        assay_type: String(payload.assay_type || 'spot'),
        lysis_score: Number(payload.lysis_score ?? 0),
        eop: (payload.eop as number | null) ?? null,
        plaque_diameter_mm: (payload.plaque_diameter_mm as number | null) ?? null,
        halo_diameter_mm: (payload.halo_diameter_mm as number | null) ?? null,
      },
    }))
    mockBridge.deleteHostAssay.mockResolvedValue({ success: true, id: 'assay-1' })

    mockBridge.listSampleBatches.mockResolvedValue({ items: [], total: 0 })
    mockBridge.saveSampleBatch.mockImplementation(async (payload: Record<string, unknown>) => ({
      success: true,
      item: {
        id: 'batch-1',
        sample_id: String(payload.sample_id || ''),
        batch_code: String(payload.batch_code || ''),
        passage_number: Number(payload.passage_number ?? 0),
        initial_titer: (payload.initial_titer as number | null) ?? null,
        current_titer: (payload.current_titer as number | null) ?? null,
        titer_unit: String(payload.titer_unit || 'PFU/mL'),
        storage_temp: (payload.storage_temp as string | null) ?? null,
      },
    }))
    mockBridge.deleteSampleBatch.mockResolvedValue({ success: true, id: 'batch-1' })

    mockBridge.listAnalysisLinks.mockResolvedValue({
      items: [
        {
          id: 'link-1',
          sample_id: 'phage-1',
          module: 'annotation',
          task_id: 'task-anno-01',
          task_name: 'T4 Functional Annotation',
          status: 'completed',
          summary: { cds_count: 278 },
          result_path: '/tmp/anno_01.gbk',
        },
      ],
      total: 1,
    })
    mockBridge.deleteAnalysisLink.mockResolvedValue({ success: true, id: 'link-1' })
  })

  it('PhageForm 应提供唯一宿主输入、标准化 lifestyle/ICTV 形态及 titer/potency 兼容', async () => {
    const updates: Array<Record<string, unknown>> = []
    let wrapper: ReturnType<typeof mount> | null = null
    wrapper = mount(PhageForm, {
      props: {
        modelValue: {
          potency: '5e9',
          lifestyle: 'Virulent',
          morphology: 'Myoviridae',
          hostStrain: 'E. coli MG1655',
        },
        'onUpdate:modelValue': (val: Record<string, unknown>) => {
          updates.push(val)
          if (wrapper) {
            void wrapper.setProps({ modelValue: val })
          }
        },
      },
    })
    await flushPromises()

    // 旧记录 Virulent -> Lytic, Myoviridae -> Myovirus, potency -> titer
    const latest = updates[updates.length - 1]
    expect(latest).toBeDefined()
    expect(latest?.lifestyle).toBe('Lytic')
    expect(latest?.morphology).toBe('Myovirus')
    expect(latest?.titer).toBe('5e9')

    const lifestyleOpts = wrapper.find('[data-testid="phage-lifestyle-select"]').findAll('option').map((o) => o.element.value)
    expect(lifestyleOpts).toEqual(['', 'Lytic', 'Temperate', 'Uncertain', 'Unknown'])

    const morphOpts = wrapper.find('[data-testid="phage-morphology-select"]').findAll('option').map((o) => o.element.value)
    expect(morphOpts).toEqual([
      '',
      'Myovirus',
      'Siphovirus',
      'Podovirus',
      'Filamentous',
      'Icosahedral',
      'Pleomorphic',
      'Other',
    ])

    expect(wrapper.find('.input-with-unit .unit').text()).toBe('PFU/mL')
    expect((wrapper.find('[data-testid="phage-host-input"]').element as HTMLInputElement).value).toBe('E. coli MG1655')
    expect((wrapper.find('[data-testid="phage-titer-input"]').element as HTMLInputElement).value).toBe('5e9')

    await wrapper.find('[data-testid="phage-lifestyle-select"]').setValue('Uncertain')
    await wrapper.find('[data-testid="phage-morphology-select"]').setValue('Siphovirus')
    expect(updates[updates.length - 1]?.lifestyle).toBe('Uncertain')
    expect(updates[updates.length - 1]?.morphology).toBe('Siphovirus')
  })

  it('SampleEntryDialog 应支持无物理库位逻辑快速入库、隐藏 Phage 重复宿主并保存 6 个编码字段', async () => {
    const strain = useStrainStore()
    strain.codeLookupEntries = [
      { level: 1, code: '3', fullPath: '3', parentPath: '', name: '噬菌体', enabled: true },
      { level: 2, code: 'ESC', fullPath: '3ESC', parentPath: '3', name: '埃希氏菌属', enabled: true },
      { level: 3, code: 'COL', fullPath: '3ESCCOL', parentPath: '3ESC', name: '大肠杆菌', enabled: true },
    ]

    const SampleCodeInputStub = defineComponent({
      name: 'SampleCodeInput',
      emits: ['update'],
      setup(_props, { emit }) {
        return () =>
          h(
            'button',
            {
              type: 'button',
              'data-testid': 'stub-emit-code',
              onClick: () =>
                emit('update', {
                  sampleCode: 'LB3ESCCOL20001',
                  codeSource: 'LB',
                  codeCategory: '3',
                  codeGenus: 'ESC',
                  codeSpecies: 'COL',
                  codePassage: 2,
                  codeSerial: 1,
                  generationRequest: null,
                }),
            },
            'Emit Code'
          )
      },
    })

    const wrapper = mount(SampleEntryDialog, {
      props: {
        logicalMode: true,
      },
      global: {
        stubs: {
          SampleCodeInput: SampleCodeInputStub,
        },
      },
    })

    // 触发 SampleCodeInput 输出 6 个编码细分字段及 Phage 类型
    await wrapper.find('[data-testid="stub-emit-code"]').trigger('click')
    await flushPromises()

    // Phage 类型应隐藏通用区重复 host 输入，仅保留 PhageForm 中的唯一宿主输入
    expect(wrapper.find('[data-testid="common-host-input"]').exists()).toBe(false)
    const phageHostInput = wrapper.find('[data-testid="phage-host-input"]')
    expect(phageHostInput.exists()).toBe(true)
    await phageHostInput.setValue('E. coli C600')
    await wrapper.find('[data-testid="phage-titer-input"]').setValue('2e11')
    await wrapper.find('input.text-input').setValue('Phage-Quick-01')

    await wrapper.find('button.btn-confirm').trigger('click')
    await flushPromises()

    expect(strain.records.length).toBe(1)
    const saved = strain.records[0]!
    expect(saved.name).toBe('Phage-Quick-01')
    expect(saved.sampleType).toBe('Phage')
    expect(saved.freezerId).toBe('')
    expect(saved.position).toBe('')
    expect(saved.host).toBe('E. coli C600')
    expect(saved.metadata.hostStrain).toBe('E. coli C600')
    expect(saved.metadata.titerUnit).toBe('PFU/mL')
    expect(saved.codeSource).toBe('LB')
    expect(saved.codeCategory).toBe('3')
    expect(saved.codeGenus).toBe('ESC')
    expect(saved.codeSpecies).toBe('COL')
    expect(saved.codePassage).toBe(2)
    expect(saved.codeSerial).toBe(1)
  })

  it('useBatchImport 类型嗅探优先识别 Phage 且补全列映射，ImportTemplateManager 消除 Phage 重复宿主列', async () => {
    // 嗅探优先级：同时有 titer 和 hoststrain/lifestyle/burstsize/latentperiod 时优先识别为 Phage
    expect(detectSampleTypeFromHeaders(['name', 'titer', 'hostStrain', 'lifestyle'])).toBe('Phage')
    expect(detectSampleTypeFromHeaders(['name', 'titer', 'burstSize', 'latentPeriod'])).toBe('Phage')
    expect(detectSampleTypeFromHeaders(['name', 'titer', 'serotype'])).toBe('Virus')

    const csvRes = parseCSVContent(
      'name,species,titer,hostStrain,lifestyle,morphology,latentPeriod,burstSize,hostRange,containerType,codePassage,sequenceType\n' +
        'T7-Like,Escherichia phage T7,1e9,E. coli BL21,Virulent,Podoviridae,15,200,E. coli,2mL tube,3,DNA'
    )
    expect(csvRes.detectedType).toBe('Phage')
    expect(csvRes.records).toHaveLength(1)

    const draft = normalizeImportRowToDraftFields(csvRes.records[0]!)
    expect(draft.sampleType).toBe('Phage')
    expect(draft.sequenceType).toBe('DNA')
    expect(draft.codePassage).toBe(3)
    expect(draft.host).toBe('E. coli BL21')
    expect(draft.metadata.hostStrain).toBe('E. coli BL21')
    expect(draft.metadata.lifestyle).toBe('Lytic')
    expect(draft.metadata.morphology).toBe('Podovirus')
    expect(draft.metadata.latentPeriod).toBe('15')
    expect(draft.metadata.burstSize).toBe('200')
    expect(draft.metadata.hostRange).toBe('E. coli')
    expect(draft.metadata.containerType).toBe('2mL tube')

    // 验证导出的 Phage Excel 模板不包含重复 host 列，且与导入列对齐
    const { blob } = await ImportTemplateManager.generateXLSX('Phage', ['LabSource'])
    const workbook = new ExcelJS.Workbook()
    await workbook.xlsx.load(await blob.arrayBuffer())
    const sheet = workbook.getWorksheet(1)!
    const headers: string[] = []
    sheet.getRow(1).eachCell((cell) => {
      headers.push(cell.text.trim())
    })
    expect(headers).toContain('hostStrain')
    expect(headers).not.toContain('host')
    expect(headers).toContain('lifestyle')
    expect(headers).toContain('morphology')
    expect(headers).toContain('latentPeriod')
    expect(headers).toContain('burstSize')
    expect(headers).toContain('hostRange')
    expect(headers).toContain('containerType')
  })

  it('StrainImportPanel 应完成文本序列导入与 NCBI 下载导入并刷新列表', async () => {
    mockBridge.importStrainText.mockResolvedValue({
      success: true,
      count: 1,
      records: [{ id: 'smp-text-1', name: 'TextPhage' }],
    })
    mockBridge.importStrainNcbi.mockResolvedValue({
      success: true,
      count: 1,
      accession: 'NC_000866.4',
      records: [{ id: 'smp-ncbi-1', name: 'NC_000866.4' }],
    })

    const strain = useStrainStore()
    const appStore = useAppStore()
    const notifySpy = vi.spyOn(appStore, 'showNotification')

    const wrapper = mount(StrainImportPanel)

    strain.switchInputMode('text')
    await flushPromises()
    await wrapper.find('[data-testid="import-text-area"]').setValue('>PhageA\nATGGCTAGC')
    await wrapper.find('[data-testid="import-text-submit"]').trigger('click')
    await flushPromises()

    expect(mockBridge.importStrainText).toHaveBeenCalledTimes(1)
    expect(mockBridge.importStrainText.mock.calls[0]?.[0]?.text).toBe('>PhageA\nATGGCTAGC')
    expect(mockBridge.db_load_all).toHaveBeenCalled()
    expect(notifySpy).toHaveBeenCalledWith(expect.stringContaining('成功导入 1 条样本序列'), 'success')

    strain.switchInputMode('ncbi')
    await flushPromises()
    await wrapper.find('[data-testid="ncbi-accession-input"]').setValue('NC_000866.4')
    await wrapper.find('[data-testid="ncbi-download-submit"]').trigger('click')
    await flushPromises()

    expect(mockBridge.importStrainNcbi).toHaveBeenCalledTimes(1)
    expect(mockBridge.importStrainNcbi.mock.calls[0]?.[0]?.accession).toBe('NC_000866.4')
    expect(notifySpy).toHaveBeenCalledWith(expect.stringContaining('共导入 1 条样本'), 'success')
  })

  it('SampleDetailDialog 应支持三大子资产 Tab 及经 workflowBus 反向发起分析', async () => {
    const bus = useWorkflowBusStore()
    const routerPush = vi.fn()
    bus.registerRouter({ push: routerPush })

    const wrapper = mount(SampleDetailDialog, {
      props: {
        record: {
          id: 'phage-1',
          name: 'Phage_T4',
          accession: 'NC_000866',
          species: 'Escherichia phage T4',
          strain: 'T4',
          sampleType: 'Phage',
          sequenceType: 'DNA',
          source: 'Lab',
          host: 'E. coli B',
          country: 'China',
          collectionDate: '2026-01-01',
          metadata: { lifestyle: 'Virulent', morphology: 'Myoviridae', titer: '1e10' },
          sequence: '',
          addedAt: '2026-01-01T00:00:00Z',
        },
      },
    })
    await flushPromises()

    // 1. 宿主裂解谱 Tab：录入与删除
    await wrapper.find('[data-testid="tab-assays"]').trigger('click')
    await wrapper.find('[data-testid="assay-host-input"]').setValue('E. coli K12')
    await wrapper.find('[data-testid="assay-eop-input"]').setValue('0.92')
    await wrapper.find('[data-testid="assay-submit-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.saveHostAssay).toHaveBeenCalledWith(
      expect.objectContaining({
        phage_sample_id: 'phage-1',
        host_name: 'E. coli K12',
        eop: 0.92,
      })
    )

    // 2. 传代批次 Tab：录入
    await wrapper.find('[data-testid="tab-batches"]').trigger('click')
    await wrapper.find('[data-testid="batch-code-input"]').setValue('B2026-P1')
    await wrapper.find('[data-testid="batch-passage-input"]').setValue('1')
    await wrapper.find('[data-testid="batch-initial-titer-input"]').setValue('1e10')
    await wrapper.find('[data-testid="batch-submit-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.saveSampleBatch).toHaveBeenCalledWith(
      expect.objectContaining({
        sample_id: 'phage-1',
        batch_code: 'B2026-P1',
        passage_number: 1,
      })
    )

    // 3. 关联生信分析 Tab：展示并跳转
    await wrapper.find('[data-testid="tab-links"]').trigger('click')
    expect(wrapper.findAll('[data-testid="link-row"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('T4 Functional Annotation')

    // 4. 顶部发起分析（即使初始 record.sequence 为空，也通过 getStrainRecord 拉取完整序列后 dispatchTo）
    await wrapper.find('[data-testid="dispatch-phage-structure"]').trigger('click')
    await flushPromises()
    expect(mockBridge.getStrainRecord).toHaveBeenCalledWith('phage-1')
    const dispatched = bus.consume('phage_structure')
    expect(dispatched).not.toBeNull()
    expect(dispatched?.sampleId).toBe('phage-1')
    expect(dispatched?.sequenceText).toContain('ATGGCTAGCGTAGCTAGCTAG')
    expect(routerPush).toHaveBeenCalledWith('/genome/phage-structure')
  })

  it('HostMatrixTool 应保持初始空态且非 .btn-link 按钮可从样本库导入实测宿主谱', async () => {
    mockBridge.getHostAssayMatrix.mockResolvedValue({
      row_labels: ['Phage_T4'],
      col_labels: ['E. coli B', 'E. coli K12'],
      values: [[3, 2]],
      col_groups: ['Escherichia coli', 'Escherichia coli'],
      matrix_csv: 'Phage,E. coli B,E. coli K12\nPhage_T4,3,2',
      assay_count: 2,
    })

    const wrapper = mount(HostMatrixTool)
    await flushPromises()

    const textarea = wrapper.find('textarea.neo-textarea')
    expect((textarea.element as HTMLTextAreaElement).value).toBe('')
    expect((wrapper.find('button.btn-primary').element as HTMLButtonElement).disabled).toBe(true)

    const importBtn = wrapper.find('[data-testid="import-strain-matrix-btn"]')
    expect(importBtn.exists()).toBe(true)
    expect(importBtn.classes()).not.toContain('btn-link')

    await importBtn.trigger('click')
    await flushPromises()

    expect(mockBridge.getHostAssayMatrix).toHaveBeenCalledWith({ metric: 'lysis_score' })
    expect((textarea.element as HTMLTextAreaElement).value).toBe('Phage,E. coli B,E. coli K12\nPhage_T4,3,2')
    expect((wrapper.find('button.btn-primary').element as HTMLButtonElement).disabled).toBe(false)
    expect(wrapper.find('[data-testid="strain-import-summary"]').text()).toContain('2 条实测')
  })

  it('StrainView 应懒挂载无物理库位快速入库弹窗且默认不渲染', async () => {
    const wrapper = mount(StrainView, {
      global: {
        stubs: {
          StrainSidebar: true,
          FreezerDetailPanel: true,
          StatisticsPanel: true,
          StrainListContainer: true,
          AddFreezerDialog: true,
          BatchImportDialog: true,
          SampleDetailDialog: true,
          SampleEntryDialog: { template: '<div data-testid="stub-quick-entry-dialog" />' },
          KeyboardShortcutsHelp: true,
          CodeLookupManager: true,
        },
      },
    })

    expect(wrapper.find('[data-testid="stub-quick-entry-dialog"]').exists()).toBe(false)
    const quickBtn = wrapper.find('[data-testid="quick-entry-btn"]')
    expect(quickBtn.exists()).toBe(true)
    expect(quickBtn.attributes('type')).toBe('button')

    await quickBtn.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="stub-quick-entry-dialog"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('菌毒种台账列表、CSV 导出、统计与侧边栏应按 sampleCode 与 sampleType 对齐展示', async () => {
    const strain = useStrainStore()
    strain.records = [
      {
        id: 'rec-b1',
        name: 'Vibrio parahaemolyticus',
        accession: '',
        sampleCode: 'HJBV0016',
        species: '副溶血弧菌',
        strain: 'VP-2026-01',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '对虾肝胰腺',
        host: '凡纳滨对虾',
        country: '山东青岛',
        collectionDate: '2026-12-01',
        metadata: {},
        position: 'HJBV-AA-46~48',
        addedAt: '2026-12-01T00:00:00Z',
      },
      {
        id: 'rec-b1-dup',
        name: 'Vibrio parahaemolyticus',
        accession: '',
        sampleCode: 'HJBV0016',
        species: '副溶血弧菌',
        strain: 'VP-2026-01',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '对虾肝胰腺',
        host: '凡纳滨对虾',
        country: '山东青岛',
        collectionDate: '2026-12-01',
        metadata: {},
        position: 'HJBV-AA-46~48',
        addedAt: '2026-12-01T00:00:00Z',
      },
    ]
    strain.applyFilters()

    const listWrapper = mount(StrainListContainer)
    await flushPromises()

    const headerTexts = listWrapper.findAll('thead th').map((th) => th.text().trim())
    expect(headerTexts).toContain('菌株编号')
    expect(headerTexts).toContain('菌株(原编号)')
    expect(headerTexts).toContain('入库时间')
    expect(headerTexts).not.toContain('NCBI 登录号')
    expect(headerTexts).not.toContain('名称')

    const bodyText = listWrapper.find('tbody').text()
    expect(bodyText).toContain('HJBV0016')
    expect(bodyText).toContain('VP-2026-01')
    expect(bodyText).toContain('细菌')
    expect(bodyText).not.toContain('DNA')

    strain.toggleSelect('rec-b1')
    const csv = strain.exportSelected('csv')
    expect(csv.split('\n')[0]).toBe(
      'Sample Code,NCBI Accession,Species,Original Strain,Sample Type,Country,Source,Host,Storage Date,Location'
    )
    expect(csv).toContain('HJBV0016')
    expect(csv).toContain('VP-2026-01')

    const statsWrapper = mount(StatisticsPanel)
    await flushPromises()
    expect(statsWrapper.text()).toContain('采集地区分布')
    expect(statsWrapper.text()).toContain('细菌')
    expect(statsWrapper.text()).not.toContain('DNA')

    const sidebarWrapper = mount(StrainSidebar)
    await flushPromises()
    expect(sidebarWrapper.text()).toContain('细菌')
  })

  it('SampleDetailDialog 与 SampleEntryDialog 应补齐原编号/采集地区/来源且严格隔离 sampleCode 与 accession', async () => {
    const strain = useStrainStore()
    const detailRecord = {
      id: 'bac-1',
      name: 'Vibrio sp.',
      accession: '',
      sampleCode: 'HJBV0016',
      species: '副溶血弧菌',
      strain: 'ORIG-99',
      sampleType: 'Bacteria' as const,
      sequenceType: 'DNA' as const,
      source: '养殖水',
      host: '对虾',
      country: '浙江舟山',
      collectionDate: '2026-12-01',
      metadata: { storageDate: '2026-12-01', growthTemp: '37℃' },
      addedAt: '2026-12-01T00:00:00Z',
    }
    strain.records = [detailRecord]

    const detailWrapper = mount(SampleDetailDialog, {
      props: {
        record: detailRecord,
      },
    })
    await flushPromises()

    expect(detailWrapper.find('[data-testid="detail-sample-code"]').text()).toBe('HJBV0016')
    expect(detailWrapper.find('[data-testid="detail-original-strain"]').text()).toBe('ORIG-99')
    expect(detailWrapper.text()).toContain('采集地区')
    expect(detailWrapper.text()).toContain('浙江舟山')
    expect(detailWrapper.text()).toContain('37℃')
    expect(detailWrapper.text()).not.toContain('37℃ °C')

    await detailWrapper.find('button.wb-btn-outline').trigger('click')
    await flushPromises()
    await detailWrapper.find('[data-testid="detail-edit-strain-input"]').setValue('ORIG-100')
    await detailWrapper.find('button.btn-save').trigger('click')
    await flushPromises()

    expect(mockBridge.db_save_records_batch).toHaveBeenCalledWith(
      expect.arrayContaining([
        expect.objectContaining({
          strain: 'ORIG-100',
          metadata: expect.objectContaining({ originalCode: 'ORIG-100', storageDate: '2026-12-01' }),
        }),
      ])
    )

    const SampleCodeInputStub = defineComponent({
      name: 'SampleCodeInput',
      emits: ['update'],
      setup(_props, { emit }) {
        return () =>
          h(
            'button',
            {
              type: 'button',
              'data-testid': 'stub-emit-code-isolated',
              onClick: () =>
                emit('update', {
                  sampleCode: 'LB1ESCCOL00001',
                  codeSource: 'LB',
                  codeCategory: '1',
                  codeGenus: 'ESC',
                  codeSpecies: 'COL',
                  codePassage: 0,
                  codeSerial: 1,
                  generationRequest: null,
                }),
            },
            'Emit'
          )
      },
    })

    strain.records = []
    const entryWrapper = mount(SampleEntryDialog, {
      props: { logicalMode: true },
      global: { stubs: { SampleCodeInput: SampleCodeInputStub } },
    })
    await entryWrapper.find('[data-testid="stub-emit-code-isolated"]').trigger('click')
    await flushPromises()
    await entryWrapper.find('input.text-input').setValue('E. coli isolate')
    await entryWrapper.find('[data-testid="entry-original-code-input"]').setValue('LAB-RAW-01')
    await entryWrapper.find('[data-testid="entry-country-input"]').setValue('广东湛江')
    await entryWrapper.find('[data-testid="entry-source-input"]').setValue('海泥')
    await entryWrapper.find('button.btn-confirm').trigger('click')
    await flushPromises()

    const saved = strain.records[0]!
    expect(saved.sampleCode).toBe('LB1ESCCOL00001')
    expect(saved.accession).toBe('')
    expect(saved.strain).toBe('LAB-RAW-01')
    expect(saved.country).toBe('广东湛江')
    expect(saved.source).toBe('海泥')
  })

  it('TopologyScanner.getGenus 与 resolveStandardSourceMapping 应避免粗糙字符串切分', () => {
    expect(TopologyScanner.getGenus('Candidatus Liberibacter asiaticus')).toBe('Liberibacter')
    expect(TopologyScanner.getGenus('[Clostridium] difficile')).toBe('Clostridium')
    expect(TopologyScanner.getGenus('[Genus] sp. strain 1')).toBe('Unknown')
    expect(TopologyScanner.getGenus('副溶血弧菌')).toBe('Unknown')
    expect(TopologyScanner.getGenus('副溶血弧菌 (Vibrio parahaemolyticus)')).toBe('Vibrio')

    expect(resolveStandardSourceMapping('原始菌株').sourceFlag).toBe('T')
    expect(resolveStandardSourceMapping('标准菌株').sourceFlag).toBe('B')
    expect(resolveStandardSourceMapping('疾控外部分离').sourceFlag).toBe('G')
    expect(resolveStandardSourceMapping('购买').sourceFlag).toBe('P')
    expect(resolveStandardSourceMapping('养殖水自采').sourceFlag).toBe('-')
  })
})
