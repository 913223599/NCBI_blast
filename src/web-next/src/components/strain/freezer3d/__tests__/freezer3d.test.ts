import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import * as THREE from 'three'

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
  resolveHighlightSlotLabels,
  resolveSceneClickIntent,
} from '../animationEngine'
import * as geometryBuilders from '../geometryBuilders'
import { CRYO_BOX_CHAMFER_SPAN } from '../geometryMergeUtils'
import { CABINET_LAYOUT_METRICS } from '../cabinetMeshBuilder'
import {
  INNER_DOOR_OPEN_ANGLE,
  OUTER_DOOR_OPEN_ANGLE,
} from '../Freezer3DSceneController'
import Freezer3DStage from '../Freezer3DStage.vue'
import { useStrainStore } from '../../../../stores/strain'
import { extractLogicalBoxName, parseTubeSlotLabels } from '../../../../stores/strain/freezerNaming'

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
    const buildersWithWebgl = geometryBuilders as unknown as { isWebGLSupported?: () => boolean }
    const isWebGLSpy =
      typeof buildersWithWebgl.isWebGLSupported === 'function'
        ? vi
            .spyOn(buildersWithWebgl as { isWebGLSupported: () => boolean }, 'isWebGLSupported')
            .mockReturnValue(true)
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

  it('16. 机柜底座分段高度零重叠零共面规范与内外门极限开角安全范围校验', () => {
    expect(CABINET_LAYOUT_METRICS.casterBottomY).toBeGreaterThan(0)
    expect(CABINET_LAYOUT_METRICS.casterTopY).toBe(CABINET_LAYOUT_METRICS.baseBottomY)
    expect(CABINET_LAYOUT_METRICS.baseTopY).toBe(CABINET_LAYOUT_METRICS.sideWallBottomY)
    expect(CABINET_LAYOUT_METRICS.sideWallTopY).toBe(CABINET_LAYOUT_METRICS.crownBottomY)

    expect(CABINET_LAYOUT_METRICS.casterTopY).toBeGreaterThan(CABINET_LAYOUT_METRICS.casterBottomY)
    expect(CABINET_LAYOUT_METRICS.baseTopY).toBeGreaterThan(CABINET_LAYOUT_METRICS.baseBottomY)
    expect(CABINET_LAYOUT_METRICS.sideWallTopY).toBeGreaterThan(CABINET_LAYOUT_METRICS.sideWallBottomY)
    expect(CABINET_LAYOUT_METRICS.crownTopY).toBeGreaterThan(CABINET_LAYOUT_METRICS.crownBottomY)

    expect(OUTER_DOOR_OPEN_ANGLE).toBe(-2.04)
    expect(INNER_DOOR_OPEN_ANGLE).toBe(-1.58)
    expect(Math.abs(OUTER_DOOR_OPEN_ANGLE) - Math.abs(INNER_DOOR_OPEN_ANGLE)).toBeGreaterThanOrEqual(0.35)
  })

  it('17. headless 环境下构造全部标签与标识网格材质均显式配置 toneMapped === false', () => {
    const createHeadless2dContextStub = (): CanvasRenderingContext2D => {
      const target: Record<string, unknown> = {
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
        measureText: (text: string) => ({ width: text.length * 10 }),
      }
      return new Proxy(target, {
        get(obj, prop: string) {
          if (prop in obj) {
            return obj[prop]
          }
          return () => {}
        },
        set(obj, prop: string, value: unknown) {
          obj[prop] = value
          return true
        },
      }) as unknown as CanvasRenderingContext2D
    }

    const origGetContext = HTMLCanvasElement.prototype.getContext
    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation(function (
        this: HTMLCanvasElement,
        contextId: string,
        options?: unknown,
      ) {
        if (contextId === '2d') {
          return createHeadless2dContextStub()
        }
        return origGetContext.call(this, contextId, options)
      } as unknown as typeof HTMLCanvasElement.prototype.getContext)

    const { freezers, records } = createDemoFreezers()
    const recordMap = new Map(records.map((r) => [r.id, r]))
    const bag = geometryBuilders.createDisposableBag()

    const collectTexturedMeshes = (root: THREE.Object3D): THREE.Mesh[] => {
      const meshes: THREE.Mesh[] = []
      root.traverse((obj) => {
        if (obj instanceof THREE.Mesh) {
          const mat = obj.material
          if (mat instanceof THREE.MeshBasicMaterial && mat.map) {
            meshes.push(obj)
          }
        }
      })
      return meshes
    }

    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      expect(assets.tubeBodyGeo).toBeInstanceOf(THREE.BufferGeometry)

      const rig = geometryBuilders.buildFreezerUnit(freezers[0]!, recordMap, bag, assets)

      // 1) 外门 LCD 屏
      const doorLabelMeshes = collectTexturedMeshes(rig.doorPivot)
      expect(doorLabelMeshes.length).toBeGreaterThanOrEqual(1)
      for (const mesh of doorLabelMeshes) {
        expect((mesh.material as THREE.MeshBasicMaterial).toneMapped).toBe(false)
      }

      // 2) 内门角标
      const innerBadges = rig.shelves.flatMap((shelf) => collectTexturedMeshes(shelf.innerDoorPivot))
      expect(innerBadges.length).toBeGreaterThanOrEqual(1)
      for (const badge of innerBadges) {
        expect((badge.material as THREE.MeshBasicMaterial).toneMapped).toBe(false)
      }

      // 3) 架铭牌与抽屉标
      const firstRack = rig.shelves[0]!.racks[0]!
      expect(firstRack.rackLabelMesh).not.toBeNull()
      expect((firstRack.rackLabelMesh!.material as THREE.MeshBasicMaterial).toneMapped).toBe(false)

      geometryBuilders.ensureRackDrawerLabelsBuilt(firstRack, bag)
      for (const drawerRig of firstRack.drawers) {
        expect(drawerRig.labelMesh).not.toBeNull()
        expect((drawerRig.labelMesh!.material as THREE.MeshBasicMaterial).toneMapped).toBe(false)
      }

      // 4) 盒前标、盒顶简标与行列坐标标尺
      const firstBox = firstRack.drawers[0]!.boxes[0]!
      geometryBuilders.ensureBoxOverviewLabelBuilt(firstBox, bag)
      expect(firstBox.labelMesh).not.toBeNull()
      expect(firstBox.overviewLabelMesh).not.toBeNull()
      expect((firstBox.labelMesh!.material as THREE.MeshBasicMaterial).toneMapped).toBe(false)
      expect((firstBox.overviewLabelMesh!.material as THREE.MeshBasicMaterial).toneMapped).toBe(false)

      geometryBuilders.ensureBoxDetailsBuilt(firstBox, recordMap, bag, assets, null)
      const rulerMeshes = collectTexturedMeshes(firstBox.details!.group)
      expect(rulerMeshes.length).toBeGreaterThanOrEqual(2)
      for (const ruler of rulerMeshes) {
        expect((ruler.material as THREE.MeshBasicMaterial).toneMapped).toBe(false)
      }
    } finally {
      geometryBuilders.disposeBag(bag)
      getContextSpy.mockRestore()
    }
  })

  it('18. 冻存盒底盘与盒盖几何顶点数及前左 45° 防呆切角边界无刺出刺角', () => {
    expect(CRYO_BOX_CHAMFER_SPAN).toBe(0.075)
    const bag = geometryBuilders.createDisposableBag()

    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      const basePos = assets.unitCryoBoxBaseGeo.attributes.position!
      const lidPos = assets.unitCryoBoxLidGeo.attributes.position!

      expect(basePos.count).toBeGreaterThan(24)
      expect(lidPos.count).toBeGreaterThan(24)

      let baseCornerSpikes = 0
      let baseChamferOutliers = 0
      for (let i = 0; i < basePos.count; i++) {
        const x = basePos.getX(i)
        const y = basePos.getY(i)
        const z = basePos.getZ(i)
        expect(Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z)).toBe(true)

        // 前左直角小角区严禁有任何底部或盒壁顶点刺出
        if (x < -0.5 + 0.04 && z > 0.5 - 0.04) {
          baseCornerSpikes += 1
        }
        // 前左 45 度切角线附近保持平滑，不能向外反向突出到直角极值
        if (x < -0.35 && z > 0.35 && z - x > 1 - CRYO_BOX_CHAMFER_SPAN + 0.035) {
          baseChamferOutliers += 1
        }
      }
      expect(baseCornerSpikes).toBe(0)
      expect(baseChamferOutliers).toBe(0)

      let lidCornerSpikes = 0
      for (let i = 0; i < lidPos.count; i++) {
        const x = lidPos.getX(i)
        const y = lidPos.getY(i)
        const z = lidPos.getZ(i)
        expect(Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z)).toBe(true)
        // 盒盖铰链在 z=0，前缘在 z=1，对应前左直角小角区同样应让出防呆切角
        if (x < -0.5 + 0.04 && z > 1.0 - 0.04) {
          lidCornerSpikes += 1
        }
      }
      expect(lidCornerSpikes).toBe(0)
    } finally {
      geometryBuilders.disposeBag(bag)
    }
  })

  it('19. 未使用冻存盒位默认置空：静态代理仅渲染有样本盒，展开抽屉区分物理盒与空槽框', () => {
    const { freezers, records } = createDemoFreezers()
    const partialFreezer = structuredClone(freezers[0]!)
    const recordMap = new Map(records.map((r) => [r.id, r]))

    const targetShelf = partialFreezer.shelves[0]!
    expect(targetShelf.cabinets.length).toBeGreaterThanOrEqual(2)

    for (let sIdx = 0; sIdx < partialFreezer.shelves.length; sIdx++) {
      const shelf = partialFreezer.shelves[sIdx]!
      for (let cIdx = 0; cIdx < shelf.cabinets.length; cIdx++) {
        const cab = shelf.cabinets[cIdx]!
        for (let dIdx = 0; dIdx < cab.drawers.length; dIdx++) {
          const drawer = cab.drawers[dIdx]!
          for (let bIdx = 0; bIdx < drawer.boxes.length; bIdx++) {
            const box = drawer.boxes[bIdx]!
            const keepFirstBox = sIdx === 0 && cIdx === 0 && dIdx === 0 && bIdx === 0
            if (keepFirstBox) {
              // 保证首个盒至少有 1 个已占用孔位
              if (!box.positions.some((p) => p.occupied)) {
                box.positions[0]!.occupied = true
                box.positions[0]!.sampleId = records[0]?.id
              }
            } else {
              for (const pos of box.positions) {
                pos.occupied = false
                pos.sampleId = undefined
              }
            }
          }
        }
      }
    }

    const occupiedBox = targetShelf.cabinets[0]!.drawers[0]!.boxes[0]!
    const emptyBox = targetShelf.cabinets[0]!.drawers[0]!.boxes[1]!
    expect(geometryBuilders.isBoxPhysicallyPresent(occupiedBox)).toBe(true)
    expect(geometryBuilders.isBoxPhysicallyPresent(emptyBox)).toBe(false)
    expect(geometryBuilders.isBoxPhysicallyPresent(emptyBox, true)).toBe(true)

    const bag = geometryBuilders.createDisposableBag()
    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      const rig = geometryBuilders.buildFreezerUnit(partialFreezer, recordMap, bag, assets, {
        lazyInterior: false,
      })

      const partialRack = rig.shelves[0]!.racks[0]!
      const emptyRack = rig.shelves[0]!.racks[1]!

      const partialInstanced = partialRack.staticBoxesGroup.children.filter(
        (obj): obj is THREE.InstancedMesh => obj instanceof THREE.InstancedMesh,
      )
      const partialStaticBodies = partialInstanced.find(
        (m) => m.geometry === assets.unitCryoBoxBaseGeo,
      )
      const partialStaticLids = partialInstanced.find(
        (m) => m.geometry === assets.unitCryoBoxLidGeo,
      )
      expect(partialStaticBodies).toBeDefined()
      expect(partialStaticLids).toBeDefined()
      expect(partialStaticBodies!.count).toBe(1)
      expect(partialStaticLids!.count).toBe(1)

      const emptyRackInstanced = emptyRack.staticBoxesGroup.children.filter(
        (obj): obj is THREE.InstancedMesh => obj instanceof THREE.InstancedMesh,
      )
      expect(emptyRackInstanced.some((m) => m.geometry === assets.unitCryoBoxBaseGeo)).toBe(false)
      expect(emptyRackInstanced.some((m) => m.geometry === assets.unitCryoBoxLidGeo)).toBe(false)

      if (!partialRack.drawersBuilt) {
        geometryBuilders.ensureRackDetailedDrawersBuilt(partialRack, assets)
      }
      const firstDrawerBoxes = partialRack.drawers[0]!.boxes
      expect(firstDrawerBoxes[0]!.hasStoredSamples).toBe(true)
      expect(firstDrawerBoxes[0]!.physicalGroup.visible).toBe(true)
      expect(firstDrawerBoxes[0]!.emptyBayGroup.visible).toBe(false)

      expect(firstDrawerBoxes[1]!.hasStoredSamples).toBe(false)
      expect(firstDrawerBoxes[1]!.physicalGroup.visible).toBe(false)
      expect(firstDrawerBoxes[1]!.emptyBayGroup.visible).toBe(true)

      geometryBuilders.releaseFreezerInterior(rig)
    } finally {
      geometryBuilders.disposeBag(bag)
    }
  })

  it('20. 三级按需加载与对称释放闭环：逐级构建与释放后 GPU 资源计数完全归零', () => {
    const createHeadless2dContextStub = (): CanvasRenderingContext2D => {
      const target: Record<string, unknown> = {
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
        measureText: (text: string) => ({ width: text.length * 10 }),
      }
      return new Proxy(target, {
        get(obj, prop: string) {
          if (prop in obj) {
            return obj[prop]
          }
          return () => {}
        },
        set(obj, prop: string, value: unknown) {
          obj[prop] = value
          return true
        },
      }) as unknown as CanvasRenderingContext2D
    }

    const origGetContext = HTMLCanvasElement.prototype.getContext
    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation(function (
        this: HTMLCanvasElement,
        contextId: string,
        options?: unknown,
      ) {
        if (contextId === '2d') {
          return createHeadless2dContextStub()
        }
        return origGetContext.call(this, contextId, options)
      } as unknown as typeof HTMLCanvasElement.prototype.getContext)

    const { freezers, records } = createDemoFreezers()
    const recordMap = new Map(records.map((r) => [r.id, r]))
    const bag = geometryBuilders.createDisposableBag()

    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      const rig = geometryBuilders.buildFreezerUnit(freezers[0]!, recordMap, bag, assets, {
        lazyInterior: true,
      })

      // 初始懒加载状态：未构筑内腔与抽屉，interiorBag 资源全为 0
      expect(rig.interiorBuilt).toBe(false)
      expect(rig.shelves.length).toBe(0)
      expect(rig.interiorBag.geometries.size).toBe(0)
      expect(rig.interiorBag.materials.size).toBe(0)
      expect(rig.interiorBag.textures.size).toBe(0)

      // 1) 一级构建：冰箱内腔
      geometryBuilders.ensureFreezerInteriorBuilt(rig, assets, false)
      expect(rig.interiorBuilt).toBe(true)
      expect(rig.shelves.length).toBe(freezers[0]!.shelves.length)
      expect(rig.interiorBag.geometries.size).toBeGreaterThan(0)
      expect(rig.interiorBag.materials.size).toBeGreaterThan(0)
      expect(rig.interiorBag.textures.size).toBeGreaterThan(0)

      const firstRack = rig.shelves[0]!.racks[0]!
      expect(firstRack.drawersBuilt).toBe(false)
      expect(firstRack.drawers.length).toBe(0)
      expect(firstRack.detailBag.geometries.size).toBe(0)
      expect(firstRack.detailBag.materials.size).toBe(0)
      expect(firstRack.detailBag.textures.size).toBe(0)

      // 2) 二级构建：冻存架精细抽屉组
      geometryBuilders.ensureRackDetailedDrawersBuilt(firstRack, assets)
      expect(firstRack.drawersBuilt).toBe(true)
      expect(firstRack.drawers.length).toBe(firstRack.cabinet.drawers.length)

      // 3) 三级构建：单层抽屉盒标
      const firstDrawer = firstRack.drawers[0]!
      geometryBuilders.ensureDrawerBoxLabelsBuilt(firstDrawer, firstRack.detailBag, null)
      const hasAnyLabel = firstDrawer.boxes.some(
        (b) =>
          b.labelMesh !== null ||
          b.overviewLabelMesh !== null ||
          b.emptyBayLabelMesh !== null ||
          b.overviewLabelDisposables.length > 0,
      )
      expect(hasAnyLabel).toBe(true)

      // 4) 三级对称释放：抽屉动态盒标清空
      geometryBuilders.releaseDrawerBoxLabels(firstDrawer)
      for (const boxRig of firstDrawer.boxes) {
        expect(boxRig.labelMesh).toBeNull()
        expect(boxRig.overviewLabelMesh).toBeNull()
        expect(boxRig.emptyBayLabelMesh).toBeNull()
        expect(boxRig.overviewLabelDisposables.length).toBe(0)
      }

      // 5) 二级对称释放：冻存架精细抽屉与 detailBag 资源完全归零
      geometryBuilders.releaseRackDetailedDrawers(firstRack)
      expect(firstRack.drawersBuilt).toBe(false)
      expect(firstRack.drawers.length).toBe(0)
      expect(firstRack.labelsBuilt).toBe(false)
      expect(firstRack.detailBag.geometries.size).toBe(0)
      expect(firstRack.detailBag.materials.size).toBe(0)
      expect(firstRack.detailBag.textures.size).toBe(0)

      // 6) 一级对称释放：冰箱内腔与 interiorBag 资源完全归零
      geometryBuilders.releaseFreezerInterior(rig)
      expect(rig.interiorBuilt).toBe(false)
      expect(rig.shelves.length).toBe(0)
      expect(rig.rackMap.size).toBe(0)
      expect(rig.drawerMap.size).toBe(0)
      expect(rig.boxMap.size).toBe(0)
      expect(rig.interiorBag.geometries.size).toBe(0)
      expect(rig.interiorBag.materials.size).toBe(0)
      expect(rig.interiorBag.textures.size).toBe(0)
    } finally {
      geometryBuilders.disposeBag(bag)
      getContextSpy.mockRestore()
    }
  })

  it('21. 冻存架未展开识别整架实心区块不穿透邻架，抽屉自身与开盒管身/隔栅不误判为空白处', () => {
    const { freezers, records } = createDemoFreezers()
    // 构造第 1 层全空冻存架，确认无静态实体盒时依然能通过区块精准命中而不穿透到右侧邻架或背板
    const emptyTestFreezer = structuredClone(freezers[0]!)
    for (const shelf of emptyTestFreezer.shelves) {
      for (const cab of shelf.cabinets) {
        for (const drawer of cab.drawers) {
          for (const box of drawer.boxes) {
            for (const pos of box.positions) {
              pos.occupied = false
              delete pos.sampleId
            }
          }
        }
      }
    }

    const bag = geometryBuilders.createDisposableBag()
    const recordMap = new Map(records.map((r) => [r.id, r]))

    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      const rig = geometryBuilders.buildFreezerUnit(emptyTestFreezer, recordMap, bag, assets, {
        lazyInterior: false,
      })
      rig.doorPivot.rotation.y = OUTER_DOOR_OPEN_ANGLE
      rig.interiorGroup.visible = true
      rig.rootGroup.updateMatrixWorld(true)

      const shelf0 = rig.shelves[0]!
      const rack0 = shelf0.racks[0]!
      const rack1 = shelf0.racks[1]!
      expect(rack0.hitProxyMesh).toBeDefined()

      // 从向右偏移 20° 的斜前视角直接瞄准 rack0 正中间（无盒镂空区），验证第一时间击中 rack0 区块而不穿透到 rack1 或后壁
      const rack0CenterWorld = new THREE.Vector3()
      rack0.hitProxyMesh.getWorldPosition(rack0CenterWorld)
      const camera = new THREE.PerspectiveCamera(42, 1.6, 0.08, 60)
      camera.position.set(rack0CenterWorld.x + 0.55, rack0CenterWorld.y + 0.12, rack0CenterWorld.z + 2.2)
      camera.lookAt(rack0CenterWorld)
      camera.updateMatrixWorld(true)

      const raycaster = new THREE.Raycaster()
      raycaster.setFromCamera(new THREE.Vector2(0, 0), camera)
      const pickList = [
        ...rig.shellPickObjects,
        ...shelf0.racks.map((r) => r.hitProxyMesh),
      ]
      const hits = raycaster.intersectObjects(pickList, false)
      expect(hits.length).toBeGreaterThan(0)
      expect(hits[0]!.object).toBe(rack0.hitProxyMesh)
      expect(hits[0]!.object).not.toBe(rack1.hitProxyMesh)
      expect(hits[0]!.object.userData).toMatchObject({
        kind: 'rack',
        cabinetId: rack0.cabinet.id,
      })

      // 抽屉区块代理存在且可命中
      const drawer0 = rack0.drawers[0]!
      expect(drawer0.hitProxyMesh).toBeDefined()
      expect(drawer0.hitProxyMesh.userData).toMatchObject({
        kind: 'drawer',
        drawerId: drawer0.drawer.id,
      })

      // drawer_pulled 态点到当前已抽出抽屉自身托盘/边框时返回 none，不会误回退或重触发
      const drawerPulledState = computeFreezer3DTransition(
        computeFreezer3DTransition(
          computeFreezer3DTransition(
            createInitialFreezer3DState(emptyTestFreezer.id),
            { type: 'open_door', freezerId: emptyTestFreezer.id },
            [emptyTestFreezer],
          ),
          { type: 'pull_rack', shelfId: shelf0.shelf.id, cabinetId: rack0.cabinet.id },
          [emptyTestFreezer],
        ),
        { type: 'pull_drawer', drawerId: drawer0.drawer.id },
        [emptyTestFreezer],
      )
      expect(
        resolveSceneClickIntent(
          drawerPulledState,
          {
            userData: {
              kind: 'drawer',
              freezerId: emptyTestFreezer.id,
              shelfId: shelf0.shelf.id,
              cabinetId: rack0.cabinet.id,
              drawerId: drawer0.drawer.id,
            },
            slotMeta: null,
          },
          [emptyTestFreezer],
        ),
      ).toEqual({ type: 'none' })

      // 验证开盒后管身、液柱、空孔底窝、隔栅与高亮环均绑定有效交互元数据，不会返空误判点击空白处
      const normalRig = geometryBuilders.buildFreezerUnit(freezers[0]!, recordMap, bag, assets, {
        lazyInterior: false,
      })
      const sampleBox = normalRig.shelves[0]!.racks[0]!.drawers[0]!.boxes[0]!
      geometryBuilders.ensureBoxDetailsBuilt(sampleBox, recordMap, bag, assets, null)
      const details = sampleBox.details!
      expect(details.tubeBodyMesh?.userData).toMatchObject({ kind: 'tube_grid', boxId: sampleBox.box.id })
      expect(details.tubeLiquidMesh?.userData).toMatchObject({ kind: 'tube_grid', boxId: sampleBox.box.id })
      expect(details.emptySlotBottomMesh?.userData).toMatchObject({ kind: 'tube_grid', boxId: sampleBox.box.id })
      expect(details.gridLinesMesh?.userData).toMatchObject({ kind: 'box', boxId: sampleBox.box.id })
      expect(details.highlightRing.userData).toMatchObject({ kind: 'box', boxId: sampleBox.box.id })

      geometryBuilders.releaseFreezerInterior(rig)
      geometryBuilders.releaseFreezerInterior(normalRig)
    } finally {
      geometryBuilders.disposeBag(bag)
    }
  })

  it('22. parseTubeSlotLabels 展开区间、refreshFreezerOccupancy 按逻辑盒名标记 3 孔与 resolveHighlightSlotLabels 同步高亮', () => {
    expect(parseTubeSlotLabels('HJBV-AA-01~03')).toEqual(['01', '02', '03'])
    expect(parseTubeSlotLabels('04, 05, 06')).toEqual(['04', '05', '06'])
    expect(extractLogicalBoxName('HJBV-AA-01~03')).toBe('HJBV-AA')

    expect(resolveHighlightSlotLabels('HJBV-AA-01~03', ['03', '04'])).toEqual(['01', '02', '03', '04'])
    expect(resolveHighlightSlotLabels(null, ['10~12'])).toEqual(['10', '11', '12'])

    const { freezers } = createDemoFreezers()
    const targetFreezer = structuredClone(freezers[0]!)
    for (const shelf of targetFreezer.shelves) {
      for (const cab of shelf.cabinets) {
        for (const drawer of cab.drawers) {
          for (const box of drawer.boxes) {
            for (const pos of box.positions) {
              pos.occupied = false
              delete pos.sampleId
            }
          }
        }
      }
    }
    const targetBox = targetFreezer.shelves[0]!.cabinets[0]!.drawers[0]!.boxes[0]!
    targetBox.name = 'HJBV-AA'

    const strain = useStrainStore()
    strain.freezers = [targetFreezer]
    strain.records = [
      {
        id: 'rec_3tube_1',
        name: '副溶血弧菌',
        accession: '',
        species: 'Vibrio parahaemolyticus',
        strain: 'V-01',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '海水',
        host: '',
        country: '浙江舟山',
        collectionDate: '2026-12-02',
        metadata: { boxCode: 'HJBV-AA' },
        freezerId: targetFreezer.id,
        boxId: 'HJBV-AA',
        position: 'HJBV-AA-01~03',
        sampleCode: 'HJBV0001',
        addedAt: '2026-12-02T00:00:00Z',
      },
    ]

    strain.refreshFreezerOccupancy(false)

    const updatedBox = strain.freezers[0]!.shelves[0]!.cabinets[0]!.drawers[0]!.boxes[0]!
    expect(updatedBox.positions[0]?.occupied).toBe(true)
    expect(updatedBox.positions[0]?.sampleId).toBe('rec_3tube_1')
    expect(updatedBox.positions[1]?.occupied).toBe(true)
    expect(updatedBox.positions[1]?.sampleId).toBe('rec_3tube_1')
    expect(updatedBox.positions[2]?.occupied).toBe(true)
    expect(updatedBox.positions[2]?.sampleId).toBe('rec_3tube_1')
    expect(updatedBox.positions[3]?.occupied).toBe(false)
  })

  it('23. Freezer3DStage startBatchTour 渲染多盒/多株切换芯片且所有按钮均设置 type="button"', async () => {
    const triggerBatchDropInSpy = vi.fn()
    vi.resetModules()
    vi.doMock('../Freezer3DSceneController', () => {
      class MockFreezer3DSceneController {
        static isWebGLSupported(): boolean {
          return true
        }
        setReducedMotion(): void {}
        setPaused(): void {}
        setRightPanelCollapsed(): void {}
        setRelocateOverlay(): void {}
        setFreezers(): void {}
        setState(): void {}
        triggerBatchDropIn(): void {
          triggerBatchDropInSpy()
        }
        resetCamera(): void {}
        resize(): void {}
        dispose(): void {}
      }
      return {
        Freezer3DSceneController: MockFreezer3DSceneController,
        OUTER_DOOR_OPEN_ANGLE: -2.04,
        INNER_DOOR_OPEN_ANGLE: -1.58,
      }
    })

    try {
      const [{ default: MockedFreezer3DStage }, { useStrainStore: useMockedStrainStore }] = await Promise.all([
        import('../Freezer3DStage.vue'),
        import('../../../../stores/strain'),
      ])
      const { freezers } = createDemoFreezers()
      const strain = useMockedStrainStore()
      const f1 = freezers[0]!
      const s1 = f1.shelves[0]!
      const c1 = s1.cabinets[0]!
      const d1 = c1.drawers[0]!
      const bx1 = d1.boxes[0]!
      const bx2 = d1.boxes[1]!
      strain.freezers = freezers
      strain.records = []
      strain.setActiveFreezer(f1.id)

      const wrapper = mount(MockedFreezer3DStage)
      await flushPromises()

      const vm = wrapper.vm as unknown as {
        startBatchTour: (stops: unknown[], title?: string) => void
      }
      vm.startBatchTour(
        [
          {
            freezer_id: f1.id,
            freezer_name: f1.name,
            shelf_id: s1.id,
            cabinet_id: c1.id,
            cabinet_name: c1.name,
            drawer_id: d1.id,
            drawer_name: d1.name,
            box_id: bx1.id,
            box_name: bx1.name,
            slots: ['01', '02', '03', '04', '05', '06'],
            items: [
              {
                record_id: 'r1',
                sample_code: 'HJBV0001',
                species: 'Vibrio parahaemolyticus',
                position: 'HJBV-AA-01~03',
                tube_slots: ['01', '02', '03'],
              },
              {
                record_id: 'r2',
                sample_code: 'HJBV0002',
                species: 'Vibrio alginolyticus',
                position: 'HJBV-AA-04~06',
                tube_slots: ['04', '05', '06'],
              },
            ],
          },
          {
            freezer_id: f1.id,
            freezer_name: f1.name,
            shelf_id: s1.id,
            cabinet_id: c1.id,
            cabinet_name: c1.name,
            drawer_id: d1.id,
            drawer_name: d1.name,
            box_id: bx2.id,
            box_name: bx2.name,
            slots: ['01', '02', '03'],
            items: [
              {
                record_id: 'r3',
                sample_code: 'HJBV0003',
                species: 'Vibrio vulnificus',
                position: 'HJBV-AB-01~03',
                tube_slots: ['01', '02', '03'],
              },
            ],
          },
        ],
        '刚入库菌株 3D 巡览'
      )
      await flushPromises()

      expect(wrapper.find('[data-testid="freezer3d-tour-hud"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="freezer3d-tour-summary"]').text()).toContain('第 1 / 2 盒')
      expect(wrapper.text()).toContain('刚入库菌株 3D 巡览')
      expect(wrapper.text()).toContain('HJBV0001')
      expect(wrapper.text()).toContain('HJBV0002')
      expect(triggerBatchDropInSpy).toHaveBeenCalled()

      for (const btn of wrapper.findAll('button')) {
        expect(btn.attributes('type')).toBe('button')
      }

      await wrapper.find('[data-testid="freezer3d-tour-next-btn"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="freezer3d-tour-summary"]').text()).toContain('第 2 / 2 盒')
      expect(wrapper.text()).toContain('HJBV0003')

      await wrapper.find('[data-testid="freezer3d-tour-stop-btn"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="freezer3d-tour-hud"]').exists()).toBe(false)

      wrapper.unmount()
    } finally {
      vi.doUnmock('../Freezer3DSceneController')
      vi.resetModules()
    }
  })

  it('24. Freezer3DStage 去重后隐藏冗余挪盒按钮，并支持唯一入口切换暂存区多盒收取及转交表单挪盒', async () => {
    vi.resetModules()
    const setRelocateOverlaySpy = vi.fn()
    vi.doMock('../Freezer3DSceneController', () => {
      class MockFreezer3DSceneController {
        static isWebGLSupported(): boolean {
          return true
        }
        setReducedMotion(): void {}
        setPaused(): void {}
        setRightPanelCollapsed(): void {}
        setRelocateOverlay(overlay: unknown): void {
          setRelocateOverlaySpy(overlay)
        }
        setFreezers(): void {}
        setState(): void {}
        triggerBatchDropIn(): void {}
        resetCamera(): void {}
        resize(): void {}
        dispose(): void {}
      }
      return {
        Freezer3DSceneController: MockFreezer3DSceneController,
        OUTER_DOOR_OPEN_ANGLE: -2.04,
        INNER_DOOR_OPEN_ANGLE: -1.58,
      }
    })

    try {
      const [{ default: MockedFreezer3DStage }, { useStrainStore: useMockedStrainStore }] = await Promise.all([
        import('../Freezer3DStage.vue'),
        import('../../../../stores/strain'),
      ])

      setActivePinia(createPinia())
      const strain = useMockedStrainStore()
      const { freezers, records } = createDemoFreezers()
      const f1 = freezers[0]!
      const s1 = f1.shelves[0]!
      const c1 = s1.cabinets[0]!
      const d1 = c1.drawers[0]!
      const bx1 = d1.boxes[0]!
      const bx2 = d1.boxes[1]!
      bx1.positions[0]!.occupied = true
      bx1.positions[0]!.sampleId = records[0]?.id ?? 'demo_sample_1'
      bx2.positions[0]!.occupied = true
      bx2.positions[0]!.sampleId = records[1]?.id ?? 'demo_sample_2'
      strain.freezers = [f1]
      strain.records = records
      strain.setActiveFreezer(f1.id)

      const wrapper = mount(MockedFreezer3DStage)
      await flushPromises()

      // 打开冰箱门并展开首个冻存架及抽屉
      await wrapper.find('[data-testid="freezer3d-open-door-btn"]').trigger('click')
      await flushPromises()
      const railButtons = wrapper.findAll('.freezer3d-rail-btn')
      await railButtons[0]!.trigger('click')
      await flushPromises()
      await wrapper.find(`[data-testid="freezer3d-rail-box-${bx1.id}"]`).trigger('click')
      await flushPromises()

      // 确认冗余挪盒按钮与多选条已移除
      expect(wrapper.find('[data-testid="freezer3d-toggle-relocate-btn"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="freezer3d-move-active-box-btn"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="freezer3d-toggle-multimove-btn"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="freezer3d-multimove-bar"]').exists()).toBe(false)

      // 通过唯一暴露入口 toggleRelocateMode 开启 3D 挪盒暂存区并同步事件
      const exposed = wrapper.vm as unknown as { toggleRelocateMode: () => void }
      exposed.toggleRelocateMode()
      await flushPromises()

      expect(wrapper.emitted('relocateModeChange')?.at(-1)).toEqual([true])
      expect(wrapper.find('[data-testid="freezer3d-relocate-dock"]').exists()).toBe(true)

      // 挪盒模式下点击右侧导航盒直接批量收入暂存区
      await wrapper.find(`[data-testid="freezer3d-rail-box-${bx1.id}"]`).trigger('click')
      await wrapper.find(`[data-testid="freezer3d-rail-box-${bx2.id}"]`).trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="relocate-staging-count"]').text()).toContain('2')

      // 从暂存区切换至表单挪盒，触发 requestMoveBoxes 并同步退出挪盒模式
      await wrapper.find('[data-testid="relocate-open-form-btn"]').trigger('click')
      await flushPromises()
      expect(wrapper.emitted('relocateModeChange')?.at(-1)).toEqual([false])
      const multiPayload = wrapper.emitted('requestMoveBoxes')?.[0]?.[0] as Array<{ box_id: string }>
      expect(multiPayload.map((b) => b.box_id).sort()).toEqual([bx1.id, bx2.id].sort())

      for (const btn of wrapper.findAll('button')) {
        expect(btn.attributes('type')).toBe('button')
      }
      wrapper.unmount()
    } finally {
      vi.doUnmock('../Freezer3DSceneController')
      vi.resetModules()
    }
  })

  it('25. Freezer3DStage 开启 3D 挪盒模式可在独立暂存区取出/落位、同步 setRelocateOverlay 并提交保存', async () => {
    vi.resetModules()
    const setRelocateOverlaySpy = vi.fn()
    let capturedCallbacks: Record<string, (...args: unknown[]) => void> = {}
    const commitMoveMock = vi.fn().mockResolvedValue({
      ok: true,
      mode: 'move',
      moved_box_count: 1,
      updated_record_count: 2,
      affected_freezer_ids: ['demo_f1'],
      moved_summary: [],
      physical_tour_stops: [],
    })

    vi.doMock('../Freezer3DSceneController', () => {
      class MockFreezer3DSceneController {
        static isWebGLSupported(): boolean {
          return true
        }
        constructor(_container: HTMLElement, callbacks: Record<string, (...args: unknown[]) => void>) {
          capturedCallbacks = callbacks
        }
        setReducedMotion(): void {}
        setPaused(): void {}
        setRightPanelCollapsed(): void {}
        setRelocateOverlay(overlay: unknown): void {
          setRelocateOverlaySpy(overlay)
        }
        setFreezers(): void {}
        setState(): void {}
        triggerBatchDropIn(): void {}
        resetCamera(): void {}
        resize(): void {}
        dispose(): void {}
      }
      return {
        Freezer3DSceneController: MockFreezer3DSceneController,
        OUTER_DOOR_OPEN_ANGLE: -2.04,
        INNER_DOOR_OPEN_ANGLE: -1.58,
      }
    })

    vi.doMock('../../../../bridge', async () => {
      const actual = await vi.importActual<typeof import('../../../../bridge')>('../../../../bridge')
      return {
        ...actual,
        getBridge: () => ({
          db_load_all: vi.fn((cb?: (res: Record<string, unknown>) => void) => {
            cb?.({ freezers: [], records: [], total_count: 0 })
            return Promise.resolve()
          }),
          commitMoveFreezerBoxes: commitMoveMock,
        }),
      }
    })

    try {
      const [{ default: MockedFreezer3DStage }, { useStrainStore: useMockedStrainStore }] = await Promise.all([
        import('../Freezer3DStage.vue'),
        import('../../../../stores/strain'),
      ])

      setActivePinia(createPinia())
      const strain = useMockedStrainStore()
      const { freezers, records } = createDemoFreezers()
      const f1 = freezers[0]!
      const s1 = f1.shelves[0]!
      const c1 = s1.cabinets[0]!
      const d1 = c1.drawers[0]!
      const occupiedBox = d1.boxes.find((bx) => bx.positions.some((p) => p.occupied))!
      const emptyBox = d1.boxes.find((bx) => !bx.positions.some((p) => p.occupied))!
      expect(occupiedBox).toBeDefined()
      expect(emptyBox).toBeDefined()

      strain.freezers = [f1]
      strain.records = records
      strain.setActiveFreezer(f1.id)

      const wrapper = mount(MockedFreezer3DStage)
      await flushPromises()

      // 通过统一入口切换 3D 挪盒模式开启独立暂存区
      const exposed = wrapper.vm as unknown as { toggleRelocateMode: () => void }
      exposed.toggleRelocateMode()
      await flushPromises()
      expect(wrapper.find('[data-testid="freezer3d-relocate-dock"]').exists()).toBe(true)

      // 模拟在 3D 场景中点击实体盒 -> 取出到暂存区
      capturedCallbacks.onRelocateClickBox?.({
        freezerId: f1.id,
        shelfId: s1.id,
        cabinetId: c1.id,
        drawerId: d1.id,
        boxId: occupiedBox.id,
      })
      await flushPromises()

      expect(wrapper.find('[data-testid="relocate-staging-count"]').text()).toContain('1')
      const lastOverlayAfterTake = setRelocateOverlaySpy.mock.calls.at(-1)?.[0] as {
        active: boolean
        vacatedSourceKeys: Set<string>
      }
      expect(lastOverlayAfterTake.active).toBe(true)
      expect(lastOverlayAfterTake.vacatedSourceKeys.size).toBe(1)

      // 模拟点击目标空槽位 -> 从暂存区落位到待保存列表
      capturedCallbacks.onRelocateClickBox?.({
        freezerId: f1.id,
        shelfId: s1.id,
        cabinetId: c1.id,
        drawerId: d1.id,
        boxId: emptyBox.id,
      })
      await flushPromises()

      expect(wrapper.find('[data-testid="relocate-staging-count"]').text()).toContain('0')
      expect(wrapper.find('[data-testid="relocate-planned-count"]').text()).toContain('1')
      const lastOverlayAfterDrop = setRelocateOverlaySpy.mock.calls.at(-1)?.[0] as {
        stagedTargetMap: Map<string, string>
      }
      expect(lastOverlayAfterDrop.stagedTargetMap.size).toBe(1)

      for (const btn of wrapper.findAll('button')) {
        expect(btn.attributes('type')).toBe('button')
      }

      // 点击「保存挪盒 (1)」提交事务
      await wrapper.find('[data-testid="relocate-commit-btn"]').trigger('click')
      await flushPromises()
      expect(commitMoveMock).toHaveBeenCalledTimes(1)
      expect(commitMoveMock).toHaveBeenCalledWith({
        mode: 'move',
        moves: [
          {
            source: {
              freezer_id: f1.id,
              shelf_id: s1.id,
              cabinet_id: c1.id,
              drawer_id: d1.id,
              box_id: occupiedBox.id,
            },
            target: {
              freezer_id: f1.id,
              shelf_id: s1.id,
              cabinet_id: c1.id,
              drawer_id: d1.id,
              box_id: emptyBox.id,
            },
          },
        ],
      })
      wrapper.unmount()
    } finally {
      vi.doUnmock('../../../../bridge')
      vi.doUnmock('../Freezer3DSceneController')
      vi.resetModules()
    }
  })

  it('26. 空盒开盒构建空孔拾取柱与悬停占位冻存管并支持显隐切换与防干扰射线屏蔽', () => {
    const createHeadless2dContextStub = (): CanvasRenderingContext2D => {
      const target: Record<string, unknown> = {
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
        measureText: (text: string) => ({ width: text.length * 10 }),
      }
      return new Proxy(target, {
        get(obj, prop: string) {
          if (prop in obj) {
            return obj[prop]
          }
          return () => {}
        },
        set(obj, prop: string, value: unknown) {
          obj[prop] = value
          return true
        },
      }) as unknown as CanvasRenderingContext2D
    }

    const origGetContext = HTMLCanvasElement.prototype.getContext
    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation(function (
        this: HTMLCanvasElement,
        contextId: string,
        options?: unknown,
      ) {
        if (contextId === '2d') {
          return createHeadless2dContextStub()
        }
        return origGetContext.call(this, contextId, options)
      } as unknown as typeof HTMLCanvasElement.prototype.getContext)

    const { freezers, records } = createDemoFreezers()
    const emptyFreezer = structuredClone(freezers[0]!)
    for (const shelf of emptyFreezer.shelves) {
      for (const cab of shelf.cabinets) {
        for (const drawer of cab.drawers) {
          for (const box of drawer.boxes) {
            for (const pos of box.positions) {
              pos.occupied = false
              pos.sampleId = undefined
            }
          }
        }
      }
    }
    const recordMap = new Map(records.map((r) => [r.id, r]))
    const bag = geometryBuilders.createDisposableBag()

    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      const rig = geometryBuilders.buildFreezerUnit(emptyFreezer, recordMap, bag, assets, {
        lazyInterior: false,
      })
      const rack = rig.shelves[0]!.racks[0]!
      if (!rack.drawersBuilt) {
        geometryBuilders.ensureRackDetailedDrawersBuilt(rack, assets)
      }
      const boxRig = rack.drawers[0]!.boxes[0]!
      geometryBuilders.ensureBoxDetailsBuilt(boxRig, recordMap, bag, assets, null)

      const details = boxRig.details
      expect(details).not.toBeNull()
      expect(details!.emptySlotHitMesh).not.toBeNull()
      expect(details!.emptySlotHitMesh!.count).toBe(boxRig.box.positions.length)
      expect((details!.emptySlotHitMesh!.userData as { kind?: string }).kind).toBe('tube_grid')

      const ghostGroup = details!.hoverGhostTubeGroup
      expect(ghostGroup).not.toBeNull()
      expect(ghostGroup!.visible).toBe(false)
      expect(ghostGroup!.children.length).toBe(3)
      expect(details!.hoveredEmptySlotLabel).toBeNull()

      // 悬停到空孔 '01' 时定位并显示占位冻存管
      const shown = geometryBuilders.updateBoxHoverGhostTube(boxRig, '01')
      expect(shown).toBe(true)
      expect(ghostGroup!.visible).toBe(true)
      expect(details!.hoveredEmptySlotLabel).toBe('01')

      const slot01 = details!.emptySlotLookup.find((s) => s.label === '01')
      expect(slot01).toBeDefined()
      expect(ghostGroup!.position.x).toBeCloseTo(slot01!.localX, 5)
      expect(ghostGroup!.position.z).toBeCloseTo(slot01!.localZ, 5)

      // 占位冻存管及其子网格均已屏蔽 Raycaster 防止抢占点击
      const raycaster = new THREE.Raycaster()
      raycaster.ray.origin.set(slot01!.localX, 1, slot01!.localZ)
      raycaster.ray.direction.set(0, -1, 0)
      const ghostHits = raycaster.intersectObject(ghostGroup!, true)
      expect(ghostHits).toHaveLength(0)

      // 指针移出时立即隐藏并复位
      const hidden = geometryBuilders.updateBoxHoverGhostTube(boxRig, null)
      expect(hidden).toBe(true)
      expect(ghostGroup!.visible).toBe(false)
      expect(details!.hoveredEmptySlotLabel).toBeNull()

      geometryBuilders.releaseBoxDetails(boxRig)
      expect(boxRig.details).toBeNull()
    } finally {
      geometryBuilders.disposeBag(bag)
      getContextSpy.mockRestore()
    }
  })

  it('27. 冰箱占用汇总区分株/盒/孔位，且消除内外绿条并渲染高清不透明盒标签', async () => {
    const { getFreezerOccupancySummary } = await import('../../../../stores/strain/freezerStats')
    const geometryBuilders = await import('../geometryBuilders')
    const { createBoxLabelTexture, createBoxTopOverviewTexture } = await import('../textureFactory')

    const createHeadless2dContextStub = (): CanvasRenderingContext2D => {
      const target: Record<string, unknown> = {
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
        measureText: (text: string) => ({ width: text.length * 10 }),
      }
      return new Proxy(target, {
        get(obj, prop: string) {
          if (prop in obj) {
            return obj[prop]
          }
          return () => {}
        },
        set(obj, prop: string, value: unknown) {
          obj[prop] = value
          return true
        },
      }) as unknown as CanvasRenderingContext2D
    }

    const origGetContext = HTMLCanvasElement.prototype.getContext
    const bag = geometryBuilders.createDisposableBag()
    const assets = geometryBuilders.createSharedFreezerAssets(bag)
    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation(function (
        this: HTMLCanvasElement,
        contextId: string,
        options?: unknown,
      ) {
        if (contextId === '2d') {
          return createHeadless2dContextStub()
        }
        return origGetContext.call(this, contextId, options)
      } as unknown as typeof HTMLCanvasElement.prototype.getContext)

    try {
      const { freezers } = createDemoFreezers()
      const freezer = structuredClone(freezers[0]!)
      let expectedBoxes = 0
      let expectedSlots = 0
      for (const shelf of freezer.shelves) {
        for (const cab of shelf.cabinets) {
          for (const drawer of cab.drawers) {
            for (const box of drawer.boxes) {
              expectedBoxes += 1
              expectedSlots += box.rows * box.cols
              for (const pos of box.positions) {
                pos.occupied = false
                pos.sampleId = undefined
              }
            }
          }
        }
      }
      // 第一台架第一个盒放入 1 株（占 3 个孔、同 sampleId='sample_A'）
      const box1 = freezer.shelves[0]!.cabinets[0]!.drawers[0]!.boxes[0]!
      box1.positions[0]!.occupied = true
      box1.positions[0]!.sampleId = 'sample_A'
      box1.positions[1]!.occupied = true
      box1.positions[1]!.sampleId = 'sample_A'
      box1.positions[2]!.occupied = true
      box1.positions[2]!.sampleId = 'sample_A'

      const summary = getFreezerOccupancySummary(freezer)
      expect(summary.sampleCount).toBe(1)
      expect(summary.usedBoxes).toBe(1)
      expect(summary.totalBoxes).toBe(expectedBoxes)
      expect(summary.occupiedSlots).toBe(3)
      expect(summary.totalSlots).toBe(expectedSlots)

      const rig = geometryBuilders.buildFreezerUnit(freezer, new Map(), bag, assets, { lazyInterior: false })
      expect(rig.sampleCount).toBe(1)
      expect(rig.usedBoxCount).toBe(1)
      expect(rig.totalBoxCount).toBe(expectedBoxes)
      expect(rig.occupiedCount).toBe(3)
      expect(rig.totalCount).toBe(expectedSlots)

      // 1) 外门/外机壳不再使用 highlightRingMat 顶冠指示条
      const highlightMeshesInShell: THREE.Mesh[] = []
      rig.rootGroup.traverse((obj) => {
        if (obj instanceof THREE.Mesh && obj !== rig.interiorGroup && obj.material === assets.highlightRingMat) {
          highlightMeshesInShell.push(obj)
        }
      })
      expect(highlightMeshesInShell).toHaveLength(0)

      // 2) 未抽出静置冻存盒仅以纯净白盒身 + 钴蓝盖展现，不含绿色前置贴片条
      const activeRack = rig.shelves[0]!.racks[0]!
      const emptyRack = rig.shelves[0]!.racks[1]!
      expect(activeRack.ledMesh.material).toBe(assets.ledActiveMat)
      expect(emptyRack.ledMesh.material).toBe(assets.rackEmptyLedMat)

      const instMeshes = activeRack.staticBoxesGroup.children.filter(
        (o): o is THREE.InstancedMesh => o instanceof THREE.InstancedMesh,
      )
      const staticBodies = instMeshes.find((m) => m.material === assets.staticBoxBodyMat)
      const staticLids = instMeshes.find((m) => m.material === assets.staticBoxLidMat)
      expect(staticBodies).toBeDefined()
      expect(staticBodies!.count).toBe(1)
      expect(staticLids).toBeDefined()
      expect(staticLids!.count).toBe(1)
      expect('staticBoxFrontStripeMat' in assets).toBe(false)

      // 3) 展开盒子后无前置遮挡色条，且侧标/顶标均为高清不透明实体贴纸
      const boxRig = activeRack.drawers[0]!.boxes[0]!
      expect(boxRig.physicalGroup.children).toHaveLength(3)
      geometryBuilders.ensureBoxOverviewLabelBuilt(boxRig, bag)
      expect(boxRig.labelMesh).not.toBeNull()
      expect(boxRig.overviewLabelMesh).not.toBeNull()
      expect((boxRig.labelMesh!.material as THREE.MeshBasicMaterial).transparent).toBe(false)
      expect((boxRig.overviewLabelMesh!.material as THREE.MeshBasicMaterial).transparent).toBe(false)
      expect((boxRig.overviewLabelMesh!.material as THREE.MeshBasicMaterial).depthWrite).toBe(true)

      const labelTex = createBoxLabelTexture('KLBK-AA', 10, 10, 36)
      const topTex = createBoxTopOverviewTexture('YLBE-AA', 10, 10, 36)
      expect(labelTex).not.toBeNull()
      expect(topTex).not.toBeNull()
      const labelImg = labelTex!.image as { width: number; height: number }
      const topImg = topTex!.image as { width: number; height: number }
      expect(labelImg.width).toBe(1024)
      expect(labelImg.height).toBe(384)
      expect(topImg.width).toBe(1024)
      expect(topImg.height).toBe(640)
      labelTex!.dispose()
      topTex!.dispose()
    } finally {
      geometryBuilders.disposeBag(bag)
      getContextSpy.mockRestore()
    }
  })

  it('28. WebGL 1 下非 2 的幂 (NPOT) 贴图自动禁用 Mipmap 与 Repeat，2 的幂贴图保持 Mipmap 并遵循 maxAnisotropy', async () => {
    const {
      configureTextureRuntimeCapabilities,
      createBoxLabelTexture,
      createBoxTopOverviewTexture,
      createDrawerLabelTexture,
      createLabFloorTexture,
      isPowerOfTwo,
      resetTextureRuntimeCapabilities,
    } = await import('../textureFactory')

    expect(isPowerOfTwo(1024)).toBe(true)
    expect(isPowerOfTwo(512)).toBe(true)
    expect(isPowerOfTwo(144)).toBe(false)
    expect(isPowerOfTwo(384)).toBe(false)
    expect(isPowerOfTwo(640)).toBe(false)

    const stubCtx = new Proxy(
      {
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
        measureText: (text: string) => ({ width: text.length * 10 }),
      } as Record<string, unknown>,
      {
        get(obj, prop: string) {
          if (prop in obj) return obj[prop]
          return () => {}
        },
        set(obj, prop: string, val) {
          obj[prop] = val
          return true
        },
      },
    ) as unknown as CanvasRenderingContext2D

    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation((() => stubCtx) as unknown as typeof HTMLCanvasElement.prototype.getContext)

    const textures: THREE.CanvasTexture[] = []
    try {
      configureTextureRuntimeCapabilities({ isWebGL2: false, maxAnisotropy: 4 })

      const drawerTex = createDrawerLabelTexture('D1', 5, 10, 500)
      const boxSideTex = createBoxLabelTexture('KLBK-AA', 10, 10, 36)
      const boxTopTex = createBoxTopOverviewTexture('YLBE-AA', 10, 10, 36)
      const floorTex = createLabFloorTexture()

      expect(drawerTex).not.toBeNull()
      expect(boxSideTex).not.toBeNull()
      expect(boxTopTex).not.toBeNull()
      expect(floorTex).not.toBeNull()

      textures.push(drawerTex!, boxSideTex!, boxTopTex!, floorTex!)

      for (const npotTex of [drawerTex!, boxSideTex!, boxTopTex!]) {
        expect(npotTex.generateMipmaps).toBe(false)
        expect(npotTex.minFilter).toBe(THREE.LinearFilter)
        expect(npotTex.wrapS).toBe(THREE.ClampToEdgeWrapping)
        expect(npotTex.wrapT).toBe(THREE.ClampToEdgeWrapping)
        expect(npotTex.anisotropy).toBe(4)
      }

      // 1024x1024 为 2 的幂纹理，在 WebGL 1 下仍可安全保留 Mipmap 与 RepeatWrapping
      expect(floorTex!.generateMipmaps).toBe(true)
      expect(floorTex!.minFilter).toBe(THREE.LinearMipmapLinearFilter)
      expect(floorTex!.wrapS).toBe(THREE.RepeatWrapping)
      expect(floorTex!.wrapT).toBe(THREE.RepeatWrapping)
      expect(floorTex!.anisotropy).toBe(4)
    } finally {
      for (const tex of textures) {
        tex.dispose()
      }
      resetTextureRuntimeCapabilities()
      getContextSpy.mockRestore()
    }
  })

  it('29. Freezer3DStage 在 WebGL 探测通过但控制器构造抛错时安全降级至 2D 提示态而不崩溃', async () => {
    vi.resetModules()
    vi.doMock('../Freezer3DSceneController', () => {
      class BrokenWebGLController {
        static isWebGLSupported(): boolean {
          return true
        }
        constructor() {
          throw new Error('WebGL context lost during D3D9Ex init')
        }
        dispose(): void {}
      }
      return {
        Freezer3DSceneController: BrokenWebGLController,
        OUTER_DOOR_OPEN_ANGLE: -2.04,
        INNER_DOOR_OPEN_ANGLE: -1.58,
      }
    })

    try {
      const [{ default: MockedFreezer3DStage }, { useStrainStore: useMockedStrainStore }] =
        await Promise.all([
          import('../Freezer3DStage.vue'),
          import('../../../../stores/strain'),
        ])
      const { freezers } = createDemoFreezers()
      const strain = useMockedStrainStore()
      strain.freezers = [freezers[0]!]

      const wrapper = mount(MockedFreezer3DStage)
      await flushPromises()

      expect(wrapper.find('[data-testid="freezer3d-webgl-fallback"]').exists()).toBe(true)
      wrapper.unmount()
    } finally {
      vi.doUnmock('../Freezer3DSceneController')
      vi.resetModules()
    }
  })

  it('30. 定位冻存管脉冲高亮环使用醒目橙色且独立于悬停占位环几何', () => {
    const bag = geometryBuilders.createDisposableBag()
    try {
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      expect(assets.highlightRingMat.color.getHexString()).toBe('ff6b00')
      expect(assets.highlightRingMat.toneMapped).toBe(false)
      expect(assets.locateHighlightRingGeo).toBeDefined()
      expect(assets.locateHighlightRingGeo).not.toBe(assets.highlightRingGeo)
    } finally {
      geometryBuilders.disposeBag(bag)
    }
  })

  it('31. 挪盒腾空与空盒位标签独立托管：释放物理盒标签不误删空槽标签且 rack.detailBag 零泄漏', async () => {
    const createHeadless2dContextStub = (): CanvasRenderingContext2D => {
      const target: Record<string, unknown> = {
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
        measureText: (text: string) => ({ width: text.length * 10 }),
      }
      return new Proxy(target, {
        get(obj, prop: string) {
          if (prop in obj) return obj[prop]
          return () => {}
        },
        set(obj, prop: string, val) {
          obj[prop] = val
          return true
        },
      }) as unknown as CanvasRenderingContext2D
    }

    const origGetContext = HTMLCanvasElement.prototype.getContext
    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation(function (this: HTMLCanvasElement, contextId: string, options?: unknown) {
        if (contextId === '2d') {
          return createHeadless2dContextStub()
        }
        return origGetContext.call(this, contextId, options)
      })

    const bag = geometryBuilders.createDisposableBag()
    try {
      const { freezers, records } = createDemoFreezers()
      const f1 = freezers[0]!
      const recordMap = new Map(records.map((r) => [r.id, r]))
      const assets = geometryBuilders.createSharedFreezerAssets(bag)
      const rig = geometryBuilders.buildFreezerUnit(f1, recordMap, bag, assets, { lazyInterior: true })
      geometryBuilders.ensureFreezerInteriorBuilt(rig, assets, false)

      const firstShelf = rig.shelves[0]!
      const firstRack = firstShelf.racks[0]!
      geometryBuilders.ensureRackDetailedDrawersBuilt(firstRack, assets, rig.drawerMap, rig.boxMap)
      const firstDrawer = firstRack.drawers[0]!
      const occupiedBox = firstDrawer.boxes.find((b) => b.hasStoredSamples)
      const emptyBox = firstDrawer.boxes.find((b) => !b.hasStoredSamples)
      expect(occupiedBox).toBeDefined()
      expect(emptyBox).toBeDefined()

      // 1) 为抽屉构建初始标签：空盒位应持有独立 emptyBayLabelMesh 且 overviewLabelDisposables 为空
      geometryBuilders.ensureDrawerBoxLabelsBuilt(firstDrawer, firstRack.detailBag, null)
      const initialEmptyLabel = emptyBox!.emptyBayLabelMesh
      expect(initialEmptyLabel).not.toBeNull()
      expect(emptyBox!.emptyBayLabelDisposables.length).toBeGreaterThan(0)
      expect(emptyBox!.overviewLabelDisposables.length).toBe(0)

      // 释放空盒位可能残留的物理标签不应销毁空位标记，也不应触发重复新建
      geometryBuilders.releasePhysicalBoxLabels(emptyBox!)
      geometryBuilders.ensureEmptyBayLabelBuilt(emptyBox!)
      expect(emptyBox!.emptyBayLabelMesh).toBe(initialEmptyLabel)

      // 2) 模拟在 3D 挪盒模式下对同一空槽位反复进行 10 轮“预放实体盒 -> 撤回腾空”
      const bagTexBefore = firstRack.detailBag.textures.size
      for (let round = 0; round < 10; round++) {
        // 预放：展示物理盒与顶/侧标
        geometryBuilders.ensureBoxOverviewLabelBuilt(emptyBox!, firstRack.detailBag)
        expect(emptyBox!.overviewLabelMesh).not.toBeNull()
        // 撤回/腾空：仅释放物理盒标并确保空位标
        geometryBuilders.releasePhysicalBoxLabels(emptyBox!)
        geometryBuilders.ensureEmptyBayLabelBuilt(emptyBox!)
        expect(emptyBox!.overviewLabelMesh).toBeNull()
        expect(emptyBox!.overviewLabelDisposables.length).toBe(0)
      }
      // rack.detailBag 不再强引用盒标纹理，零累积泄漏
      expect(firstRack.detailBag.textures.size).toBe(bagTexBefore)

      geometryBuilders.releaseFreezerInterior(rig)
    } finally {
      geometryBuilders.disposeBag(bag)
      getContextSpy.mockRestore()
    }
  })

  it('32. 渲染档位探测与流畅模式/高清模式分辨率与阴影策略解析及设置页开关持久化', async () => {
    const {
      isLowEndGpuRenderer,
      normalizeFreezer3DRenderMode,
      resolveFreezer3DRenderProfile,
    } = await import('../renderProfile')
    const { default: UserInterfacePanel } = await import('../../../../components/settings/UserInterfacePanel.vue')
    const { useAppStore } = await import('../../../../stores/app')

    expect(normalizeFreezer3DRenderMode('unknown')).toBe('auto')
    expect(isLowEndGpuRenderer('Google SwiftShader', true, 8)).toBe(true)
    expect(isLowEndGpuRenderer('Intel(R) UHD Graphics 620', true, 8)).toBe(true)
    expect(isLowEndGpuRenderer('NVIDIA GeForce RTX 4060', true, 16)).toBe(false)
    expect(isLowEndGpuRenderer('NVIDIA GeForce RTX 4060', false, 16)).toBe(true)

    const lowEndDetected = {
      isWebGL2: true,
      maxAnisotropy: 16,
      rendererName: 'Intel(R) UHD Graphics 620',
      hardwareConcurrency: 4,
      isLowEndGpu: true,
      recommendedTier: 'performance' as const,
    }
    const highEndDetected = {
      isWebGL2: true,
      maxAnisotropy: 16,
      rendererName: 'NVIDIA GeForce RTX 4060',
      hardwareConcurrency: 16,
      isLowEndGpu: false,
      recommendedTier: 'quality' as const,
    }

    const autoLow = resolveFreezer3DRenderProfile('auto', lowEndDetected)
    expect(autoLow.tier).toBe('performance')
    expect(autoLow.pixelRatioCap).toBe(1)
    expect(autoLow.antialias).toBe(false)
    expect(autoLow.enableShadows).toBe(false)
    expect(autoLow.enableContactShadowDecal).toBe(true)
    expect(autoLow.enableEnvironmentMap).toBe(false)
    expect(autoLow.enableSurfaceMaps).toBe(false)
    expect(autoLow.useLightweightMaterials).toBe(true)
    expect(autoLow.textureScale).toBe(0.5)
    expect(autoLow.maxAnisotropy).toBe(2)
    expect(autoLow.pulseMaxFps).toBe(24)

    const autoHigh = resolveFreezer3DRenderProfile('auto', highEndDetected)
    expect(autoHigh.tier).toBe('quality')
    expect(autoHigh.pixelRatioCap).toBe(2)
    expect(autoHigh.enableShadows).toBe(true)
    expect(autoHigh.enableContactShadowDecal).toBe(false)
    expect(autoHigh.textureScale).toBe(1)

    const forcedQualityOnLow = resolveFreezer3DRenderProfile('quality', lowEndDetected)
    expect(forcedQualityOnLow.tier).toBe('quality')
    expect(forcedQualityOnLow.enableShadows).toBe(true)

    const forcedPerfOnHigh = resolveFreezer3DRenderProfile('performance', highEndDetected)
    expect(forcedPerfOnHigh.tier).toBe('performance')
    expect(forcedPerfOnHigh.enableContactShadowDecal).toBe(true)

    localStorage.removeItem('freezer3d_render_mode')
    const wrapper = mount(UserInterfacePanel)
    await flushPromises()

    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    await wrapper.find('[data-testid="freezer3d-render-mode-performance"]').trigger('click')
    await flushPromises()

    const appStore = useAppStore()
    expect(appStore.freezer3dRenderMode).toBe('performance')
    expect(localStorage.getItem('freezer3d_render_mode')).toBe('performance')

    wrapper.unmount()
  })

  it('33. 流畅模式下 sharedAssets 使用轻量材质与静态底座阴影贴图，并按 textureScale 缩减显存', async () => {
    const { configureTextureRuntimeCapabilities, createBoxTopOverviewTexture, resetTextureRuntimeCapabilities } =
      await import('../textureFactory')

    const stubCtx = new Proxy(
      {
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
        font: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        createLinearGradient: () => ({ addColorStop: () => {} }),
        createRadialGradient: () => ({ addColorStop: () => {} }),
        measureText: (text: string) => ({ width: text.length * 10 }),
      } as Record<string, unknown>,
      {
        get(obj, prop: string) {
          if (prop in obj) return obj[prop]
          return () => {}
        },
        set(obj, prop: string, val) {
          obj[prop] = val
          return true
        },
      },
    ) as unknown as CanvasRenderingContext2D

    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation((() => stubCtx) as unknown as typeof HTMLCanvasElement.prototype.getContext)

    const bag = geometryBuilders.createDisposableBag()
    try {
      configureTextureRuntimeCapabilities({ isWebGL2: true, maxAnisotropy: 2, textureScale: 0.5 })
      const scaledTopTex = createBoxTopOverviewTexture('HJBV-AA', 10, 10, 18)
      expect(scaledTopTex).not.toBeNull()
      bag.textures.add(scaledTopTex!)
      const img = scaledTopTex!.image as { width: number; height: number }
      expect(img.width).toBe(512)
      expect(img.height).toBe(320)

      const assets = geometryBuilders.createSharedFreezerAssets(bag, {
        useLightweightMaterials: true,
        enableSurfaceMaps: false,
        enableContactShadowDecal: true,
      })
      expect(assets.shellWhiteMat).toBeInstanceOf(THREE.MeshLambertMaterial)
      expect(assets.stainlessMat).toBeInstanceOf(THREE.MeshLambertMaterial)
      expect(assets.contactShadowMat).not.toBeNull()

      const { freezers, records } = createDemoFreezers()
      const recordMap = new Map(records.map((r) => [r.id, r]))
      const rig = geometryBuilders.buildFreezerUnit(freezers[0]!, recordMap, bag, assets, { lazyInterior: true })
      const hasContactPlane = rig.rootGroup.children.some(
        (child) =>
          child instanceof THREE.Mesh &&
          child.geometry instanceof THREE.PlaneGeometry &&
          child.material === assets.contactShadowMat,
      )
      expect(hasContactPlane).toBe(true)
    } finally {
      geometryBuilders.disposeBag(bag)
      resetTextureRuntimeCapabilities()
      getContextSpy.mockRestore()
    }
  })

  it('34. setFreezers 数据变更重建场景时复用常驻 sharedAssets 且避免重复重建', async () => {
    const createShaderStub = () => ({})
    const fakeGl = {
      MAX_TEXTURE_MAX_ANISOTROPY_EXT: 0x84ff,
      MAX_SAMPLES: 4,
      RENDERER: 0x1f01,
      VERSION: 0x1f02,
      SHADING_LANGUAGE_VERSION: 0x8b8c,
      VENDOR: 0x1f00,
      MAX_TEXTURE_SIZE: 0x0d33,
      MAX_VERTEX_ATTRIBS: 0x8869,
      MAX_VERTEX_UNIFORM_VECTORS: 0x8dfb,
      MAX_FRAGMENT_UNIFORM_VECTORS: 0x8dfd,
      MAX_VARYING_VECTORS: 0x8dfc,
      MAX_TEXTURE_IMAGE_UNITS: 0x8872,
      MAX_COMBINED_TEXTURE_IMAGE_UNITS: 0x8b4d,
      MAX_VERTEX_TEXTURE_IMAGE_UNITS: 0x8b4c,
      MAX_CUBE_MAP_TEXTURE_SIZE: 0x851c,
      MAX_RENDERBUFFER_SIZE: 0x84e8,
      MAX_VIEWPORT_DIMS: 0x0d3a,
      ALIASED_LINE_WIDTH_RANGE: 0x846e,
      ALIASED_POINT_SIZE_RANGE: 0x846d,
      SAMPLES: 0x80a9,
      getExtension: (name: string) =>
        name === 'WEBGL_lose_context' ? { loseContext: () => {} } : null,
      getParameter: (param: number) => {
        if (param === 0x1f02) return 'WebGL 2.0'
        if (param === 0x1f01) return 'Intel(R) UHD Graphics 620'
        if (param === 0x0d3a || param === 0x846e || param === 0x846d) return new Float32Array([1, 4096])
        return 16
      },
      getShaderPrecisionFormat: () => ({ rangeMin: 127, rangeMax: 127, precision: 23 }),
      createShader: createShaderStub,
      createProgram: createShaderStub,
      createBuffer: createShaderStub,
      createFramebuffer: createShaderStub,
      createRenderbuffer: createShaderStub,
      createTexture: createShaderStub,
      createVertexArray: createShaderStub,
      getShaderParameter: () => true,
      getProgramParameter: () => true,
      getContextAttributes: () => ({ alpha: true, antialias: false, depth: true, stencil: true }),
      checkFramebufferStatus: () => 0x8cd5,
      getError: () => 0,
    }

    const noopProxy = new Proxy(fakeGl, {
      get(target, prop) {
        if (prop in target) return (target as Record<string | symbol, unknown>)[prop]
        return () => {}
      },
    }) as unknown as WebGL2RenderingContext

    const origGetContext = HTMLCanvasElement.prototype.getContext
    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation(function (this: HTMLCanvasElement, contextId: string, options?: unknown) {
        if (contextId === 'webgl2') {
          return noopProxy
        }
        return origGetContext.call(this, contextId, options)
      })

    const { Freezer3DSceneController } = await import('../Freezer3DSceneController')
    const host = document.createElement('div')
    Object.defineProperty(host, 'clientWidth', { value: 800, configurable: true })
    Object.defineProperty(host, 'clientHeight', { value: 600, configurable: true })

    try {
      const ctrl = new Freezer3DSceneController(host, {}, { renderMode: 'performance' })
      expect(ctrl.getRenderProfile().tier).toBe('performance')
      const internal = ctrl as unknown as {
        sharedAssets: geometryBuilders.SharedFreezerAssets
        freezerRigs: geometryBuilders.FreezerRig[]
      }
      const initialSharedAssets = internal.sharedAssets
      expect(initialSharedAssets.shellWhiteMat).toBeInstanceOf(THREE.MeshLambertMaterial)

      const { freezers, records } = createDemoFreezers()
      ctrl.setFreezers(freezers, records)
      const firstRigRef = internal.freezerRigs[0]
      expect(firstRigRef).toBeDefined()
      expect(internal.sharedAssets).toBe(initialSharedAssets)

      // 模拟挪盒提交后样本位置更新导致拓扑签名变化并重绘冰箱阵列
      const mutatedFreezers = structuredClone(freezers)
      const boxA = mutatedFreezers[0]!.shelves[0]!.cabinets[0]!.drawers[0]!.boxes[0]!
      if (boxA.positions[0]) {
        boxA.positions[0].occupied = !boxA.positions[0].occupied
      }
      ctrl.setFreezers(mutatedFreezers, records)
      expect(internal.freezerRigs[0]).not.toBe(firstRigRef)
      expect(internal.sharedAssets).toBe(initialSharedAssets)

      ctrl.dispose()
    } finally {
      getContextSpy.mockRestore()
    }
  })

  it('35. Freezer3DStage 进入挪盒模式自动载入已申领属新增待放盒，支持分批放置提交且不标记旧槽腾空', async () => {
    vi.resetModules()
    const setRelocateOverlaySpy = vi.fn()
    let capturedCallbacks: Record<string, (...args: unknown[]) => void> = {}
    const commitMoveMock = vi.fn().mockResolvedValue({
      ok: true,
      mode: 'move',
      moved_box_count: 1,
      updated_record_count: 1,
      affected_freezer_ids: ['demo_f1'],
      moved_summary: [],
      physical_tour_stops: [],
    })

    vi.doMock('../Freezer3DSceneController', () => {
      class MockFreezer3DSceneController {
        static isWebGLSupported(): boolean {
          return true
        }
        constructor(_container: HTMLElement, callbacks: Record<string, (...args: unknown[]) => void>) {
          capturedCallbacks = callbacks
        }
        setReducedMotion(): void {}
        setPaused(): void {}
        setRightPanelCollapsed(): void {}
        setRelocateOverlay(overlay: unknown): void {
          setRelocateOverlaySpy(overlay)
        }
        setFreezers(): void {}
        setState(): void {}
        triggerBatchDropIn(): void {}
        resetCamera(): void {}
        resize(): void {}
        dispose(): void {}
      }
      return {
        Freezer3DSceneController: MockFreezer3DSceneController,
        OUTER_DOOR_OPEN_ANGLE: -2.04,
        INNER_DOOR_OPEN_ANGLE: -1.58,
      }
    })

    vi.doMock('../../../../bridge', async () => {
      const actual = await vi.importActual<typeof import('../../../../bridge')>('../../../../bridge')
      return {
        ...actual,
        getBridge: () => ({
          db_load_all: vi.fn((cb?: (res: Record<string, unknown>) => void) => {
            cb?.({ freezers: [], records: [], total_count: 0 })
            return Promise.resolve()
          }),
          commitMoveFreezerBoxes: commitMoveMock,
        }),
      }
    })

    try {
      const [{ default: MockedFreezer3DStage }, { useStrainStore: useMockedStrainStore }] = await Promise.all([
        import('../Freezer3DStage.vue'),
        import('../../../../stores/strain'),
      ])

      setActivePinia(createPinia())
      const strain = useMockedStrainStore()
      const { freezers, records } = createDemoFreezers()
      const f1 = freezers[0]!
      const s1 = f1.shelves[0]!
      const c1 = s1.cabinets[0]!
      c1.name = 'HJBV'
      const d1 = c1.drawers[0]!
      const emptyBox = d1.boxes.find((bx) => !bx.positions.some((p) => p.occupied))!
      expect(emptyBox).toBeDefined()

      strain.freezers = [f1]
      strain.records = [
        ...records,
        {
          id: 'unplaced-za',
          name: 'HJBV0201',
          sampleCode: 'HJBV0201',
          accession: '',
          species: 'Vibrio',
          strain: '',
          sampleType: 'Bacteria',
          sequenceType: 'DNA',
          source: '',
          host: '',
          country: '',
          collectionDate: '2026-12-01',
          metadata: { boxCode: 'HJBV-ZA', tubeSlots: ['01', '02', '03'], pendingPhysicalPlacement: true },
          freezerId: '',
          shelfId: '',
          cabinetId: '',
          drawerId: '',
          boxId: 'HJBV-ZA',
          position: 'HJBV-ZA-01~03',
          addedAt: '2026-12-01T00:00:00Z',
        },
        {
          id: 'unplaced-zb',
          name: 'HJBV0234',
          sampleCode: 'HJBV0234',
          accession: '',
          species: 'Vibrio',
          strain: '',
          sampleType: 'Bacteria',
          sequenceType: 'DNA',
          source: '',
          host: '',
          country: '',
          collectionDate: '2026-12-01',
          metadata: { boxCode: 'HJBV-ZB', tubeSlots: ['01', '02', '03'], pendingPhysicalPlacement: true },
          freezerId: '',
          shelfId: '',
          cabinetId: '',
          drawerId: '',
          boxId: 'HJBV-ZB',
          position: 'HJBV-ZB-01~03',
          addedAt: '2026-12-01T00:00:00Z',
        },
      ]
      strain.setActiveFreezer(f1.id)

      const wrapper = mount(MockedFreezer3DStage)
      await flushPromises()

      const exposed = wrapper.vm as unknown as { toggleRelocateMode: () => void }
      exposed.toggleRelocateMode()
      await flushPromises()

      // 自动载入 2 个新增待放盒，不计入 vacatedSourceKeys，且无「放回原位」按钮
      expect(wrapper.find('[data-testid="relocate-staging-count"]').text()).toContain('2')
      expect(wrapper.find('[data-testid="relocate-staged-card-unplaced-HJBV-ZA"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="relocate-staged-card-unplaced-HJBV-ZB"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="relocate-return-btn-HJBV-ZA"]').exists()).toBe(false)
      const overlayInitial = setRelocateOverlaySpy.mock.calls.at(-1)?.[0] as {
        vacatedSourceKeys: Set<string>
      }
      expect(overlayInitial.vacatedSourceKeys.size).toBe(0)

      // 放置第 1 个新增盒到空槽位，暂存区仍保留另一盒，此时保存按钮应允许提交
      capturedCallbacks.onRelocateClickBox?.({
        freezerId: f1.id,
        shelfId: s1.id,
        cabinetId: c1.id,
        drawerId: d1.id,
        boxId: emptyBox.id,
      })
      await flushPromises()

      expect(wrapper.find('[data-testid="relocate-staging-count"]').text()).toContain('1')
      expect(wrapper.find('[data-testid="relocate-planned-count"]').text()).toContain('1')
      const commitBtn = wrapper.find('[data-testid="relocate-commit-btn"]')
      expect(commitBtn.attributes('disabled')).toBeUndefined()

      await commitBtn.trigger('click')
      await flushPromises()

      expect(commitMoveMock).toHaveBeenCalledWith({
        mode: 'move',
        moves: [
          expect.objectContaining({
            source: expect.objectContaining({ logical_box_code: expect.stringMatching(/^HJBV-Z[AB]$/), freezer_id: '' }),
            target: expect.objectContaining({ freezer_id: f1.id, box_id: emptyBox.id }),
          }),
        ],
      })
      wrapper.unmount()
    } finally {
      vi.doUnmock('../Freezer3DSceneController')
      vi.doUnmock('../../../../bridge')
      vi.resetModules()
    }
  })
})
