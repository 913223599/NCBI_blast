import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const apiGetMock = vi.fn()
const apiPostMock = vi.fn()

vi.mock('../../../locales', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}))

vi.mock('../../../bridge/electron-bridge', () => ({
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
  onEvent: () => () => {},
}))

vi.mock('../../../bridge', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
  getClientId: () => 'test-client-spades',
  onEvent: () => () => {},
  getBridge: () => ({
    request_file_load: vi.fn().mockResolvedValue([]),
    upload_file: vi.fn().mockResolvedValue({ success: true, path: 'tmp/reads_R1.fq.gz' }),
  }),
}))

import AssemblySetup from '../components/AssemblySetup.vue'
import SpadesUpdateCard from '../../../components/settings/SpadesUpdateCard.vue'

describe('SPAdes 4.3 拼接引擎与软件跟踪升级前端测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('AssemblySetup 渲染 NGCS / SPAdes 引擎切换并透传 SPAdes 4.3 参数与纯长读防护', async () => {
    apiGetMock.mockResolvedValue({
      data: {
        default_engine: 'ngcs',
        engines: [
          {
            id: 'ngcs',
            name: 'NGCS',
            label: 'NGCS 内置引擎',
            ready: true,
            installed: true,
            version: 'C++20',
            supported_techs: ['ILLUMINA', 'NANOPORE', 'PACBIO_HIFI', 'HYBRID'],
            description: 'built-in',
          },
          {
            id: 'spades',
            name: 'SPAdes',
            label: 'SPAdes 拼接引擎',
            ready: true,
            installed: true,
            version: '4.3.0',
            recommended_version: '4.3.0',
            source: 'managed',
            supports_frugal: true,
            supported_techs: ['ILLUMINA', 'HYBRID'],
            description: 'spades',
          },
        ],
      },
    })

    const wrapper = mount(AssemblySetup, {
      props: { isRunning: false, isBusy: false },
    })
    await flushPromises()

    const ngcsRadio = wrapper.find('[data-testid="engine-radio-ngcs"]')
    const spadesRadio = wrapper.find('[data-testid="engine-radio-spades"]')
    expect(ngcsRadio.exists()).toBe(true)
    expect(spadesRadio.exists()).toBe(true)
    expect(wrapper.text()).toContain('v4.3.0')

    // 切换至 SPAdes 引擎
    await spadesRadio.setValue(true)
    await flushPromises()

    // 展示 SPAdes 组装模式与高级参数
    const spadesModeSelect = wrapper.find('[data-testid="spades-mode-select"]')
    expect(spadesModeSelect.exists()).toBe(true)
    await spadesModeSelect.setValue('careful')

    await wrapper.find('.advanced-toggle').trigger('click')
    const frugalToggle = wrapper.find('[data-testid="toggle-spades-frugal"]')
    const kListInput = wrapper.find('[data-testid="input-spades-klist"]')
    expect(frugalToggle.exists()).toBe(true)
    expect(kListInput.exists()).toBe(true)
    await frugalToggle.setValue(true)
    await kListInput.setValue('21,33,55,77')

    // 切换至纯三代长读时提示不支持并禁用提交
    const selects = wrapper.findAll('select')
    await selects[0]?.setValue('NANOPORE')
    expect(wrapper.find('[data-testid="spades-unsupported-tech-banner"]').exists()).toBe(true)

    // 切回二代短读
    await selects[0]?.setValue('ILLUMINA')
    expect(wrapper.find('[data-testid="spades-unsupported-tech-banner"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('SpadesUpdateCard 展示本机 SPAdes 状态、检查最新 Release 并触发后台升级', async () => {
    apiGetMock.mockImplementation((url: string) => {
      if (url.includes('/api/settings/update/spades/status')) {
        return Promise.resolve({
          installed: true,
          ready: true,
          version: '3.99.9',
          source: 'wsl',
          exec_mode: 'wsl',
          wsl_available: true,
          recommended_version: '4.3.0',
          supports_frugal: false,
          managed_dir: 'tools/runtime/spades',
          releases_url: 'https://github.com/ablab/spades/releases',
          hint: '建议升级至 4.3.0',
          upgrade_running: false,
        })
      }
      if (url.includes('/api/settings/update/spades/check')) {
        return Promise.resolve({
          checked: true,
          has_update: true,
          needs_install: false,
          latest_version: '4.3.0',
          latest_tag: 'v4.3.0',
          release_name: 'SPAdes v4.3.0',
          published_at: '2026-06-14T10:06:02Z',
          html_url: 'https://github.com/ablab/spades/releases/tag/v4.3.0',
          release_notes: ['- New memory-saving frugal mode: --frugal'],
          asset_name: 'SPAdes-4.3.0-Linux.tar.gz',
          asset_size_bytes: 196325000,
          asset_available: true,
          error: null,
        })
      }
      return Promise.resolve({
        progress: {
          running: false,
          status: 'completed',
          progress: 100,
          stage: '已就绪 (SPAdes v4.3.0)',
          logs: ['SPAdes v4.3.0 安装/升级完成并已激活。'],
          error: null,
        },
      })
    })
    apiPostMock.mockResolvedValue({
      started: true,
      progress: {
        running: true,
        status: 'running',
        progress: 10,
        stage: '正在下载 SPAdes 安装包...',
        logs: ['启动 SPAdes 在线安装/升级任务...'],
        error: null,
      },
    })

    const wrapper = mount(SpadesUpdateCard)
    await flushPromises()

    expect(wrapper.text()).toContain('3.99.9')
    const checkBtn = wrapper.find('[data-testid="spades-check-update-btn"]')
    expect(checkBtn.exists()).toBe(true)
    await checkBtn.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('v4.3.0')
    expect(wrapper.text()).toContain('--frugal')

    const upgradeBtn = wrapper.find('[data-testid="spades-upgrade-btn"]')
    expect(upgradeBtn.exists()).toBe(true)
    await upgradeBtn.trigger('click')
    await flushPromises()

    expect(apiPostMock).toHaveBeenCalledWith('/api/settings/update/spades/upgrade', {
      target_version: '4.3.0',
    })

    wrapper.unmount()
  })

  it('SPAdes 已安装但运行库不兼容时显示修复状态与修复按钮', async () => {
    apiGetMock.mockImplementation((url: string) => {
      if (url.includes('/api/assembly/engines')) {
        return Promise.resolve({
          data: {
            default_engine: 'ngcs',
            engines: [
              {
                id: 'ngcs',
                name: 'NGCS',
                label: 'NGCS 内置引擎',
                ready: true,
                installed: true,
                version: 'C++20',
                supported_techs: ['ILLUMINA', 'NANOPORE', 'PACBIO_HIFI', 'HYBRID'],
                description: 'built-in',
              },
              {
                id: 'spades',
                name: 'SPAdes',
                label: 'SPAdes 拼接引擎',
                ready: false,
                installed: true,
                version: '4.3.0',
                recommended_version: '4.3.0',
                source: 'managed',
                supports_frugal: true,
                supported_techs: ['ILLUMINA', 'HYBRID'],
                hint: '检测到宿主机缺少 GLIBCXX_3.4.31，请前往设置页修复运行库。',
                description: 'spades',
              },
            ],
          },
        })
      }
      if (url.includes('/api/settings/update/spades/status')) {
        return Promise.resolve({
          installed: true,
          ready: false,
          version: '4.3.0',
          source: 'managed',
          exec_mode: 'wsl',
          wsl_available: true,
          recommended_version: '4.3.0',
          supports_frugal: true,
          managed_dir: 'tools/runtime/spades',
          releases_url: 'https://github.com/ablab/spades/releases',
          error: 'SPAdes 核心动态库不兼容：宿主机缺少 GLIBCXX_3.4.31',
          hint: '检测到宿主机缺少 GLIBCXX_3.4.31，可点击一键修复补齐独立 C++ 运行库。',
          upgrade_running: false,
        })
      }
      return Promise.resolve({})
    })

    const setupWrapper = mount(AssemblySetup, {
      props: { isRunning: false, isBusy: false },
    })
    await flushPromises()
    expect(setupWrapper.text()).toContain('需修复运行库')
    await setupWrapper.find('[data-testid="engine-radio-spades"]').setValue(true)
    await flushPromises()
    expect(setupWrapper.text()).toContain('GLIBCXX_3.4.31')
    expect(setupWrapper.text()).toContain('修复')
    setupWrapper.unmount()

    const cardWrapper = mount(SpadesUpdateCard)
    await flushPromises()
    const repairBtn = cardWrapper.find('[data-testid="spades-quick-install-btn"]')
    expect(repairBtn.exists()).toBe(true)
    expect(repairBtn.text()).toContain('修复')
    expect(cardWrapper.text()).toContain('GLIBCXX_3.4.31')
    cardWrapper.unmount()
  })
})
