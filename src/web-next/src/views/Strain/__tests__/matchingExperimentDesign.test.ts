import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { mockGenerateMatchingPlates, mockCreateMatchingPanel, mockListMatchingPlates } = vi.hoisted(() => ({
  mockGenerateMatchingPlates: vi.fn(),
  mockCreateMatchingPanel: vi.fn(),
  mockListMatchingPlates: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  onEvent: vi.fn(() => vi.fn()),
  getBridge: () => ({
    generateMatchingPlates: mockGenerateMatchingPlates,
    createMatchingPanel: mockCreateMatchingPanel,
    listMatchingPlates: mockListMatchingPlates,
  }),
}))

import { useConfirmDialog } from '../../../composables/useConfirmDialog'

import { useStrainStore } from '../../../stores/strain'
import ExperimentDesignPanel from '../modules/matching/components/ExperimentDesignPanel.vue'

function seedStrainStore(): void {
  const store = useStrainStore()
  store.isInitialized = true
  // 故意打乱顺序，验证候选列表会按编号自然排序（避免像 SMPS0007 这样被插入顺序挤到列表末尾）
  store.records = [
    { id: 'b2', name: 'KP-102', sampleCode: 'KP-102', species: 'Klebsiella pneumoniae', sampleType: 'Bacteria' },
    { id: 'p2', name: 'Phage-2', sampleCode: 'HJV002', species: 'Phage', sampleType: 'Phage' },
    { id: 'b1', name: 'KP-101', sampleCode: 'KP-101', species: 'Klebsiella pneumoniae', sampleType: 'Bacteria' },
    { id: 'p1', name: 'Phage-1', sampleCode: 'HJV001', species: 'Phage', sampleType: 'Phage' },
  ] as never
}

async function mountPanel(panelId: string | null = 'panel_1') {
  const wrapper = mount(ExperimentDesignPanel, {
    props: {
      panelId,
      panel: panelId
        ? { id: 'panel_1', name: '实验A', assay_method: 'spot', experiment_code: 'E1209-01' }
        : null,
    },
  })
  await flushPromises()
  return wrapper
}

describe('ExperimentDesignPanel', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    seedStrainStore()
    mockGenerateMatchingPlates.mockReset()
    mockCreateMatchingPanel.mockReset()
    mockListMatchingPlates.mockReset()
    mockListMatchingPlates.mockResolvedValue({ items: [] })
    mockGenerateMatchingPlates.mockResolvedValue({
      success: true,
      experiment_code: 'E1209-01',
      generated_plates: 4,
      plates: [],
    })
    mockCreateMatchingPanel.mockResolvedValue({
      success: true,
      item: { id: 'panel_new', name: '新实验', assay_method: 'spot' },
    })
  })

  it('按台账样本类型拆分宿主与噬菌体候选', async () => {
    const wrapper = await mountPanel()
    expect(wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')).toHaveLength(2)
    expect(wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')).toHaveLength(2)
  })

  it('候选列表按编号自然排序，不受台账插入顺序影响', async () => {
    const wrapper = await mountPanel()
    const hostCodes = wrapper
      .get('[data-testid="host-candidate-list"]')
      .findAll('.record-code')
      .map((node) => node.text())
    const phageCodes = wrapper
      .get('[data-testid="phage-candidate-list"]')
      .findAll('.record-code')
      .map((node) => node.text())
    expect(hostCodes).toEqual(['KP-101', 'KP-102'])
    expect(phageCodes).toEqual(['HJV001', 'HJV002'])
  })

  it('勾选范围与板型后预演板数与点位数', async () => {
    const wrapper = await mountPanel()
    const hostBoxes = wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')
    const phageBoxes = wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')
    await hostBoxes[0].setValue(true)
    await hostBoxes[1].setValue(true)
    await phageBoxes[0].setValue(true)
    await wrapper.get('[data-testid="row-count-input"]').setValue(1)
    await wrapper.get('[data-testid="row-points-input-0"]').setValue(3)
    await flushPromises()

    const summary = wrapper.get('[data-testid="experiment-summary"]')
    const totals = summary.findAll('strong').map((node) => node.text())
    // 2 宿主 × 1 噬菌体 ÷ 每板 3 点 = 2 块板
    expect(totals[0]).toBe('2')
    expect(totals[1]).toBe('6')
  })

  it('支持逐行调整点数（第一行 6 个、第二行 8 个）', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="row-count-input"]').setValue(2)
    await wrapper.get('[data-testid="row-points-input-0"]').setValue(6)
    await wrapper.get('[data-testid="row-points-input-1"]').setValue(8)
    await flushPromises()

    expect(wrapper.get('.preview-strong').text()).toContain('每板 14 点')
    expect(wrapper.get('.preview-strong').text()).toContain('2 行')

    await wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="generate-plates-btn"]').trigger('click')
    await flushPromises()

    const [, payload] = mockGenerateMatchingPlates.mock.calls[0]
    expect(payload.layout.points).toHaveLength(14)
    expect(payload.layout.points[13].label).toBe('B8')
  })

  it('生成实验板时下发宿主/噬菌体范围与点位布局', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await wrapper.get('[data-testid="row-count-input"]').setValue(1)
    await wrapper.get('[data-testid="row-points-input-0"]').setValue(4)
    await flushPromises()

    await wrapper.get('[data-testid="generate-plates-btn"]').trigger('click')
    await flushPromises()

    expect(mockGenerateMatchingPlates).toHaveBeenCalledTimes(1)
    const [panelId, payload] = mockGenerateMatchingPlates.mock.calls[0]
    expect(panelId).toBe('panel_1')
    expect(payload.hosts).toHaveLength(1)
    expect(payload.hosts[0].sample_id).toBe('b1')
    expect(payload.phages[0].sample_id).toBe('p1')
    expect(payload.layout.points).toHaveLength(4)
    expect(payload.experiment_code).toBe('E1209-01')
    expect(wrapper.get('[data-testid="generate-result"]').text()).toContain('4 块板')
  })

  it('支持蛇形填充顺序与板图拖拽自定义点位顺序', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="fill-order-select"]').setValue('serpentine')
    await wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="generate-plates-btn"]').trigger('click')
    await flushPromises()
    const firstPayload = mockGenerateMatchingPlates.mock.calls.at(-1)?.[1]
    expect(firstPayload.fill_order).toBe('serpentine')
    wrapper.unmount()

    // 打开板图顺序编辑器：拖拽 A2 到 A1 前面
    const second = await mountPanel()
    await second.get('[data-testid="open-order-dialog"]').trigger('click')
    await flushPromises()
    const dialogEl = document.querySelector('[data-testid="plate-order-dialog"]') as HTMLElement
    expect(dialogEl).not.toBeNull()
    const dialog = new DOMWrapper(dialogEl)

    await dialog.get('[data-testid="order-well-A2"]').trigger('dragstart')
    await dialog.get('[data-testid="order-well-A1"]').trigger('drop')
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    await flushPromises()

    await second.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await second.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await flushPromises()
    await second.get('[data-testid="generate-plates-btn"]').trigger('click')
    await flushPromises()

    const payload = mockGenerateMatchingPlates.mock.calls.at(-1)?.[1]
    expect(payload.layout.point_order.slice(0, 2)).toEqual(['A2', 'A1'])
    second.unmount()
  })

  it('板图编辑器内置行/列/蛇形/反转预设', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="open-order-dialog"]').trigger('click')
    await flushPromises()
    const dialog = new DOMWrapper(document.querySelector('[data-testid="plate-order-dialog"]') as HTMLElement)

    await dialog.get('[data-testid="order-preset-serpentine"]').trigger('click')
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="generate-plates-btn"]').trigger('click')
    await flushPromises()

    const payload = mockGenerateMatchingPlates.mock.calls.at(-1)?.[1]
    expect(payload.layout.point_order[0]).toBe('A1')
    // 蛇形：第二行（B 行）从右往左
    expect(payload.layout.point_order[6]).toBe('B6')
    wrapper.unmount()
  })

  it('板图编辑器显示已选噬菌体编号', async () => {
    const wrapper = await mountPanel()
    const phageBoxes = wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')
    await phageBoxes[0].setValue(true)
    await phageBoxes[1].setValue(true)
    await flushPromises()

    await wrapper.get('[data-testid="open-order-dialog"]').trigger('click')
    await flushPromises()
    const dialog = new DOMWrapper(document.querySelector('[data-testid="plate-order-dialog"]') as HTMLElement)
    expect(dialog.get('[data-testid="order-well-A1"]').text()).toContain('HJV001')
    expect(dialog.get('[data-testid="order-well-A2"]').text()).toContain('HJV002')
    wrapper.unmount()
  })

  it('已有实验板时应用新顺序会提示并可直接重新生成', async () => {
    mockListMatchingPlates.mockResolvedValue({ items: [{ id: 'plate_1' }] })
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await flushPromises()

    await wrapper.get('[data-testid="open-order-dialog"]').trigger('click')
    await flushPromises()
    const dialog = new DOMWrapper(document.querySelector('[data-testid="plate-order-dialog"]') as HTMLElement)
    const confirm = dialog.get('[data-testid="order-confirm-btn"]')
    await confirm.trigger('click')
    await flushPromises()

    const confirmDialog = useConfirmDialog()
    expect(confirmDialog.activeRequest.value?.title).toBe('让新点位顺序生效')
    confirmDialog.settle(true)
    await flushPromises()
    expect(mockGenerateMatchingPlates).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('回显已保存实验时兼容 scope.sample_id，并保留自定义点位顺序', async () => {
    const layout = {
      shape: 'square',
      capacity: 4,
      points: [
        { label: 'A1', index: 0, row: 0, col: 0, x: 0.2, y: 0.2 },
        { label: 'A2', index: 1, row: 0, col: 1, x: 0.8, y: 0.2 },
        { label: 'B1', index: 2, row: 1, col: 0, x: 0.2, y: 0.8 },
        { label: 'B2', index: 3, row: 1, col: 1, x: 0.8, y: 0.8 },
      ],
      point_order: ['A2', 'A1', 'B2', 'B1'],
      scope: { hosts: [{ sample_id: 'b1' }], phages: [{ sample_id: 'p1' }] },
    }
    const wrapper = mount(ExperimentDesignPanel, {
      props: {
        panelId: 'panel_1',
        panel: {
          id: 'panel_1',
          name: '实验A',
          assay_method: 'spot',
          experiment_code: 'E1209-01',
          dish_shape: 'square',
          plate_capacity: 4,
          layout,
          fill_order: 'row',
          replicate_count: 1,
        },
      },
    })
    await flushPromises()

    const hostChecks = wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')
    const phageChecks = wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')
    expect((hostChecks[0].element as HTMLInputElement).checked).toBe(true)
    expect((phageChecks[0].element as HTMLInputElement).checked).toBe(true)

    await wrapper.get('[data-testid="generate-plates-btn"]').trigger('click')
    await flushPromises()
    const payload = mockGenerateMatchingPlates.mock.calls.at(-1)?.[1]
    expect(payload.layout.point_order).toEqual(['A2', 'A1', 'B2', 'B1'])
    wrapper.unmount()
  })

  it('板图编辑器插入的占位孔会进入生成请求的点位与顺序', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="open-order-dialog"]').trigger('click')
    await flushPromises()
    const dialog = new DOMWrapper(document.querySelector('[data-testid="plate-order-dialog"]') as HTMLElement)
    await dialog.get('[data-testid="insert-placeholder-btn"]').trigger('click')
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="host-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await wrapper.get('[data-testid="phage-candidate-list"]').findAll('input[type="checkbox"]')[0].setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="generate-plates-btn"]').trigger('click')
    await flushPromises()

    const payload = mockGenerateMatchingPlates.mock.calls.at(-1)?.[1]
    const placeholder = payload.layout.points.find((point: { placeholder?: boolean }) => point.placeholder)
    expect(placeholder).toBeTruthy()
    expect(payload.layout.point_order).toContain(placeholder.label)
    expect(payload.layout.points).toHaveLength(37)
    wrapper.unmount()
  })

  it('未选择实验面板时可直接创建并切换到新实验', async () => {
    const wrapper = await mountPanel(null)
    expect(wrapper.find('[data-testid="create-experiment-card"]').exists()).toBe(true)
    await wrapper.get('[data-testid="new-experiment-name-input"]').setValue('新实验')
    await wrapper.get('[data-testid="create-experiment-btn"]').trigger('click')
    await flushPromises()

    expect(mockCreateMatchingPanel).toHaveBeenCalledWith({ name: '新实验', assay_method: 'spot' })
    expect(wrapper.emitted('select-panel')?.[0]).toEqual(['panel_new'])
  })

  it('编号区间可一次选中区间内样本', async () => {
    const wrapper = await mountPanel()
    const rangeInput = wrapper.get('[data-testid="host-range-input"]')
    await rangeInput.setValue('KP-101~KP-102')
    await rangeInput.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    const boxes = wrapper.get('[data-testid="host-candidate-list"]').findAll<HTMLInputElement>('input[type="checkbox"]')
    expect(boxes.map((box) => box.element.checked)).toEqual([true, true])
    expect(wrapper.text()).toContain('2/2')
  })

  it('编号区间支持简写（第二段只写数字）', async () => {
    const wrapper = await mountPanel()
    const rangeInput = wrapper.get('[data-testid="phage-range-input"]')
    await rangeInput.setValue('HJV001-002')
    await rangeInput.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    const boxes = wrapper
      .get('[data-testid="phage-candidate-list"]')
      .findAll<HTMLInputElement>('input[type="checkbox"]')
    expect(boxes.map((box) => box.element.checked)).toEqual([true, true])
  })

  it('拖拽框选可批量选中列表内样本', async () => {
    const wrapper = await mountPanel()
    const shell = wrapper.get('.list-shell')
    const items = wrapper.findAll('[data-testid="host-candidate-list"] [data-record-id]')
    expect(items.length).toBe(2)
    shell.element.getBoundingClientRect = () =>
      ({ left: 0, top: 0, right: 200, bottom: 100, width: 200, height: 100, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    items.forEach((item, index) => {
      item.element.getBoundingClientRect = () =>
        ({
          left: 0,
          top: index * 22,
          right: 150,
          bottom: index * 22 + 20,
          width: 150,
          height: 20,
          x: 0,
          y: 0,
          toJSON: () => ({}),
        }) as DOMRect
    })

    const dispatchPointer = (type: string, clientX: number, clientY: number): void => {
      const event = new Event(type, { bubbles: true })
      Object.defineProperties(event, {
        clientX: { value: clientX },
        clientY: { value: clientY },
        button: { value: 0 },
        pointerId: { value: 1 },
      })
      shell.element.dispatchEvent(event)
    }

    dispatchPointer('pointerdown', 5, 5)
    dispatchPointer('pointermove', 140, 40)
    dispatchPointer('pointerup', 140, 40)
    await flushPromises()

    const boxes = wrapper.get('[data-testid="host-candidate-list"]').findAll<HTMLInputElement>('input[type="checkbox"]')
    expect(boxes.map((box) => box.element.checked)).toEqual([true, true])
  })

  it('按属码分组并支持整属选中', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="host-genus-select"]').trigger('click')
    const panel = wrapper.get('[data-testid="host-genus-select-panel"]')
    expect(panel.text()).toContain('全部属（2）')
    expect(panel.text()).toContain('KP')
    expect(panel.text()).toContain('Klebsiella pneumoniae')

    await panel.get('[data-testid="host-genus-select-option-KP"]').setValue(true)
    await wrapper.get('[data-testid="select-host-genus-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('2/2')
    wrapper.unmount()
  })

  it('同属内可按种细分多选', async () => {
    const store = useStrainStore()
    store.records = [
      ...store.records,
      {
        id: 'b3',
        name: 'KP-103',
        sampleCode: 'KP-103',
        species: 'Klebsiella oxytoca',
        sampleType: 'Bacteria',
      },
    ] as never
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="host-genus-select"]').trigger('click')
    const panel = wrapper.get('[data-testid="host-genus-select-panel"]')
    await panel.get('[data-testid="host-genus-select-expand-KP"]').trigger('click')
    await panel.get('[data-testid="host-genus-select-species-Klebsiella oxytoca"]').setValue(true)
    await flushPromises()

    await wrapper.get('[data-testid="select-host-genus-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('1/3')
    const checked = wrapper
      .get('[data-testid="host-candidate-list"]')
      .findAll('input[type="checkbox"]')
      .map((box) => (box.element as HTMLInputElement).checked)
    expect(checked.filter(Boolean)).toHaveLength(1)
    wrapper.unmount()
  })

  it('再次框选已选中的样本可取消选择', async () => {
    const wrapper = await mountPanel()
    const rangeInput = wrapper.get('[data-testid="host-range-input"]')
    await rangeInput.setValue('KP-101~KP-102')
    await rangeInput.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    const shell = wrapper.get('.list-shell')
    const items = wrapper.findAll('[data-testid="host-candidate-list"] [data-record-id]')
    shell.element.getBoundingClientRect = () =>
      ({ left: 0, top: 0, right: 200, bottom: 100, width: 200, height: 100, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    items.forEach((item, index) => {
      item.element.getBoundingClientRect = () =>
        ({
          left: 0,
          top: index * 22,
          right: 150,
          bottom: index * 22 + 20,
          width: 150,
          height: 20,
          x: 0,
          y: 0,
          toJSON: () => ({}),
        }) as DOMRect
    })

    const dispatchPointer = (type: string, clientX: number, clientY: number, target: HTMLElement = shell.element): void => {
      const event = new Event(type, { bubbles: true })
      Object.defineProperties(event, {
        clientX: { value: clientX },
        clientY: { value: clientY },
        button: { value: 0 },
        pointerId: { value: 1 },
      })
      target.dispatchEvent(event)
    }

    // 从已选中的首个样本上起拖，按「取消选择」语义处理
    dispatchPointer('pointerdown', 5, 5, items[0].element)
    dispatchPointer('pointermove', 140, 40)
    dispatchPointer('pointerup', 140, 40)
    await flushPromises()

    const boxes = wrapper.get('[data-testid="host-candidate-list"]').findAll<HTMLInputElement>('input[type="checkbox"]')
    expect(boxes.map((box) => box.element.checked)).toEqual([false, false])
  })

  it('中文输入法组字态按回车不应触发新建实验或编号区间应用', async () => {
    const wrapper = mount(ExperimentDesignPanel, {
      props: { panelId: null, panel: null },
    })
    await flushPromises()
    const input = wrapper.get('[data-testid="new-experiment-name-input"]')
    await input.setValue('弧菌配型')
    await input.trigger('keydown', { key: 'Enter', isComposing: true })
    await flushPromises()
    expect(mockCreateMatchingPanel).not.toHaveBeenCalled()

    await input.trigger('keydown', { key: 'Enter', isComposing: false })
    await flushPromises()
    expect(mockCreateMatchingPanel).toHaveBeenCalledTimes(1)
  })
})
