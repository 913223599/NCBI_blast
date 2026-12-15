import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const mockShowNotification = vi.fn()
const mockConfirm = vi.fn().mockResolvedValue(false)

const mockBridge = {
  extractSangonSequences: vi.fn(),
  save_file: vi.fn(),
  open_external_url: vi.fn(),
  translate_text: vi.fn(),
  db_load_all: vi.fn((cb: (res: unknown) => void) => cb(null)),
  sync_event: { connect: vi.fn() },
}

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
  getClientId: () => 'test-client-sangon-mail-config',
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

import Sangon16SPipelineModule from '../modules/Sangon16SPipelineModule.vue'

function createJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('生工 16S 原地邮箱配置弹窗与缺配置自动引导', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  function createTestRouter() {
    return createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/strain/catalog', component: { template: '<div />' } },
      ],
    })
  }

  it('1. 生工 16S 页面可直接配置完整收件/发件邮箱与授权码，并保留原有邮件流水线目录和白名单配置', async () => {
    const configPayloads: Array<Record<string, unknown>> = []
    const authPayloads: Array<Record<string, unknown>> = []

    let mailConfigState: Record<string, unknown> = {
      imap_server: 'imap.qq.com',
      imap_port: 993,
      account: '',
      sender_whitelist: ['lab-sender@example.com'],
      subject_keywords: ['拼接'],
      attachment_exts: ['.fasta', '.fa'],
      max_attach_size_mb: 200,
      since_days: 14,
      download_dir: 'D:/custom/email_downloads',
      mark_seen: false,
      smtp_server: 'smtp.qq.com',
      smtp_port: 465,
      smtp_account: '',
      smtp_display_name: '实验室测序服务',
      reply_to: 'reply@example.com',
      send_dir: 'D:/custom/email_sends',
    }
    let mailAuthState = {
      imap_ready: false,
      imap_masked: '',
      imap_file: 'F:/work/.mail_auth',
      smtp_ready: false,
      smtp_masked: '',
      smtp_file: 'F:/work/.mail_smtp_auth',
      smtp_separate: false,
    }

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url.includes('/api/other_tools/sangon_16s/overview')) {
        return Promise.resolve(
          createJsonResponse({
            status: 'success',
            sangon_root: 'D:/测序数据/生工16s',
            downloads_dir: 'C:/Users/Test/Downloads',
            root_exists: true,
            db_16s_ready: true,
            orders: [],
            download_candidates: [],
            runtime: { running: false, progress: 0, logs: [] },
          }),
        )
      }
      if (url.includes('/api/other_tools/mail_pipeline/overview')) {
        return Promise.resolve(
          createJsonResponse({
            status: 'success',
            config: mailConfigState,
            auth: mailAuthState,
          }),
        )
      }
      if (url.includes('/api/other_tools/mail_pipeline/config')) {
        const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        configPayloads.push(body)
        mailConfigState = { ...mailConfigState, ...body }
        return Promise.resolve(createJsonResponse({ status: 'success', config: mailConfigState, migrations: [] }))
      }
      if (url.includes('/api/other_tools/mail_pipeline/auth')) {
        const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        authPayloads.push(body)
        if (typeof body.imap_auth_code === 'string' && body.imap_auth_code.trim()) {
          mailAuthState = {
            ...mailAuthState,
            imap_ready: true,
            imap_masked: 'ab********99',
            smtp_ready: true,
            smtp_masked: 'ab********99',
          }
        }
        return Promise.resolve(createJsonResponse({ status: 'success', auth: mailAuthState }))
      }
      return Promise.resolve(createJsonResponse({ status: 'success' }))
    })

    const router = createTestRouter()
    const wrapper = mount(Sangon16SPipelineModule, {
      global: { plugins: [router], stubs: { teleport: true } },
    })
    await flushPromises()

    // 打开「更多与设置」菜单并点击「邮箱配置」
    const moreBtn = wrapper.findAll('button').find((b) => b.text().includes('更多与设置'))
    expect(moreBtn).toBeTruthy()
    await moreBtn!.trigger('click')
    await flushPromises()

    const mailCfgMenuItem = wrapper.findAll('button').find((b) => b.text().includes('邮箱配置'))
    expect(mailCfgMenuItem).toBeTruthy()
    expect(mailCfgMenuItem!.text()).toContain('未配置')
    await mailCfgMenuItem!.trigger('click')
    await flushPromises()

    // 原地打开了原生 <dialog> 邮箱配置弹窗（未加冗余 role/aria-modal）
    const dialogEl = wrapper.find('dialog.mail-config-dialog')
    expect(dialogEl.exists()).toBe(true)
    expect(dialogEl.attributes('open')).toBeDefined()
    expect(dialogEl.attributes('role')).toBeUndefined()
    expect(dialogEl.attributes('aria-modal')).toBeUndefined()

    // 填写收件邮箱账号与授权码，不单独填发件账号时自动同步为收件账号
    await dialogEl.find('input[name="mail-account"]').setValue('researcher@qq.com')
    await dialogEl.find('input[name="imap-auth-code"]').setValue('auth-code-9999')
    await dialogEl.find('form').trigger('submit')
    await flushPromises()

    expect(configPayloads).toHaveLength(1)
    expect(configPayloads[0]).toMatchObject({
      account: 'researcher@qq.com',
      smtp_account: 'researcher@qq.com',
      imap_server: 'imap.qq.com',
      imap_port: 993,
      sender_whitelist: ['lab-sender@example.com'],
      download_dir: 'D:/custom/email_downloads',
      send_dir: 'D:/custom/email_sends',
      since_days: 14,
      migrate: false,
    })
    expect(authPayloads).toHaveLength(1)
    expect(authPayloads[0]).toEqual({
      imap_auth_code: 'auth-code-9999',
      smtp_auth_code: null,
    })

    // 保存后弹窗关闭，菜单已展示当前邮箱账号
    expect(dialogEl.attributes('open')).toBeUndefined()
    fetchSpy.mockRestore()
    wrapper.unmount()
  })

  it('2. 点击检查新订单遇到缺少邮箱配置错误时，自动原地弹出邮箱配置并在保存后自动重试扫描', async () => {
    let scanCalls = 0
    let configuredAccount = ''

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url.includes('/api/other_tools/sangon_16s/overview')) {
        return Promise.resolve(
          createJsonResponse({
            status: 'success',
            sangon_root: 'D:/测序数据/生工16s',
            downloads_dir: 'C:/Users/Test/Downloads',
            root_exists: true,
            db_16s_ready: true,
            orders: [],
            download_candidates: [],
            runtime: { running: false, progress: 0, logs: [] },
          }),
        )
      }
      if (url.includes('/api/other_tools/mail_pipeline/overview')) {
        return Promise.resolve(
          createJsonResponse({
            status: 'success',
            config: {
              imap_server: 'imap.qq.com',
              imap_port: 993,
              account: configuredAccount,
              smtp_server: 'smtp.qq.com',
              smtp_port: 465,
              smtp_account: configuredAccount,
              download_dir: 'results/email_downloads',
              send_dir: 'results/email_sends',
            },
            auth: {
              imap_ready: Boolean(configuredAccount),
              imap_masked: configuredAccount ? 'ab****99' : '',
              imap_file: '.mail_auth',
            },
          }),
        )
      }
      if (url.includes('/api/other_tools/sangon_16s/scan_mail')) {
        scanCalls += 1
        if (!configuredAccount) {
          return Promise.resolve(
            createJsonResponse(
              { detail: '未配置收件邮箱账号：请在当前页面的「邮箱配置」中填写收件账号并保存。' },
              400,
            ),
          )
        }
        return Promise.resolve(
          createJsonResponse({
            status: 'success',
            mails: [],
            created_dirs: [],
            existing_count: 2,
          }),
        )
      }
      if (url.includes('/api/other_tools/mail_pipeline/config')) {
        const body = JSON.parse(String(init?.body || '{}')) as { account?: string }
        configuredAccount = body.account || ''
        return Promise.resolve(createJsonResponse({ status: 'success', config: body, migrations: [] }))
      }
      if (url.includes('/api/other_tools/mail_pipeline/auth')) {
        return Promise.resolve(
          createJsonResponse({
            status: 'success',
            auth: { imap_ready: true, imap_masked: 'ab****99', imap_file: '.mail_auth' },
          }),
        )
      }
      return Promise.resolve(createJsonResponse({ status: 'success' }))
    })

    const router = createTestRouter()
    const wrapper = mount(Sangon16SPipelineModule, {
      global: { plugins: [router] },
    })
    await flushPromises()

    const checkBtn = wrapper.findAll('button').find((b) => b.text().includes('检查新订单'))
    expect(checkBtn).toBeTruthy()
    await checkBtn!.trigger('click')
    await flushPromises()

    // 自动弹出原地邮箱配置弹窗并展示错误引导提示
    const dialogEl = wrapper.find('dialog.mail-config-dialog')
    expect(dialogEl.exists()).toBe(true)
    expect(dialogEl.attributes('open')).toBeDefined()
    expect(dialogEl.text()).toContain('未配置收件邮箱账号')
    expect(scanCalls).toBe(1)

    // 填写邮箱与授权码并提交 -> 自动触发重新检查新订单
    await dialogEl.find('input[name="mail-account"]').setValue('lab@qq.com')
    await dialogEl.find('input[name="imap-auth-code"]').setValue('imap-secret-8888')
    await dialogEl.find('form').trigger('submit')
    await flushPromises()

    expect(scanCalls).toBe(2)
    expect(dialogEl.attributes('open')).toBeUndefined()
    fetchSpy.mockRestore()
    wrapper.unmount()
  })
})
