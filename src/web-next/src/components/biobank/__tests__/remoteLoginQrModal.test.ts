import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { mockCreate, mockGet, mockCancel, mockClick } = vi.hoisted(() => ({
  mockCreate: vi.fn(),
  mockGet: vi.fn(),
  mockCancel: vi.fn(),
  mockClick: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    createBrowserLoginSession: mockCreate,
    getBrowserLoginSession: mockGet,
    cancelBrowserLoginSession: mockCancel,
    clickBrowserLoginSession: mockClick,
  }),
}))

import RemoteLoginQrModal from '../RemoteLoginQrModal.vue'

function session(overrides: Record<string, unknown> = {}) {
  return {
    session_id: 'login_1',
    status: 'waiting_scan',
    message: '请用微信扫码',
    qr_data_url: 'data:image/png;base64,AAAA',
    remaining_sec: 120,
    shared_session: true,
    ...overrides,
  }
}

describe('RemoteLoginQrModal', () => {
  beforeEach(() => {
    mockCreate.mockReset()
    mockGet.mockReset()
    mockCancel.mockReset()
    mockClick.mockReset()
    mockCreate.mockResolvedValue({ ok: true, session: session() })
    mockGet.mockResolvedValue({ ok: true, session: session() })
    mockCancel.mockResolvedValue({ ok: true, session: session({ status: 'cancelled' }) })
    mockClick.mockResolvedValue({ ok: true, session: session({ status: 'scanned' }) })
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('打开后创建扫码会话并展示二维码与共享会话提示', async () => {
    mount(RemoteLoginQrModal, {
      props: { open: true, connectorId: 'conn_1', connectorName: '腾讯文档-配型' },
    })
    await flushPromises()

    expect(mockCreate).toHaveBeenCalledWith('conn_1', expect.objectContaining({ wait_timeout_sec: 180 }))
    const image = new DOMWrapper(document.querySelector('[data-testid="remote-login-qr-image"]') as HTMLElement)
    expect(image.attributes('src')).toContain('data:image/png;base64,AAAA')
    const modal = new DOMWrapper(document.querySelector('[data-testid="remote-login-qr-modal"]') as HTMLElement)
    expect(modal.text()).toContain('服务器共享登录会话')
  })

  it('扫码成功后触发 success 并关闭', async () => {
    mockGet.mockResolvedValue({ ok: true, session: session({ status: 'success', message: '登录成功' }) })
    const wrapper = mount(RemoteLoginQrModal, {
      props: { open: true, connectorId: 'conn_1' },
    })
    await flushPromises()

    expect(wrapper.emitted('success')).toBeTruthy()
  })

  it('关闭时取消服务端扫码会话', async () => {
    const wrapper = mount(RemoteLoginQrModal, {
      props: { open: true, connectorId: 'conn_1' },
    })
    await flushPromises()
    await new DOMWrapper(document.querySelector('[data-testid="remote-login-close"]') as HTMLElement).trigger('click')
    await flushPromises()
    expect(mockCancel).toHaveBeenCalledWith('conn_1', 'login_1')
    expect(wrapper.emitted('close')).toBeTruthy()
  })
})

describe('RemoteLoginQrModal 扫码后页面点选', () => {
  beforeEach(() => {
    mockCreate.mockReset()
    mockGet.mockReset()
    mockCancel.mockReset()
    mockClick.mockReset()
    mockCreate.mockResolvedValue({ ok: true, session: session() })
    mockGet.mockResolvedValue({ ok: true, session: session() })
    mockCancel.mockResolvedValue({ ok: true, session: session({ status: 'cancelled' }) })
    mockClick.mockResolvedValue({ ok: true, session: session({ status: 'scanned' }) })
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('scanned 状态展示页面截图，点击后回传相对坐标', async () => {
    mockGet.mockResolvedValue({
      ok: true,
      session: {
        session_id: 'login_1',
        status: 'scanned',
        message: '请选择账号',
        qr_data_url: '',
        page_shot: 'data:image/jpeg;base64,BBBB',
        page_size: { width: 1280, height: 720 },
        scanned: true,
        remaining_sec: 100,
      },
    })
    mount(RemoteLoginQrModal, {
      props: { open: true, connectorId: 'conn_1' },
    })
    await flushPromises()

    const shot = new DOMWrapper(document.querySelector('[data-testid="remote-login-page-shot"]') as HTMLElement)
    expect(shot.exists()).toBe(true)
    shot.element.getBoundingClientRect = () =>
      ({ left: 0, top: 0, right: 200, bottom: 100, width: 200, height: 100, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    const event = new MouseEvent('click', { bubbles: true, clientX: 50, clientY: 25 })
    shot.element.dispatchEvent(event)
    await flushPromises()
    expect(mockClick).toHaveBeenCalledWith('conn_1', 'login_1', { x_ratio: 0.25, y_ratio: 0.25 })
  })

  it('刷新二维码与外部关闭弹窗前均先取消旧会话避免锁冲突', async () => {
    mockCreate
      .mockResolvedValueOnce({ ok: true, session: session({ session_id: 'login_old' }) })
      .mockResolvedValueOnce({ ok: true, session: session({ session_id: 'login_new' }) })
    mockGet.mockImplementation((_cid: string, sid: string) =>
      Promise.resolve({ ok: true, session: session({ session_id: sid }) })
    )

    const wrapper = mount(RemoteLoginQrModal, {
      props: { open: true, connectorId: 'conn_1' },
    })
    await flushPromises()
    expect(mockCreate).toHaveBeenCalledTimes(1)

    await new DOMWrapper(document.querySelector('[data-testid="remote-login-refresh"]') as HTMLElement).trigger('click')
    await flushPromises()
    expect(mockCancel).toHaveBeenCalledWith('conn_1', 'login_old')
    expect(mockCreate).toHaveBeenCalledTimes(2)

    await wrapper.setProps({ open: false })
    await flushPromises()
    expect(mockCancel).toHaveBeenCalledWith('conn_1', 'login_new')
  })
})
