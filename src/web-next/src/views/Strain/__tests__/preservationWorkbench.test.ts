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
    expect((wrapper.find('[data-testid="claim-confirm-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    await wrapper.find('[data-testid="claim-preview-btn"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="claim-preview-panel"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('预计认领株数：5 株')
    expect(wrapper.text()).toContain('5 株 / 15 孔')
    expect((wrapper.find('[data-testid="claim-confirm-btn"]').element as HTMLButtonElement).disabled).toBe(false)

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
})
