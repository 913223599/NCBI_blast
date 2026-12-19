import { describe, expect, it } from 'vitest'
import type { Freezer, StrainRecord } from '../types'
import { computeClaimedGenera, computePendingUnplacedBoxes } from '../unplacedBoxes'

function buildEmptyGrid() {
  return [
    { row: 0, col: 1, label: '01', occupied: false },
    { row: 0, col: 2, label: '02', occupied: false },
    { row: 0, col: 3, label: '03', occupied: false },
  ]
}

function buildFreezer(cabName: string, boxName: string, occupied = false): Freezer {
  const positions = buildEmptyGrid()
  if (occupied && positions[0]) {
    positions[0].occupied = true
    positions[0].sampleId = 'r-bound'
  }
  return {
    id: 'frz_1',
    name: 'A1 主力冰箱',
    model: 'MDF-86',
    location: 'Lab-1',
    createdAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T00:00:00Z',
    shelves: [
      {
        id: 'shf_1',
        name: '第1层',
        cabinets: [
          {
            id: 'cab_1',
            name: cabName,
            drawers: [
              {
                id: 'drw_1',
                name: '抽屉-01',
                boxes: [
                  {
                    id: 'pbox_1',
                    name: boxName,
                    rows: 10,
                    cols: 10,
                    positions,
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

function makeRec(partial: Partial<StrainRecord> & { id: string; sampleCode: string }): StrainRecord {
  return {
    name: partial.sampleCode,
    accession: '',
    species: 'Vibrio parahaemolyticus',
    strain: '',
    sampleType: 'Bacteria',
    sequenceType: 'DNA',
    source: '',
    host: '',
    country: '',
    collectionDate: '2026-12-01',
    metadata: {},
    freezerId: '',
    shelfId: '',
    cabinetId: '',
    drawerId: '',
    boxId: '',
    position: '',
    addedAt: '2026-12-01T00:00:00Z',
    ...partial,
  }
}

describe('unplacedBoxes 待手动分配新增冻存盒识别口径', () => {
  it('1. 仅识别已申领属下具合法孔位的未绑定新盒，跳过无孔位记录与未申领属', () => {
    const freezers = [buildFreezer('HJBV', 'HJBV-AA', true)]
    const records: StrainRecord[] = [
      makeRec({
        id: 'r-bound',
        sampleCode: 'HJBV0001',
        freezerId: 'frz_1',
        boxId: 'pbox_1',
        position: 'HJBV-AA-01~03',
        metadata: { boxCode: 'HJBV-AA', tubeSlots: ['01', '02', '03'] },
      }),
      // 已申领属下新增盒（应计入）
      makeRec({
        id: 'r-new-1',
        sampleCode: 'HJBV0034',
        boxId: 'HJBV-AB',
        position: 'HJBV-AB-01~03',
        metadata: { boxCode: 'HJBV-AB', tubeSlots: ['01', '02', '03'] },
      }),
      makeRec({
        id: 'r-new-2',
        sampleCode: 'HJBV0035',
        boxId: 'HJBV-AB',
        position: 'HJBV-AB-04~06',
        metadata: { boxCode: 'HJBV-AB', tubeSlots: ['04', '05', '06'] },
      }),
      // 已申领属但缺少有效孔位的存量记录（应跳过）
      makeRec({
        id: 'r-no-slot',
        sampleCode: 'HJBV0099',
        boxId: '',
        position: '',
        metadata: { genusCode: 'HJBV' },
      }),
      // 未申领存量属（应跳过，交给认领流程）
      makeRec({
        id: 'r-unclaimed',
        sampleCode: 'QDBA0001',
        boxId: 'QDBA-AA',
        position: 'QDBA-AA-01~03',
        metadata: { boxCode: 'QDBA-AA', tubeSlots: ['01', '02', '03'] },
      }),
    ]

    const genera = computeClaimedGenera(records, freezers)
    expect(genera.has('HJBV')).toBe(true)
    expect(genera.has('QDBA')).toBe(false)

    const pending = computePendingUnplacedBoxes(records, freezers)
    expect(pending).toHaveLength(1)
    expect(pending[0]?.logicalBoxCode).toBe('HJBV-AB')
    expect(pending[0]?.genusCode).toBe('HJBV')
    expect(pending[0]?.sampleCount).toBe(2)
    expect(pending[0]?.tubeCount).toBe(6)
    expect(pending[0]?.recordIds).toEqual(['r-new-1', 'r-new-2'])
  })

  it('2. 默认架名不误认属码，通过前缀物理盒或已绑定记录同样识别已申领属', () => {
    const freezers = [buildFreezer('A1-L1-R1', 'HJPV-AA', false)]
    const records: StrainRecord[] = [
      makeRec({
        id: 'p-new',
        sampleCode: 'HJPV0042',
        sampleType: 'Phage',
        boxId: 'HJPV-AD',
        position: 'HJPV-AD-01~03',
        metadata: { boxCode: 'HJPV-AD', tubeSlots: ['01', '02', '03'] },
      }),
      // 显式携带 pendingPhysicalPlacement 标记即使不在 claimedGenera 也应计入
      makeRec({
        id: 'explicit-new',
        sampleCode: 'SMBS0001',
        boxId: 'SMBS-AA',
        position: 'SMBS-AA-01~03',
        metadata: {
          boxCode: 'SMBS-AA',
          tubeSlots: ['01', '02', '03'],
          pendingPhysicalPlacement: true,
        },
      }),
    ]

    const genera = computeClaimedGenera(records, freezers)
    expect(genera.has('A1-L1-R1')).toBe(false)
    expect(genera.has('HJPV')).toBe(true)

    const pending = computePendingUnplacedBoxes(records, freezers)
    expect(pending.map((b) => b.logicalBoxCode)).toEqual(['HJPV-AD', 'SMBS-AA'])
  })

  it('3. 无物理冰箱时返回空队列；同名已存在物理盒不重复进入队列', () => {
    const records: StrainRecord[] = [
      makeRec({
        id: 'p-1',
        sampleCode: 'HJBV0034',
        boxId: 'HJBV-AB',
        position: 'HJBV-AB-01~03',
        metadata: {
          boxCode: 'HJBV-AB',
          tubeSlots: ['01', '02', '03'],
          pendingPhysicalPlacement: true,
        },
      }),
    ]
    expect(computePendingUnplacedBoxes(records, [])).toEqual([])

    const freezerWithSameName = [buildFreezer('HJBV', 'HJBV-AB', true)]
    expect(computePendingUnplacedBoxes(records, freezerWithSameName)).toEqual([])
  })
})
