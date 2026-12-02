import { beforeEach, describe, expect, it, vi } from 'vitest'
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

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
}))

import { useStrainStore } from '..'
import type { Freezer } from '../types'
import {
  applyGenusPrefixToRackBoxes,
  formatBoxCode,
  formatRackCode,
  generateBoxPositions,
  indexToBoxCode,
  isLegacyBoxName,
  isLegacyRackName,
  migrateLegacyFreezerNaming,
} from '../freezerNaming'

function makeLegacyFreezer(): Freezer {
  return {
    id: 'frz_legacy_1',
    name: 'A1',
    model: 'Thermo',
    location: 'Lab-A',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    shelves: [
      {
        id: 'shelf_1',
        name: '第1层',
        cabinets: [
          {
            id: 'cabinet_1_1',
            name: '柜-01',
            drawers: [
              {
                id: 'drawer_1_1_1',
                name: '抽屉-01',
                boxes: [
                  {
                    id: 'box_1_1_1_1',
                    name: 'Box-01-01-01-01',
                    rows: 10,
                    cols: 10,
                    positions: [
                      { row: 0, col: 1, label: 'A1', occupied: false },
                      { row: 0, col: 2, label: 'A2', occupied: false },
                    ],
                  },
                  {
                    id: 'box_1_1_1_2',
                    name: 'Box-01-01-01-02',
                    rows: 10,
                    cols: 10,
                    positions: [
                      { row: 0, col: 1, label: 'A1', occupied: true, sampleId: 's_1' },
                    ],
                  },
                ],
              },
            ],
          },
        ],
      },
    ],
  }
}

describe('新规范冻存架编码、盒号顺延与重命名持久化测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('1. indexToBoxCode / formatRackCode / formatBoxCode 与 01~100 孔位生成符合实验室新规范', () => {
    expect(indexToBoxCode(0)).toBe('AA')
    expect(indexToBoxCode(25)).toBe('AZ')
    expect(indexToBoxCode(26)).toBe('BA')
    expect(indexToBoxCode(27)).toBe('BB')

    expect(formatRackCode('A1', 1, 3)).toBe('A1-L1-R3')
    expect(formatRackCode('A区-01号超低温库 (演示)', 2, 1)).toBe('A区-01号超低温库-L2-R1')
    expect(formatBoxCode(0)).toBe('AA')
    expect(formatBoxCode(1, 'HJBV')).toBe('HJBV-AB')

    const positions = generateBoxPositions(10, 10)
    expect(positions).toHaveLength(100)
    expect(positions[0]?.label).toBe('01')
    expect(positions[99]?.label).toBe('100')
  })

  it('2. migrateLegacyFreezerNaming 幂等迁移旧架名/盒号并保护已占用孔位标签', () => {
    expect(isLegacyRackName('柜-01')).toBe(true)
    expect(isLegacyRackName('架-02')).toBe(true)
    expect(isLegacyRackName('A1-L1-R1')).toBe(false)
    expect(isLegacyBoxName('Box-01-01-01-01')).toBe(true)
    expect(isLegacyBoxName('AA')).toBe(false)

    const legacy = makeLegacyFreezer()
    const first = migrateLegacyFreezerNaming(legacy)
    expect(first.migrated).toBe(true)
    const cab = first.freezer.shelves[0]!.cabinets[0]!
    expect(cab.name).toBe('A1-L1-R1')
    const box1 = cab.drawers[0]!.boxes[0]!
    const box2 = cab.drawers[0]!.boxes[1]!
    expect(box1.name).toBe('AA')
    expect(box2.name).toBe('AB')
    // 全空盒中的字母标签迁移为数字 01/02
    expect(box1.positions[0]?.label).toBe('01')
    expect(box1.positions[1]?.label).toBe('02')
    // 有样本占用的盒保留原位置标签不破坏引用
    expect(box2.positions[0]?.label).toBe('A1')

    // 二次运行应保持幂等
    const second = migrateLegacyFreezerNaming(first.freezer)
    expect(second.migrated).toBe(false)

    // 属码前缀同步应用到架内全部盒
    applyGenusPrefixToRackBoxes(cab, 'HJBV')
    expect(cab.drawers[0]!.boxes[0]!.name).toBe('HJBV-AA')
    expect(cab.drawers[0]!.boxes[1]!.name).toBe('HJBV-AB')
  })

  it('3. useStrainStore renameCabinet 与 renameBox 支持改名、同步属码前缀并持久化', () => {
    const strain = useStrainStore()
    const migrated = migrateLegacyFreezerNaming(makeLegacyFreezer()).freezer
    strain.freezers = [migrated]

    const okCab = strain.renameCabinet(migrated.id, 'shelf_1', 'cabinet_1_1', 'HJBV', true)
    expect(okCab).toBe(true)
    expect(strain.freezers[0]!.shelves[0]!.cabinets[0]!.name).toBe('HJBV')
    expect(strain.freezers[0]!.shelves[0]!.cabinets[0]!.drawers[0]!.boxes[0]!.name).toBe('HJBV-AA')
    expect(mockBridge.db_save_freezer).toHaveBeenCalledTimes(1)

    const okBox = strain.renameBox(
      migrated.id,
      'shelf_1',
      'cabinet_1_1',
      'drawer_1_1_1',
      'box_1_1_1_2',
      'QDBA-AA',
    )
    expect(okBox).toBe(true)
    expect(strain.freezers[0]!.shelves[0]!.cabinets[0]!.drawers[0]!.boxes[1]!.name).toBe('QDBA-AA')
    expect(strain.locationMap[`${migrated.id}|box_1_1_1_2`]).toContain('QDBA-AA')
    expect(mockBridge.db_save_freezer).toHaveBeenCalledTimes(2)
  })
})
