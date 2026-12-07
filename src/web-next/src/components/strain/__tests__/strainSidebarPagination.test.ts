import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const mockBridge = vi.hoisted(() => ({
  db_load_all: vi.fn((cb?: (res: Record<string, unknown>) => void) => {
    cb?.({ freezers: [], records: [], total_count: 0 })
    return Promise.resolve()
  }),
  db_save_freezer: vi.fn((_f: unknown, cb?: (ok: boolean) => void) => cb?.(true)),
  db_delete_freezer: vi.fn((_id: string, cb?: (ok: boolean) => void) => cb?.(true)),
  db_save_record: vi.fn((_r: unknown, cb?: (ok: boolean) => void) => cb?.(true)),
  db_save_records_batch: vi.fn((_r: unknown[], cb?: (ok: boolean) => void) => cb?.(true)),
  db_delete_record: vi.fn((_id: string, cb?: (ok: boolean) => void) => cb?.(true)),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
}))

import StrainSidebar from '../StrainSidebar.vue'
import StorageModule from '../../../views/Strain/modules/storage/StorageModule.vue'
import { useStrainStore, type StrainRecord } from '../../../stores/strain'

function buildMockRecords(count: number): StrainRecord[] {
  return Array.from({ length: count }, (_, idx) => {
    const seq = String(idx + 1).padStart(4, '0')
    return {
      id: `rec-${seq}`,
      name: `菌株_${seq}`,
      accession: '',
      sampleCode: `NMBC${seq}`,
      species: '溶藻弧菌 Vibrio alginolyticus',
      strain: `ORIG-${seq}`,
      sampleType: 'Bacteria',
      sequenceType: 'DNA',
      source: '海水',
      host: '',
      country: '青岛',
      collectionDate: '2026-12-06',
      freezerId: 'frz-1',
      boxId: 'box-1',
      position: `0${(idx % 9) + 1}`,
      metadata: {},
      addedAt: '2026-12-06T00:00:00Z',
    }
  })
}

describe('StrainSidebar 真分页加载与 StorageModule 左侧栏收起展开测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.removeItem('storage_sidebar_collapsed')
  })

  it('1. 样本 Tab 取消 300 条硬截断，改为真分页按需渲染并支持切换每页条数', async () => {
    const strain = useStrainStore()
    strain.records = buildMockRecords(55)
    strain.applyFilters()

    const wrapper = mount(StrainSidebar)
    await flushPromises()

    expect(wrapper.findAll('.sample-card')).toHaveLength(20)
    expect(wrapper.find('[data-testid="sidebar-sample-page-info"]').text()).toBe('1/3 页 · 共 55 项')
    expect(wrapper.find('.sample-card').text()).toContain('NMBC0001')

    const prevBtn = wrapper.find('[data-testid="sidebar-sample-prev-btn"]')
    const nextBtn = wrapper.find('[data-testid="sidebar-sample-next-btn"]')
    expect((prevBtn.element as HTMLButtonElement).disabled).toBe(true)
    expect((nextBtn.element as HTMLButtonElement).disabled).toBe(false)

    // 翻到第 2 页：仅渲染第 21~40 项
    await nextBtn.trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.sample-card')).toHaveLength(20)
    expect(wrapper.find('[data-testid="sidebar-sample-page-info"]').text()).toBe('2/3 页 · 共 55 项')
    expect(wrapper.find('.sample-card').text()).toContain('NMBC0021')

    // 翻到第 3 页：仅渲染剩余 15 项（覆盖原 300 条内全部且可扩展到任意页），下一页禁用
    await nextBtn.trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.sample-card')).toHaveLength(15)
    expect(wrapper.find('[data-testid="sidebar-sample-page-info"]').text()).toBe('3/3 页 · 共 55 项')
    expect((nextBtn.element as HTMLButtonElement).disabled).toBe(true)

    // 切换每页条数至 50 条：自动回到第 1 页并渲染 50 项
    await wrapper.find('[data-testid="sidebar-sample-page-size"]').setValue('50')
    await flushPromises()
    expect(wrapper.findAll('.sample-card')).toHaveLength(50)
    expect(wrapper.find('[data-testid="sidebar-sample-page-info"]').text()).toBe('1/2 页 · 共 55 项')

    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }
    wrapper.unmount()
  })

  it('2. 在后页输入搜索关键词触发防抖过滤后自动重置回第 1 页', async () => {
    vi.useFakeTimers()
    try {
      const strain = useStrainStore()
      strain.records = buildMockRecords(45)
      strain.applyFilters()

      const wrapper = mount(StrainSidebar)
      await flushPromises()

      await wrapper.find('[data-testid="sidebar-sample-next-btn"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="sidebar-sample-page-info"]').text()).toBe('2/3 页 · 共 45 项')

      const input = wrapper.find('.search-input')
      await input.setValue('NMBC00')
      await input.trigger('input')
      vi.advanceTimersByTime(320)
      await flushPromises()

      expect(wrapper.find('[data-testid="sidebar-sample-page-info"]').text()).toBe('1/3 页 · 共 45 项')
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('3. StorageModule 支持左侧保藏管理栏收起与从工具栏恢复展开，并持久化状态', async () => {
    const strain = useStrainStore()
    strain.records = buildMockRecords(5)

    const wrapper = mount(StorageModule, {
      global: {
        stubs: {
          Freezer3DStage: { template: '<div data-testid="stub-3d-stage" />' },
          FreezerDetailPanel: { template: '<div data-testid="stub-2d-panel" />' },
          AddFreezerDialog: true,
          LegacyClaimModal: true,
          MoveBoxesModal: true,
          KeyboardShortcutsHelp: true,
        },
      },
    })
    await flushPromises()

    const sidebarEl = wrapper.find('.sidebar-with-search')
    expect(sidebarEl.exists()).toBe(true)
    expect((sidebarEl.element as HTMLElement).style.display).not.toBe('none')
    expect(wrapper.find('[data-testid="storage-sidebar-expand-btn"]').exists()).toBe(false)

    // 点击侧栏收起按钮
    await wrapper.find('[data-testid="strain-sidebar-collapse-btn"]').trigger('click')
    await flushPromises()

    expect((sidebarEl.element as HTMLElement).style.display).toBe('none')
    expect(localStorage.getItem('storage_sidebar_collapsed')).toBe('true')
    const expandBtn = wrapper.find('[data-testid="storage-sidebar-expand-btn"]')
    expect(expandBtn.exists()).toBe(true)

    // 点击工具栏恢复展开按钮
    await expandBtn.trigger('click')
    await flushPromises()

    expect((sidebarEl.element as HTMLElement).style.display).not.toBe('none')
    expect(localStorage.getItem('storage_sidebar_collapsed')).toBe('false')
    expect(wrapper.find('[data-testid="storage-sidebar-expand-btn"]').exists()).toBe(false)

    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }
    wrapper.unmount()
  })
})
