import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import AuthGateOverlay from '../AuthGateOverlay.vue'
import { useAuthStore } from '../../../stores/auth'

const bridgeMock = {
  get_auth_status: vi.fn(),
  get_auth_me: vi.fn(),
  auth_login: vi.fn(),
  auth_register: vi.fn(),
  auth_logout: vi.fn(),
}

vi.mock('../../../bridge', () => ({
  getBridge: () => bridgeMock,
}))

describe('AuthGateOverlay & useAuthStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    window.localStorage.clear()
    vi.clearAllMocks()
    bridgeMock.auth_logout.mockResolvedValue({ success: true })
  })

  it('待机模式 (auth_enabled=false) 下不显示使用验证门禁', async () => {
    bridgeMock.get_auth_status.mockResolvedValue({
      success: true,
      auth_enabled: false,
      admin_initialized: true,
      schema_ready: true,
    })
    const store = useAuthStore()
    await store.initAuthGate()

    const wrapper = mount(AuthGateOverlay)
    expect(wrapper.find('[data-testid="auth-gate-overlay"]').exists()).toBe(false)
  })

  it('启用模式且管理员已初始化时拦截并支持登录验证通过后解锁', async () => {
    bridgeMock.get_auth_status.mockResolvedValue({
      success: true,
      auth_enabled: true,
      admin_initialized: true,
      schema_ready: true,
    })
    bridgeMock.auth_login.mockResolvedValue({
      success: true,
      token: 'tok_verified_123',
      user: { id: 'u1', username: 'alice', display_name: 'Alice', role: 'member', is_active: true },
    })

    const store = useAuthStore()
    await store.initAuthGate()

    const wrapper = mount(AuthGateOverlay)
    expect(wrapper.find('[data-testid="auth-gate-overlay"]').exists()).toBe(true)

    await wrapper.find('#gate-login-username').setValue('alice')
    await wrapper.find('#gate-login-password').setValue('AlicePass#2026')
    await wrapper.find('[data-testid="auth-gate-login-form"]').trigger('submit')
    await flushPromises()

    expect(bridgeMock.auth_login).toHaveBeenCalledWith({
      username: 'alice',
      password: 'AlicePass#2026',
    })
    expect(store.authenticated).toBe(true)
    expect(wrapper.find('[data-testid="auth-gate-overlay"]').exists()).toBe(false)
  })

  it('支持注册页无邀请码提交待审核申请及携带邀请码即时激活', async () => {
    bridgeMock.get_auth_status.mockResolvedValue({
      success: true,
      auth_enabled: true,
      admin_initialized: true,
      schema_ready: true,
    })
    bridgeMock.auth_register
      .mockResolvedValueOnce({
        success: true,
        verified: false,
        pending_approval: true,
        message: '已提交审批，请等待管理员启用',
      })
      .mockResolvedValueOnce({
        success: true,
        verified: true,
        pending_approval: false,
        token: 'tok_invite_ok',
        user: { id: 'u2', username: 'bob', display_name: 'Bob', role: 'member', is_active: true },
      })

    const store = useAuthStore()
    await store.initAuthGate()
    const wrapper = mount(AuthGateOverlay)

    await wrapper.find('[data-testid="auth-gate-tab-register"]').trigger('click')
    await wrapper.find('#gate-reg-username').setValue('pending_user')
    await wrapper.find('#gate-reg-password').setValue('PendingPass#2026')
    await wrapper.find('[data-testid="auth-gate-register-form"]').trigger('submit')
    await flushPromises()

    expect(wrapper.find('[data-testid="auth-gate-pending-notice"]').text()).toContain('已提交审批')
    expect(store.authenticated).toBe(false)

    await wrapper.find('#gate-reg-username').setValue('bob')
    await wrapper.find('#gate-reg-password').setValue('BobPass#2026')
    await wrapper.find('#gate-reg-invite').setValue('BIO-AAAA-BBBB-CCCC')
    await wrapper.find('[data-testid="auth-gate-register-form"]').trigger('submit')
    await flushPromises()

    expect(store.authenticated).toBe(true)
    expect(store.currentUser?.username).toBe('bob')
    expect(wrapper.find('[data-testid="auth-gate-overlay"]').exists()).toBe(false)
  })
})
