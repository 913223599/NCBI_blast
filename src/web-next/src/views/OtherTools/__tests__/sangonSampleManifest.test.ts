import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const mockShowNotification = vi.fn()

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    extractSangonSequences: vi.fn(),
    save_file: vi.fn(),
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

      // 切换选中第 2 行，预览上方应显示真实失败明细与原因
      await row1!.trigger('click')
      await flushPromises()
      const banner1 = wrapper.find('[data-testid="sangon-sample-gap-banner"]')
      expect(banner1.exists()).toBe(true)
      expect(banner1.text()).toContain('送测 43')
      expect(banner1.text()).toContain('失败 11')
      expect(banner1.text()).toContain('-4')
      expect(banner1.text()).toContain('无信号')

      wrapper.unmount()
    } finally {
      fetchSpy.mockRestore()
    }
  })
})
