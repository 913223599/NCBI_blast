import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { mockCreate, mockGet, mockCancel } = vi.hoisted(() => ({
  mockCreate: vi.fn(),
  mockGet: vi.fn(),
  mockCancel: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    createBrowserLoginSession: mockCreate,
    getBrowserLoginSession: mockGet,
    cancelBrowserLoginSession: mockCancel,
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
    mockCreate.mockResolvedValue({ ok: true, session: session() })
    mockGet.mockResolvedValue({ ok: true, session: session() })
    mockCancel.mockResolvedValue({ ok: true, session: session({ status: 'cancelled' }) })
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
