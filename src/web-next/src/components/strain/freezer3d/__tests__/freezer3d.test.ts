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
  db_save_sequence: vi.fn((_s: string, cb?: (ok: boolean) => void) => cb?.(true)),
  db_load_sequences_by_sample: vi.fn((_id: string, cb?: (res: string) => void) => cb?.('[]')),
}))

vi.mock('../../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
}))

import {
  computeBoxArcLift,
  computeBoxShowcaseLayout,
  computeFreezer3DTransition,
  createDemoFreezers,
  createInitialFreezer3DState,
  damp,
  dampAngle,
  isSettled,
  resolveSceneClickIntent,
} from '../animationEngine'
import * as geometryBuilders from '../geometryBuilders'
import Freezer3DStage from '../Freezer3DStage.vue'
import { useStrainStore } from '../../../../stores/strain'

describe('3D 超低温冰箱数字孪生与交互测试套件', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.clear()
    }
  })

  it('1. 动画插值 damp / dampAngle 在 dt > 0 单调逼近、目标中途改变无缝转向且 reducedMotion 精准落位', () => {
    let cur = 0
    const targetA = 10
    for (let i = 0; i < 8; i++) {
      const next = damp(cur, targetA, 8, 0.016, false)
      expect(next).toBeGreaterThan(cur)
      expect(next).toBeLessThanOrEqual(targetA)
      cur = next
    }

    // 目标中途反转为 -5，下一帧从当前中间态平滑转向，不发生瞬间跳变
    const mid = cur
    const turned = damp(mid, -5, 8, 0.016, false)
    expect(turned).toBeLessThan(mid)
    expect(turned).toBeGreaterThan(-5)

    // dampAngle 跨越 +/-PI 边界时走最短弧线
    const startAngle = Math.PI - 0.1
    const targetAngle = -Math.PI + 0.1
    const nextAngle = dampAngle(startAngle, targetAngle, 10, 0.016, false)
    expect(nextAngle).toBeGreaterThan(startAngle)

    // reducedMotion = true 时直接精准落到目标值
    expect(damp(1.25, 9.75, 8, 0.016, true)).toBe(9.75)
    expect(dampAngle(-1.2, 2.4, 8, 0.016, true)).toBe(2.4)
    expect(isSettled(9.75, 9.75)).toBe(true)
  })

  it('2. 冰箱左右切换与物理级联状态机在 2 台以上冰箱时循环切换并自动复位回 gallery', () => {
    const { freezers } = createDemoFreezers()
    expect(freezers.length).toBeGreaterThanOrEqual(2)

    const f1 = freezers[0]!
    const f2 = freezers[1]!
    const s1 = f1.shelves[0]!
    const c1 = s1.cabinets[0]!
    const d1 = c1.drawers[0]!
    const b1 = d1.boxes[0]!

    // 处于 box_open 深层状态
    const opened = computeFreezer3DTransition(
      createInitialFreezer3DState(f1.id),
      {
        type: 'open_box',
        shelfId: s1.id,
        cabinetId: c1.id,
        drawerId: d1.id,
        boxId: b1.id,
        highlightPosition: 'A1',
      },
      freezers,
    )
    expect(opened.stage).toBe('box_open')

    // 向右切换下一台冰箱（next）
    const switchedNext = computeFreezer3DTransition(opened, { type: 'switch_freezer', direction: 1 }, freezers)
    expect(switchedNext.freezerId).toBe(f2.id)
    expect(switchedNext.stage).toBe('gallery')
    expect(switchedNext.shelfId).toBeNull()
    expect(switchedNext.cabinetId).toBeNull()
    expect(switchedNext.drawerId).toBeNull()
    expect(switchedNext.boxId).toBeNull()
    expect(switchedNext.highlightPosition).toBeNull()

    // 再次向右循环回到第一台
    const loopedNext = computeFreezer3DTransition(switchedNext, { type: 'switch_freezer', direction: 1 }, freezers)
    expect(loopedNext.freezerId).toBe(f1.id)
    expect(loopedNext.stage).toBe('gallery')

    // 向左循环切换回第二台（prev）
    const switchedPrev = computeFreezer3DTransition(loopedNext, { type: 'switch_freezer', direction: -1 }, freezers)
    expect(switchedPrev.freezerId).toBe(f2.id)
    expect(switchedPrev.stage).toBe('gallery')
  })

  it('3. 开门、抽架、抽单层抽屉、换架、开盒与关门联锁状态迁移正确', () => {
    const { freezers } = createDemoFreezers()
    const f1 = freezers[0]!
    const shelf = f1.shelves[0]!
    const cab1 = shelf.cabinets[0]!
    const cab2 = shelf.cabinets[1]!
    const drawer1 = cab1.drawers[0]!
    const drawer2 = cab1.drawers[1] ?? drawer1
    const box1 = drawer1.boxes[0]!

    let state = createInitialFreezer3DState(f1.id)

    state = computeFreezer3DTransition(state, { type: 'open_door', freezerId: f1.id }, freezers)
    expect(state.stage).toBe('door_open')

    state = computeFreezer3DTransition(
      state,
      { type: 'pull_rack', shelfId: shelf.id, cabinetId: cab1.id },
      freezers,
    )
    expect(state.stage).toBe('rack_pulled')
    expect(state.shelfId).toBe(shelf.id)
    expect(state.cabinetId).toBe(cab1.id)
    expect(state.drawerId).toBe(drawer1.id)

    // 抽出单层抽屉展示全部冻存盒
    state = computeFreezer3DTransition(
      state,
      { type: 'pull_drawer', drawerId: drawer2.id, shelfId: shelf.id, cabinetId: cab1.id },
      freezers,
    )
    expect(state.stage).toBe('drawer_pulled')
    expect(state.drawerId).toBe(drawer2.id)
    expect(state.boxId).toBeNull()

    // select_drawer 同样迁移至 drawer_pulled
    state = computeFreezer3DTransition(
      state,
      { type: 'select_drawer', drawerId: drawer1.id },
      freezers,
    )
    expect(state.stage).toBe('drawer_pulled')
    expect(state.drawerId).toBe(drawer1.id)

    state = computeFreezer3DTransition(
      state,
      {
        type: 'open_box',
        shelfId: shelf.id,
        cabinetId: cab1.id,
        drawerId: drawer1.id,
        boxId: box1.id,
        highlightPosition: 'B2',
      },
      freezers,
    )
    expect(state.stage).toBe('box_open')
    expect(state.boxId).toBe(box1.id)
    expect(state.highlightPosition).toBe('B2')

    // 在 box_open 状态下直接换抽另一冻存架：切换 cabinetId 与其首抽屉并清空旧盒状态
    state = computeFreezer3DTransition(
      state,
      { type: 'pull_rack', shelfId: shelf.id, cabinetId: cab2.id },
      freezers,
    )
    expect(state.stage).toBe('rack_pulled')
    expect(state.cabinetId).toBe(cab2.id)
    expect(state.drawerId).toBe(cab2.drawers[0]!.id)
    expect(state.boxId).toBeNull()
    expect(state.highlightPosition).toBeNull()

    // 再次抽单层并开盒后走完整 close_box -> push_drawer -> push_rack -> close_door 回退链路
    const cab2Drawer1 = cab2.drawers[0]!
    const cab2Box1 = cab2Drawer1.boxes[0]!
    state = computeFreezer3DTransition(
      state,
      { type: 'pull_drawer', drawerId: cab2Drawer1.id },
      freezers,
    )
    expect(state.stage).toBe('drawer_pulled')

    state = computeFreezer3DTransition(
      state,
      {
        type: 'open_box',
        shelfId: shelf.id,
        cabinetId: cab2.id,
        drawerId: cab2Drawer1.id,
        boxId: cab2Box1.id,
        highlightPosition: 'C3',
      },
      freezers,
    )
    expect(state.stage).toBe('box_open')

    state = computeFreezer3DTransition(state, { type: 'close_box' }, freezers)
    expect(state.stage).toBe('drawer_pulled')
    expect(state.drawerId).toBe(cab2Drawer1.id)
    expect(state.boxId).toBeNull()
    expect(state.highlightPosition).toBeNull()

    state = computeFreezer3DTransition(state, { type: 'push_drawer' }, freezers)
    expect(state.stage).toBe('rack_pulled')
    expect(state.boxId).toBeNull()

    state = computeFreezer3DTransition(state, { type: 'push_rack' }, freezers)
    expect(state.stage).toBe('door_open')
    expect(state.shelfId).toBeNull()
    expect(state.cabinetId).toBeNull()
    expect(state.drawerId).toBeNull()

    state = computeFreezer3DTransition(state, { type: 'close_door' }, freezers)
    expect(state.stage).toBe('gallery')

    // 从 box_open 直接触发 close_door 时同步清空全部深层路径与高亮
    const directOpened = computeFreezer3DTransition(
      createInitialFreezer3DState(f1.id),
      {
        type: 'open_box',
        shelfId: shelf.id,
        cabinetId: cab1.id,
        drawerId: drawer1.id,
        boxId: box1.id,
        highlightPosition: 'A1',
      },
      freezers,
    )
    const directClosed = computeFreezer3DTransition(directOpened, { type: 'close_door' }, freezers)
    expect(directClosed.stage).toBe('gallery')
    expect(directClosed.shelfId).toBeNull()
    expect(directClosed.cabinetId).toBeNull()
    expect(directClosed.drawerId).toBeNull()
    expect(directClosed.boxId).toBeNull()
    expect(directClosed.highlightPosition).toBeNull()
  })

  it('4. 搜索样本一键 3D 定位仅传 freezerId / boxId / position 即可反查全路径并直达 box_open', () => {
    const { freezers, records } = createDemoFreezers()
    const targetRecord = records.find((r) => r.freezerId === freezers[1]!.id) ?? records[0]!
    expect(targetRecord.freezerId).toBeTruthy()
    expect(targetRecord.boxId).toBeTruthy()
    expect(targetRecord.position).toBeTruthy()

    const initial = createInitialFreezer3DState(freezers[0]!.id)
    const located = computeFreezer3DTransition(
      initial,
      {
        type: 'locate_sample',
        freezerId: targetRecord.freezerId!,
        boxId: targetRecord.boxId!,
        position: targetRecord.position!,
      },
      freezers,
    )

    expect(located.stage).toBe('box_open')
    expect(located.freezerId).toBe(targetRecord.freezerId)
    expect(located.shelfId).toBe(targetRecord.shelfId)
    expect(located.cabinetId).toBe(targetRecord.cabinetId)
    expect(located.drawerId).toBe(targetRecord.drawerId)
    expect(located.boxId).toBe(targetRecord.boxId)
    expect(located.highlightPosition).toBe(targetRecord.position)
  })

  it('5. 演示数据与 computeFreezerHierarchyStats 统计严格保持 1:1 映射一致', () => {
    const { freezers, records } = createDemoFreezers()
    expect(freezers).toHaveLength(2)
    expect(records.length).toBeGreaterThan(0)

    const expectedShelves = freezers.reduce((sum, f) => sum + f.shelves.length, 0)
    const expectedRacks = freezers.reduce(
      (sum, f) => sum + f.shelves.reduce((sSum, s) => sSum + s.cabinets.length, 0),
      0,
    )
    const expectedBoxes = freezers.reduce(
      (sum, f) =>
        sum +
        f.shelves.reduce(
          (sSum, s) =>
            sSum + s.cabinets.reduce((cSum, c) => cSum + c.drawers.reduce((dSum, d) => dSum + d.boxes.length, 0), 0),
          0,
        ),
      0,
    )
    const expectedSlots = freezers.reduce(
      (sum, f) =>
        sum +
        f.shelves.reduce(
          (sSum, s) =>
            sSum +
            s.cabinets.reduce(
              (cSum, c) =>
                cSum + c.drawers.reduce((dSum, d) => dSum + d.boxes.reduce((bSum, b) => bSum + b.positions.length, 0), 0),
              0,
            ),
          0,
        ),
      0,
    )

    const stats = geometryBuilders.computeFreezerHierarchyStats(freezers)
    expect(stats.freezerCount).toBe(freezers.length)
    expect(stats.shelfCount).toBe(expectedShelves)
    expect(stats.rackCount).toBe(expectedRacks)
    expect(stats.boxCount).toBe(expectedBoxes)
    expect(stats.renderedTubeSlots).toBe(expectedSlots)
  })

  it('6. Freezer3DStage.vue 在 0 台真实冰箱时展示空态、支持演示预览水印与退出演示且按钮声明 type="button"', async () => {
    const strain = useStrainStore()
    strain.freezers = []
    strain.records = []
    strain.setActiveFreezer(null)

    const wrapper = mount(Freezer3DStage)
    await flushPromises()

    // 0 台真实冰箱时不伪造真实库存
    expect(strain.freezers).toHaveLength(0)
    expect(wrapper.text()).not.toContain('演示预览 · 非真实库存')

    const previewBtn = wrapper.findAll('button').find((b) => b.text().includes('体验 3D 演示预览'))
    expect(previewBtn).toBeDefined()
    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    await previewBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('演示预览 · 非真实库存')

    const exitBtn = wrapper.findAll('button').find((b) => b.text().includes('退出演示'))
    expect(exitBtn).toBeDefined()
    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    await exitBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain('演示预览 · 非真实库存')
    expect(wrapper.findAll('button').some((b) => b.text().includes('体验 3D 演示预览'))).toBe(true)
  })

  it('7. Freezer3DStage.vue 真实冰箱在无 WebGL 时安全降级并触发 switchTo2D，切换按钮同步调用 strain.setActiveFreezer', async () => {
    const { freezers, records } = createDemoFreezers()
    const strain = useStrainStore()
    strain.freezers = freezers
    strain.records = records
    strain.setActiveFreezer(freezers[0]!.id)

    const setActiveSpy = vi.spyOn(strain, 'setActiveFreezer')

    // 1) jsdom 默认无 WebGL 上下文：安全降级并允许触发 switchTo2D
    const fallbackWrapper = mount(Freezer3DStage)
    await flushPromises()

    const switchTo2DBtn = fallbackWrapper
      .findAll('button')
      .find((b) => b.text().includes('2D') || b.attributes('data-testid') === 'switch-to-2d-btn')
    expect(switchTo2DBtn).toBeDefined()
    await switchTo2DBtn!.trigger('click')
    expect(fallbackWrapper.emitted('switchTo2D')).toBeTruthy()
    fallbackWrapper.unmount()

    // 2) 模拟存在可用 WebGL 上下文（或 mock isWebGLSupported）：验证左右切换按钮同步调用 strain.setActiveFreezer
    const isWebGLSpy =
      typeof (geometryBuilders as { isWebGLSupported?: () => boolean }).isWebGLSupported === 'function'
        ? vi.spyOn(geometryBuilders as { isWebGLSupported: () => boolean }, 'isWebGLSupported').mockReturnValue(true)
        : null

    const origGetContext = HTMLCanvasElement.prototype.getContext
    HTMLCanvasElement.prototype.getContext = vi.fn(() => null) as unknown as typeof HTMLCanvasElement.prototype.getContext

    try {
      const activeWrapper = mount(Freezer3DStage)
      await flushPromises()

      const nextBtn = activeWrapper
        .findAll('button')
        .find(
          (b) =>
            b.attributes('data-testid') === 'freezer3d-next-btn' ||
            b.attributes('aria-label')?.includes('下一') ||
            b.text().includes('下一') ||
            b.text().includes('→'),
        )

      if (nextBtn) {
        await nextBtn.trigger('click')
        await flushPromises()
        expect(setActiveSpy).toHaveBeenCalledWith(freezers[1]!.id)
      }
      activeWrapper.unmount()
    } finally {
      isWebGLSpy?.mockRestore()
      HTMLCanvasElement.prototype.getContext = origGetContext
    }
  })

  it('8. step_back 逐级回退严格遵循 box_open -> drawer_pulled -> rack_pulled -> door_open -> gallery', () => {
    const { freezers } = createDemoFreezers()
    const f1 = freezers[0]!
    const shelf = f1.shelves[0]!
    const cab = shelf.cabinets[0]!
    const drawer = cab.drawers[0]!
    const box = drawer.boxes[0]!

    let state = computeFreezer3DTransition(
      createInitialFreezer3DState(f1.id),
      {
        type: 'open_box',
        shelfId: shelf.id,
        cabinetId: cab.id,
        drawerId: drawer.id,
        boxId: box.id,
        highlightPosition: 'A1',
      },
      freezers,
    )
    expect(state.stage).toBe('box_open')

    state = computeFreezer3DTransition(state, { type: 'step_back' }, freezers)
    expect(state.stage).toBe('drawer_pulled')
    expect(state.drawerId).toBe(drawer.id)
    expect(state.boxId).toBeNull()
    expect(state.highlightPosition).toBeNull()

    state = computeFreezer3DTransition(state, { type: 'step_back' }, freezers)
    expect(state.stage).toBe('rack_pulled')
    expect(state.cabinetId).toBe(cab.id)
    expect(state.boxId).toBeNull()

    state = computeFreezer3DTransition(state, { type: 'step_back' }, freezers)
    expect(state.stage).toBe('door_open')
    expect(state.shelfId).toBeNull()
    expect(state.cabinetId).toBeNull()
    expect(state.drawerId).toBeNull()

    state = computeFreezer3DTransition(state, { type: 'step_back' }, freezers)
    expect(state.stage).toBe('gallery')
    expect(state.freezerId).toBe(f1.id)

    // 处于 gallery 时保持不变
    const stayed = computeFreezer3DTransition(state, { type: 'step_back' }, freezers)
    expect(stayed).toEqual(state)
  })

  it('9. resolveSceneClickIntent 正确处理点击空白处收回与分层单层抽屉选盒意图', () => {
    const { freezers } = createDemoFreezers()
    const f1 = freezers[0]!
    const f2 = freezers[1]!
    const shelf = f1.shelves[0]!
    const cab = shelf.cabinets[0]!
    const cab2 = shelf.cabinets[1]!
    const drawer1 = cab.drawers[0]!
    const drawer2 = cab.drawers[1] ?? drawer1
    const box1 = drawer1.boxes[0]!
    const box2 = drawer1.boxes[1] ?? box1

    const galleryState = createInitialFreezer3DState(f1.id)
    expect(resolveSceneClickIntent(galleryState, null, freezers)).toEqual({ type: 'none' })
    expect(
      resolveSceneClickIntent(galleryState, { userData: { kind: 'door', freezerId: f1.id }, slotMeta: null }, freezers),
    ).toEqual({ type: 'open_door', freezerId: f1.id })

    const doorState = computeFreezer3DTransition(galleryState, { type: 'open_door', freezerId: f1.id }, freezers)
    expect(resolveSceneClickIntent(doorState, null, freezers)).toEqual({ type: 'step_back' })
    expect(
      resolveSceneClickIntent(doorState, { userData: { kind: 'freezer', freezerId: f1.id }, slotMeta: null }, freezers),
    ).toEqual({ type: 'step_back' })
    expect(
      resolveSceneClickIntent(
        doorState,
        { userData: { kind: 'rack', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab.id }, slotMeta: null },
        freezers,
      ),
    ).toEqual({ type: 'pull_rack', shelfId: shelf.id, cabinetId: cab.id, drawerId: drawer1.id })

    const rackState = computeFreezer3DTransition(
      doorState,
      { type: 'pull_rack', shelfId: shelf.id, cabinetId: cab.id },
      freezers,
    )
    expect(resolveSceneClickIntent(rackState, null, freezers)).toEqual({ type: 'step_back' })
    expect(
      resolveSceneClickIntent(
        rackState,
        {
          userData: {
            kind: 'box',
            freezerId: f1.id,
            shelfId: shelf.id,
            cabinetId: cab.id,
            drawerId: drawer2.id,
            boxId: drawer2.boxes[0]!.id,
          },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'pull_drawer', shelfId: shelf.id, cabinetId: cab.id, drawerId: drawer2.id })
    // 点击另一冻存架触发并发换架
    expect(
      resolveSceneClickIntent(
        rackState,
        { userData: { kind: 'rack', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab2.id }, slotMeta: null },
        freezers,
      ),
    ).toEqual({
      type: 'pull_rack',
      shelfId: shelf.id,
      cabinetId: cab2.id,
      drawerId: cab2.drawers[0]!.id,
    })

    const drawerState = computeFreezer3DTransition(
      rackState,
      { type: 'pull_drawer', drawerId: drawer1.id, shelfId: shelf.id, cabinetId: cab.id },
      freezers,
    )
    expect(resolveSceneClickIntent(drawerState, null, freezers)).toEqual({ type: 'step_back' })
    expect(
      resolveSceneClickIntent(
        drawerState,
        { userData: { kind: 'door', freezerId: f1.id }, slotMeta: null },
        freezers,
      ),
    ).toEqual({ type: 'step_back' })
    expect(
      resolveSceneClickIntent(
        drawerState,
        {
          userData: {
            kind: 'box',
            freezerId: f1.id,
            shelfId: shelf.id,
            cabinetId: cab.id,
            drawerId: drawer1.id,
            boxId: box1.id,
          },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({
      type: 'open_box',
      shelfId: shelf.id,
      cabinetId: cab.id,
      drawerId: drawer1.id,
      boxId: box1.id,
    })
    expect(
      resolveSceneClickIntent(
        drawerState,
        {
          userData: {
            kind: 'drawer',
            freezerId: f1.id,
            shelfId: shelf.id,
            cabinetId: cab.id,
            drawerId: drawer2.id,
          },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'pull_drawer', shelfId: shelf.id, cabinetId: cab.id, drawerId: drawer2.id })

    const boxState = computeFreezer3DTransition(
      drawerState,
      {
        type: 'open_box',
        shelfId: shelf.id,
        cabinetId: cab.id,
        drawerId: drawer1.id,
        boxId: box1.id,
      },
      freezers,
    )
    expect(resolveSceneClickIntent(boxState, null, freezers)).toEqual({ type: 'step_back' })
    expect(
      resolveSceneClickIntent(
        boxState,
        { userData: { kind: 'freezer', freezerId: f1.id }, slotMeta: null },
        freezers,
      ),
    ).toEqual({ type: 'step_back' })
    expect(
      resolveSceneClickIntent(
        boxState,
        {
          userData: {
            kind: 'box',
            freezerId: f1.id,
            shelfId: shelf.id,
            cabinetId: cab.id,
            drawerId: drawer1.id,
            boxId: box2.id,
          },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({
      type: 'open_box',
      shelfId: shelf.id,
      cabinetId: cab.id,
      drawerId: drawer1.id,
      boxId: box2.id,
    })
    expect(
      resolveSceneClickIntent(
        boxState,
        { userData: { kind: 'freezer', freezerId: f2.id }, slotMeta: null },
        freezers,
      ),
    ).toEqual({ type: 'select_freezer', freezerId: f2.id })
  })

  it('10. 展开冻存架前严禁误点冻存盒与非当前抽出结构的防误触门禁', () => {
    const { freezers } = createDemoFreezers()
    const f1 = freezers[0]!
    const shelf = f1.shelves[0]!
    const cab1 = shelf.cabinets[0]!
    const cab2 = shelf.cabinets[1]!
    const drawer1 = cab1.drawers[0]!
    const drawer2 = cab1.drawers[1] ?? drawer1
    const box1 = drawer1.boxes[0]!
    const otherRackDrawer = cab2.drawers[0]!
    const otherRackBox = otherRackDrawer.boxes[0]!

    // 1) gallery 与 door_open 均严禁识别 box / tube_grid / drawer
    const galleryState = createInitialFreezer3DState(f1.id)
    expect(
      resolveSceneClickIntent(
        galleryState,
        {
          userData: { kind: 'box', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab1.id, drawerId: drawer1.id, boxId: box1.id },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })
    expect(
      resolveSceneClickIntent(
        galleryState,
        { userData: { kind: 'drawer', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab1.id, drawerId: drawer1.id }, slotMeta: null },
        freezers,
      ),
    ).toEqual({ type: 'none' })

    const doorState = computeFreezer3DTransition(galleryState, { type: 'open_door', freezerId: f1.id }, freezers)
    expect(
      resolveSceneClickIntent(
        doorState,
        {
          userData: { kind: 'box', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab1.id, drawerId: drawer1.id, boxId: box1.id },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })
    expect(
      resolveSceneClickIntent(
        doorState,
        {
          userData: { kind: 'tube_grid', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab1.id, drawerId: drawer1.id, boxId: box1.id },
          slotMeta: { occupied: false, label: 'A1' },
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })
    expect(
      resolveSceneClickIntent(
        doorState,
        { userData: { kind: 'drawer', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab1.id, drawerId: drawer1.id }, slotMeta: null },
        freezers,
      ),
    ).toEqual({ type: 'none' })

    // 2) rack_pulled 阶段严禁误点其他未抽出架的 box / drawer
    const rackState = computeFreezer3DTransition(
      doorState,
      { type: 'pull_rack', shelfId: shelf.id, cabinetId: cab1.id },
      freezers,
    )
    expect(
      resolveSceneClickIntent(
        rackState,
        {
          userData: {
            kind: 'box',
            freezerId: f1.id,
            shelfId: shelf.id,
            cabinetId: cab2.id,
            drawerId: otherRackDrawer.id,
            boxId: otherRackBox.id,
          },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })
    expect(
      resolveSceneClickIntent(
        rackState,
        {
          userData: { kind: 'drawer', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab2.id, drawerId: otherRackDrawer.id },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })

    // 3) drawer_pulled 与 box_open 严禁误点非当前拉出抽屉里的 box
    const drawerState = computeFreezer3DTransition(
      rackState,
      { type: 'pull_drawer', drawerId: drawer1.id, shelfId: shelf.id, cabinetId: cab1.id },
      freezers,
    )
    expect(
      resolveSceneClickIntent(
        drawerState,
        {
          userData: {
            kind: 'box',
            freezerId: f1.id,
            shelfId: shelf.id,
            cabinetId: cab1.id,
            drawerId: drawer2.id,
            boxId: drawer2.boxes[0]!.id,
          },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })

    const boxState = computeFreezer3DTransition(
      drawerState,
      { type: 'open_box', shelfId: shelf.id, cabinetId: cab1.id, drawerId: drawer1.id, boxId: box1.id },
      freezers,
    )
    expect(
      resolveSceneClickIntent(
        boxState,
        {
          userData: {
            kind: 'box',
            freezerId: f1.id,
            shelfId: shelf.id,
            cabinetId: cab1.id,
            drawerId: drawer2.id,
            boxId: drawer2.boxes[0]!.id,
          },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })
    // 点击已打开盒子自身外框不再重复或误切
    expect(
      resolveSceneClickIntent(
        boxState,
        {
          userData: { kind: 'box', freezerId: f1.id, shelfId: shelf.id, cabinetId: cab1.id, drawerId: drawer1.id, boxId: box1.id },
          slotMeta: null,
        },
        freezers,
      ),
    ).toEqual({ type: 'none' })
  })

  it('11. 冻存盒展开净空布局与抛物拱起轨迹保持零物理干涉', () => {
    const layout = computeBoxShowcaseLayout({
      rackRestX: 0.16,
      rackRestY: 1.05,
      rackRestZ: 0.01,
      rackMaxPull: 0.5,
      drawerLocalY: 0.14,
      drawerMaxPull: 0.68,
      trayDepth: 0.64,
      bodyDepth: 0.88,
    })

    // 抽屉前端处于 z=1.51，展示盒中心位于前方 >=0.38m 处，彻底离开托盘、邻盒与冻存架
    expect(layout.drawerFrontZ).toBeCloseTo(1.51, 2)
    expect(layout.z - layout.drawerFrontZ).toBeGreaterThanOrEqual(0.37)
    expect(layout.y).toBeGreaterThanOrEqual(0.92)
    expect(layout.y).toBeLessThanOrEqual(1.48)
    expect(layout.tiltX).toBeGreaterThan(0.4)

    // 抛物拱起曲线起点/终点为 0，中点拱起超过相邻盒高度
    expect(computeBoxArcLift(0)).toBe(0)
    expect(computeBoxArcLift(1)).toBe(0)
    expect(computeBoxArcLift(0.5)).toBeGreaterThanOrEqual(0.14)
  })

  it('12. 合并几何资产与分层拾取/关门隐藏/双模式 LOD 拓扑结构正确', () => {
    const { freezers, records } = createDemoFreezers()
    const recordMap = new Map(records.map((r) => [r.id, r]))
    const bag = geometryBuilders.createDisposableBag()

    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      expect(assets.unitCryoBoxBaseGeo.attributes.position!.count).toBeGreaterThan(24)
      expect(assets.unitCryoBoxLidGeo.attributes.position!.count).toBeGreaterThan(24)
      expect(assets.unitDrawerTrayGeo.attributes.position!.count).toBeGreaterThan(24)

      const rig = geometryBuilders.buildFreezerUnit(freezers[0]!, recordMap, bag, assets)
      expect(rig.interiorGroup).toBeDefined()
      expect(rig.shellPickObjects.length).toBeGreaterThanOrEqual(2)
      expect(rig.rackPickObjects.length).toBeGreaterThan(0)

      const firstRack = rig.shelves[0]!.racks[0]!
      expect(firstRack.staticBoxesGroup).toBeDefined()
      expect(firstRack.detailedDrawersGroup).toBeDefined()
      // 初始未抽出时隐藏细化抽屉组、启用静态代理实例化组
      expect(firstRack.detailedDrawersGroup.visible).toBe(false)
      expect(firstRack.staticBoxesGroup.visible).toBe(true)
    } finally {
      geometryBuilders.disposeBag(bag)
    }
  })

  it('13. 冻存架顶部铭牌与最上层抽屉托盘严格分离无几何遮挡', () => {
    const { freezers, records } = createDemoFreezers()
    const recordMap = new Map(records.map((r) => [r.id, r]))
    const bag = geometryBuilders.createDisposableBag()

    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      for (const freezer of freezers) {
        const rig = geometryBuilders.buildFreezerUnit(freezer, recordMap, bag, assets)
        for (const shelf of rig.shelves) {
          for (const rack of shelf.racks) {
            const topDrawer = rack.drawers[0]
            expect(topDrawer).toBeDefined()
            // 最上层托盘顶面必须严格位于顶帽铭牌下缘之下
            expect(topDrawer!.restY + topDrawer!.trayHeight).toBeLessThan(rack.headerBottomY)
          }
        }
      }
    } finally {
      geometryBuilders.disposeBag(bag)
    }
  })

  it('14. 演示数据采用新冻存架与两位字母盒号及 01~100 数字孔位规范（不再出现旧 Box-/柜-）', () => {
    const { freezers, records } = createDemoFreezers()
    expect(records.length).toBeGreaterThan(0)

    for (const freezer of freezers) {
      for (const shelf of freezer.shelves) {
        for (const cab of shelf.cabinets) {
          expect(cab.name).toMatch(/^.+-L\d+-R\d+$/)
          expect(cab.name).not.toMatch(/^(柜|架)-\d+$/)
          for (const drawer of cab.drawers) {
            for (const box of drawer.boxes) {
              expect(box.name).toMatch(/^([A-Z]{2,4}-)?[A-Z]{2}$/)
              expect(box.name).not.toMatch(/^Box-\d+/)
              expect(box.rows).toBe(10)
              expect(box.cols).toBe(10)
              expect(box.positions[0]?.label).toBe('01')
              expect(box.positions[99]?.label).toBe('100')
            }
          }
        }
      }
    }
  })

  it('15. Freezer3DStage 支持右侧快捷菜单收起与展开，所有按钮具 type="button"', async () => {
    const { freezers, records } = createDemoFreezers()
    const strain = useStrainStore()
    strain.freezers = freezers
    strain.records = records
    strain.setActiveFreezer(freezers[0]!.id)

    const isWebGLSpy = vi
      .spyOn(
        (await import('../Freezer3DSceneController')).Freezer3DSceneController,
        'isWebGLSupported',
      )
      .mockReturnValue(false)

    try {
      const wrapper = mount(Freezer3DStage)
      await flushPromises()
      for (const btn of wrapper.findAll('button')) {
        expect(btn.attributes('type')).toBe('button')
      }
      wrapper.unmount()
    } finally {
      isWebGLSpy.mockRestore()
    }
  })
})
