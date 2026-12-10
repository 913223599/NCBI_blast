import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import PlateOrderDialog from '../modules/matching/components/PlateOrderDialog.vue'
import type { PlateLayout, PlatePoint } from '../../utils/plateLayout'

const POINTS: PlatePoint[] = [
  { label: 'A1', index: 0, row: 0, col: 0, x: 0.2, y: 0.2 },
  { label: 'A2', index: 1, row: 0, col: 1, x: 0.8, y: 0.2 },
  { label: 'B1', index: 2, row: 1, col: 0, x: 0.2, y: 0.8 },
  { label: 'B2', index: 3, row: 1, col: 1, x: 0.8, y: 0.8 },
]

function makeLayout(): PlateLayout {
  return { shape: 'square', capacity: 4, points: POINTS.map((point) => ({ ...point })), warnings: [] }
}

function dispatchDrag(target: Element, type: string, init: { clientX?: number; clientY?: number } = {}): void {
  const event = new Event(type, { bubbles: true, cancelable: true })
  Object.defineProperties(event, {
    clientX: { value: init.clientX ?? 0 },
    clientY: { value: init.clientY ?? 0 },
  })
  target.dispatchEvent(event)
}

async function mountDialog(extra: Record<string, unknown> = {}) {
  const wrapper = mount(PlateOrderDialog, {
    props: {
      open: true,
      layout: makeLayout(),
      defaultOrder: ['A1', 'A2', 'B1', 'B2'],
      allowLayoutEditing: true,
      ...extra,
    },
  })
  await flushPromises()
  const dialogEl = document.querySelector('[data-testid="plate-order-dialog"]') as HTMLElement
  return { wrapper, dialog: new DOMWrapper(dialogEl) }
}

function stubRect(element: Element, rect: Partial<DOMRect>): void {
  element.getBoundingClientRect = () =>
    ({
      left: 0,
      top: 0,
      right: 0,
      bottom: 0,
      width: 0,
      height: 0,
      x: 0,
      y: 0,
      toJSON: () => ({}),
      ...rect,
    }) as DOMRect
}

describe('PlateOrderDialog', () => {
  it('插入模式：拖到目标点位左侧即插入到其前面', async () => {
    const { wrapper, dialog } = await mountDialog()
    const a1 = dialog.get('[data-testid="order-well-A1"]')
    stubRect(a1.element, { width: 100, height: 100 })
    dispatchDrag(dialog.get('[data-testid="order-well-A2"]').element, 'dragstart')
    dispatchDrag(a1.element, 'dragover', { clientX: 10, clientY: 50 })
    dispatchDrag(a1.element, 'drop', { clientX: 10, clientY: 50 })
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    const payload = wrapper.emitted('apply')?.[0]?.[0] as { order: string[] }
    expect(payload.order.slice(0, 2)).toEqual(['A2', 'A1'])
    wrapper.unmount()
  })

  it('交换模式：拖到目标点位即交换两者顺序', async () => {
    const { wrapper, dialog } = await mountDialog()
    await dialog.get('[data-testid="order-mode-swap"]').trigger('click')
    dispatchDrag(dialog.get('[data-testid="order-well-A1"]').element, 'dragstart')
    dispatchDrag(dialog.get('[data-testid="order-well-B1"]').element, 'drop')
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    const payload = wrapper.emitted('apply')?.[0]?.[0] as { order: string[] }
    expect(payload.order).toEqual(['B1', 'A2', 'A1', 'B2'])
    wrapper.unmount()
  })

  it('自由摆放：拖到画布空白处会更新该点位坐标', async () => {
    const { wrapper, dialog } = await mountDialog()
    await dialog.get('[data-testid="order-mode-free"]').trigger('click')
    const canvas = dialog.get('[data-testid="order-canvas"]')
    stubRect(canvas.element, { width: 200, height: 200 })
    dispatchDrag(dialog.get('[data-testid="order-well-A1"]').element, 'dragstart')
    dispatchDrag(canvas.element, 'drop', { clientX: 160, clientY: 40 })
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    const payload = wrapper.emitted('apply')?.[0]?.[0] as { points: PlatePoint[] }
    const moved = payload.points.find((point) => point.label === 'A1')
    expect(moved?.x).toBeCloseTo(0.8, 5)
    expect(moved?.y).toBeCloseTo(0.2, 5)
    expect(moved?.row).toBeNull()
    wrapper.unmount()
  })

  it('可插入与删除占位孔，占位孔并入所在行且与同排对齐', async () => {
    const { wrapper, dialog } = await mountDialog()
    await dialog.get('[data-testid="insert-placeholder-btn"]').trigger('click')
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    const payload = wrapper.emitted('apply')?.[0]?.[0] as { order: string[]; points: PlatePoint[] }
    expect(payload.order).toHaveLength(5)
    const placeholder = payload.points.find((point) => point.placeholder)
    expect(placeholder?.label).toBe('P1')
    expect(placeholder?.row).not.toBeNull()
    const sameRow = payload.points.filter((point) => point.row === placeholder?.row && !point.placeholder)
    expect(sameRow.length).toBeGreaterThan(0)
    // 与同排点位的 y 对齐，且不与任何点位重叠
    for (const sibling of sameRow) {
      expect(placeholder?.y).toBeCloseTo(sibling.y, 6)
      const distance = Math.hypot((placeholder?.x ?? 0) - sibling.x, (placeholder?.y ?? 0) - sibling.y)
      expect(distance).toBeGreaterThan(0.05)
    }
    expect(payload.order[payload.order.length - 1]).toBe('P1')
    wrapper.unmount()
  })

  it('重置位置：自由摆放过的点位回到规则网格', async () => {
    const { wrapper, dialog } = await mountDialog()
    await dialog.get('[data-testid="order-mode-free"]').trigger('click')
    const canvas = dialog.get('[data-testid="order-canvas"]')
    stubRect(canvas.element, { width: 200, height: 200 })
    dispatchDrag(dialog.get('[data-testid="order-well-A1"]').element, 'dragstart')
    dispatchDrag(canvas.element, 'drop', { clientX: 180, clientY: 20 })
    await flushPromises()
    await dialog.get('[data-testid="reset-positions-btn"]').trigger('click')
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    const payload = wrapper.emitted('apply')?.[0]?.[0] as { points: PlatePoint[] }
    const moved = payload.points.find((point) => point.label === 'A1')
    expect(moved?.row).not.toBeNull()
    // 重置后与同排点位对齐，不再停在自由摆放的角落
    const sameRow = payload.points.filter((point) => point.row === moved?.row && point.label !== 'A1')
    expect(sameRow.length).toBeGreaterThan(0)
    expect(sameRow.some((point) => Math.abs(point.y - (moved?.y ?? -1)) < 1e-6)).toBe(true)
    wrapper.unmount()
  })

  it('未开启布局编辑时不显示占位孔按钮', async () => {
    const { wrapper, dialog } = await mountDialog({ allowLayoutEditing: false })
    expect(dialog.find('[data-testid="insert-placeholder-btn"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
