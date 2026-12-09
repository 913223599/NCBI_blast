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
  openBrowserLogin: vi.fn(),
  listGenusRules: vi.fn(),
  upsertGenusRule: vi.fn(),
  createRemoteGenusSheet: vi.fn(),
  suggestGenusCode: vi.fn(),
  syncGenusRulesFromRemote: vi.fn(),
  planBiobankPreservation: vi.fn(),
  commitBiobankPreservation: vi.fn(),
  listPreservationBatches: vi.fn(),
  getPreservationBatch: vi.fn(),
  retryPreservationRemoteSync: vi.fn(),
  getPreservationPrintPayload: vi.fn(),
  updatePreservationBatchPassage: vi.fn(),
  backfillStrainPassage: vi.fn(),
  updatePreservationBatchLabelInfo: vi.fn(),
  backfillStrainLabelInfo: vi.fn(),
  extractSangonSequences: vi.fn(),
  previewClaimLegacyToFreezer: vi.fn(),
  commitClaimLegacyToFreezer: vi.fn(),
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
import LegacyClaimModal from '../../../components/strain/LegacyClaimModal.vue'
import { useBlastStore } from '../../../stores/blast'
import { useStrainStore } from '../../../stores/strain'
import * as analysisLinkRecorder from '../../../utils/analysisLinkRecorder'
import Sangon16SPipelineModule from '../../OtherTools/modules/Sangon16SPipelineModule.vue'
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
    expect(strain.preservationQueue[0]?.original_code).toBe('')
    expect(strain.preservationQueue[1]?.original_code).toBe('')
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
            country: '山东省青岛市',
            source: '养殖水体',
            host: '凡纳滨对虾',
            passage: 'P1',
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
            country: '福建省漳州市',
            source: '对虾肝胰腺',
            host: '凡纳滨对虾',
            passage: 'P1',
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

  it('5. 生工 16S 送保藏正确读取「访问号」、去除原编号预填且不向 source 写入订单占位文本', async () => {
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
    expect(draft.original_code).toBe('')
    expect(draft.sequence).toBe('ATGCATGC')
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

  it('8. 工作台支持物理冰箱映射改选、冲突禁提交、BLAST分析关联回写与 3D 入库巡览联动', async () => {
    const linkSpy = vi.spyOn(analysisLinkRecorder, 'recordSampleAnalysisLink').mockResolvedValue(true)
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/strain/catalog', component: { template: '<div />' } },
        { path: '/strain/storage', component: { template: '<div />' } },
      ],
    })
    const pushSpy = vi.spyOn(router, 'push')

    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.openPreservationWorkbench()
    strain.enqueuePreservationDrafts([
      {
        source_module: 'blast',
        original_code: 'S-100',
        species_cn: '副溶血弧菌',
        species_latin: 'Vibrio parahaemolyticus',
        sequence: 'ATGCATGC',
      },
    ])

    const planBaseItem = {
      index: 0,
      source_module: 'blast',
      original_code: 'S-100',
      species_cn: '副溶血弧菌',
      species_latin: 'Vibrio parahaemolyticus',
      matched: true,
      match_basis: 'latin',
      genus_code: 'HJBV',
      sheet_name: 'HJBV',
      serial_number: 1,
      sample_code: 'HJBV0001',
      source_flag: '-',
      box_code: 'AA',
      box_id: 'HJBV-AA',
      slot_range: '01~03',
      tube_slots: ['01', '02', '03'],
      position: 'HJBV-AA-01~03',
      is_gap_fill: false,
      target_excel_row: 3,
      storage_date: '2026-12-02',
      country: '山东省青岛市',
      source: '海水养殖',
      host: '凡纳滨对虾',
      passage: 'P1',
      is_verified: '是',
      is_sequenced: '是',
      sequence: 'ATGCATGC',
    }

    mockBridge.planBiobankPreservation
      .mockResolvedValueOnce({
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: false,
        rules: [],
        freezer_options: [
          {
            id: 'f_1',
            name: 'A1超低温冰箱',
            shelves: [
              {
                id: 's_1',
                name: '第1层',
                cabinets: [
                  {
                    id: 'c_1',
                    name: 'HJBV',
                    drawers: [
                      {
                        id: 'd_1',
                        name: '抽屉-01',
                        boxes: [{ id: 'bx_1', name: 'HJBV-AA' }],
                      },
                    ],
                  },
                ],
              },
            ],
          },
        ],
        box_bindings: [
          {
            logical_box_code: 'HJBV-AA',
            genus_code: 'HJBV',
            item_count: 1,
            tube_count: 3,
            match_mode: 'auto_rack',
            freezer_id: 'f_1',
            freezer_name: 'A1超低温冰箱',
            shelf_id: 's_1',
            shelf_name: '第1层',
            cabinet_id: 'c_1',
            cabinet_name: 'HJBV',
            drawer_id: 'd_1',
            drawer_name: '抽屉-01',
            physical_box_id: 'bx_1',
            physical_box_name: 'HJBV-AA',
            target_box_name: 'HJBV-AA',
            will_rename_box: false,
            will_rename_cabinet: false,
            physical_conflict: true,
            conflict_slots: ['01', '02'],
            path_display: 'A1超低温冰箱 / 第1层 / 抽屉-01 / HJBV-AA',
          },
        ],
        items: [planBaseItem],
      })
      .mockResolvedValueOnce({
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: false,
        rules: [],
        freezer_options: [],
        box_bindings: [
          {
            logical_box_code: 'HJBV-AA',
            genus_code: 'HJBV',
            item_count: 1,
            tube_count: 3,
            match_mode: 'logical_only',
            freezer_id: null,
            freezer_name: null,
            shelf_id: null,
            shelf_name: null,
            cabinet_id: null,
            cabinet_name: null,
            drawer_id: null,
            drawer_name: null,
            physical_box_id: null,
            physical_box_name: null,
            target_box_name: 'HJBV-AA',
            will_rename_box: false,
            will_rename_cabinet: false,
            physical_conflict: false,
            conflict_slots: [],
            path_display: '仅逻辑记录（不占用物理位）',
          },
        ],
        items: [planBaseItem],
      })

    mockBridge.commitBiobankPreservation.mockResolvedValue({
      batch: {
        id: 'pres_tour_1',
        connector_id: 'conn_online_1',
        source_module: 'blast',
        status: 'local_only',
        total_items: 1,
        synced_items: 0,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: {},
        created_at: '2026-12-02T10:00:00Z',
        updated_at: '2026-12-02T10:00:00Z',
      },
      items: [
        {
          ...planBaseItem,
          id: 'item_1',
          batch_id: 'pres_tour_1',
          record_id: 'rec_blast_1',
          local_status: 'saved',
          remote_status: 'skipped',
          print_status: 'pending',
        },
      ],
      physical_tour_stops: [
        {
          freezer_id: 'f_1',
          freezer_name: 'A1超低温冰箱',
          shelf_id: 's_1',
          cabinet_id: 'c_1',
          cabinet_name: 'HJBV',
          drawer_id: 'd_1',
          drawer_name: '抽屉-01',
          box_id: 'bx_1',
          box_name: 'HJBV-AA',
          slots: ['01', '02', '03'],
          items: [
            {
              record_id: 'rec_blast_1',
              sample_code: 'HJBV0001',
              species: 'Vibrio parahaemolyticus',
              position: 'HJBV-AA-01~03',
              tube_slots: ['01', '02', '03'],
            },
          ],
        },
      ],
    })

    const wrapper = mount(PreservationWorkbenchModal, {
      props: { open: true },
      global: { plugins: [router] },
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="physical-box-bindings-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="box-binding-conflict-HJBV-AA"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="physical-conflict-footer-warn"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    await wrapper.find('[data-testid="box-binding-mode-HJBV-AA"]').setValue('logical_only')
    await flushPromises()

    expect(mockBridge.planBiobankPreservation).toHaveBeenLastCalledWith(
      expect.objectContaining({
        physical_bindings: { 'HJBV-AA': { mode: 'logical_only' } },
      })
    )
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.commitBiobankPreservation).toHaveBeenCalledWith(
      expect.objectContaining({
        physical_bindings: { 'HJBV-AA': { mode: 'logical_only' } },
      })
    )
    expect(linkSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        sampleId: 'rec_blast_1',
        module: 'blast',
      })
    )

    const tourBtn = wrapper.find('[data-testid="launch-3d-tour-btn"]')
    expect(tourBtn.exists()).toBe(true)
    expect(tourBtn.text()).toContain('在 3D 冰箱中查看入库动画')
    await tourBtn.trigger('click')
    await flushPromises()

    expect(strain.pendingLocateRequest).toEqual({
      mode: 'batch_tour',
      stops: expect.arrayContaining([expect.objectContaining({ box_id: 'bx_1' })]),
      title: '刚入库菌株 3D 巡览',
    })
    expect(strain.preservationWorkbenchOpen).toBe(false)
    expect(pushSpy).toHaveBeenCalledWith('/strain/storage')

    linkSpy.mockRestore()
    wrapper.unmount()
  })

  it('9. 生工 16S 结果列表支持已保藏回标展示、全选防重与一键 3D 定位', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/strain/storage', component: { template: '<div />' } },
      ],
    })
    const pushSpy = vi.spyOn(router, 'push')

    const strain = useStrainStore()
    strain.records = [
      {
        id: 'rec_hjbv_1',
        name: '副溶血弧菌',
        accession: 'NR_041838.1',
        species: 'Vibrio parahaemolyticus',
        strain: 'Q-01',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '海水',
        host: '',
        country: '浙江舟山',
        collectionDate: '2026-12-01',
        metadata: { originalCode: 'Q-01', boxCode: 'HJBV-AA' },
        freezerId: 'f_1',
        shelfId: 's_1',
        cabinetId: 'c_1',
        drawerId: 'd_1',
        boxId: 'bx_1',
        position: 'HJBV-AA-01~03',
        sampleCode: 'HJBV0001',
        addedAt: '2026-12-01T00:00:00Z',
      },
    ]

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url.includes('/order/order_dir_1/results')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              headers: ['查询序列', '鉴定物种(中文翻译)', '原始鉴定物种(拉丁文)'],
              rows: [
                {
                  查询序列: 'Q-01',
                  '鉴定物种(中文翻译)': '副溶血弧菌',
                  '原始鉴定物种(拉丁文)': 'Vibrio parahaemolyticus',
                },
                {
                  查询序列: 'Q-02',
                  '鉴定物种(中文翻译)': '大肠埃希菌',
                  '原始鉴定物种(拉丁文)': 'Escherichia coli',
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
        )
      }
      if (url.includes('/sangon_16s/overview')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sangon_root: 'D:/sangon',
              downloads_dir: 'D:/downloads',
              root_exists: true,
              db_16s_ready: true,
              orders: [
                {
                  dir_name: 'order_dir_1',
                  order_no: 'SG001',
                  status: 'completed',
                  has_result_csv: true,
                  zip_count: 1,
                  consensus_fasta_count: 2,
                  ab1_count: 2,
                  blast_report_count: 2,
                  total_samples: 2,
                  with_hits: 2,
                  no_hits: 0,
                  order_path: 'D:/sangon/order_dir_1',
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } })
      )
    })

    try {
      const wrapper = mount(Sangon16SPipelineModule, {
        global: { plugins: [router] },
      })
      await flushPromises()

      const badge = wrapper.find('[data-testid="sangon-preserved-badge-0"]')
      expect(badge.exists()).toBe(true)
      expect(badge.text()).toContain('已保藏 · HJBV0001')

      // 全选当前鉴定结果时应默认跳过已保藏的 Q-01，仅勾选 Q-02
      const checkAll = wrapper.find('input[aria-label="全选当前鉴定结果"]')
      await checkAll.setValue(true)
      await flushPromises()
      const check0 = wrapper.find('[data-testid="sangon-result-check-0"]').element as HTMLInputElement
      const check1 = wrapper.find('[data-testid="sangon-result-check-1"]').element as HTMLInputElement
      expect(check0.checked).toBe(false)
      expect(check1.checked).toBe(true)

      const locateBtn = wrapper.find('[data-testid="sangon-locate-3d-0"]')
      expect(locateBtn.exists()).toBe(true)
      await locateBtn.trigger('click')
      await flushPromises()

      expect(strain.pendingLocateRequest).toEqual({
        mode: 'single',
        target: expect.objectContaining({
          freezerId: 'f_1',
          boxId: 'bx_1',
          positions: ['01', '02', '03'],
        }),
      })
      expect(pushSpy).toHaveBeenCalledWith('/strain/storage')
      wrapper.unmount()
    } finally {
      fetchSpy.mockRestore()
    }
  })

  it('10. LegacyClaimModal 遵循原生 dialog 规范并完成预览、提交与 3D 巡览派发', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.freezers = [
      {
        id: 'f_1',
        name: 'A1超低温冰箱',
        model: 'Thermo',
        location: 'A101',
        createdAt: '2026-12-01',
        updatedAt: '2026-12-01',
        shelves: [
          {
            id: 's_1',
            name: '第1层',
            cabinets: [
              {
                id: 'c_1',
                name: 'HJBV-L1-R1',
                drawers: [
                  {
                    id: 'd_1',
                    name: '抽屉-01',
                    boxes: [{ id: 'bx_1', name: 'AA', rows: 10, cols: 10, positions: [] }],
                  },
                ],
              },
            ],
          },
        ],
      },
    ]

    mockBridge.previewClaimLegacyToFreezer.mockResolvedValue({
      freezer_id: 'f_1',
      freezer_name: 'A1超低温冰箱',
      shelf_id: 's_1',
      shelf_name: '第1层',
      cabinet_id: 'c_1',
      cabinet_name: 'HJBV-L1-R1',
      genus_code: 'HJBV',
      rename_cabinet: true,
      will_rename_cabinet: true,
      target_cabinet_name: 'HJBV',
      matched_record_count: 5,
      matched_box_count: 1,
      can_commit: true,
      warnings: [],
      box_mappings: [
        {
          drawer_id: 'd_1',
          drawer_name: '抽屉-01',
          physical_box_id: 'bx_1',
          physical_box_name: 'AA',
          target_box_name: 'HJBV-AA',
          logical_box_code: 'HJBV-AA',
          record_count: 5,
          tube_count: 15,
          will_rename_box: true,
          physical_conflict: false,
          conflict_slots: [],
          conflict_reason: null,
        },
      ],
    })
    mockBridge.commitClaimLegacyToFreezer.mockResolvedValue({
      ok: true,
      claimed_count: 5,
      updated_box_count: 1,
      physical_tour_stops: [
        {
          freezer_id: 'f_1',
          freezer_name: 'A1超低温冰箱',
          shelf_id: 's_1',
          cabinet_id: 'c_1',
          cabinet_name: 'HJBV',
          drawer_id: 'd_1',
          drawer_name: '抽屉-01',
          box_id: 'bx_1',
          box_name: 'HJBV-AA',
          slots: ['01', '02', '03'],
          items: [
            {
              record_id: 'r1',
              sample_code: 'HJBV0001',
              species: 'Vibrio',
              position: 'HJBV-AA-01~03',
              tube_slots: ['01', '02', '03'],
            },
          ],
        },
      ],
    })

    const wrapper = mount(LegacyClaimModal, {
      props: { open: true },
    })
    await flushPromises()

    const dialogEl = wrapper.find('dialog').element as HTMLDialogElement
    expect(dialogEl.getAttribute('closedby')).toBe('any')
    expect(dialogEl.hasAttribute('role')).toBe(false)
    expect(dialogEl.hasAttribute('aria-modal')).toBe(false)
    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    expect((wrapper.find('[data-testid="claim-genus-input"]').element as HTMLInputElement).value).toBe('HJBV')
    expect((wrapper.find('[data-testid="claim-rename-cabinet-checkbox"]').element as HTMLInputElement).checked).toBe(false)
    expect((wrapper.find('[data-testid="claim-confirm-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    await wrapper.find('[data-testid="claim-preview-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.previewClaimLegacyToFreezer).toHaveBeenCalledWith({
      freezer_id: 'f_1',
      shelf_id: 's_1',
      cabinet_id: 'c_1',
      genus_code: 'HJBV',
      rename_cabinet: false,
    })
    expect(wrapper.find('[data-testid="claim-preview-panel"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('预计认领株数：5 株')
    expect(wrapper.text()).toContain('5 株 / 15 孔')
    expect((wrapper.find('[data-testid="claim-confirm-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    // 手动勾选重命名为属码后应向后端提交 rename_cabinet: true
    await wrapper.find('[data-testid="claim-rename-cabinet-checkbox"]').setValue(true)
    await flushPromises()

    await wrapper.find('[data-testid="claim-confirm-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.commitClaimLegacyToFreezer).toHaveBeenCalledWith({
      freezer_id: 'f_1',
      shelf_id: 's_1',
      cabinet_id: 'c_1',
      genus_code: 'HJBV',
      rename_cabinet: true,
    })
    expect(mockInitFromDatabase).toHaveBeenCalledWith(true)
    expect(wrapper.find('[data-testid="claim-commit-success"]').text()).toContain('已绑定 5 条菌株记录')

    const claimTourBtn = wrapper.find('[data-testid="claim-launch-3d-tour-btn"]')
    expect(claimTourBtn.exists()).toBe(true)
    await claimTourBtn.trigger('click')
    expect(strain.pendingLocateRequest).toEqual(
      expect.objectContaining({
        mode: 'batch_tour',
        stops: expect.arrayContaining([expect.objectContaining({ box_id: 'bx_1' })]),
      })
    )

    // 0 株（can_commit: false）时必须保持禁用确认按钮
    mockBridge.previewClaimLegacyToFreezer.mockResolvedValueOnce({
      freezer_id: 'f_1',
      freezer_name: 'A1超低温冰箱',
      shelf_id: 's_1',
      shelf_name: '第1层',
      cabinet_id: 'c_1',
      cabinet_name: 'HJBV-L1-R1',
      genus_code: 'QDBA',
      rename_cabinet: true,
      will_rename_cabinet: true,
      target_cabinet_name: 'QDBA',
      matched_record_count: 0,
      matched_box_count: 0,
      can_commit: false,
      warnings: ['未找到属码为 QDBA 且尚未绑定物理冰箱的存量记录'],
      box_mappings: [],
    })
    await wrapper.find('[data-testid="claim-genus-input"]').setValue('QDBA')
    await wrapper.find('[data-testid="claim-preview-btn"]').trigger('click')
    await flushPromises()
    expect((wrapper.find('[data-testid="claim-confirm-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    wrapper.unmount()
  })

  it('7. 默认 remote_first、缺失属表一键建表同步远程与撞号/登录失效原地恢复', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.enqueuePreservationDrafts([
      {
        source_module: 'blast',
        original_code: 'N-01',
        species_cn: '新测试菌',
        species_latin: 'Newgenus sp.',
        genus_code: 'NEWG',
      },
    ])

    // 首次算号提示远端缺少 NEWG 分表
    mockBridge.planBiobankPreservation
      .mockResolvedValueOnce({
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: false,
        rules: [
          {
            genus_code: 'NEWG',
            genus_cn: '新属菌',
            genus_latin: 'Newgenus',
            sheet_name: 'NEWG',
            is_builtin: false,
            notes: '',
            in_stock_count: 0,
            box_count: 0,
            max_serial: 0,
            gap_serials: [],
            gap_count: 0,
            next_serial: 1,
            next_sample_code: 'NEWG0001',
            next_position: 'NEWG-AA-01~03',
          },
        ],
        missing_remote_sheets: [
          {
            genus_code: 'NEWG',
            sheet_name: 'NEWG',
            genus_cn: '新属菌',
            genus_latin: 'Newgenus',
            item_count: 1,
          },
        ],
        format_validation: { ok: true, errors: [], warnings: [] },
        items: [
          {
            index: 0,
            source_module: 'blast',
            original_code: 'N-01',
            species_cn: '新测试菌',
            species_latin: 'Newgenus sp.',
            matched: false,
            match_basis: 'manual',
            genus_code: 'NEWG',
            sheet_name: 'NEWG',
            serial_number: 1,
            sample_code: 'NEWG0001',
            source_flag: '-',
            box_code: 'AA',
            box_id: 'NEWG-AA',
            slot_range: '01~03',
            tube_slots: ['01', '02', '03'],
            position: 'NEWG-AA-01~03',
            is_gap_fill: false,
            target_excel_row: null,
            storage_date: '2026-12-02',
            country: '山东省青岛市',
            source: '水样',
            host: '对虾',
            is_verified: '是',
            is_sequenced: '否',
            missing_remote_sheet: true,
          },
        ],
      })
      .mockResolvedValue({
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: true,
        rules: [],
        missing_remote_sheets: [],
        format_validation: { ok: true, errors: [], warnings: [] },
        items: [
          {
            index: 0,
            source_module: 'blast',
            original_code: 'N-01',
            species_cn: '新测试菌',
            species_latin: 'Newgenus sp.',
            matched: true,
            match_basis: 'manual',
            genus_code: 'NEWG',
            sheet_name: 'NEWG',
            serial_number: 1,
            sample_code: 'NEWG0001',
            source_flag: '-',
            box_code: 'AA',
            box_id: 'NEWG-AA',
            slot_range: '01~03',
            tube_slots: ['01', '02', '03'],
            position: 'NEWG-AA-01~03',
            is_gap_fill: false,
            target_excel_row: 3,
            storage_date: '2026-12-02',
            country: '山东省青岛市',
            source: '水样',
            host: '对虾',
            passage: 'P1',
            is_verified: '是',
            is_sequenced: '否',
            missing_remote_sheet: false,
          },
        ],
      })

    mockBridge.createRemoteGenusSheet.mockResolvedValue({
      ok: true,
      created: true,
      sheet_name: 'NEWG',
      genus_code: 'NEWG',
      header_count: 20,
      message: '已在远端创建标准 20 列属分表「NEWG」。',
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    // 1. 缺表横幅显示且在 remote_first 下阻止提交
    expect(wrapper.find('[data-testid="missing-remote-sheets-banner"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="write-mode-select"]').element as HTMLSelectElement).value).toBe('remote_first')
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // 2. 点击「立即在远程新建属表」后解锁提交
    await wrapper.find('[data-testid="create-remote-sheet-btn-NEWG"]').trigger('click')
    await flushPromises()
    expect(mockBridge.createRemoteGenusSheet).toHaveBeenCalledWith(
      expect.objectContaining({ genus_code: 'NEWG', sheet_name: 'NEWG', connector_id: 'conn_online_1' })
    )
    expect(wrapper.find('[data-testid="missing-remote-sheets-banner"]').exists()).toBe(false)
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    // 3. 模拟远端撞号拦截 -> 本地不清空、显示刷新重算按钮
    mockBridge.commitBiobankPreservation.mockResolvedValueOnce({
      ok: false,
      write_mode: 'remote_first',
      batch: null,
      items: [],
      remote_result: {
        ok: false,
        verified: false,
        synced_codes: [],
        failed_codes: ['NEWG0001'],
        message: '远端分表「NEWG」中已存在编号 NEWG0001',
        details: { error_code: 'code_conflict', conflict_codes: ['NEWG0001'] },
      },
    })
    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.commitBiobankPreservation).toHaveBeenCalledWith(
      expect.objectContaining({ write_mode: 'remote_first', sync_to_remote: true })
    )
    expect(wrapper.find('[data-testid="remote-commit-error-card"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="replan-after-conflict-btn"]').exists()).toBe(true)
    expect(strain.preservationQueue).toHaveLength(1)

    // 4. 模拟扫码会话过期 -> 显示原地重新扫码按钮
    mockBridge.commitBiobankPreservation.mockResolvedValueOnce({
      ok: false,
      write_mode: 'remote_first',
      batch: null,
      items: [],
      remote_result: {
        ok: false,
        verified: false,
        synced_codes: [],
        failed_codes: ['NEWG0001'],
        message: '尚未完成腾讯文档扫码登录或会话已失效',
        details: { error_code: 'login_required' },
      },
    })
    mockBridge.openBrowserLogin.mockResolvedValueOnce({
      logged_in: true,
      message: '已扫码',
    })
    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="relogin-tencent-docs-btn"]').exists()).toBe(true)
    await wrapper.find('[data-testid="relogin-tencent-docs-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.openBrowserLogin).toHaveBeenCalledWith('conn_online_1')
    expect(wrapper.find('[data-testid="remote-commit-error-card"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('11. remoteCommitError 支持 missing_sheets 一键建表与 timeout 原地刷新核对恢复', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.enqueuePreservationDrafts([
      {
        source_module: 'blast',
        original_code: 'M-01',
        species_cn: '新测试菌',
        species_latin: 'Newgenus sp.',
        genus_code: 'NEWG',
      },
    ])

    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: 'conn_online_1',
      connector_name: '在线菌株入库表',
      remote_refreshed: false,
      rules: [
        {
          genus_code: 'NEWG',
          genus_cn: '新属菌',
          genus_latin: 'Newgenus',
          sheet_name: 'NEWG',
          is_builtin: false,
          notes: '',
          in_stock_count: 0,
          box_count: 0,
          max_serial: 0,
          gap_serials: [],
          gap_count: 0,
          next_serial: 1,
          next_sample_code: 'NEWG0001',
          next_position: 'NEWG-AA-01~03',
        },
      ],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          source_module: 'blast',
          original_code: 'M-01',
          species_cn: '新测试菌',
          species_latin: 'Newgenus sp.',
          matched: true,
          match_basis: 'manual',
          genus_code: 'NEWG',
          sheet_name: 'NEWG',
          serial_number: 1,
          sample_code: 'NEWG0001',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'NEWG-AA',
          slot_range: '01~03',
          tube_slots: ['01', '02', '03'],
          position: 'NEWG-AA-01~03',
          is_gap_fill: false,
          target_excel_row: 3,
          storage_date: '2026-12-02',
          country: '山东省青岛市',
          source: '养殖水体',
          host: '凡纳滨对虾',
          passage: 'P1',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })

    // 1. 远端提交返回 missing_sheets
    mockBridge.commitBiobankPreservation.mockResolvedValueOnce({
      ok: false,
      write_mode: 'remote_first',
      batch: null,
      items: [],
      remote_result: {
        ok: false,
        verified: false,
        synced_codes: [],
        failed_codes: ['NEWG0001'],
        message: '远端文档缺少属分表: NEWG',
        details: {
          error_code: 'missing_sheets',
          missing_sheets: ['NEWG'],
        },
      },
    })
    mockBridge.createRemoteGenusSheet.mockResolvedValueOnce({
      ok: true,
      created: true,
      sheet_name: 'NEWG',
      genus_code: 'NEWG',
      message: '已在远端创建标准 20 列属分表「NEWG」',
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    const createMissingBtn = wrapper.find('[data-testid="error-create-remote-sheet-btn-NEWG"]')
    expect(createMissingBtn.exists()).toBe(true)
    expect(createMissingBtn.text()).toContain('立即新建远程属表 NEWG')
    await createMissingBtn.trigger('click')
    await flushPromises()

    expect(mockBridge.createRemoteGenusSheet).toHaveBeenCalledWith(
      expect.objectContaining({
        genus_code: 'NEWG',
        sheet_name: 'NEWG',
        connector_id: 'conn_online_1',
      })
    )
    expect(wrapper.find('[data-testid="remote-commit-error-card"]').exists()).toBe(false)

    // 2. 远端提交返回包含 AbortError / 超时 的失败响应 -> error_code = 'timeout'
    mockBridge.commitBiobankPreservation.mockResolvedValueOnce({
      ok: false,
      write_mode: 'remote_first',
      batch: null,
      items: [],
      remote_result: {
        ok: false,
        verified: false,
        synced_codes: [],
        failed_codes: ['NEWG0001'],
        message: 'AbortError: 请求超时未收到回执',
        details: {},
      },
    })

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    const timeoutReplanBtn = wrapper.find('[data-testid="replan-after-timeout-btn"]')
    expect(timeoutReplanBtn.exists()).toBe(true)
    expect(timeoutReplanBtn.text()).toContain('刷新远端核对状态')
    await timeoutReplanBtn.trigger('click')
    await flushPromises()

    expect(mockBridge.planBiobankPreservation).toHaveBeenLastCalledWith(
      expect.objectContaining({ refresh_remote: true })
    )
    expect(wrapper.find('[data-testid="remote-commit-error-card"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('12. partial_committed 局部提交将已入库条目从 plannedItems 与队列精准剔除，保留未提交条目等待重试', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.enqueuePreservationDrafts([
      {
        source_module: 'blast',
        original_code: 'S-1',
        species_cn: '肠道沙门氏菌',
        species_latin: 'Salmonella enterica',
      },
      {
        source_module: 'blast',
        original_code: 'N-2',
        species_cn: '新测试菌',
        species_latin: 'Newgenus sp.',
        genus_code: 'NEWG',
      },
    ])

    mockBridge.planBiobankPreservation.mockResolvedValueOnce({
      connector_id: 'conn_online_1',
      connector_name: '在线菌株入库表',
      remote_refreshed: false,
      rules: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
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
          storage_date: '2026-12-02',
          country: '山东省青岛市',
          source: '水样',
          host: '对虾',
          passage: 'P1',
          is_verified: '是',
          is_sequenced: '否',
        },
        {
          index: 1,
          source_module: 'blast',
          original_code: 'N-2',
          species_cn: '新测试菌',
          species_latin: 'Newgenus sp.',
          matched: true,
          match_basis: 'manual',
          genus_code: 'NEWG',
          sheet_name: 'NEWG',
          serial_number: 1,
          sample_code: 'NEWG0001',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'NEWG-AA',
          slot_range: '01~03',
          tube_slots: ['01', '02', '03'],
          position: 'NEWG-AA-01~03',
          is_gap_fill: false,
          target_excel_row: 3,
          storage_date: '2026-12-02',
          country: '浙江省舟山市',
          source: '底泥',
          host: '海参',
          passage: 'P1',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })

    mockBridge.commitBiobankPreservation.mockResolvedValueOnce({
      ok: false,
      partial_committed: true,
      committed_codes: ['SMBS0017'],
      failed_codes: ['NEWG0001'],
      write_mode: 'remote_first',
      batch: null,
      items: [],
      remote_result: {
        ok: false,
        verified: false,
        synced_codes: ['SMBS0017'],
        failed_codes: ['NEWG0001'],
        message: '分表 NEWG 写入失败',
        details: {
          error_code: 'missing_sheets',
          missing_sheets: ['NEWG'],
        },
      },
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    expect(wrapper.text()).toContain('SMBS0017')
    expect(wrapper.text()).toContain('NEWG0001')

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    expect(strain.preservationQueue).toHaveLength(1)
    expect(strain.preservationQueue[0]?.original_code).toBe('N-2')
    expect(wrapper.find('[data-testid="preservation-plan-table"]').text()).not.toContain('SMBS0017')
    expect(wrapper.find('[data-testid="preservation-plan-table"]').text()).toContain('NEWG0001')
    expect(wrapper.find('[data-testid="remote-commit-error-card"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="remote-commit-error-card"]').text()).toContain('已部分落盘 1 株')
    expect(mockBridge.listPreservationBatches).toHaveBeenCalledWith(5)
    expect(mockInitFromDatabase).toHaveBeenCalledWith(true)

    wrapper.unmount()
  })

  it('13. 行内编辑实时格式校验解锁提交按钮并兼容服务端复杂校验报错', async () => {
    const strain = useStrainStore()
    strain.enqueuePreservationDrafts([
      {
        source_module: 'manual',
        original_code: 'E-01',
        species_cn: '肠道沙门氏菌',
        species_latin: 'Salmonella enterica',
      },
    ])

    mockBridge.planBiobankPreservation
      .mockResolvedValueOnce({
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: false,
        rules: [],
        missing_remote_sheets: [],
        format_validation: {
          ok: false,
          errors: ["来源标识 'X' 非法，仅允许 -/B/G/P/T"],
          warnings: [],
        },
        items: [
          {
            index: 0,
            source_module: 'manual',
            original_code: 'E-01',
            species_cn: '肠道沙门氏菌',
            species_latin: 'Salmonella enterica',
            matched: true,
            match_basis: 'latin',
            genus_code: 'SMBS',
            sheet_name: 'SMBS',
            serial_number: 18,
            sample_code: 'SMBS0018',
            source_flag: 'X',
            box_code: 'AA',
            box_id: 'SMBS-AA',
            slot_range: '52~54',
            tube_slots: ['52', '53', '54'],
            position: 'SMBS-AA-52~54',
            is_gap_fill: false,
            target_excel_row: 20,
            storage_date: '2026-12-02',
            country: '山东省青岛市',
            source: '水样',
            host: '对虾',
            passage: 'P1',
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
        missing_remote_sheets: [],
        format_validation: {
          ok: false,
          errors: ['SMBS0018: 是否验证 取值异常（服务端复杂校验）'],
          warnings: [],
        },
        items: [
          {
            index: 0,
            source_module: 'manual',
            original_code: 'E-01',
            species_cn: '肠道沙门氏菌',
            species_latin: 'Salmonella enterica',
            matched: true,
            match_basis: 'latin',
            genus_code: 'SMBS',
            sheet_name: 'SMBS',
            serial_number: 18,
            sample_code: 'SMBS0018',
            source_flag: '-',
            box_code: 'AA',
            box_id: 'SMBS-AA',
            slot_range: '52~54',
            tube_slots: ['52', '53', '54'],
            position: 'SMBS-AA-52~54',
            is_gap_fill: false,
            target_excel_row: 20,
            storage_date: '2026-12-02',
            country: '山东省青岛市',
            source: '水样',
            host: '对虾',
            passage: 'P1',
            is_verified: '是',
            is_sequenced: '否',
          },
        ],
      })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    expect(wrapper.find('[data-testid="format-validation-error-banner"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // 行内编辑将 source_flag 从非法 'X' 改回合法 '-'，应实时解锁提交按钮
    await wrapper.find('[data-testid="plan-source-flag-0"]').setValue('-')
    await flushPromises()

    expect(wrapper.find('[data-testid="format-validation-error-banner"]').exists()).toBe(false)
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    // 刷新预检若带回其它服务端复杂报错，仍应保留拦截
    await wrapper.find('[data-testid="preservation-replan-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="format-validation-error-banner"]').text()).toContain('服务端复杂校验')
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    wrapper.unmount()
  })

  it('14. 连接器切换「不绑定远端」自动联动关闭远端同步与隐藏写入策略，选回连接器自动恢复', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.enqueuePreservationDrafts([
      {
        source_module: 'manual',
        original_code: 'L-01',
        species_cn: '肠道沙门氏菌',
        species_latin: 'Salmonella enterica',
      },
    ])

    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: 'conn_online_1',
      connector_name: '在线菌株入库表',
      remote_refreshed: false,
      rules: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          source_module: 'manual',
          original_code: 'L-01',
          species_cn: '肠道沙门氏菌',
          species_latin: 'Salmonella enterica',
          matched: true,
          match_basis: 'latin',
          genus_code: 'SMBS',
          sheet_name: 'SMBS',
          serial_number: 19,
          sample_code: 'SMBS0019',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'SMBS-AA',
          slot_range: '55~57',
          tube_slots: ['55', '56', '57'],
          position: 'SMBS-AA-55~57',
          is_gap_fill: false,
          target_excel_row: 21,
          storage_date: '2026-12-02',
          country: '山东省青岛市',
          source: '水样',
          host: '对虾',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    expect(wrapper.find('[data-testid="sync-to-remote-checkbox"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="write-mode-select"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="sync-to-remote-checkbox"]').element as HTMLInputElement).checked).toBe(true)

    // 切换为「不绑定远端」
    await wrapper.find('[data-testid="preservation-connector-select"]').setValue('')
    await flushPromises()

    expect(wrapper.find('[data-testid="sync-to-remote-checkbox"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="write-mode-select"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="local-only-mode-hint"]').text()).toContain('当前仅本地分配编号入库')

    // 选回远端连接器后自动恢复勾选并展示写入策略
    await wrapper.find('[data-testid="preservation-connector-select"]').setValue('conn_online_1')
    await flushPromises()

    expect(wrapper.find('[data-testid="sync-to-remote-checkbox"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="sync-to-remote-checkbox"]').element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.find('[data-testid="write-mode-select"]').exists()).toBe(true)

    wrapper.unmount()
  })

  it('15. GenusRulesPanel 支持登记属码同时创建远程 20 列分表并展示结果提示', async () => {
    mockBridge.upsertGenusRule
      .mockResolvedValueOnce({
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
        remote_sheet_result: {
          ok: true,
          created: true,
          sheet_name: 'MGBM',
          genus_code: 'MGBM',
          message: '已在远端创建分表',
        },
      })
      .mockResolvedValueOnce({
        rule: {
          genus_code: 'KLSB',
          genus_cn: '克雷伯菌属',
          genus_latin: 'Klebsiella',
          sheet_name: 'KLSB',
          is_builtin: false,
          notes: '',
          in_stock_count: 0,
          box_count: 0,
          max_serial: 0,
          gap_serials: [],
          gap_count: 0,
          next_serial: 1,
          next_sample_code: 'KLSB0001',
          next_position: 'KLSB-AA-01~03',
        },
      })

    const wrapper = mount(TaxonomyModule)
    await flushPromises()

    const syncCheck = wrapper.find('[data-testid="rule-sync-remote-checkbox"]').element as HTMLInputElement
    expect(syncCheck.checked).toBe(true)

    await wrapper.find('input[placeholder*="中文属名"]').setValue('摩根菌属')
    await wrapper.find('input[placeholder*="拉丁属名"]').setValue('Morganella')
    await wrapper.find('[data-testid="rule-code-input"]').setValue('MGBM')
    await wrapper.find('[data-testid="save-genus-rule-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.upsertGenusRule).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({
        genus_code: 'MGBM',
        genus_cn: '摩根菌属',
        create_remote_sheet: true,
      })
    )
    expect(mockShowNotification).toHaveBeenCalledWith(
      expect.stringContaining('远程新建 20 列属分表'),
      'success'
    )

    // 取消勾选后仅本地保存属码
    await wrapper.find('[data-testid="rule-sync-remote-checkbox"]').setValue(false)
    await wrapper.find('input[placeholder*="中文属名"]').setValue('克雷伯菌属')
    await wrapper.find('[data-testid="rule-code-input"]').setValue('KLSB')
    await wrapper.find('[data-testid="save-genus-rule-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.upsertGenusRule).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({
        genus_code: 'KLSB',
        create_remote_sheet: false,
      })
    )

    wrapper.unmount()
  })

  it('16. 原编号、采集地区、分离来源、宿主样本必填拦截与实时标红解锁（本地与远端模式均生效）', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.enqueuePreservationDrafts([
      {
        source_module: 'blast',
        original_code: '',
        species_cn: '维氏气单胞菌',
        species_latin: 'Aeromonas veronii',
      },
    ])

    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: 'conn_online_1',
      connector_name: '在线菌株入库表',
      remote_refreshed: false,
      rules: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          source_module: 'blast',
          original_code: '',
          species_cn: '维氏气单胞菌',
          species_latin: 'Aeromonas veronii',
          matched: true,
          match_basis: 'latin',
          genus_code: 'QDBA',
          sheet_name: 'QDBA',
          serial_number: 153,
          sample_code: 'QDBA0153',
          source_flag: '-',
          box_code: 'AE',
          box_id: 'QDBA-AE',
          slot_range: '61~63',
          tube_slots: ['61', '62', '63'],
          position: 'QDBA-AE-61~63',
          is_gap_fill: false,
          target_excel_row: 155,
          storage_date: '2026-12-02',
          country: '',
          source: '',
          host: '',
          is_verified: '是',
          is_sequenced: '是',
        },
      ],
    })
    mockBridge.commitBiobankPreservation.mockResolvedValue({
      ok: true,
      batch: {
        id: 'pres_req_ok',
        connector_id: 'conn_online_1',
        source_module: 'blast',
        status: 'remote_synced',
        total_items: 1,
        synced_items: 1,
        failed_items: 0,
        print_status: 'pending',
        created_at: '2026-12-02T16:40:00Z',
        updated_at: '2026-12-02T16:40:01Z',
      },
      items: [],
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    // 1. 5 项均为空时：输入框标红、横幅与底部警示出现，远端与纯本地模式下按钮均禁用
    expect(wrapper.find('[data-testid="plan-original-code-0"]').classes()).toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-passage-0"]').classes()).toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-country-0"]').classes()).toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-source-0"]').classes()).toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-host-0"]').classes()).toContain('input-required-missing')
    expect(wrapper.find('[data-testid="required-fields-error-banner"]').text()).toContain('原编号、传代代数、采集地区、分离来源、宿主样本')
    expect(wrapper.find('[data-testid="required-fields-footer-warn"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // 切换为仅本地入库，仍必须禁用提交
    await wrapper.find('[data-testid="preservation-connector-select"]').setValue('')
    await flushPromises()
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)
    await wrapper.find('[data-testid="preservation-connector-select"]').setValue('conn_online_1')
    await flushPromises()

    // 2. 通过批量公共字段填入传代代数、采集地区、分离来源、宿主样本，仍缺原编号 -> 依旧阻断
    await wrapper.find('[data-testid="batch-default-passage"]').setValue('P1')
    await wrapper.find('[data-testid="batch-default-country"]').setValue('山东青岛')
    await wrapper.find('[data-testid="batch-default-source"]').setValue('对虾肝胰腺')
    await wrapper.find('[data-testid="batch-default-host"]').setValue('凡纳滨对虾')
    await wrapper.find('[data-testid="apply-batch-defaults-btn"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="plan-passage-0"]').classes()).not.toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-country-0"]').classes()).not.toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-source-0"]').classes()).not.toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-host-0"]').classes()).not.toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-original-code-0"]').classes()).toContain('input-required-missing')
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // 若清空传代代数（或改为无效 P0）也应阻断提交
    await wrapper.find('[data-testid="plan-original-code-0"]').setValue('ISO-01')
    await wrapper.find('[data-testid="plan-passage-0"]').setValue('P0')
    await flushPromises()
    expect(wrapper.find('[data-testid="plan-passage-0"]').classes()).toContain('input-required-missing')
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // 3. 补齐有效传代代数 P1 后：红框与横幅消失，提交按钮解锁并可成功提交
    await wrapper.find('[data-testid="plan-passage-0"]').setValue('P1')
    await flushPromises()

    expect(wrapper.find('[data-testid="plan-original-code-0"]').classes()).not.toContain('input-required-missing')
    expect(wrapper.find('[data-testid="plan-passage-0"]').classes()).not.toContain('input-required-missing')
    expect(wrapper.find('[data-testid="required-fields-error-banner"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="required-fields-footer-warn"]').exists()).toBe(false)
    expect((wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.commitBiobankPreservation).toHaveBeenCalledTimes(1)

    wrapper.unmount()
  })

  it('12. 批量保藏提交后与历史批次均支持直接唤起标签打印弹窗', async () => {
    const strain = useStrainStore()
    strain.enqueuePreservationDrafts([
      {
        source_module: 'blast',
        original_code: 'ORG-1',
        species_cn: '溶藻弧菌',
        species_latin: 'Vibrio alginolyticus',
        country: '山东青岛',
        source: '海水',
        host: '对虾',
      },
    ])

    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: null,
      connector_name: null,
      remote_refreshed: false,
      rules: [],
      items: [
        {
          index: 0,
          source_module: 'blast',
          original_code: 'ORG-1',
          species_cn: '溶藻弧菌',
          species_latin: 'Vibrio alginolyticus',
          matched: true,
          match_basis: 'latin',
          genus_code: 'HJBV',
          sheet_name: 'HJBV',
          serial_number: 1,
          sample_code: 'HJBV0001',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'HJBV-AA',
          slot_range: '01~03',
          tube_slots: ['01', '02', '03'],
          position: 'HJBV-AA-01~03',
          is_gap_fill: false,
          target_excel_row: null,
          storage_date: '2026-12-02',
          country: '山东青岛',
          source: '海水',
          host: '对虾',
          passage: 'P1',
          is_verified: '是',
          is_sequenced: '是',
        },
      ],
    })

    const samplePayload = {
      schema_version: 'biobank.label_print.v1',
      batch_id: 'pres_print_01',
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
    }

    mockBridge.commitBiobankPreservation.mockResolvedValue({
      ok: true,
      batch: {
        id: 'pres_print_01',
        connector_id: null,
        source_module: 'blast',
        status: 'local_only',
        total_items: 1,
        synced_items: 0,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: {},
        created_at: '2026-12-02T12:00:00Z',
        updated_at: '2026-12-02T12:00:00Z',
      },
      items: [],
      label_print_payload: samplePayload,
    })

    mockBridge.listPreservationBatches.mockResolvedValue({
      batches: [
        {
          id: 'pres_print_01',
          connector_id: null,
          source_module: 'blast',
          status: 'local_only',
          total_items: 1,
          synced_items: 0,
          failed_items: 0,
          print_status: 'pending',
          tsv_by_sheet: {},
          created_at: '2026-12-02T12:00:00Z',
          updated_at: '2026-12-02T12:00:00Z',
        },
      ],
    })
    mockBridge.getPreservationPrintPayload.mockResolvedValue(samplePayload)

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    const directPrintBtn = wrapper.find('[data-testid="direct-print-batch-btn"]')
    expect(directPrintBtn.exists()).toBe(true)
    await directPrintBtn.trigger('click')
    expect(strain.labelPrintQuickModalOpen).toBe(true)
    expect(strain.labelPrintContext?.preservationBatchId).toBe('pres_print_01')
    expect(strain.labelPrintContext?.records).toHaveLength(3)

    strain.closeLabelPrintModal()
    await wrapper.find('[data-testid="preservation-tab-batches"]').trigger('click')
    await flushPromises()
    // 历史批次仅保留最近 5 条，界面需明确提示覆盖删除规则
    expect(wrapper.find('[data-testid="preservation-batch-history-hint"]').text()).toContain('仅保留最近 5 条')
    await wrapper.find('[data-testid="batch-print-btn-pres_print_01"]').trigger('click')
    await flushPromises()

    expect(mockBridge.getPreservationPrintPayload).toHaveBeenCalledWith('pres_print_01')
    expect(strain.labelPrintQuickModalOpen).toBe(true)
    wrapper.unmount()
  })

  it('19. 支持切换噬菌体入库模式(P)、优先选噬菌体连接器、属码推导传 category=P 并推荐噬菌体打印模板', async () => {
    const strain = useStrainStore()
    strain.openPreservationWorkbench({ sampleType: 'Phage' })

    mockBridge.listBiobankConnectors.mockResolvedValue({
      connectors: [
        { id: 'conn-bac', name: '腾讯文档-菌株入库表', plugin_id: 'tencent_docs_browser', enabled: true, target_type: 'strain_records' },
        { id: 'conn-phage', name: '腾讯文档-噬菌体入库表', plugin_id: 'tencent_docs_browser', enabled: true, target_type: 'strain_records' },
      ],
    })
    mockBridge.listGenusRules.mockResolvedValue({
      rules: [
        {
          genus_code: 'HJBV',
          genus_cn: '弧菌属',
          genus_latin: 'Vibrio',
          sheet_name: 'HJBV',
          is_builtin: true,
          category: 'B',
          is_phage: false,
          notes: '',
          in_stock_count: 1,
          box_count: 1,
          max_serial: 1,
          gap_serials: [],
          gap_count: 0,
          next_serial: 2,
          next_sample_code: 'HJBV0002',
          next_position: 'HJBV-AA-04~06',
        },
        {
          genus_code: 'HJPV',
          genus_cn: '弧菌属',
          genus_latin: 'Vibrio',
          sheet_name: 'HJPV',
          is_builtin: true,
          category: 'P',
          is_phage: true,
          notes: '',
          in_stock_count: 0,
          box_count: 0,
          max_serial: 0,
          gap_serials: [],
          gap_count: 0,
          next_serial: 1,
          next_sample_code: 'HJPV0001',
          next_position: 'HJPV-AA-01~03',
        },
      ],
    })
    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: 'conn-phage',
      connector_name: '腾讯文档-噬菌体入库表',
      remote_refreshed: false,
      rules: [],
      freezer_options: [],
      box_bindings: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          matched: false,
          match_basis: 'unmatched_phage',
          sample_type: 'Phage',
          source_module: 'manual',
          phage_original_code: 'HP-88',
          original_code: 'HP-88',
          optimal_host_code: 'HJBV0005',
          host: 'HJBV0005',
          source: '海水养殖水样',
          species_cn: '新属噬菌体',
          species_latin: 'Novumvirus sp.',
          genus_code: '',
          sheet_name: '',
          serial_number: 0,
          sample_code: '',
          source_flag: '-',
          box_code: '',
          box_id: '',
          slot_range: '',
          tube_slots: [],
          position: '',
          is_gap_fill: false,
          target_excel_row: null,
          storage_date: '2026-12-02',
          is_verified: '是',
          is_sequenced: '否',
          suggested_rule: {
            suggested_code: 'XSPP',
            genus_cn: '新属',
            genus_latin: 'Novumvirus',
            conflict: false,
            formula_note: 'XP + P + N',
            needs_manual_genus: false,
          },
        },
      ],
    })
    mockBridge.suggestGenusCode.mockResolvedValue({
      suggested_code: 'XSPN',
      genus_cn: '新属',
      genus_latin: 'Novumvirus',
      conflict: false,
      formula_note: 'XS + P + N',
    })
    mockBridge.commitBiobankPreservation.mockResolvedValue({
      ok: true,
      batch: {
        id: 'pres_phage_01',
        connector_id: 'conn-phage',
        source_module: 'manual',
        status: 'local_only',
        total_items: 1,
        synced_items: 0,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: {},
        created_at: '2026-12-02T12:00:00Z',
        updated_at: '2026-12-02T12:00:00Z',
      },
      items: [],
      label_print_payload: {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_phage_01',
        source_module: 'manual',
        created_at: '2026-12-02T12:00:00Z',
        print_status: 'pending',
        jobs: [
          {
            sample_code: 'HJPV0001',
            sample_type: 'Phage',
            source_flag: '-',
            species_cn: '副溶血弧菌噬菌体',
            species_latin: '',
            box_id: 'HJPV-AA',
            position: 'HJPV-AA-01~03',
            tube_slots: ['01', '02', '03'],
            tube_count: 3,
            storage_date: '2026-12-02',
            original_code: 'HP-88',
            phage_original_code: 'HP-88',
            optimal_host_code: 'HJBV0005',
            host: 'HJBV0005',
            max_titer: '2e10',
          },
        ],
      },
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    // 打开即处于噬菌体入库(P)模式且自动选中噬菌体连接器
    expect(wrapper.find('[data-testid="preservation-entity-phage-btn"]').classes()).toContain('active')
    const connSelect = wrapper.find('[data-testid="preservation-connector-select"]').element as HTMLSelectElement
    expect(connSelect.value).toBe('conn-phage')

    // 手工追加噬菌体（必填：原编号 + 毒株来源 + 最适宿主菌）
    await wrapper.find('[data-testid="manual-original-code"]').setValue('HP-88')
    await wrapper.find('[data-testid="manual-species-cn"]').setValue('新属噬菌体')
    await wrapper.find('[data-testid="manual-source"]').setValue('海水养殖水样')
    await wrapper.find('[data-testid="manual-optimal-host"]').setValue('HJBV0005')
    await wrapper.find('[data-testid="manual-max-titer"]').setValue('2e10')
    await wrapper.find('[data-testid="manual-add-draft-btn"]').trigger('click')
    await flushPromises()

    // 噬菌体入库(P)模式：属表候选仅来自噬菌体 P 码分表（不出现细菌 HJBV），且允许手动纠正
    const phagePlanTable = wrapper.find('[data-testid="preservation-plan-table"]')
    expect(phagePlanTable.text()).toContain('自动匹配 P 码')
    const phageGenusSelect = wrapper.find('[data-testid="plan-genus-select-0"]')
    expect(phageGenusSelect.exists()).toBe(true)
    const phageGenusOpts = phageGenusSelect.findAll('option').map((o) => o.text())
    expect(phageGenusOpts.some((txt) => txt.includes('HJPV') && txt.includes('噬菌体分表'))).toBe(true)
    expect(phageGenusOpts.some((txt) => txt.includes('HJBV'))).toBe(false)
    // 未匹配时给出待匹配提示，并保留「按公式登记新属」入口
    expect(wrapper.find('[data-testid="plan-genus-pending-0"]').exists()).toBe(true)

    // 点击“按公式登记新属” -> 公式显示 + P +，建议接口携带 category='P'
    await wrapper.find('[data-testid="open-new-genus-btn-0"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="new-genus-panel"]').text()).toContain('+ P +')
    await wrapper.find('[data-testid="new-genus-suggest-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.suggestGenusCode).toHaveBeenCalledWith(expect.objectContaining({ category: 'P' }))

    // 换上已匹配好的噬菌体条目并提交 -> 直打自动推荐 phage_cryovial_2ml_dm
    mockBridge.planBiobankPreservation.mockResolvedValueOnce({
      connector_id: 'conn-phage',
      connector_name: '腾讯文档-噬菌体入库表',
      remote_refreshed: false,
      rules: [],
      freezer_options: [],
      box_bindings: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          matched: true,
          match_basis: 'chinese',
          sample_type: 'Phage',
          source_module: 'manual',
          phage_original_code: 'HP-88',
          original_code: 'HP-88',
          optimal_host_code: 'HJBV0005',
          host: 'HJBV0005',
          source: '海水养殖水样',
          species_cn: '副溶血弧菌噬菌体',
          species_latin: '',
          genus_code: 'HJPV',
          sheet_name: 'HJPV',
          serial_number: 1,
          sample_code: 'HJPV0001',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'HJPV-AA',
          slot_range: '01~03',
          tube_slots: ['01', '02', '03'],
          position: 'HJPV-AA-01~03',
          is_gap_fill: false,
          target_excel_row: null,
          storage_date: '2026-12-02',
          passage: 'P1',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })
    // 自动匹配结果不是只读的：可手动改成其它噬菌体 P 码并重算回显
    await wrapper.find('[data-testid="plan-genus-select-0"]').setValue('HJPV')
    await flushPromises()
    const matchedGenusSelect = wrapper.find('[data-testid="plan-genus-select-0"]').element as HTMLSelectElement
    expect(matchedGenusSelect.value).toBe('HJPV')
    expect(wrapper.find('[data-testid="plan-genus-pending-0"]').exists()).toBe(false)
    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="direct-print-batch-btn"]').trigger('click')
    expect(strain.labelPrintQuickModalOpen).toBe(true)
    expect(strain.labelPrintContext?.suggestedTemplateId).toBe('phage_cryovial_2ml_dm')
    expect(strain.labelPrintContext?.records[0]?.host).toBe('HJBV0005')

    wrapper.unmount()
  })

  it('20. 噬菌体入库(P)模式不渲染细菌属表下拉，切回细菌入库(B)模式恢复属码候选', async () => {
    const strain = useStrainStore()
    strain.openPreservationWorkbench({ sampleType: 'Phage' })

    mockBridge.listBiobankConnectors.mockResolvedValue({
      connectors: [
        { id: 'conn-bac', name: '腾讯文档-菌株入库表', plugin_id: 'tencent_docs_browser', enabled: true, target_type: 'strain_records' },
        { id: 'conn-phage', name: '腾讯文档-噬菌体入库表', plugin_id: 'tencent_docs_browser', enabled: true, target_type: 'strain_records' },
      ],
    })
    mockBridge.listGenusRules.mockResolvedValue({
      rules: [
        {
          genus_code: 'SMBS',
          genus_cn: '沙门氏菌属',
          genus_latin: 'Salmonella',
          sheet_name: 'SMBS',
          is_builtin: true,
          category: 'B',
          is_phage: false,
          notes: '',
          in_stock_count: 1,
          box_count: 1,
          max_serial: 1,
          gap_serials: [],
          gap_count: 0,
          next_serial: 2,
          next_sample_code: 'SMBS0002',
          next_position: 'SMBS-AA-04~06',
        },
        {
          genus_code: 'SMPS',
          genus_cn: '沙门氏菌属',
          genus_latin: 'Salmonella phage',
          sheet_name: 'SMPS',
          is_builtin: true,
          category: 'P',
          is_phage: true,
          notes: '',
          in_stock_count: 0,
          box_count: 0,
          max_serial: 0,
          gap_serials: [],
          gap_count: 0,
          next_serial: 1,
          next_sample_code: 'SMPS0001',
          next_position: 'SMPS-AA-01~03',
        },
      ],
    })
    mockBridge.planBiobankPreservation.mockResolvedValueOnce({
      connector_id: 'conn-phage',
      connector_name: '腾讯文档-噬菌体入库表',
      remote_refreshed: false,
      rules: [],
      freezer_options: [],
      box_bindings: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          matched: false,
          match_basis: 'unmatched_phage',
          sample_type: 'Phage',
          source_module: 'manual',
          phage_original_code: 'HP-21',
          original_code: 'HP-21',
          optimal_host_code: 'SMBS0001',
          host: 'SMBS0001',
          source: '养殖水样',
          species_cn: '沙门氏菌噬菌体',
          species_latin: 'Salmonella phage',
          genus_code: '',
          sheet_name: '',
          serial_number: 0,
          sample_code: '',
          source_flag: '-',
          box_code: '',
          box_id: '',
          slot_range: '',
          tube_slots: [],
          position: '',
          is_gap_fill: false,
          target_excel_row: null,
          storage_date: '2026-12-04',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })
    mockBridge.planBiobankPreservation.mockResolvedValueOnce({
      connector_id: 'conn-bac',
      connector_name: '腾讯文档-菌株入库表',
      remote_refreshed: false,
      rules: [],
      freezer_options: [],
      box_bindings: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          matched: true,
          match_basis: 'chinese',
          sample_type: 'Bacteria',
          source_module: 'manual',
          original_code: 'HP-21',
          species_cn: '肠道沙门氏菌',
          species_latin: 'Salmonella enterica',
          genus_code: 'SMBS',
          sheet_name: 'SMBS',
          serial_number: 2,
          sample_code: 'SMBS0002',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'SMBS-AA',
          slot_range: '04~06',
          tube_slots: ['04', '05', '06'],
          position: 'SMBS-AA-04~06',
          is_gap_fill: false,
          target_excel_row: 4,
          storage_date: '2026-12-04',
          country: '山东省青岛市',
          source: '养殖水体',
          host: '凡纳滨对虾',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    // 以噬菌体打开入库对话框
    expect(wrapper.find('[data-testid="preservation-entity-phage-btn"]').classes()).toContain('active')
    await wrapper.find('[data-testid="manual-original-code"]').setValue('HP-21')
    await wrapper.find('[data-testid="manual-species-cn"]').setValue('沙门氏菌噬菌体')
    await wrapper.find('[data-testid="manual-source"]').setValue('养殖水样')
    await wrapper.find('[data-testid="manual-optimal-host"]').setValue('SMBS0001')
    await wrapper.find('[data-testid="manual-add-draft-btn"]').trigger('click')
    await flushPromises()

    // 噬菌体模式的属表候选仅来源于噬菌体 P 码分表，不含任何细菌属表（SMBS）
    expect(wrapper.find('[data-testid="preservation-plan-table"]').text()).toContain('自动匹配 P 码')
    const phageGenusSelect = wrapper.find('[data-testid="plan-genus-select-0"]')
    expect(phageGenusSelect.exists()).toBe(true)
    const phageOpts = phageGenusSelect.findAll('option').map((o) => o.text())
    expect(phageOpts.some((txt) => txt.includes('SMPS') && txt.includes('噬菌体分表'))).toBe(true)
    expect(phageOpts.some((txt) => txt.includes('SMBS'))).toBe(false)
    // 自动匹配失败时给出待匹配提示，并允许手动选择 P 码分表
    expect(wrapper.find('[data-testid="plan-genus-pending-0"]').exists()).toBe(true)
    expect((phageGenusSelect.element as HTMLSelectElement).value).toBe('')

    // 切回细菌入库(B)：属表下拉恢复细菌 B 码候选，不含噬菌体 P 码
    await wrapper.find('[data-testid="preservation-entity-bacteria-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="preservation-entity-bacteria-btn"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="preservation-plan-table"]').text()).toContain('归属分表（属码）')
    const genusSelect = wrapper.find('[data-testid="plan-genus-select-0"]')
    expect(genusSelect.exists()).toBe(true)
    const genusOpts = genusSelect.findAll('option').map((o) => o.text())
    expect(genusOpts.some((txt) => txt.includes('SMBS'))).toBe(true)
    expect(genusOpts.some((txt) => txt.includes('SMPS'))).toBe(false)
    expect(genusOpts.some((txt) => txt.includes('噬菌体分表'))).toBe(false)
    expect((genusSelect.element as HTMLSelectElement).value).toBe('SMBS')
    expect(wrapper.find('[data-testid="plan-genus-pending-0"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('21. 噬菌体录入默认不写生活史（留空），可按需选择未知/烈性等', async () => {
    const strain = useStrainStore()
    strain.openPreservationWorkbench({ sampleType: 'Phage' })

    mockBridge.listBiobankConnectors.mockResolvedValue({
      connectors: [
        { id: 'conn-phage', name: '腾讯文档-噬菌体入库表', plugin_id: 'tencent_docs_browser', enabled: true, target_type: 'strain_records' },
      ],
    })
    mockBridge.listGenusRules.mockResolvedValue({
      rules: [
        {
          genus_code: 'HJPV',
          genus_cn: '弧菌属',
          genus_latin: 'Vibrio',
          sheet_name: 'HJPV',
          is_builtin: true,
          category: 'P',
          is_phage: true,
          notes: '',
          in_stock_count: 0,
          box_count: 0,
          max_serial: 0,
          gap_serials: [],
          gap_count: 0,
          next_serial: 1,
          next_sample_code: 'HJPV0001',
          next_position: 'HJPV-AA-01~03',
        },
      ],
    })
    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: 'conn-phage',
      connector_name: '腾讯文档-噬菌体入库表',
      remote_refreshed: false,
      rules: [],
      freezer_options: [],
      box_bindings: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          matched: true,
          match_basis: 'chinese',
          sample_type: 'Phage',
          source_module: 'manual',
          phage_original_code: 'HP-31',
          original_code: 'HP-31',
          optimal_host_code: 'HJBV0005',
          host: 'HJBV0005',
          source: '养殖水样',
          species_cn: '副溶血弧菌噬菌体',
          species_latin: 'Vibrio phage',
          genus_code: 'HJPV',
          sheet_name: 'HJPV',
          serial_number: 1,
          sample_code: 'HJPV0001',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'HJPV-AA',
          slot_range: '01~03',
          tube_slots: ['01', '02', '03'],
          position: 'HJPV-AA-01~03',
          is_gap_fill: false,
          target_excel_row: 3,
          storage_date: '2026-12-04',
          passage: 'P1',
          is_verified: '是',
          is_sequenced: '否',
        },
      ],
    })
    mockBridge.commitBiobankPreservation.mockResolvedValue({
      ok: true,
      batch: {
        id: 'pres_lifestyle_01',
        connector_id: 'conn-phage',
        source_module: 'manual',
        status: 'local_only',
        total_items: 1,
        synced_items: 0,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: {},
        created_at: '2026-12-04T12:00:00Z',
        updated_at: '2026-12-04T12:00:00Z',
      },
      items: [],
      label_print_payload: {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_lifestyle_01',
        source_module: 'manual',
        created_at: '2026-12-04T12:00:00Z',
        print_status: 'pending',
        jobs: [],
      },
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    await wrapper.find('[data-testid="manual-original-code"]').setValue('HP-31')
    await wrapper.find('[data-testid="manual-species-cn"]').setValue('副溶血弧菌噬菌体')
    await wrapper.find('[data-testid="manual-source"]').setValue('养殖水样')
    await wrapper.find('[data-testid="manual-optimal-host"]').setValue('HJBV0005')
    await wrapper.find('[data-testid="manual-passage"]').setValue('P1')
    await wrapper.find('[data-testid="manual-add-draft-btn"]').trigger('click')
    await flushPromises()

    // 编号预检提交的 lifestyle 为空值，而不是静默写成「烈性」
    const planArgs = mockBridge.planBiobankPreservation.mock.calls.at(-1)?.[0] as { items: Array<{ lifestyle?: string }> }
    expect(planArgs.items[0]?.lifestyle).toBe('')

    // 计划行生活史默认未录入，可手动选择未知等选项
    const lifestyleSelect = wrapper.find('[data-testid="plan-lifestyle-0"]')
    expect(lifestyleSelect.exists()).toBe(true)
    expect((lifestyleSelect.element as HTMLSelectElement).value).toBe('')
    expect(lifestyleSelect.findAll('option').map((o) => o.text().trim())).toEqual([
      '未录入',
      '烈性',
      '温和',
      '不确定',
      '未知',
    ])

    await lifestyleSelect.setValue('未知')
    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()
    const commitArgs = mockBridge.commitBiobankPreservation.mock.calls.at(-1)?.[0] as {
      items: Array<{ lifestyle?: string }>
    }
    expect(commitArgs.items[0]?.lifestyle).toBe('未知')

    wrapper.unmount()
  })

  it('支持一键清空待保藏队列及统一或单独调整保种管数并触发重算', async () => {
    const strainStore = useStrainStore()
    strainStore.enqueuePreservationDrafts([
      {
        source_module: 'manual',
        original_code: 'TUBE-1',
        species_cn: '副溶血弧菌',
        species_latin: 'Vibrio parahaemolyticus',
        country: '青岛',
        source: '海水',
        host: '对虾',
      },
      {
        source_module: 'manual',
        original_code: 'TUBE-2',
        species_cn: '副溶血弧菌',
        species_latin: 'Vibrio parahaemolyticus',
        country: '青岛',
        source: '海水',
        host: '对虾',
      },
    ])

    mockBridge.planBiobankPreservation.mockImplementation(async (req: { items?: Array<Record<string, unknown>> }) => {
      const items = (req?.items || []).map((it, idx) => {
        const count = Number(it.tube_count ?? 3)
        return {
          ...it,
          index: idx,
          matched: true,
          match_basis: 'latin',
          genus_code: 'HJBV',
          sheet_name: 'HJBV',
          serial_number: idx + 1,
          sample_code: `HJBV000${idx + 1}`,
          source_flag: '-',
          box_code: 'AA',
          box_id: 'HJBV-AA',
          slot_range: count === 1 ? '01' : `01~0${count}`,
          tube_slots: Array.from({ length: count }, (_, k) => String(k + 1).padStart(2, '0')),
          tube_count: count,
          position: count === 1 ? 'HJBV-AA-01' : `HJBV-AA-01~0${count}`,
          is_gap_fill: false,
          target_excel_row: 3 + idx,
          storage_date: '2026-12-07',
        }
      })
      return {
        connector_id: 'conn_online_1',
        connector_name: '在线菌株入库表',
        remote_refreshed: false,
        rules: [],
        items,
      }
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    // 1. 单独调整第 1 行为 4 管
    const rowTubeInput = wrapper.find('[data-testid="plan-tube-count-0"]')
    expect(rowTubeInput.exists()).toBe(true)
    await rowTubeInput.setValue('4')
    await rowTubeInput.trigger('change')
    await flushPromises()
    const singlePlanReq = mockBridge.planBiobankPreservation.mock.calls.at(-1)?.[0] as {
      items: Array<{ tube_count?: number }>
    }
    expect(singlePlanReq.items[0]?.tube_count).toBe(4)

    // 2. 在批量公共字段统一设置为 2 管并应用至全表
    const batchTubeInput = wrapper.find('[data-testid="batch-default-tube-count"]')
    expect(batchTubeInput.exists()).toBe(true)
    await batchTubeInput.setValue('2')
    await wrapper.find('[data-testid="apply-batch-defaults-btn"]').trigger('click')
    await flushPromises()
    const batchPlanReq = mockBridge.planBiobankPreservation.mock.calls.at(-1)?.[0] as {
      items: Array<{ tube_count?: number }>
    }
    expect(batchPlanReq.items.map((it) => it.tube_count)).toEqual([2, 2])

    // 3. 一键清空队列（经确认框确认后清空）
    const { useConfirmDialog } = await import('../../../composables/useConfirmDialog')
    const confirmDialog = useConfirmDialog()
    const clearBtn = wrapper.find('[data-testid="preservation-clear-queue-btn"]')
    expect(clearBtn.exists()).toBe(true)
    await clearBtn.trigger('click')
    await flushPromises()
    confirmDialog.settle(true)
    await flushPromises()

    expect(strainStore.preservationQueue).toHaveLength(0)
    expect(wrapper.find('[data-testid="preservation-plan-table"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('支持批量统一设置与单行编辑传代代数并透传至重算和提交载荷', async () => {
    const strainStore = useStrainStore()
    strainStore.initFromDatabase = mockInitFromDatabase
    strainStore.enqueuePreservationDrafts([
      {
        source_module: 'manual',
        original_code: 'PASS-01',
        species_cn: '副溶血弧菌',
        species_latin: 'Vibrio parahaemolyticus',
        country: '青岛',
        source: '海水',
        host: '对虾',
      },
      {
        source_module: 'manual',
        original_code: 'PASS-02',
        species_cn: '副溶血弧菌',
        species_latin: 'Vibrio parahaemolyticus',
        country: '青岛',
        source: '海水',
        host: '对虾',
      },
    ])

    mockBridge.planBiobankPreservation.mockImplementation(
      async (req: { items?: Array<Record<string, unknown>> }) => {
        const items = (req?.items || []).map((it, idx) => {
          const count = Number(it.tube_count ?? 3)
          return {
            ...it,
            index: idx,
            matched: true,
            match_basis: 'latin',
            genus_code: 'HJBV',
            sheet_name: 'HJBV',
            serial_number: idx + 1,
            sample_code: `HJBV000${idx + 1}`,
            source_flag: '-',
            box_code: 'AA',
            box_id: 'HJBV-AA',
            slot_range: count === 1 ? '01' : `01~0${count}`,
            tube_slots: Array.from({ length: count }, (_, k) => String(k + 1).padStart(2, '0')),
            tube_count: count,
            position: count === 1 ? 'HJBV-AA-01' : `HJBV-AA-01~0${count}`,
            is_gap_fill: false,
            target_excel_row: 3 + idx,
            storage_date: '2026-12-07',
          }
        })
        return {
          connector_id: 'conn_online_1',
          connector_name: '在线菌株入库表',
          remote_refreshed: false,
          rules: [],
          items,
        }
      }
    )

    mockBridge.commitBiobankPreservation.mockResolvedValue({
      ok: true,
      batch: {
        id: 'pres_passage_01',
        connector_id: 'conn_online_1',
        source_module: 'manual',
        status: 'remote_synced',
        total_items: 2,
        synced_items: 2,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: {},
        created_at: '2026-12-07T12:00:00Z',
        updated_at: '2026-12-07T12:00:00Z',
      },
      items: [],
      label_print_payload: {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_passage_01',
        source_module: 'manual',
        created_at: '2026-12-07T12:00:00Z',
        print_status: 'pending',
        jobs: [],
      },
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    const planCountBeforeDefaults = mockBridge.planBiobankPreservation.mock.calls.length
    const batchPassageInput = wrapper.find('[data-testid="batch-default-passage"]')
    expect(batchPassageInput.exists()).toBe(true)
    await batchPassageInput.setValue('P1')
    await wrapper.find('[data-testid="apply-batch-defaults-btn"]').trigger('click')
    await flushPromises()

    expect((wrapper.find('[data-testid="plan-passage-0"]').element as HTMLInputElement).value).toBe('P1')
    expect((wrapper.find('[data-testid="plan-passage-1"]').element as HTMLInputElement).value).toBe('P1')
    expect(mockBridge.planBiobankPreservation.mock.calls.length).toBe(planCountBeforeDefaults)

    await wrapper.find('[data-testid="plan-passage-1"]').setValue('P3')

    const rowTubeInput = wrapper.find('[data-testid="plan-tube-count-0"]')
    await rowTubeInput.setValue('4')
    await rowTubeInput.trigger('change')
    await flushPromises()

    const replanReq = mockBridge.planBiobankPreservation.mock.calls.at(-1)?.[0] as {
      items: Array<{ passage?: string; tube_count?: number }>
    }
    expect(replanReq.items.map((it) => it.passage)).toEqual(['P1', 'P3'])

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    const commitReq = mockBridge.commitBiobankPreservation.mock.calls.at(-1)?.[0] as {
      items: Array<{ passage?: string }>
    }
    expect(commitReq.items.map((it) => it.passage)).toEqual(['P1', 'P3'])
    wrapper.unmount()
  })

  it('历史保藏批次支持缺信息提醒、单批次补填信息面板与全部历史批次一键补填', async () => {
    const strainStore = useStrainStore()
    strainStore.initFromDatabase = mockInitFromDatabase
    mockBridge.listPreservationBatches.mockResolvedValue({
      batches: [
        {
          id: 'pres_legacy_01',
          connector_id: 'conn_online_1',
          source_module: 'sangon_16s',
          status: 'remote_synced',
          total_items: 2,
          synced_items: 2,
          failed_items: 0,
          missing_passage_count: 2,
          missing_info_count: 2,
          missing_fields_summary: ['代数', '学名'],
          print_status: 'pending',
          tsv_by_sheet: {},
          created_at: '2026-12-07T11:02:02Z',
          updated_at: '2026-12-07T11:02:02Z',
        },
      ],
    })
    mockBridge.getPreservationBatch.mockResolvedValue({
      batch: {
        id: 'pres_legacy_01',
        connector_id: 'conn_online_1',
        source_module: 'sangon_16s',
        status: 'remote_synced',
        total_items: 2,
        synced_items: 2,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: {},
        created_at: '2026-12-07T11:02:02Z',
        updated_at: '2026-12-07T11:02:02Z',
      },
      items: [
        {
          id: 'pbi_1',
          batch_id: 'pres_legacy_01',
          record_id: 'rec_1',
          sample_code: 'QDBA0153',
          sample_type: 'Bacteria',
          species_cn: '维氏气单胞菌',
          species_latin: '',
          genus_code: 'QDBA',
          sheet_name: 'QDBA',
          serial_number: 153,
          source_flag: '-',
          box_code: 'AE',
          box_id: 'QDBA-AE',
          slot_range: '61~63',
          tube_slots: ['61', '62', '63'],
          position: 'QDBA-AE-61~63',
          is_gap_fill: false,
          target_excel_row: 155,
          storage_date: '',
          original_code: '2701-3',
          passage: '',
          matched: true,
          match_basis: 'latin',
          is_verified: '是',
          is_sequenced: '是',
          local_status: 'committed',
          remote_status: 'synced',
          print_status: 'pending',
          metadata: {},
        },
      ],
    })
    mockBridge.updatePreservationBatchLabelInfo.mockResolvedValue({
      ok: true,
      batch_id: 'pres_legacy_01',
      updated_items: 1,
      updated_records: 1,
      label_print_payload: {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_legacy_01',
        source_module: 'sangon_16s',
        created_at: '2026-12-07T11:02:02Z',
        print_status: 'pending',
        jobs: [
          {
            sample_code: 'QDBA0153',
            sample_type: 'Bacteria',
            source_flag: '-',
            species_cn: '维氏气单胞菌',
            species_latin: 'Aeromonas veronii',
            box_id: 'QDBA-AE',
            position: 'QDBA-AE-61~63',
            tube_slots: ['61', '62', '63'],
            tube_count: 3,
            storage_date: '2026-12-08',
            original_code: '2701-3',
            passage: 'P1',
          },
        ],
      },
    })
    mockBridge.backfillStrainLabelInfo.mockResolvedValue({
      ok: true,
      scope: 'all_batches',
      updated_records: 2,
      updated_items: 2,
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    await wrapper.find('[data-testid="preservation-tab-batches"]').trigger('click')
    await flushPromises()

    const missingBadge = wrapper.find('[data-testid="batch-missing-info-pres_legacy_01"]')
    expect(missingBadge.text()).toContain('缺信息 2 株')
    const infoBtn = wrapper.find('[data-testid="batch-backfill-info-btn-pres_legacy_01"]')
    expect(infoBtn.text()).toContain('补填信息')
    await infoBtn.trigger('click')
    await flushPromises()

    expect(mockBridge.getPreservationBatch).toHaveBeenCalledWith('pres_legacy_01')
    expect(wrapper.find('[data-testid="batch-info-editor-panel"]').exists()).toBe(true)

    await wrapper.find('[data-testid="batch-info-row-latin-0"]').setValue('Aeromonas veronii')
    await wrapper.find('[data-testid="batch-info-row-passage-0"]').setValue('1')
    await wrapper.find('[data-testid="batch-info-row-date-0"]').setValue('2026-12-08')
    await wrapper.find('[data-testid="batch-info-save-and-print-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.updatePreservationBatchLabelInfo).toHaveBeenCalledWith('pres_legacy_01', {
      only_missing: false,
      item_updates: {
        QDBA0153: {
          species_cn: '维氏气单胞菌',
          species_latin: 'Aeromonas veronii',
          passage: 'P1',
          storage_date: '2026-12-08',
          original_code: '2701-3',
        },
      },
    })
    expect(strainStore.labelPrintQuickModalOpen).toBe(true)

    await wrapper.find('[data-testid="history-backfill-passage-input"]').setValue('P1')
    await wrapper.find('[data-testid="history-backfill-date-input"]').setValue('2026-12-08')
    await wrapper.find('[data-testid="history-backfill-batches-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.backfillStrainLabelInfo).toHaveBeenCalledWith({
      fields: { passage: 'P1', storage_date: '2026-12-08' },
      only_missing: true,
      scope: 'all_batches',
    })
    wrapper.unmount()
  })

  it('22. 噬菌体入库支持采集地区（地址来源）、扩增温度/培养基与是否测序默认留空，且切换模式不遗漏 sample_type', async () => {
    const strain = useStrainStore()
    strain.enqueuePreservationDrafts([
      {
        source_module: 'manual',
        species_cn: '副溶血弧菌噬菌体',
        species_latin: 'Vibrio parahaemolyticus',
        phage_original_code: 'HP-NEW-01',
        original_code: 'HP-NEW-01',
        optimal_host_code: 'HJBV0001',
        host: 'HJBV0001',
        passage: 'P1',
        sequence: 'ATGCTAGCTAGCTA',
      },
    ])

    mockBridge.listGenusRules.mockResolvedValue({
      rules: [
        {
          genus_code: 'HJPV',
          genus_cn: '弧菌噬菌体属',
          genus_latin: 'Vibrio phage',
          sheet_name: 'HJPV',
          is_builtin: true,
          is_phage: true,
          category: 'P',
          notes: '',
          in_stock_count: 1,
          box_count: 1,
          max_serial: 1,
          gap_serials: [],
          gap_count: 0,
          next_serial: 2,
          next_sample_code: 'HJPV0002',
          next_position: 'HJPV-AA-04~06',
        },
      ],
    })
    mockBridge.planBiobankPreservation.mockResolvedValue({
      connector_id: 'conn-phage',
      connector_name: '腾讯文档-噬菌体入库表',
      remote_refreshed: false,
      rules: [],
      freezer_options: [],
      box_bindings: [],
      missing_remote_sheets: [],
      format_validation: { ok: true, errors: [], warnings: [] },
      items: [
        {
          index: 0,
          matched: true,
          match_basis: 'chinese',
          sample_type: 'Bacteria',
          source_module: 'manual',
          phage_original_code: 'HP-NEW-01',
          original_code: 'HP-NEW-01',
          optimal_host_code: 'HJBV0001',
          host: 'HJBV0001',
          country: '',
          source: '',
          species_cn: '副溶血弧菌噬菌体',
          species_latin: 'Vibrio parahaemolyticus',
          genus_code: 'HJPV',
          sheet_name: 'HJPV',
          serial_number: 2,
          sample_code: 'HJPV0002',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'HJPV-AA',
          slot_range: '04~06',
          tube_slots: ['04', '05', '06'],
          tube_count: 3,
          position: 'HJPV-AA-04~06',
          is_gap_fill: false,
          target_excel_row: null,
          storage_date: '2026-12-08',
          passage: 'P1',
          sequence: 'ATGCTAGCTAGCTA',
          is_verified: '',
          is_sequenced: '',
        },
      ],
    })
    mockBridge.commitBiobankPreservation.mockResolvedValue({
      ok: true,
      batch: {
        id: 'pres_phage_origin',
        connector_id: 'conn-phage',
        source_module: 'manual',
        status: 'remote_synced',
        total_items: 1,
        synced_items: 1,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: { HJPV: 'HJPV0002\t-' },
        created_at: '2026-12-08',
        updated_at: '2026-12-08',
      },
      items: [],
      tsv_by_sheet: { HJPV: 'HJPV0002\t-' },
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    // 切换至噬菌体入库 (P) 模式
    await wrapper.find('[data-testid="preservation-entity-phage-btn"]').trigger('click')
    await flushPromises()

    // 批量公共字段与手工追加均存在采集地区（地址来源）及扩增温度/培养基、是否测序（默认留空）
    expect(wrapper.find('[data-testid="batch-default-country"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="manual-country"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="manual-growth-temp"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="manual-optimal-medium"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="batch-default-is-sequenced"]').element as HTMLSelectElement).value).toBe('')
    expect((wrapper.find('[data-testid="manual-is-sequenced"]').element as HTMLSelectElement).value).toBe('')
    expect((wrapper.find('[data-testid="plan-is-sequenced-0"]').element as HTMLSelectElement).value).toBe('')

    // 在明细表中仅填地址来源（country）、扩增温度与培养基，不再提示缺来源报错并可提交
    await wrapper.find('[data-testid="plan-country-0"]').setValue('湖北省武汉市')
    await wrapper.find('[data-testid="plan-growth-temp-0"]').setValue('36')
    await wrapper.find('[data-testid="plan-optimal-medium-0"]').setValue('2XLBS')
    await flushPromises()

    expect(wrapper.find('[data-testid="required-fields-error-banner"]').exists()).toBe(false)
    const commitBtn = wrapper.find('[data-testid="preservation-commit-btn"]').element as HTMLButtonElement
    expect(commitBtn.disabled).toBe(false)

    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.commitBiobankPreservation).toHaveBeenCalledTimes(1)
    const commitArgs = mockBridge.commitBiobankPreservation.mock.calls[0]?.[0]
    expect(commitArgs.items[0].sample_type).toBe('Phage')
    expect(commitArgs.items[0].country).toBe('湖北省武汉市')
    expect(commitArgs.items[0].growth_temp).toBe('36')
    expect(commitArgs.items[0].optimal_medium).toBe('2XLBS')
    expect(commitArgs.items[0].is_sequenced).toBe('')
    wrapper.unmount()
  })

  it('23. 菌毒种批量保藏工作台明细表支持上下左右方向键与回车切换单元格焦点', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.enqueuePreservationDrafts([
      {
        source_module: 'sangon_16s',
        original_code: '',
        species_cn: '维氏气单胞菌',
        species_latin: 'Aeromonas veronii',
      },
      {
        source_module: 'sangon_16s',
        original_code: '',
        species_cn: '大肠埃希菌',
        species_latin: 'Escherichia coli',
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
          original_code: '',
          species_cn: '维氏气单胞菌',
          species_latin: 'Aeromonas veronii',
          matched: true,
          genus_code: 'SMBS',
          sheet_name: 'SMBS',
          serial_number: 1,
          sample_code: 'SMBS0001',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'SMBS-AA',
          slot_range: '01~03',
          tube_slots: ['01', '02', '03'],
          tube_count: 3,
          position: 'SMBS-AA-01~03',
          is_gap_fill: false,
          target_excel_row: 3,
          storage_date: '2026-12-08',
          passage: 'P1',
          country: '',
          source: '',
          host: '',
          is_sequenced: '',
        },
        {
          index: 1,
          source_module: 'sangon_16s',
          original_code: '',
          species_cn: '大肠埃希菌',
          species_latin: 'Escherichia coli',
          matched: true,
          genus_code: 'SMBS',
          sheet_name: 'SMBS',
          serial_number: 2,
          sample_code: 'SMBS0002',
          source_flag: '-',
          box_code: 'AA',
          box_id: 'SMBS-AA',
          slot_range: '04~06',
          tube_slots: ['04', '05', '06'],
          tube_count: 3,
          position: 'SMBS-AA-04~06',
          is_gap_fill: false,
          target_excel_row: 4,
          storage_date: '2026-12-08',
          passage: 'P1',
          country: '',
          source: '',
          host: '',
          is_sequenced: '',
        },
      ],
    })

    const wrapper = mount(PreservationWorkbenchModal, {
      attachTo: document.body,
      props: { open: true },
    })
    await flushPromises()

    const code0 = wrapper.find('[data-testid="plan-original-code-0"]')
    const code1 = wrapper.find('[data-testid="plan-original-code-1"]')
    const genus0 = wrapper.find('[data-testid="plan-genus-select-0"]')
    const flag0 = wrapper.find('[data-testid="plan-source-flag-0"]')
    const tube0 = wrapper.find('[data-testid="plan-tube-count-0"]')
    const passage0 = wrapper.find('[data-testid="plan-passage-0"]')
    const passage1 = wrapper.find('[data-testid="plan-passage-1"]')

    ;(code0.element as HTMLInputElement).focus()
    expect(document.activeElement).toBe(code0.element)

    await code0.trigger('keydown', { key: 'ArrowDown' })
    expect(document.activeElement).toBe(code1.element)

    await code1.trigger('keydown', { key: 'ArrowUp' })
    expect(document.activeElement).toBe(code0.element)

    // 原编号为空时，ArrowRight 逐格向右跨越 input / select
    await code0.trigger('keydown', { key: 'ArrowRight' })
    expect(document.activeElement).toBe(genus0.element)

    await genus0.trigger('keydown', { key: 'ArrowRight' })
    expect(document.activeElement).toBe(flag0.element)

    // select 内按 ArrowDown 保留原生下拉导航，不切离
    await flag0.trigger('keydown', { key: 'ArrowDown' })
    expect(document.activeElement).toBe(flag0.element)

    await flag0.trigger('keydown', { key: 'ArrowRight' })
    expect(document.activeElement).toBe(tube0.element)

    await tube0.trigger('keydown', { key: 'ArrowRight' })
    expect(document.activeElement).toBe(passage0.element)

    await passage0.trigger('keydown', { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(tube0.element)

    // 输入框按 Enter 向下切换至下一行同列
    ;(passage0.element as HTMLInputElement).focus()
    await passage0.trigger('keydown', { key: 'Enter' })
    expect(document.activeElement).toBe(passage1.element)

    wrapper.unmount()
  })

  it('24. 噬菌体最适宿主与初始宿主独立编辑、仅补填缺失、手工追加与弹窗重开均不串值且完整提交', async () => {
    const strain = useStrainStore()
    strain.initFromDatabase = mockInitFromDatabase
    strain.preservationDefaultSampleType = 'Phage'

    mockBridge.listBiobankConnectors.mockResolvedValue({
      connectors: [
        {
          id: 'conn_phage_host',
          plugin_id: 'tencent_docs_browser',
          name: '腾讯文档-噬菌体入库表',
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
          genus_code: 'SMPS',
          genus_cn: '沙门氏菌噬菌体',
          genus_latin: 'Salmonella phage',
          sheet_name: 'SMPS',
          is_builtin: true,
          is_phage: true,
          category: 'P',
          notes: '',
          in_stock_count: 10,
          box_count: 1,
          max_serial: 10,
          gap_serials: [],
          gap_count: 0,
          next_serial: 11,
          next_sample_code: 'SMPS0011',
          next_position: 'SMPS-AA-31~33',
        },
      ],
    })
    mockBridge.planBiobankPreservation.mockImplementation(
      async (req: { items?: Array<Record<string, unknown>> }) => {
        const items = (req?.items || []).map((it, idx) => ({
          ...it,
          index: idx,
          matched: true,
          match_basis: 'chinese',
          sample_type: 'Phage',
          genus_code: 'SMPS',
          sheet_name: 'SMPS',
          serial_number: 11 + idx,
          sample_code: `SMPS00${11 + idx}`,
          source_flag: String(it.source_flag || '-'),
          box_code: 'AA',
          box_id: 'SMPS-AA',
          slot_range: `${31 + idx * 3}~${33 + idx * 3}`,
          tube_slots: [
            String(31 + idx * 3).padStart(2, '0'),
            String(32 + idx * 3).padStart(2, '0'),
            String(33 + idx * 3).padStart(2, '0'),
          ],
          tube_count: 3,
          position: `SMPS-AA-${31 + idx * 3}~${33 + idx * 3}`,
          is_gap_fill: false,
          target_excel_row: 13 + idx,
          storage_date: String(it.storage_date || '2026-12-09'),
          is_verified: String(it.is_verified || ''),
          is_sequenced: String(it.is_sequenced || ''),
          metadata: {
            optimalHostCode: 'SMBS0016',
            initialHostCode: 'SMBS0016',
          },
        }))
        return {
          connector_id: 'conn_phage_host',
          connector_name: '腾讯文档-噬菌体入库表',
          remote_refreshed: false,
          rules: [],
          freezer_options: [],
          box_bindings: [],
          missing_remote_sheets: [],
          format_validation: { ok: true, errors: [], warnings: [] },
          items,
        }
      }
    )
    mockBridge.commitBiobankPreservation.mockResolvedValue({
      ok: true,
      batch: {
        id: 'pres_phage_host_01',
        connector_id: 'conn_phage_host',
        source_module: 'manual',
        status: 'remote_synced',
        total_items: 3,
        synced_items: 3,
        failed_items: 0,
        print_status: 'pending',
        tsv_by_sheet: {},
        created_at: '2026-12-09T12:00:00Z',
        updated_at: '2026-12-09T12:00:00Z',
      },
      items: [],
      label_print_payload: {
        schema_version: 'biobank.label_print.v1',
        batch_id: 'pres_phage_host_01',
        source_module: 'manual',
        created_at: '2026-12-09T12:00:00Z',
        print_status: 'pending',
        jobs: [],
      },
    })

    const wrapper = mount(PreservationWorkbenchModal, { props: { open: true } })
    await flushPromises()

    // 1. 顶部批量公共字段设置：来源标识 P、最适宿主 SMBS0016、初始宿主 SMBS0010、传代代数 P1
    await wrapper.find('select[aria-label="默认来源标识"]').setValue('P')
    await wrapper.find('[data-testid="batch-default-host"]').setValue('SMBS0016')
    await wrapper.find('[data-testid="batch-default-initial-host"]').setValue('SMBS0010')
    await wrapper.find('[data-testid="batch-default-passage"]').setValue('P1')

    // 2. 手工追加 3 株噬菌体：第 1 株留空宿主走公共默认，第 2/3 株手动输入不同宿主
    await wrapper.find('[data-testid="manual-original-code"]').setValue('S16 C')
    await wrapper.find('[data-testid="manual-species-cn"]').setValue('沙门氏菌噬菌体')
    await wrapper.find('[data-testid="manual-country"]').setValue('未知')
    await wrapper.find('[data-testid="manual-add-draft-btn"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="manual-original-code"]').setValue('S18 AX')
    await wrapper.find('[data-testid="manual-species-cn"]').setValue('沙门氏菌噬菌体')
    await wrapper.find('[data-testid="manual-optimal-host"]').setValue('SMBS0018')
    await wrapper.find('[data-testid="manual-add-draft-btn"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="manual-original-code"]').setValue('S19 AZ')
    await wrapper.find('[data-testid="manual-species-cn"]').setValue('沙门氏菌噬菌体')
    await wrapper.find('[data-testid="manual-optimal-host"]').setValue('SMBS0019')
    await wrapper.find('[data-testid="manual-initial-host"]').setValue('SMBS0017')
    await wrapper.find('[data-testid="manual-add-draft-btn"]').trigger('click')
    await flushPromises()

    // 断言手工追加已继承批量公共来源标识 P 和初始宿主 SMBS0010
    expect((wrapper.find('[data-testid="plan-source-flag-0"]').element as HTMLSelectElement).value).toBe('P')
    expect((wrapper.find('[data-testid="plan-host-0"]').element as HTMLInputElement).value).toBe('SMBS0016')
    expect((wrapper.find('[data-testid="plan-initial-host-0"]').element as HTMLInputElement).value).toBe('SMBS0010')

    // 3. 在明细表行内修改第 2 株最适宿主为 SMBS0018、清空其初始宿主；第 3 株保持 SMBS0019 / SMBS0017
    await wrapper.find('[data-testid="plan-host-1"]').setValue('SMBS0018')
    await wrapper.find('[data-testid="plan-initial-host-1"]').setValue('')

    // 4. 点击「仅补填缺失项」不应把行内已改好的 SMBS0018/SMBS0019 覆盖回顶部的 SMBS0016
    await wrapper.find('[data-testid="apply-batch-defaults-missing-btn"]').trigger('click')
    await flushPromises()
    expect((wrapper.find('[data-testid="plan-host-0"]').element as HTMLInputElement).value).toBe('SMBS0016')
    expect((wrapper.find('[data-testid="plan-host-1"]').element as HTMLInputElement).value).toBe('SMBS0018')
    expect((wrapper.find('[data-testid="plan-host-2"]').element as HTMLInputElement).value).toBe('SMBS0019')
    expect((wrapper.find('[data-testid="plan-initial-host-2"]').element as HTMLInputElement).value).toBe('SMBS0017')

    // 再次清空第 2 株初始宿主，确认关闭再重开弹窗不会丢失行内修改
    await wrapper.find('[data-testid="plan-initial-host-1"]').setValue('')
    await wrapper.setProps({ open: false })
    await flushPromises()
    await wrapper.setProps({ open: true })
    await flushPromises()
    expect((wrapper.find('[data-testid="plan-host-1"]').element as HTMLInputElement).value).toBe('SMBS0018')
    expect((wrapper.find('[data-testid="plan-host-2"]').element as HTMLInputElement).value).toBe('SMBS0019')
    expect((wrapper.find('[data-testid="plan-initial-host-2"]').element as HTMLInputElement).value).toBe('SMBS0017')

    // 5. 提交保藏：断言每行显式透传独立的 optimal_host_code / initial_host_code / host 且清理旧 metadata
    await wrapper.find('[data-testid="preservation-commit-btn"]').trigger('click')
    await flushPromises()
    const commitReq = mockBridge.commitBiobankPreservation.mock.calls.at(-1)?.[0] as {
      items: Array<{
        optimal_host_code?: string
        initial_host_code?: string
        host?: string
        metadata?: Record<string, unknown>
      }>
    }
    expect(commitReq.items).toHaveLength(3)
    expect(commitReq.items[0]?.optimal_host_code).toBe('SMBS0016')
    expect(commitReq.items[0]?.initial_host_code).toBe('SMBS0010')
    expect(commitReq.items[0]?.host).toBe('SMBS0016')

    expect(commitReq.items[1]?.optimal_host_code).toBe('SMBS0018')
    expect(commitReq.items[1]?.initial_host_code).toBe('')
    expect(commitReq.items[1]?.host).toBe('SMBS0018')
    expect(commitReq.items[1]?.metadata?.optimalHostCode).toBe('SMBS0018')
    expect(commitReq.items[1]?.metadata?.initialHostCode).toBeUndefined()

    expect(commitReq.items[2]?.optimal_host_code).toBe('SMBS0019')
    expect(commitReq.items[2]?.initial_host_code).toBe('SMBS0017')
    expect(commitReq.items[2]?.host).toBe('SMBS0019')
    expect(commitReq.items[2]?.metadata?.optimalHostCode).toBe('SMBS0019')
    expect(commitReq.items[2]?.metadata?.initialHostCode).toBe('SMBS0017')

    // 6. 提交成功清空队列后，顶部公共宿主字段已重置，防止污染下一批次
    expect((wrapper.find('[data-testid="batch-default-host"]').element as HTMLInputElement).value).toBe('')
    expect((wrapper.find('[data-testid="batch-default-initial-host"]').element as HTMLInputElement).value).toBe('')

    wrapper.unmount()
  })
})
