import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const mockShowNotification = vi.fn()
const mockSaveFile = vi.fn()
const mockConfirm = vi.fn().mockResolvedValue(false)

const mockBridge = {
  extractSangonSequences: vi.fn(),
  save_file: mockSaveFile,
  open_external_url: vi.fn(),
  translate_text: vi.fn(),
  db_load_all: vi.fn((cb: (res: unknown) => void) => cb(null)),
  sync_event: { connect: vi.fn() },
}

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
  getClientId: () => 'test-client-original-codes',
}))

vi.mock('../../../stores/app', () => ({
  useAppStore: () => ({
    locale: 'zh_CN',
    translations: {},
    translationsLocale: null,
    showNotification: mockShowNotification,
  }),
}))

vi.mock('../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: mockConfirm,
  }),
}))

import BlastResultsTable from '../../../components/blast/BlastResultsTable.vue'
import { useBlastResultHandler } from '../../../composables/useBlastResultHandler'
import { useBlastStore } from '../../../stores/blast'
import { useStrainStore } from '../../../stores/strain'
import {
  buildCsvWithBom,
  ORIGINAL_CODE_HEADER,
  parseOriginalCodesFromClipboard,
} from '../../../utils/originalCodePaste'
import Sangon16SPipelineModule from '../modules/Sangon16SPipelineModule.vue'

describe('原始编号列编辑、多行粘贴、导出与入库直拉契约', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockBridge.extractSangonSequences.mockResolvedValue({
      sequences: { '-1': 'ATGC', '-2': 'GGCC', '-3': 'TTAA' },
    })
  })

  it('1. 剪贴板多行解析与 CSV BOM 导出工具正确处理首列与引号转义', () => {
    expect(parseOriginalCodesFromClipboard('0105G-1\t维氏气单胞菌\r\n0105G-2\t其他\r\n\r\n')).toEqual([
      '0105G-1',
      '0105G-2',
    ])
    const csv = buildCsvWithBom(
      [ORIGINAL_CODE_HEADER, '查询序列', '详细标题'],
      [{ [ORIGINAL_CODE_HEADER]: '0105G-1', 查询序列: '-1', 详细标题: 'Aeromonas, "type"' }],
    )
    expect(csv.startsWith('\uFEFF')).toBe(true)
    const lines = csv.slice(1).split('\n')
    expect(lines[0]).toBe('"原始编号","查询序列","详细标题"')
    expect(lines[1]).toBe('"0105G-1","-1","Aeromonas, ""type"""')
  })

  it('2. 生工 16S 支持旧 11 列自动补原编号列、单行/Excel 多行粘贴持久化、导出 CSV、入库直拉与按原编号回标', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/strain/catalog', component: { template: '<div />' } },
      ],
    })

    const strain = useStrainStore()
    strain.records = [
      {
        id: 'rec_1',
        name: '维氏气单胞菌',
        accession: 'NR_118947.1',
        species: 'Aeromonas veronii',
        strain: '0105G-2',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '水体',
        host: '',
        country: '浙江舟山',
        collectionDate: '2026-12-08',
        metadata: { originalCode: '0105G-2', boxCode: 'AERO-AA' },
        freezerId: 'f_1',
        shelfId: 's_1',
        cabinetId: 'c_1',
        drawerId: 'd_1',
        boxId: 'bx_1',
        position: 'AERO-AA-01~03',
        sampleCode: 'AERO0001',
        addedAt: '2026-12-08T00:00:00Z',
      },
    ]

    const savedPayloads: Array<Record<string, string>> = []
    let failNextOriginalSave = false
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url.includes('/order/order_dir_1/original_codes')) {
        if (failNextOriginalSave) {
          failNextOriginalSave = false
          return Promise.resolve(
            new Response(JSON.stringify({ detail: '模拟磁盘忙写失败' }), {
              status: 500,
              headers: { 'Content-Type': 'application/json' },
            }),
          )
        }
        const body = JSON.parse(String(init?.body || '{}')) as { original_codes?: Record<string, string> }
        savedPayloads.push(body.original_codes || {})
        return Promise.resolve(
          new Response(
            JSON.stringify({ status: 'success', updated_count: Object.keys(body.original_codes || {}).length }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/order/order_dir_1/results')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              headers: ['查询序列', '鉴定物种(中文翻译)', '原始鉴定物种(拉丁文)', '访问号'],
              rows: [
                { 查询序列: '-1', '鉴定物种(中文翻译)': '维氏气单胞菌', '原始鉴定物种(拉丁文)': 'Aeromonas veronii', 访问号: 'NR_118947.1' },
                { 查询序列: '-2', '鉴定物种(中文翻译)': '维氏气单胞菌', '原始鉴定物种(拉丁文)': 'Aeromonas veronii', 访问号: 'NR_118947.1' },
                { 查询序列: '-3', '鉴定物种(中文翻译)': '大肠埃希菌', '原始鉴定物种(拉丁文)': 'Escherichia coli', 访问号: 'NR_024570.1' },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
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
                  order_no: '2140619872',
                  status: 'completed',
                  has_result_csv: true,
                  zip_count: 1,
                  consensus_fasta_count: 3,
                  ab1_count: 3,
                  blast_report_count: 3,
                  total_samples: 3,
                  with_hits: 3,
                  no_hits: 0,
                  order_path: 'D:/sangon/order_dir_1',
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }))
    })

    try {
      const wrapper = mount(Sangon16SPipelineModule, {
        attachTo: document.body,
        global: { plugins: [router] },
      })
      await flushPromises()

      // 首列自动呈现“原始编号”输入列
      const headerTexts = wrapper.findAll('.csv-table thead th').map((th) => th.text())
      expect(headerTexts).toContain('原始编号')
      expect(headerTexts.indexOf('原始编号')).toBeLessThan(headerTexts.indexOf('查询序列'))

      const input0 = wrapper.find('[data-testid="sangon-original-code-input-0"]')
      const input1 = wrapper.find('[data-testid="sangon-original-code-input-1"]')
      expect(input0.exists()).toBe(true)

      // 方向键支持在原始编号列上下切换填写单元格
      ;(input0.element as HTMLInputElement).focus()
      expect(document.activeElement).toBe(input0.element)
      await input0.trigger('keydown', { key: 'ArrowDown' })
      expect(document.activeElement).toBe(input1.element)
      await input1.trigger('keydown', { key: 'ArrowUp' })
      expect(document.activeElement).toBe(input0.element)

      // 从第 0 行模拟从 Excel 粘贴两行原编号
      await input0.trigger('paste', {
        clipboardData: {
          getData: () => '0105G-1\r\n0105G-2\r\n',
        },
      })
      await flushPromises()

      expect((input0.element as HTMLInputElement).value).toBe('0105G-1')
      expect((input1.element as HTMLInputElement).value).toBe('0105G-2')
      expect(savedPayloads.length).toBeGreaterThanOrEqual(1)
      expect(savedPayloads[savedPayloads.length - 1]).toEqual({
        '-1': '0105G-1',
        '-2': '0105G-2',
        '-3': '',
      })

      // 自动保存模式不再在右侧工具栏弹出闪烁的“保存原编号”按钮，而是在标题区显示静默已保存状态
      expect(wrapper.find('[data-testid="sangon-save-original-codes-btn"]').exists()).toBe(false)
      const statusBadge = wrapper.find('[data-testid="sangon-original-codes-save-status"]')
      expect(statusBadge.exists()).toBe(true)
      expect(statusBadge.text()).toContain('已自动保存')

      // 模拟一次保存失败并失焦，应显示重试入口，点击可重试成功
      failNextOriginalSave = true
      await input0.setValue('0105G-1B')
      await input0.trigger('blur')
      await flushPromises()
      const retryBtn = wrapper.find('[data-testid="sangon-retry-save-original-codes-btn"]')
      expect(retryBtn.exists()).toBe(true)
      await retryBtn.trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="sangon-retry-save-original-codes-btn"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="sangon-original-codes-save-status"]').text()).toContain('已自动保存')
      await input0.setValue('0105G-1')
      await input0.trigger('blur')
      await flushPromises()

      // 填入 0105G-2 后，第 1 行实时匹配到库存 AERO0001 回标已保藏
      const badge1 = wrapper.find('[data-testid="sangon-preserved-badge-1"]')
      expect(badge1.exists()).toBe(true)
      expect(badge1.text()).toContain('已保藏 · AERO0001')

      // 导出 CSV 前可带出已填原编号
      await wrapper.find('[data-testid="sangon-export-csv-btn"]').trigger('click')
      await flushPromises()
      expect(mockSaveFile).toHaveBeenCalledTimes(1)
      const [exportedCsv, exportedFilename] = mockSaveFile.mock.calls[0] ?? []
      expect(String(exportedFilename)).toContain('2140619872')
      expect(String(exportedCsv).startsWith('\uFEFF')).toBe(true)
      expect(String(exportedCsv)).toContain('"原始编号","查询序列"')
      expect(String(exportedCsv)).toContain('"0105G-1","-1"')

      // 勾选第 0 行（有原编号）与第 2 行（未填原编号）送去保藏
      await wrapper.find('[data-testid="sangon-result-check-0"]').setValue(true)
      await wrapper.find('[data-testid="sangon-result-check-2"]').setValue(true)
      await wrapper.find('[data-testid="sangon-batch-preserve-btn"]').trigger('click')
      await flushPromises()

      expect(strain.preservationQueue).toHaveLength(2)
      expect(strain.preservationQueue[0]?.original_code).toBe('0105G-1')
      expect(strain.preservationQueue[1]?.original_code).toBe('')
      wrapper.unmount()
    } finally {
      fetchSpy.mockRestore()
    }
  })

  it('3. 常规 BLAST 结果表支持原编号单行输入、多行粘贴、导出 CSV 与入库直拉', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/strain/catalog', component: { template: '<div />' } },
      ],
    })

    const blast = useBlastStore()
    const strain = useStrainStore()
    blast.results = [
      {
        queryTitle: '-1',
        speciesName: 'Aeromonas veronii',
        translatedName: '维氏气单胞菌',
        genusStrain: '',
        geneSource: '16S',
        seqType: 'rRNA',
        host: '',
        alignLen: '1400',
        identity: 99.6,
        evalue: '0.0',
        accession: 'NR_118947.1',
        hitTitle: 'Aeromonas veronii 16S',
        rawSequence: 'ATGC',
      },
      {
        queryTitle: '-2',
        speciesName: 'Escherichia coli',
        translatedName: '大肠埃希菌',
        genusStrain: '',
        geneSource: '16S',
        seqType: 'rRNA',
        host: '',
        alignLen: '1400',
        identity: 99.1,
        evalue: '0.0',
        accession: 'NR_024570.1',
        hitTitle: 'Escherichia coli 16S',
        rawSequence: 'TTAA',
      },
    ]

    const Host = defineComponent({
      components: { BlastResultsTable },
      setup() {
        const { exportResults } = useBlastResultHandler()
        return { exportResults }
      },
      template: '<BlastResultsTable :is-translating="false" @export-results="exportResults" />',
    })

    const wrapper = mount(Host, { attachTo: document.body, global: { plugins: [router] } })
    const input0 = wrapper.find('[data-testid="blast-original-code-input-0"]')
    const input1 = wrapper.find('[data-testid="blast-original-code-input-1"]')
    expect(input0.exists()).toBe(true)

    ;(input0.element as HTMLInputElement).focus()
    expect(document.activeElement).toBe(input0.element)
    await input0.trigger('keydown', { key: 'ArrowDown' })
    expect(document.activeElement).toBe(input1.element)
    await input1.trigger('keydown', { key: 'ArrowUp' })
    expect(document.activeElement).toBe(input0.element)

    await input0.trigger('paste', {
      clipboardData: {
        getData: () => '0106G-1\n0106G-2\n',
      },
    })
    await flushPromises()
    expect(blast.results[0]?.originalCode).toBe('0106G-1')
    expect((input1.element as HTMLInputElement).value).toBe('0106G-2')

    await wrapper.find('.btn-export').trigger('click')
    await flushPromises()
    expect(mockSaveFile).toHaveBeenCalledTimes(1)
    const [blastCsv] = mockSaveFile.mock.calls[0] ?? []
    expect(String(blastCsv).split('\n')[0]).toContain('原始编号,查询序列,')
    expect(String(blastCsv)).toContain('"0106G-1","-1",')

    await wrapper.find('[data-testid="blast-row-check-0"]').setValue(true)
    await wrapper.find('[data-testid="blast-batch-preserve-btn"]').trigger('click')
    await flushPromises()

    expect(strain.preservationQueue).toHaveLength(1)
    expect(strain.preservationQueue[0]?.original_code).toBe('0106G-1')
    wrapper.unmount()
  })
})
