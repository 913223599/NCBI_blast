import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, onMounted, onUnmounted } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import AppConfirmDialog from '../AppConfirmDialog.vue'
import {
  buildAppCloseConfirmMessage,
  registerAppCloseConfirmHandler,
} from '../../../composables/useAppCloseConfirm'
import type { ElectronAPI } from '../../../types/electron'

describe('桌面端退出二次确认 (AppCloseConfirm)', () => {
  let originalElectronApi: ElectronAPI | undefined
  let closeRequestedListener: (() => void) | null = null
  let unsubscribeSpy: ReturnType<typeof vi.fn<() => void>>
  let ackSpy: ReturnType<typeof vi.fn<() => void>>
  let confirmAppCloseSpy: ReturnType<typeof vi.fn<(shouldClose: boolean) => Promise<boolean>>>

  beforeEach(() => {
    setActivePinia(createPinia())
    originalElectronApi = window.electronAPI
    closeRequestedListener = null
    unsubscribeSpy = vi.fn<() => void>()
    ackSpy = vi.fn<() => void>()
    confirmAppCloseSpy = vi.fn<(shouldClose: boolean) => Promise<boolean>>(async () => true)

    const mockApi = {
      getPathForFile: vi.fn(() => ''),
      openFileDialog: vi.fn(async () => null),
      saveFileDialog: vi.fn(async () => null),
      openExternal: vi.fn(async () => {}),
      openPath: vi.fn(async () => {}),
      readFile: vi.fn(async () => null),
      writeFile: vi.fn(async () => true),
      writeBinaryFile: vi.fn(async () => true),
      getApiPort: vi.fn(async () => 8765),
      getProjectRoot: vi.fn(async () => ''),
      relaunchApp: vi.fn(async () => true),
      onCloseRequested: vi.fn((cb: () => void) => {
        closeRequestedListener = cb
        return unsubscribeSpy
      }),
      ackCloseRequest: ackSpy,
      confirmAppClose: confirmAppCloseSpy,
    } satisfies ElectronAPI

    window.electronAPI = mockApi
  })

  afterEach(() => {
    window.electronAPI = originalElectronApi
    vi.restoreAllMocks()
  })

  it('无活跃任务时点击取消保留在软件内，点击确认退出才回调 true', async () => {
    const Host = defineComponent({
      components: { AppConfirmDialog },
      setup() {
        let stop: (() => void) | null = null
        onMounted(() => {
          stop = registerAppCloseConfirmHandler({ getActiveTaskCount: () => 0 })
        })
        onUnmounted(() => {
          stop?.()
        })
      },
      template: '<AppConfirmDialog />',
    })

    const wrapper = mount(Host, { attachTo: document.body })
    await flushPromises()
    expect(closeRequestedListener).not.toBeNull()

    // 1. 触发退出请求 -> 立即 ack 并弹出确认框，点击「继续使用」取消
    closeRequestedListener!()
    await flushPromises()
    expect(ackSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('确认退出软件')
    expect(wrapper.text()).toContain('自动清理在线文档登录记录')

    const dialogWrapper = wrapper.find('dialog.app-confirm-dialog')
    const dialogEl = dialogWrapper.element as HTMLDialogElement
    const cancelBtn = wrapper.findAll('button').find((b) => b.text().includes('继续使用'))
    expect(cancelBtn).toBeDefined()
    expect(cancelBtn!.attributes('value')).toBe('cancel')
    dialogEl.returnValue = 'cancel'
    await dialogWrapper.trigger('close')
    await flushPromises()
    expect(confirmAppCloseSpy).toHaveBeenCalledWith(false)

    // 2. 再次触发退出请求 -> 点击「确认退出」放行退出
    closeRequestedListener!()
    await flushPromises()
    const confirmBtn = wrapper.findAll('button').find((b) => b.text().includes('确认退出'))
    expect(confirmBtn).toBeDefined()
    expect(confirmBtn!.attributes('value')).toBe('confirm')
    dialogEl.returnValue = 'confirm'
    await dialogWrapper.trigger('close')
    await flushPromises()
    expect(confirmAppCloseSpy).toHaveBeenLastCalledWith(true)

    wrapper.unmount()
    expect(unsubscribeSpy).toHaveBeenCalledTimes(1)
  })

  it('存在活跃计算任务时弹窗文案准确提醒活跃任务数量', async () => {
    expect(buildAppCloseConfirmMessage(0)).toContain('停止本地计算服务')
    expect(buildAppCloseConfirmMessage(3)).toContain('3 个后台任务正在运行或排队')

    const Host = defineComponent({
      components: { AppConfirmDialog },
      setup() {
        let stop: (() => void) | null = null
        onMounted(() => {
          stop = registerAppCloseConfirmHandler({ getActiveTaskCount: () => 2 })
        })
        onUnmounted(() => {
          stop?.()
        })
      },
      template: '<AppConfirmDialog />',
    })

    const wrapper = mount(Host, { attachTo: document.body })
    await flushPromises()

    closeRequestedListener!()
    await flushPromises()
    expect(wrapper.text()).toContain('当前有 2 个后台任务正在运行或排队')

    const dialogWrapper = wrapper.find('dialog.app-confirm-dialog')
    const dialogEl = dialogWrapper.element as HTMLDialogElement
    dialogEl.returnValue = 'cancel'
    await dialogWrapper.trigger('close')
    await flushPromises()
    expect(confirmAppCloseSpy).toHaveBeenCalledWith(false)
    wrapper.unmount()
  })
})
