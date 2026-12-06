import { describe, expect, it, vi, beforeEach } from 'vitest'
import { ref } from 'vue'
import type { Freezer, StrainRecord } from '../types'

const mockDbLoadAll = vi.fn()
const mockOnEvent = vi.fn()

vi.mock('../../../bridge', () => ({
  getBridge: () => ({
    db_load_all: mockDbLoadAll,
    db_save_freezer: vi.fn(),
  }),
  onEvent: (...args: unknown[]) => mockOnEvent(...args),
}))

import { useSyncActions } from '../actions-sync'

function createSyncHarness() {
  const freezers = ref<Freezer[]>([])
  const records = ref<StrainRecord[]>([
    {
      id: 'existing_1',
      name: 'HJBV0001',
      accession: '',
      species: '溶藻弧菌',
      strain: 'HJBV0001',
      source: '',
      host: '',
      country: '',
      sampleType: 'Bacteria',
      sequenceType: 'DNA',
      collectionDate: '',
      sampleCode: 'HJBV0001',
      addedAt: '',
      metadata: {},
    } as StrainRecord,
  ])
  const isInitialized = ref(false)
  const serverTotalCount = ref(1)
  const applyFilters = vi.fn()

  const actions = useSyncActions(
    {
      freezers,
      records,
      isInitialized,
      serverTotalCount,
      getIsUpdating: () => false,
    },
    { applyFilters }
  )

  return { actions, records, applyFilters, isInitialized, serverTotalCount }
}

describe('useSyncActions 刷新穿透与防静默丢失', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('后端返回 throttled 时自动重试并在成功响应后更新列表', async () => {
    let callIdx = 0
    mockDbLoadAll.mockImplementation(
      (cb: (res: unknown) => void, force?: boolean) => {
        callIdx += 1
        expect(force).toBe(true)
        if (callIdx === 1) {
          cb({ freezers: [], records: [], status: 'throttled' })
        } else {
          cb({
            freezers: [],
            records: [{ id: 'rec_new', name: 'HJBV0002', species: '弧菌', sample_code: 'HJBV0002' }],
            total_count: 1,
          })
        }
      }
    )

    const { actions, records, applyFilters } = createSyncHarness()
    await actions.initFromDatabase(true)

    expect(mockDbLoadAll).toHaveBeenCalledTimes(2)
    expect(records.value).toHaveLength(1)
    expect(records.value[0]?.sampleCode).toBe('HJBV0002')
    expect(applyFilters).toHaveBeenCalled()
  })

  it('在加载进行中触发 force=true 会在结束后自动补拉一次最新数据', async () => {
    let releaseFirst!: () => void
    const firstGate = new Promise<void>((resolve) => {
      releaseFirst = resolve
    })
    let callIdx = 0
    mockDbLoadAll.mockImplementation(async (cb: (res: unknown) => void) => {
      callIdx += 1
      if (callIdx === 1) {
        await firstGate
        cb({
          freezers: [],
          records: [{ id: 'rec_1', name: 'OLD', species: 'OldSp', sample_code: 'HJBV0001' }],
          total_count: 1,
        })
      } else {
        cb({
          freezers: [],
          records: [{ id: 'rec_2', name: 'NEW', species: 'NewSp', sample_code: 'HJBV0009' }],
          total_count: 1,
        })
      }
    })

    const { actions, records } = createSyncHarness()
    const p1 = actions.initFromDatabase(true)
    const p2 = actions.initFromDatabase(true)
    releaseFirst()
    await Promise.all([p1, p2])

    expect(mockDbLoadAll).toHaveBeenCalledTimes(2)
    expect(records.value[0]?.sampleCode).toBe('HJBV0009')
  })

  it('后端返回 error 或 success=false 时不覆盖现有内存记录', async () => {
    mockDbLoadAll.mockImplementation((cb: (res: unknown) => void) => {
      cb({ freezers: [], records: [], success: false, error: 'sqlite locked' })
    })

    const { actions, records } = createSyncHarness()
    await actions.initFromDatabase(true)

    expect(records.value).toHaveLength(1)
    expect(records.value[0]?.id).toBe('existing_1')
  })
})
