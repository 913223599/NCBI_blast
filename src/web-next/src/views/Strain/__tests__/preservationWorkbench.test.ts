import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, KeepAlive, nextTick, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { biobankPreservationDomain } from '../../../bridge/domains/biobankPreservation'

const mockShowNotification = vi.fn()
const mockInitFromDatabase = vi.fn().mockResolvedValue(undefined)
const mockRouterPush = vi.fn()

const mockBridge = {
  listBiobankConnectors: vi.fn(),
  listGenusRules: vi.fn(),
  upsertGenusRule: vi.fn(),
  suggestGenusCode: vi.fn(),
  syncGenusRulesFromRemote: vi.fn(),
  planBiobankPreservation: vi.fn(),
  commitBiobankPreservation: vi.fn(),
  listPreservationBatches: vi.fn(),
  retryPreservationRemoteSync: vi.fn(),
  getPreservationPrintPayload: vi.fn(),
  extractSangonSequences: vi.fn(),
  db_load_all: vi.fn((cb: (res: unknown) => void) => cb(null)),
  sync_event: { connect: vi.fn() },
}

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
  getClientId: () => 'test-client-pres',
}))

vi.mock('../../../stores/app', () => ({
  useAppStore: () => ({
    locale: 'zh_CN',
    translations: {},
    translationsLocale: null,
    showNotification: mockShowNotification,
  }),
}))

import BlastResultsTable from '../../../components/blast/BlastResultsTable.vue'
import { useBlastStore } from '../../../stores/blast'
import { useStrainStore } from '../../../stores/strain'
import { useSangonPipeline } from '../../OtherTools/modules/sangon_16s/useSangonPipeline'
import PreservationWorkbenchModal from '../modules/catalog/components/PreservationWorkbenchModal.vue'
import TaxonomyModule from '../modules/taxonomy/TaxonomyModule.vue'

describe('新规则菌株批量保藏工作台、BLAST多选送保藏与属码规则页', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()

    mockBridge.listBiobankConnectors.mockResolvedValue({
      connectors: [
        {
          id: 'conn_online_1',
          plugin_id: 'tencent_docs_browser',
          name: '在线菌株入库表',
          enabled: true,
          target_type: 'strain_records',
          config: {},
          masked_secrets: {},
          mapping_profile: {},
          last_sync_status: 'completed',
          last_sync_at: null,
          last_error: null,
          created_at: null,
          updated_at: null,
        },
      ],
    })
    mockBridge.listGenusRules.mockResolvedValue({
      rules: [
        {
          genus_code: 'SMBS',
          genus_cn: '沙门氏菌',
          genus_latin: 'Salmonella',
          sheet_name: 'SMBS',
          is_builtin: true,
          notes: '',
          in_stock_count: 19,
          box_count: 1,
          max_serial: 20,
          gap_serials: [17],
          gap_count: 1,
          next_serial: 17,
          next_sample_code: 'SMBS0017',
          next_position: 'SMBS-AA-49~51',
        },
        {
          genus_code: 'ZJ',
          genus_cn: '杂菌',
          genus_latin: '',
          sheet_name: '杂菌',
          is_builtin: true,
          notes: '',
          in_stock_count: 3,
          box_count: 1,
          max_serial: 3,
          gap_serials: [],
          gap_count: 0,
          next_serial: 4,
          next_sample_code: 'ZJ0004',
          next_position: 'ZJ-AA-10~12',
        },
      ],
    })
    mockBridge.listPreservationBatches.mockResolvedValue({ batches: [] })
  })

  it('1. BlastResultsTable 支持勾选多株送去保藏工作台', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/strain/catalog', component: { template: '<div />' } },
      ],
    })
    const pushSpy = vi.spyOn(router, 'push')

    const blast = useBlastStore()
    const strain = useStrainStore()
    blast.results = [
      {
        queryTitle: 'S-1',
        speciesName: 'Salmonella enterica',
        translatedName: '肠道沙门氏菌',
        genusStrain: 'ATCC 14028',
        geneSource: '16S',
        identity: 99.8,
        evalue: '0.0',
        accession: 'NR_074910',
        hitTitle: 'Salmonella enterica 16S',
        rawSequence: 'ACTG',
      },
      {
        queryTitle: 'S-2',
        speciesName: 'Pseudoalteromonas sp.',
        translatedName: '假交替单胞菌',
        genusStrain: '',
        geneSource: '16S',
        identity: 98.5,
        evalue: '1e-120',
        accession: 'NR_111111',
        hitTitle: 'Pseudoalteromonas 16S',
        rawSequence: 'TGCA',
      },
    ]

    const wrapper = mount(BlastResultsTable, {
      props: { isTranslating: false },
      global: { plugins: [router] },
    })

    await wrapper.find('[data-testid="blast-row-check-0"]').setValue(true)
    await wrapper.find('[data-testid="blast-row-check-1"]').setValue(true)
    await wrapper.find('[data-testid="blast-batch-preserve-btn"]').trigger('click')
    await flushPromises()

    expect(strain.preservationQueue).toHaveLength(2)
    expect(strain.preservationQueue[0]?.species_cn).toBe('肠道沙门氏菌')
    expect(strain.preservationWorkbenchOpen).toBe(true)
    expect(pushSpy).toHaveBeenCalledWith('/strain/catalog')
    mockRouterPush.mockClear()
  })

  it('2. PreservationWorkbenchModal 空缺算号展示、新属登记、远端失败TSV兜底与重试', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.enqueuePreservationDrafts([
      {
        source_module: 'blast',
        original_code: 'S-1',
        species_cn: '肠道沙门氏菌',
        species_latin: 'Salmonella enterica',
        sequence: 'ACTG',
      },
      {
        source_module: 'sangon_16s',
        original_code: 'M-1',
        species_cn: '摩根菌属',
        species_latin: 'Morganella morganii',
      },
    ])

    mockBridge.planBiobankPreservation
      .mockResolvedValueOnce({
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: false,
        rules: [],
        items: [
          {
            index: 0,
            source_module: 'blast',
            original_code: 'S-1',
            species_cn: '肠道沙门氏菌',
            species_latin: 'Salmonella enterica',
            matched: true,
            match_basis: 'latin',
            genus_code: 'SMBS',
            sheet_name: 'SMBS',
            serial_number: 17,
            sample_code: 'SMBS0017',
            source_flag: '-',
            box_code: 'AA',
            box_id: 'SMBS-AA',
            slot_range: '49~51',
            tube_slots: ['49', '50', '51'],
            position: 'SMBS-AA-49~51',
            is_gap_fill: true,
            target_excel_row: 19,
            storage_date: '2026-12-01',
            is_verified: '是',
            is_sequenced: '是',
            sequence: 'ACTG',
          },
          {
            index: 1,
            source_module: 'sangon_16s',
            original_code: 'M-1',
            species_cn: '摩根菌属',
            species_latin: 'Morganella morganii',
            matched: false,
            match_basis: 'fallback_zj',
            suggested_rule: {
              suggested_code: 'MGBM',
              genus_cn: '摩根菌属',
              genus_latin: 'Morganella',
              conflict: false,
              formula_note: 'MG + B + M',
            },
            genus_code: 'ZJ',
            sheet_name: '杂菌',
            serial_number: 4,
            sample_code: 'ZJ0004',
            source_flag: '-',
            box_code: 'AA',
            box_id: 'ZJ-AA',
            slot_range: '10~12',
            tube_slots: ['10', '11', '12'],
            position: 'ZJ-AA-10~12',
            is_gap_fill: false,
            target_excel_row: 6,
            storage_date: '2026-12-01',
            is_verified: '是',
            is_sequenced: '否',
          },
        ],
      })
      .mockResolvedValueOnce({
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: false,
        rules: [],
        items: [
          {
            index: 0,
            source_module: 'blast',
            original_code: 'S-1',
            species_cn: '肠道沙门氏菌',
            species_latin: 'Salmonella enterica',
            matched: true,
            match_basis: 'latin',
            genus_code: 'SMBS',
            sheet_name: 'SMBS',
            serial_number: 17,
            sample_code: 'SMBS0017',
            source_flag: '-',
            box_code: 'AA',
            box_id: 'SMBS-AA',
            slot_range: '49~51',
            tube_slots: ['49', '50', '51'],
            position: 'SMBS-AA-49~51',
            is_gap_fill: true,
            target_excel_row: 19,
            storage_date: '2026-12-01',
            is_verified: '是',
            is_sequenced: '是',
          },
          {
            index: 1,
            source_module: 'sangon_16s',
            original_code: 'M-1',
            species_cn: '摩根菌属',
            species_latin: 'Morganella morganii',
            matched: true,
            match_basis: 'manual',
            genus_code: 'MGBM',
            sheet_name: 'MGBM',
            serial_number: 1,
            sample_code: 'MGBM0001',
            source_flag: '-',
            box_code: 'AA',
            box_id: 'MGBM-AA',
            slot_range: '01~03',
            tube_slots: ['01', '02', '03'],
            position: 'MGBM-AA-01~03',
            is_gap_fill: false,
            target_excel_row: 3,
            storage_date: '2026-12-01',
            is_verified: '是',
            is_sequenced: '否',
          },
        ],
      })

    mockBridge.upsertGenusRule.mockResolvedValue({
      rule: {
        genus_code: 'MGBM',
        genus_cn: '摩根菌属',
        genus_latin: 'Morganella',
        sheet_name: 'MGBM',
        is_builtin: false,
        notes: '',
        in_stock_count: 0,
        box_count: 0,
        max_serial: 0,
        gap_serials: [],
        gap_count: 0,
        next_serial: 1,
        next_sample_code: 'MGBM0001',
        next_position: 'MGBM-AA-01~03',
      },
    })

    mockBridge.commitBiobankPreservation.mockResolvedValue({
      batch: {
        id: 'pres_001',
        connector_id: 'conn_online_1',
        source_module: 'blast',
        status: 'remote_failed',
        total_items: 2,
        synced_items: 0,
        failed_items: 2,
        print_status: 'pending',
        remote_error: '目标文档需要重新扫码',
        tsv_by_sheet: { SMBS: 'SMBS0017\t-\t肠道沙门氏菌\tSMBS-AA-49~51' },
        created_at: '2026-12-01T12:00:00Z',
        updated_at: '2026-12-01T12:00:00Z',
      },
      tsv_by_sheet: { SMBS: 'SMBS0017\t-\t肠道沙门氏菌\tSMBS-AA-49~51' },
      label_print_payload: {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_001',
        source_module: 'blast',
        created_at: '2026-12-01T12:00:00Z',
        print_status: 'pending',
        jobs: [
          {
            sample_code: 'SMBS0017',
            source_flag: '-',
            species_cn: '肠道沙门氏菌',
            species_latin: 'Salmonella enterica',
            box_id: 'SMBS-AA',
            position: 'SMBS-AA-49~51',
            tube_slots: ['49', '50', '51'],
            tube_count: 3,
            storage_date: '2026-12-01',
            original_code: 'S-1',
          },
        ],
      },
      remote_result: {
        ok: false,
        verified: false,
        synced_codes: [],
        failed_codes: ['SMBS0017', 'MGBM0001'],
        message: '目标文档需要重新扫码',
      },
    })
    mockBridge.retryPreservationRemoteSync.mockResolvedValue({
      batch: {
        id: 'pres_001',
        connector_id: 'conn_online_1',
        source_module: 'blast',
        status: 'remote_synced',
        total_items: 2,
        synced_items: 2,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: { SMBS: 'SMBS0017\t-\t肠道沙门氏菌\tSMBS-AA-49~51' },
        created_at: '2026-12-01T12:00:00Z',
        updated_at: '2026-12-01T12:00:02Z',
      },
      remote_result: {
        ok: true,
        verified: true,
        synced_codes: ['SMBS0017', 'MGBM0001'],
        failed_codes: [],
        message: '已写入并完成二次核验',
      },
    })

    const wrapper = mount(PreservationWorkbenchModal, {
      props: { open: true },
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="gap-fill-badge"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('SMBS0017')
    expect(wrapper.find('[data-testid="open-new-genus-btn-1"]').exists()).toBe(true)

    await wrapper.find('[data-testid="open-new-genus-btn-1"]').trigger('click')
    await flushPromises()
    expect((wrapper.find('[data-testid="new-genus-code-input"]').element as HTMLInputElement).value).toBe('MGBM')
    await wrapper.find('[data-testid="new-genus-save-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.upsertGenusRule).toHaveBeenCalledWith(
      expect.objectContaining({ genus_code: 'MGBM' })
    )
    expect(wrapper.text()).toContain('MGBM0001')

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    expect(mockInitFromDatabase).toHaveBeenCalledWith(true)
    expect(wrapper.find('[data-testid="preservation-commit-result"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="copy-tsv-SMBS"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="export-print-payload-btn"]').exists()).toBe(true)

    await wrapper.find('[data-testid="retry-remote-sync-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.retryPreservationRemoteSync).toHaveBeenCalledWith('pres_001')
    expect(wrapper.text()).toContain('远端已校验同步')
  })

  it('3. TaxonomyModule 直接展示属码规则看板且不含旧词典页签', async () => {
    const wrapper = mount(TaxonomyModule)
    await flushPromises()

    expect(wrapper.find('[data-testid="genus-rules-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="taxonomy-tab-legacy-dict"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('SMBS0017')
  })

  it('4. PreservationWorkbenchModal 支持采集地区/来源/宿主拆列、原编号行内编辑及智能属码推导提示', async () => {
    const strain = useStrainStore()
    strain.enqueuePreservationDrafts([
      {
        source_module: 'sangon_16s',
        original_code: 'T-01',
        species_cn: '弗氏柠檬酸杆菌',
        species_latin: 'Citrobacter freundii',
      },
    ])

    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: 'conn_online_1',
      connector_name: '在线菌株入库表',
      remote_refreshed: false,
      rules: [],
      items: [
        {
          index: 0,
          source_module: 'sangon_16s',
          original_code: 'T-01',
          species_cn: '弗氏柠檬酸杆菌',
          species_latin: 'Citrobacter freundii',
          matched: false,
          match_basis: 'fallback_zj',
          suggested_rule: {
            suggested_code: 'XXBC',
            genus_cn: '',
            genus_latin: 'Citrobacter',
            conflict: false,
            formula_note: 'XX(中文首字母) + B + C(拉丁首字母)',
            needs_manual_genus: true,
          },
          genus_code: 'ZJ',
          sheet_name: '杂菌',
          serial_number: 5,
          sample_code: 'ZJ0005',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'ZJ-AA',
          slot_range: '13~15',
          tube_slots: ['13', '14', '15'],
          position: 'ZJ-AA-13~15',
          is_gap_fill: false,
          target_excel_row: 7,
          storage_date: '2026-12-01',
          country: '',
          source: '',
          host: '',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })
    mockBridge.suggestGenusCode.mockResolvedValue({
      suggested_code: 'NMBC',
      genus_cn: '柠檬酸杆菌属',
      genus_latin: 'Citrobacter',
      conflict: false,
      formula_note: 'NM(中文首字母) + B + C(拉丁首字母)',
      needs_manual_genus: false,
      dict_matched: true,
    })

    const wrapper = mount(PreservationWorkbenchModal, {
      props: { open: true },
    })
    await flushPromises()

    await wrapper.find('[data-testid="batch-default-country"]').setValue('山东青岛')
    await wrapper.find('[data-testid="batch-default-source"]').setValue('对虾肝胰腺')
    await wrapper.find('[data-testid="batch-default-host"]').setValue('凡纳滨对虾')
    await wrapper.find('[data-testid="apply-batch-defaults-btn"]').trigger('click')
    await flushPromises()

    expect((wrapper.find('[data-testid="plan-country-0"]').element as HTMLInputElement).value).toBe('山东青岛')
    expect((wrapper.find('[data-testid="plan-source-0"]').element as HTMLInputElement).value).toBe('对虾肝胰腺')
    expect((wrapper.find('[data-testid="plan-host-0"]').element as HTMLInputElement).value).toBe('凡纳滨对虾')

    await wrapper.find('[data-testid="plan-original-code-0"]').setValue('T-01-REV')
    expect((wrapper.find('[data-testid="plan-original-code-0"]').element as HTMLInputElement).value).toBe('T-01-REV')

    await wrapper.find('[data-testid="open-new-genus-btn-0"]').trigger('click')
    await flushPromises()

    // 不应把整段中文种名硬塞进新属输入框
    expect((wrapper.find('[data-testid="new-genus-cn-input"]').element as HTMLInputElement).value).toBe('')
    expect(wrapper.find('[data-testid="needs-manual-genus-hint"]').exists()).toBe(true)

    await wrapper.find('[data-testid="new-genus-cn-input"]').setValue('柠檬酸杆菌属')
    await wrapper.find('[data-testid="new-genus-suggest-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.suggestGenusCode).toHaveBeenCalledWith({
      genus_cn: '柠檬酸杆菌属',
      genus_latin: 'Citrobacter',
      species_cn: '弗氏柠檬酸杆菌',
      species_latin: 'Citrobacter freundii',
    })
    expect((wrapper.find('[data-testid="new-genus-code-input"]').element as HTMLInputElement).value).toBe('NMBC')
    expect(wrapper.find('[data-testid="needs-manual-genus-hint"]').exists()).toBe(false)
  })

  it('5. 生工 16S 送保藏正确读取「访问号」、保留纯样品管号且不向 source 写入订单占位文本', async () => {
    const strain = useStrainStore()
    mockBridge.extractSangonSequences.mockResolvedValue({
      sequences: { 'Q-01': 'ATGCATGC' },
    })

    const pipeline = useSangonPipeline()
    pipeline.selectedOrder.value = {
      order_no: 'SG20261201',
      dir_name: 'order_dir_1',
    } as never
    pipeline.resultRows.value = [
      {
        查询序列: 'Q-01',
        '鉴定物种(中文翻译)': '副溶血弧菌',
        '原始鉴定物种(拉丁文)': 'Vibrio parahaemolyticus',
        访问号: 'NR_041838.1',
      },
    ]
    pipeline.checkedResultQueries.value = ['Q-01']

    await pipeline.sendCheckedResultsToPreservation()

    expect(strain.preservationQueue).toHaveLength(1)
    const draft = strain.preservationQueue[0] as unknown as Record<string, unknown>
    expect(draft.original_code).toBe('Q-01')
    expect(draft.accession).toBe('NR_041838.1')
    expect(draft.source).toBe('')
    expect(String(draft.notes || '')).toContain('SG20261201')
    expect(strain.preservationWorkbenchOpen).toBe(true)
  })

  it('6. PreservationWorkbenchModal 在 KeepAlive 离屏态不调用 showModal，重新激活连接后正常弹窗', async () => {
    const DummyView = defineComponent({ template: '<div data-testid="dummy-view" />' })
    const showModal = ref(false)
    const keepAliveActive = ref(true)

    const Host = defineComponent({
      components: { PreservationWorkbenchModal, DummyView, KeepAlive },
      setup() {
        return { showModal, keepAliveActive }
      },
      template: `
        <KeepAlive>
          <PreservationWorkbenchModal v-if="keepAliveActive" :open="showModal" @close="showModal = false" />
          <DummyView v-else />
        </KeepAlive>
      `,
    })

    const wrapper = mount(Host)
    await flushPromises()

    const dialog = wrapper.find('dialog').element as HTMLDialogElement
    let connected = false
    Object.defineProperty(dialog, 'isConnected', {
      configurable: true,
      get: () => connected,
    })
    const showModalSpy = vi.fn(() => {
      if (!connected) {
        throw new DOMException(
          'Failed to execute showModal on HTMLDialogElement: The element is not in a Document.',
          'InvalidStateError'
        )
      }
      dialog.setAttribute('open', '')
    })
    dialog.showModal = showModalSpy

    // 初始离屏态将 open 设为 true，应防护不调用 showModal 且不抛 InvalidStateError
    showModal.value = true
    await nextTick()
    await flushPromises()
    expect(showModalSpy).not.toHaveBeenCalled()

    // KeepAlive 切走再切回，且 isConnected 变为 true 后，重新激活应触发 showModal
    keepAliveActive.value = false
    await nextTick()
    await flushPromises()

    connected = true
    keepAliveActive.value = true
    await nextTick()
    await flushPromises()

    expect(showModalSpy).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('7. biobankPreservationDomain.extractSangonSequences 应请求 /api/other_tools/sangon_16s/extract-sequences', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ status: 'ok', sequences: { 'Q-01': 'ATGC' } }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    )

    try {
      const res = await biobankPreservationDomain.extractSangonSequences({
        order_dir_name: 'order_dir_1',
        query_titles: ['Q-01'],
      })

      expect(fetchSpy).toHaveBeenCalledTimes(1)
      const [requestUrl] = fetchSpy.mock.calls[0]!
      expect(String(requestUrl)).toContain('/api/other_tools/sangon_16s/extract-sequences')
      expect(String(requestUrl)).not.toContain('/api/other-tools/')
      expect(res.sequences?.['Q-01']).toBe('ATGC')
    } finally {
      fetchSpy.mockRestore()
    }
  })
})
