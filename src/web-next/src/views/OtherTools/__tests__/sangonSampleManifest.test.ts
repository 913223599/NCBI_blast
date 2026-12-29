import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const mockShowNotification = vi.fn()
const mockSaveFile = vi.fn()

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    extractSangonSequences: vi.fn(),
    save_file: mockSaveFile,
    open_external_url: vi.fn(),
    translate_text: vi.fn(),
    db_load_all: vi.fn((cb: (res: unknown) => void) => cb(null)),
    sync_event: { connect: vi.fn() },
  }),
  onEvent: () => () => {},
  getClientId: () => 'test-client-sangon-manifest',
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
    confirm: vi.fn().mockResolvedValue(false),
  }),
}))

import Sangon16SPipelineModule from '../modules/Sangon16SPipelineModule.vue'

describe('生工 16S 失败与缺失样本展示与明细同步契约', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('订单表展示真实失败数与疑似缺号徽章，结果预览上方呈现摘要条且可触发同步', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    })

    const syncCalls: Array<Record<string, unknown>> = []
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url.includes('/sangon_16s/sync_manifests')) {
        syncCalls.push(JSON.parse(String(init?.body || '{}')) as Record<string, unknown>)
        return Promise.resolve(
          new Response(
            JSON.stringify({
              status: 'started',
              runtime: { running: false, progress: 100, current_stage: 'completed', last_message: '已同步', logs: [] },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/order/') && url.includes('/results')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              headers: ['原始编号', '查询序列', '鉴定物种(中文翻译)', '原始鉴定物种(拉丁文)', '访问号'],
              rows: [
                { 原始编号: '', 查询序列: '-3', '鉴定物种(中文翻译)': '特耶恩贝格不动杆菌', '原始鉴定物种(拉丁文)': 'Acinetobacter tjernbergiae', 访问号: 'NR_1' },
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
              sangon_auth: {
                account: 'tester',
                password_ready: true,
                password_masked: 't***r',
                password_file: '.sangon_auth',
                auto_confirm_fee: true,
              },
              orders: [
                {
                  dir_name: '20261106_2140619871',
                  order_date: '20261106',
                  order_no: '2140619871',
                  order_path: 'D:/sangon/20261106_2140619871',
                  status: 'completed',
                  zip_count: 1,
                  zip_files: [],
                  raw_file_count: 39,
                  consensus_fasta_count: 3,
                  ab1_count: 3,
                  blast_task_id: '20261106_2140619871_16s',
                  blast_report_count: 3,
                  has_result_csv: true,
                  result_csv_path: 'D:/sangon/20261106_2140619871/BLAST结果/16S鉴定结果.csv',
                  result_mtime: '2026-11-12 11:19:36',
                  total_samples: 3,
                  with_hits: 3,
                  no_hits: 0,
                  download_url: 'http://store.sangon.com/cxOrderDetail?cxOrderDetail.cxOrderID=CX1',
                  sample_manifest_source: 'inferred_gap',
                  submitted_total: 0,
                  succeeded_count: 3,
                  failed_count: 0,
                  pending_count: 0,
                  missing_count: 7,
                  missing_sample_nos: ['-1', '-2', '-4', '-5', '-6', '-7', '-8'],
                  failed_samples: [],
                  expected_sample_span: 10,
                },
                {
                  dir_name: '20261104_2140618818',
                  order_date: '20261104',
                  order_no: '2140618818',
                  order_path: 'D:/sangon/20261104_2140618818',
                  status: 'completed',
                  zip_count: 1,
                  zip_files: [],
                  raw_file_count: 416,
                  consensus_fasta_count: 32,
                  ab1_count: 32,
                  blast_task_id: '20261104_2140618818_16s',
                  blast_report_count: 32,
                  has_result_csv: true,
                  result_csv_path: 'D:/sangon/20261104_2140618818/BLAST结果/16S鉴定结果.csv',
                  result_mtime: '2026-11-11 23:52:32',
                  total_samples: 32,
                  with_hits: 28,
                  no_hits: 4,
                  download_url: 'http://store.sangon.com/cxOrderDetail?cxOrderDetail.cxOrderID=CX2',
                  sample_manifest_source: 'order_page',
                  manifest_synced_at: '2026-12-25 11:30:00',
                  submitted_total: 43,
                  succeeded_count: 32,
                  failed_count: 11,
                  pending_count: 0,
                  missing_count: 0,
                  missing_sample_nos: [],
                  failed_samples: [
                    { sample_no: '-4', status: 'failed', status_text: '测序失败', reason: '无信号' },
                    { sample_no: '-6', status: 'failed', status_text: '反应中止', reason: '套峰' },
                  ],
                  expected_sample_span: 0,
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

      // 顶部统计不显示“疑似缺号”，仅保留真实生工失败计数
      const metricsText = wrapper.find('.metrics-row').text()
      expect(metricsText).not.toContain('疑似缺号')
      expect(metricsText).toContain('生工失败 11')

      // 第 1 行：本地推断疑似缺号
      const row0 = wrapper.findAll('.data-table tbody tr')[0]
      expect(row0?.text()).toContain('缺号 7')

      // 第 2 行：已同步真实明细
      const row1 = wrapper.findAll('.data-table tbody tr')[1]
      expect(row1?.text()).toContain('32 / 43')
      expect(row1?.text()).toContain('失败 11')

      // 对缺号订单点击“更多 -> 重新运行比对（重下数据）”应走 /download_orders 并传 force_redownload + auto_run_blast + force_reblast
      const downloadCalls: Array<Record<string, unknown>> = []
      const origImpl = fetchSpy.getMockImplementation()!
      fetchSpy.mockImplementation((input, init) => {
        const url = String(input)
        if (url.includes('/sangon_16s/download_orders')) {
          downloadCalls.push(JSON.parse(String(init?.body || '{}')) as Record<string, unknown>)
          return Promise.resolve(
            new Response(
              JSON.stringify({
                status: 'started',
                runtime: { running: false, progress: 100, current_stage: 'completed', last_message: '重下完成', logs: [] },
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }
        return origImpl(input, init)
      })
      const moreTrigger0 = row0!.findAll('button').find((b) => b.text().includes('更多'))
      expect(moreTrigger0).toBeTruthy()
      await moreTrigger0!.trigger('click')
      await flushPromises()
      const rerunBtn = Array.from(document.body.querySelectorAll('.pm-panel .menu-item')).find((b) =>
        (b.textContent || '').includes('重新下载并比对'),
      ) as HTMLButtonElement | undefined
      expect(rerunBtn).toBeTruthy()
      rerunBtn!.click()
      await flushPromises()
      expect(downloadCalls).toHaveLength(1)
      expect(downloadCalls[0]).toMatchObject({
        order_names: ['20261106_2140619871'],
        auto_run_blast: true,
        force_reblast: true,
        force_redownload: true,
      })

      // 默认选中第 1 行，预览上方应显示疑似缺号摘要条并可点击同步
      const banner0 = wrapper.find('[data-testid="sangon-sample-gap-banner"]')
      expect(banner0.exists()).toBe(true)
      expect(banner0.text()).toContain('疑似缺号')
      expect(banner0.text()).toContain('-1')
      expect(banner0.text()).toContain('-8')

      const syncBtn = wrapper.find('[data-testid="sangon-sync-manifest-btn"]')
      expect(syncBtn.exists()).toBe(true)
      await syncBtn.trigger('click')
      await flushPromises()
      expect(syncCalls).toHaveLength(1)
      expect(syncCalls[0]?.order_names).toEqual(['20261106_2140619871'])

      // 切换选中第 2 行，预览上方应显示真实失败明细与原因，且失败样本混排进结果表格
      await row1!.trigger('click')
      await flushPromises()
      const banner1 = wrapper.find('[data-testid="sangon-sample-gap-banner"]')
      expect(banner1.exists()).toBe(true)
      expect(banner1.text()).toContain('送测 43')
      expect(banner1.text()).toContain('失败 11')
      expect(banner1.text()).toContain('-4')
      expect(banner1.text()).toContain('无信号')

      // 结果表格应按 -3, -4, -6 顺序包含 2 个失败占位行
      const resultRowsEls = wrapper.findAll('.csv-table tbody tr')
      expect(resultRowsEls).toHaveLength(3)
      expect(resultRowsEls[0]!.text()).toContain('-3')
      expect(resultRowsEls[1]!.text()).toContain('-4')
      expect(resultRowsEls[1]!.text()).toContain('无信号')
      expect(resultRowsEls[2]!.text()).toContain('-6')
      expect(resultRowsEls[2]!.text()).toContain('套峰')

      // 失败行禁用送去保藏勾选，选未保藏时跳过失败行
      const check0 = wrapper.find('[data-testid="sangon-result-check-0"]').element as HTMLInputElement
      const check1 = wrapper.find('[data-testid="sangon-result-check-1"]').element as HTMLInputElement
      const check2 = wrapper.find('[data-testid="sangon-result-check-2"]').element as HTMLInputElement
      expect(check0.disabled).toBe(false)
      expect(check1.disabled).toBe(true)
      expect(check2.disabled).toBe(true)
      await wrapper.find('[data-testid="sangon-quick-unpreserved-btn"]').trigger('click')
      expect(check0.checked).toBe(true)
      expect(check1.checked).toBe(false)
      expect(check2.checked).toBe(false)

      // 失败行支持从 Excel 连续粘贴原编号并保存至后端（含 -4/-6）
      const savedOriginalPayloads: Array<Record<string, string>> = []
      const prevImpl = fetchSpy.getMockImplementation()!
      fetchSpy.mockImplementation((input, init) => {
        const url = String(input)
        if (url.includes('/original_codes')) {
          const body = JSON.parse(String(init?.body || '{}')) as { original_codes?: Record<string, string> }
          savedOriginalPayloads.push(body.original_codes || {})
          return Promise.resolve(
            new Response(JSON.stringify({ status: 'success', updated_count: 3 }), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
          )
        }
        return prevImpl(input, init)
      })
      const origInput0 = wrapper.find('[data-testid="sangon-original-code-input-0"]')
      await origInput0.trigger('paste', {
        clipboardData: { getData: () => 'S003\r\nS004\r\nS006\r\n' },
      })
      await flushPromises()
      expect((wrapper.find('[data-testid="sangon-original-code-input-1"]').element as HTMLInputElement).value).toBe('S004')
      expect(savedOriginalPayloads[savedOriginalPayloads.length - 1]).toEqual({
        '-3': 'S003',
        '-4': 'S004',
        '-6': 'S006',
      })

      // 导出 CSV 应包含失败行与原因
      await wrapper.find('[data-testid="sangon-export-csv-btn"]').trigger('click')
      await flushPromises()
      expect(mockSaveFile).toHaveBeenCalledTimes(1)
      const [exportedCsv] = mockSaveFile.mock.calls[0] ?? []
      expect(String(exportedCsv)).toContain('"S004","-4","无信号"')
      expect(String(exportedCsv)).toContain('"S006","-6","套峰"')

      // 当后端自动化 CSV 已自带失败行时，前端不得重复插入且仍应识别失败行并禁用勾选
      const prevImpl2 = fetchSpy.getMockImplementation()!
      fetchSpy.mockImplementation((input, init) => {
        const url = String(input)
        if (url.includes('/order/20261104_2140618818/results')) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                headers: ['原始编号', '查询序列', '鉴定物种(中文翻译)', '原始鉴定物种(拉丁文)', '访问号'],
                rows: [
                  { 原始编号: 'S003', 查询序列: '-3', '鉴定物种(中文翻译)': '特耶恩贝格不动杆菌', '原始鉴定物种(拉丁文)': 'Acinetobacter tjernbergiae', 访问号: 'NR_1' },
                  { 原始编号: 'S004', 查询序列: '-4', '鉴定物种(中文翻译)': '无信号', '原始鉴定物种(拉丁文)': '测序失败', 访问号: '-' },
                  { 原始编号: 'S006', 查询序列: '-6', '鉴定物种(中文翻译)': '套峰', '原始鉴定物种(拉丁文)': '测序失败', 访问号: '-' },
                ],
                sample_manifest_source: 'order_page',
                failed_samples: [
                  { sample_no: '-4', status: 'failed', status_text: '测序失败', reason: '无信号', original_code: 'S004' },
                  { sample_no: '-6', status: 'failed', status_text: '反应中止', reason: '套峰', original_code: 'S006' },
                ],
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }
        return prevImpl2(input, init)
      })
      await row0!.trigger('click')
      await flushPromises()
      await row1!.trigger('click')
      await flushPromises()
      expect(wrapper.findAll('.csv-table tbody tr')).toHaveLength(3)
      expect((wrapper.find('[data-testid="sangon-result-check-1"]').element as HTMLInputElement).disabled).toBe(true)
      expect((wrapper.find('[data-testid="sangon-result-check-2"]').element as HTMLInputElement).disabled).toBe(true)

      wrapper.unmount()
    } finally {
      fetchSpy.mockRestore()
    }
  })

  it('无本地链接的缺号订单仍显示同步明细入口，顶部菜单严格遵循勾选订单列表', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    })

    const syncCalls: Array<Record<string, unknown>> = []
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url.includes('/sangon_16s/sync_manifests')) {
        syncCalls.push(JSON.parse(String(init?.body || '{}')) as Record<string, unknown>)
        return Promise.resolve(
          new Response(
            JSON.stringify({
              status: 'started',
              runtime: { running: false, progress: 100, current_stage: 'completed', last_message: '已同步', logs: [] },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/order/') && url.includes('/results')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              headers: ['原始编号', '查询序列', '鉴定物种(中文翻译)', '原始鉴定物种(拉丁文)', '访问号'],
              rows: [
                { 原始编号: '', 查询序列: '-2', '鉴定物种(中文翻译)': '维氏气单胞菌', '原始鉴定物种(拉丁文)': 'Aeromonas veronii', 访问号: 'NR_1' },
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
              sangon_auth: {
                account: 'tester',
                password_ready: true,
                password_masked: 't***r',
                password_file: '.sangon_auth',
                auto_confirm_fee: true,
              },
              orders: [
                {
                  dir_name: '20261030_2140616649',
                  order_date: '20261030',
                  order_no: '2140616649',
                  order_path: 'D:/sangon/20261030_2140616649',
                  status: 'completed',
                  zip_count: 1,
                  zip_files: [],
                  raw_file_count: 53,
                  consensus_fasta_count: 53,
                  ab1_count: 53,
                  blast_task_id: '20261030_2140616649_16s',
                  blast_report_count: 53,
                  has_result_csv: true,
                  result_csv_path: 'D:/sangon/20261030_2140616649/BLAST结果/16S鉴定结果.csv',
                  result_mtime: '2026-11-12 11:20:02',
                  total_samples: 53,
                  with_hits: 52,
                  no_hits: 1,
                  download_url: '',
                  cx_order_id: '',
                  sample_manifest_source: 'inferred_gap',
                  submitted_total: 0,
                  succeeded_count: 53,
                  failed_count: 0,
                  pending_count: 0,
                  missing_count: 16,
                  missing_sample_nos: ['-1', '-4'],
                  failed_samples: [],
                  expected_sample_span: 69,
                },
                {
                  dir_name: '20261031_2140616642',
                  order_date: '20261031',
                  order_no: '2140616642',
                  order_path: 'D:/sangon/20261031_2140616642',
                  status: 'completed',
                  zip_count: 1,
                  zip_files: [],
                  raw_file_count: 63,
                  consensus_fasta_count: 63,
                  ab1_count: 63,
                  blast_task_id: '20261031_2140616642_16s',
                  blast_report_count: 63,
                  has_result_csv: true,
                  result_csv_path: 'D:/sangon/20261031_2140616642/BLAST结果/16S鉴定结果.csv',
                  result_mtime: '2026-11-12 11:19:50',
                  total_samples: 63,
                  with_hits: 56,
                  no_hits: 7,
                  download_url: '',
                  cx_order_id: '',
                  sample_manifest_source: 'inferred_gap',
                  submitted_total: 0,
                  succeeded_count: 63,
                  failed_count: 0,
                  pending_count: 0,
                  missing_count: 7,
                  missing_sample_nos: ['-1'],
                  failed_samples: [],
                  expected_sample_span: 70,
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

      // 缺号但无本地链接时，横幅仍应渲染“同步生工明细”按钮
      const bannerSyncBtn = wrapper.find('[data-testid="sangon-sync-manifest-btn"]')
      expect(bannerSyncBtn.exists()).toBe(true)
      await bannerSyncBtn.trigger('click')
      await flushPromises()
      expect(syncCalls[0]?.order_names).toEqual(['20261030_2140616649'])

      // 行尾“更多”菜单无本地链接也应显示“同步订单样本明细”
      const row0 = wrapper.findAll('.data-table tbody tr')[0]!
      const rowMoreBtn = row0.findAll('button').find((b) => b.text().includes('更多'))!
      await rowMoreBtn.trigger('click')
      await flushPromises()
      const rowSyncItem = Array.from(document.body.querySelectorAll('.pm-panel .menu-item')).find((b) =>
        (b.textContent || '').includes('同步订单样本明细'),
      )
      expect(rowSyncItem).toBeTruthy()
      await rowMoreBtn.trigger('click')
      await flushPromises()

      // 勾选第 2 个订单后，顶部“更多与设置”应只同步所选 1 个订单
      const row1Checkbox = wrapper.findAll('.data-table tbody tr')[1]!.find('input[type="checkbox"]')
      await row1Checkbox.setValue(true)
      await flushPromises()

      const topMoreBtn = wrapper.findAll('button').find((b) => b.text().includes('更多与设置'))!
      await topMoreBtn.trigger('click')
      await flushPromises()
      const bulkBtn = document.body.querySelector('[data-testid="sangon-bulk-sync-manifest-btn"]') as HTMLButtonElement | null
      expect(bulkBtn).toBeTruthy()
      expect(bulkBtn!.textContent).toContain('同步所选订单明细 (1)')
      bulkBtn!.click()
      await flushPromises()
      expect(syncCalls[1]?.order_names).toEqual(['20261031_2140616642'])

      // 取消勾选后应显示“同步全部订单明细（核实失败样本）”并传空数组
      await row1Checkbox.setValue(false)
      await flushPromises()
      await topMoreBtn.trigger('click')
      await flushPromises()
      const bulkAllBtn = document.body.querySelector('[data-testid="sangon-bulk-sync-manifest-btn"]') as HTMLButtonElement | null
      expect(bulkAllBtn).toBeTruthy()
      expect(bulkAllBtn!.textContent).toContain('同步全部订单明细（核实失败样本）')
      bulkAllBtn!.click()
      await flushPromises()
      expect(syncCalls[2]?.order_names).toEqual([])

      wrapper.unmount()
    } finally {
      fetchSpy.mockRestore()
    }
  })
})
