import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const mockConfirm = vi.hoisted(() => vi.fn().mockResolvedValue(true))

const mockBridge = vi.hoisted(() => ({
  db_load_all: vi.fn((cb?: (res: Record<string, unknown>) => void) => {
    cb?.({ freezers: [], records: [], total_count: 0 })
    return Promise.resolve()
  }),
  db_save_record: vi.fn((_r: unknown, cb?: (ok: boolean) => void) => cb?.(true)),
  db_save_records_batch: vi.fn((_r: unknown[], cb?: (ok: boolean) => void) => cb?.(true)),
  db_delete_record: vi.fn((_id: string, cb?: (ok: boolean) => void) => cb?.(true)),
  db_delete_records_batch: vi.fn((_ids: string[], cb?: (ok: boolean) => void) => cb?.(true)),
  db_save_freezer: vi.fn((_f: unknown, cb?: (ok: boolean) => void) => cb?.(true)),
  previewMoveFreezerBoxes: vi.fn(),
  commitMoveFreezerBoxes: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
}))

vi.mock('../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: mockConfirm,
  }),
}))

const mockPush = vi.fn().mockResolvedValue(undefined)
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mockPush }),
  useRoute: () => ({ path: '/strain/catalog' }),
}))

import StrainListTable from '../list/StrainListTable.vue'
import StrainListContainer from '../list/StrainListContainer.vue'
import MoveBoxesModal from '../MoveBoxesModal.vue'
import BlastResultsTable from '../../blast/BlastResultsTable.vue'
import { useSampleDetail } from '../detail/useSampleDetail'
import { useAppStore } from '../../../stores/app'
import { useBlastStore } from '../../../stores/blast'
import { useStrainStore, type Freezer, type StrainRecord } from '../../../stores/strain'

function buildGrid(occupiedMap: Record<string, string> = {}) {
  const positions = []
  let seq = 1
  for (let r = 0; r < 10; r += 1) {
    for (let c = 1; c <= 10; c += 1) {
      const label = seq < 100 ? String(seq).padStart(2, '0') : String(seq)
      positions.push({
        row: r,
        col: c,
        label,
        occupied: Boolean(occupiedMap[label]),
        sampleId: occupiedMap[label],
      })
      seq += 1
    }
  }
  return positions
}

function buildTestRecords(): StrainRecord[] {
  return [
    {
      id: 'rec-1',
      name: 'HJBV0001',
      sampleCode: 'HJBV0001',
      accession: '',
      species: 'Vibrio parahaemolyticus',
      strain: 'S1',
      sampleType: 'Bacteria',
      sequenceType: 'DNA',
      source: '海水',
      host: '',
      country: '中国',
      collectionDate: '2026-12-01',
      metadata: { boxCode: 'HJBV-AA', physicalBoxId: 'box_1', tubeSlots: ['01', '02', '03'] },
      freezerId: 'frz_1',
      shelfId: 'shf_1',
      cabinetId: 'cab_1',
      drawerId: 'drw_1',
      boxId: 'box_1',
      position: 'HJBV-AA-01~03',
      addedAt: '2026-12-01T00:00:00Z',
    },
    {
      id: 'rec-2',
      name: 'HJBV0002',
      sampleCode: 'HJBV0002',
      accession: '',
      species: 'Vibrio parahaemolyticus',
      strain: 'S2',
      sampleType: 'Bacteria',
      sequenceType: 'DNA',
      source: '海水',
      host: '',
      country: '中国',
      collectionDate: '2026-12-01',
      metadata: { boxCode: 'HJBV-AA', physicalBoxId: 'box_1', tubeSlots: ['04', '05', '06'] },
      freezerId: 'frz_1',
      shelfId: 'shf_1',
      cabinetId: 'cab_1',
      drawerId: 'drw_1',
      boxId: 'box_1',
      position: 'HJBV-AA-04~06',
      addedAt: '2026-12-01T00:00:00Z',
    },
    {
      id: 'rec-3',
      name: 'QDBA0001',
      sampleCode: 'QDBA0001',
      accession: '',
      species: 'Aeromonas veronii',
      strain: 'S3',
      sampleType: 'Bacteria',
      sequenceType: 'DNA',
      source: '淡水',
      host: '',
      country: '中国',
      collectionDate: '2026-12-01',
      metadata: { boxCode: 'QDBA-AA', tubeSlots: ['01', '02', '03'] },
      freezerId: '',
      shelfId: '',
      cabinetId: '',
      drawerId: '',
      boxId: 'QDBA-AA',
      position: 'QDBA-AA-01~03',
      addedAt: '2026-12-01T00:00:00Z',
    },
    {
      id: 'rec-4',
      name: 'SMBS0001',
      sampleCode: 'SMBS0001',
      accession: '',
      species: 'Salmonella enterica',
      strain: 'S4',
      sampleType: 'Bacteria',
      sequenceType: 'DNA',
      source: '动物',
      host: '',
      country: '中国',
      collectionDate: '2026-12-01',
      metadata: { boxCode: 'SMBS-AA', tubeSlots: ['01', '02', '03'] },
      freezerId: '',
      shelfId: '',
      cabinetId: '',
      drawerId: '',
      boxId: 'SMBS-AA',
      position: 'SMBS-AA-01~03',
      addedAt: '2026-12-01T00:00:00Z',
    },
  ]
}

function buildTestFreezers(): Freezer[] {
  return [
    {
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
              name: 'HJBV',
              drawers: [
                {
                  id: 'drw_1',
                  name: '抽屉-01',
                  boxes: [
                    {
                      id: 'box_1',
                      name: 'HJBV-AA',
                      rows: 10,
                      cols: 10,
                      positions: buildGrid({ '01': 'rec-1', '02': 'rec-1', '03': 'rec-1', '04': 'rec-2', '05': 'rec-2', '06': 'rec-2' }),
                    },
                    {
                      id: 'box_2',
                      name: 'HJBV-AB',
                      rows: 10,
                      cols: 10,
                      positions: buildGrid({ '01': 'other_1' }),
                    },
                    {
                      id: 'box_empty_1',
                      name: 'AC',
                      rows: 10,
                      cols: 10,
                      positions: buildGrid(),
                    },
                  ],
                },
              ],
            },
            {
              id: 'cab_2',
              name: 'A1-L1-R2',
              drawers: [
                {
                  id: 'drw_2',
                  name: '抽屉-01',
                  boxes: [
                    {
                      id: 'box_empty_2',
                      name: 'AA',
                      rows: 10,
                      cols: 10,
                      positions: buildGrid(),
                    },
                  ],
                },
              ],
            },
          ],
        },
      ],
    },
  ]
}

describe('台账勾选冲突修复、全站快捷多选与冻存盒挪盒联动测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockPush.mockClear()
    mockConfirm.mockReset()
    mockConfirm.mockResolvedValue(true)
  })

  it('1. StrainListTable 勾选复选框/单元格空白区及 Shift/Ctrl 连选绝不触发 rowClick 打开详情', async () => {
    const recs = buildTestRecords()
    const wrapper = mount(StrainListTable, {
      props: {
        records: recs.map((r) => ({ representative: r, duplicates: [] })),
        selectedIds: new Set<string>(),
        visibility: {
          sampleCode: true,
          species: true,
          strain: true,
          sampleType: true,
          country: true,
          source: true,
          host: true,
          collectionDate: true,
          location: true,
        },
        isAllSelected: false,
        isIndeterminate: false,
      },
    })

    // 点击第 1 行复选框 -> 只发 toggleSelect，不发 rowClick
    await wrapper.find('[data-testid="strain-row-check-rec-1"]').trigger('click')
    expect(wrapper.emitted('toggleSelect')?.[0]).toEqual(['rec-1'])
    expect(wrapper.emitted('rowClick')).toBeUndefined()

    // 点击第 2 行 <td class="col-checkbox"> 空白区 -> 只发 toggleSelect，不发 rowClick
    const cells = wrapper.findAll('td.col-checkbox')
    await cells[1]!.trigger('click')
    expect(wrapper.emitted('toggleSelect')?.[1]).toEqual(['rec-2'])
    expect(wrapper.emitted('rowClick')).toBeUndefined()

    // Shift + 点击第 4 行复选框 -> 以独立锚点 rec-2 发出 shiftSelect，不发 rowClick
    await wrapper.find('[data-testid="strain-row-check-rec-4"]').trigger('click', { shiftKey: true })
    expect(wrapper.emitted('shiftSelect')?.[0]?.[0]).toBe('rec-2')
    expect(wrapper.emitted('shiftSelect')?.[0]?.[1]).toBe('rec-4')
    expect(wrapper.emitted('rowClick')).toBeUndefined()

    // Shift + 点击第 3 行数据区 -> 快捷多选且不打开详情
    const speciesCells = wrapper.findAll('td.col-species')
    await speciesCells[2]!.trigger('click', { shiftKey: true })
    expect(wrapper.emitted('rowClick')).toBeUndefined()

    // 普通无修饰键点击第 1 行数据区 -> 触发 rowClick 打开详情
    await speciesCells[0]!.trigger('click')
    expect(wrapper.emitted('rowClick')?.length).toBe(1)
    expect((wrapper.emitted('rowClick')?.[0]?.[0] as StrainRecord).id).toBe('rec-1')
  })

  it('2. StrainListContainer 支持快捷多选（反选 / 未入冰箱 / 已入冰箱 / 选同盒 / 清空）且勾选不置激活详情', async () => {
    const strain = useStrainStore()
    strain.records = buildTestRecords()
    strain.filteredRecords = [...strain.records]

    const wrapper = mount(StrainListContainer)
    await flushPromises()

    // 点勾选第 1 行 -> activeRecord 保持 null（不弹出 SampleDetailDialog）
    await wrapper.find('[data-testid="strain-row-check-rec-1"]').trigger('click')
    expect(strain.selectedRecords.has('rec-1')).toBe(true)
    expect(strain.activeRecord).toBeNull()

    // 选同盒样本 -> rec-1 在 box_1，rec-2 也在 box_1，一键带出 rec-2
    await wrapper.find('[data-testid="strain-quick-same-box-btn"]').trigger('click')
    expect(Array.from(strain.selectedRecords).sort()).toEqual(['rec-1', 'rec-2'])
    expect(strain.activeRecord).toBeNull()

    // 反选 -> 变为未入冰箱的两条 rec-3, rec-4
    await wrapper.find('[data-testid="strain-quick-invert-btn"]').trigger('click')
    expect(Array.from(strain.selectedRecords).sort()).toEqual(['rec-3', 'rec-4'])

    // 选已入冰箱
    await wrapper.find('[data-testid="strain-quick-bound-btn"]').trigger('click')
    expect(Array.from(strain.selectedRecords).sort()).toEqual(['rec-1', 'rec-2'])

    // 选未入冰箱
    await wrapper.find('[data-testid="strain-quick-unbound-btn"]').trigger('click')
    expect(Array.from(strain.selectedRecords).sort()).toEqual(['rec-3', 'rec-4'])

    // 清空
    await wrapper.find('[data-testid="strain-quick-clear-btn"]').trigger('click')
    expect(strain.selectedRecords.size).toBe(0)
  })

  it('3. BlastResultsTable 支持选 >=97%、反选与 Shift 连续多选', async () => {
    const blast = useBlastStore()
    blast.results = [
      {
        queryTitle: 'Q1',
        speciesName: 'Vibrio parahaemolyticus',
        identity: 99.5,
        evalue: '0.0',
        accession: 'NR_1',
        status: 'done',
      } as unknown as (typeof blast.results)[number],
      {
        queryTitle: 'Q2',
        speciesName: 'Vibrio alginolyticus',
        identity: 94.0,
        evalue: '1e-5',
        accession: 'NR_2',
        status: 'done',
      } as unknown as (typeof blast.results)[number],
      {
        queryTitle: 'Q3',
        speciesName: 'Vibrio vulnificus',
        identity: 98.2,
        evalue: '0.0',
        accession: 'NR_3',
        status: 'done',
      } as unknown as (typeof blast.results)[number],
    ]

    const wrapper = mount(BlastResultsTable, {
      props: { isTranslating: false },
    })
    await flushPromises()

    await wrapper.find('[data-testid="blast-quick-high-id-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="blast-batch-preserve-btn"]').text()).toContain('(2)')

    await wrapper.find('[data-testid="blast-quick-invert-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="blast-batch-preserve-btn"]').text()).toContain('(1)')

    await wrapper.find('[data-testid="blast-quick-clear-btn"]').trigger('click')
    await wrapper.find('[data-testid="blast-row-check-0"]').trigger('click')
    await wrapper.find('[data-testid="blast-row-check-2"]').trigger('click', { shiftKey: true })
    expect(wrapper.find('[data-testid="blast-batch-preserve-btn"]').text()).toContain('(3)')
  })

  it('4. MoveBoxesModal 支持多盒自动顺延分配、单盒互换 Swap、预检提交与 3D 定位闭环', async () => {
    const strain = useStrainStore()
    strain.freezers = buildTestFreezers()
    strain.records = buildTestRecords()
    strain.activeFreezerId = 'frz_1'
    mockBridge.db_load_all.mockImplementation((cb?: (res: Record<string, unknown>) => void) => {
      const res = {
        freezers: buildTestFreezers(),
        records: buildTestRecords(),
        total_count: 4,
      }
      cb?.(res)
      return Promise.resolve(res)
    })

    mockBridge.previewMoveFreezerBoxes.mockImplementation(
      async (payload: { moves: Array<{ source: Record<string, string>; target: Record<string, string> }>; mode?: string }) => {
        const mode = payload.mode || 'move'
        const items = payload.moves.map((m) => ({
          source: m.source,
          target: m.target,
          source_box_name: m.source.box_id === 'box_1' ? 'HJBV-AA' : 'HJBV-AB',
          target_box_name: m.target.box_id === 'box_2' ? 'HJBV-AB' : 'AC',
          source_path: `A1 / ${m.source.box_id}`,
          target_path: `A1 / ${m.target.box_id}`,
          record_count: 1,
          tube_count: 3,
          target_occupied_count: m.target.box_id === 'box_2' ? 1 : 0,
          source_reset_name: 'AA',
          conflict: mode === 'move' && m.target.box_id === 'box_2',
          conflict_reason:
            mode === 'move' && m.target.box_id === 'box_2'
              ? '目标槽位 HJBV-AB 已占用 1 个孔位，可切换为互换位置'
              : null,
        }))
        const hasConflict = items.some((it) => it.conflict)
        return {
          mode,
          can_commit: !hasConflict,
          can_swap: mode === 'move' && items.length === 1 && hasConflict,
          warnings: items.filter((it) => it.conflict_reason).map((it) => String(it.conflict_reason)),
          total_moved_boxes: items.length,
          total_affected_records: items.length,
          total_affected_tubes: items.length * 3,
          items,
        }
      },
    )

    mockBridge.commitMoveFreezerBoxes.mockResolvedValue({
      ok: true,
      mode: 'move',
      moved_box_count: 2,
      updated_record_count: 3,
      affected_freezer_ids: ['frz_1'],
      moved_summary: [{ box_name: 'HJBV-AA', from_path: 'box_1', to_path: 'box_empty_1', record_count: 2 }],
      physical_tour_stops: [
        {
          freezer_id: 'frz_1',
          freezer_name: 'A1 主力冰箱',
          shelf_id: 'shf_1',
          cabinet_id: 'cab_1',
          cabinet_name: 'HJBV',
          drawer_id: 'drw_1',
          drawer_name: '抽屉-01',
          box_id: 'box_empty_1',
          box_name: 'HJBV-AA',
          slots: ['01', '02', '03', '04', '05', '06'],
          items: [],
        },
      ],
    })

    const onClose = vi.fn()
    const wrapper = mount(MoveBoxesModal, {
      props: {
        open: true,
        initialFreezerId: 'frz_1',
        initialBoxes: [
          { freezer_id: 'frz_1', shelf_id: 'shf_1', cabinet_id: 'cab_1', drawer_id: 'drw_1', box_id: 'box_1' },
        ],
        onClose,
      },
    })
    await flushPromises()

    for (const btn of wrapper.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    // 1) 验证单盒默认自动找到空槽位 box_empty_1，并可手工改指 box_2 触发互换提示
    expect(wrapper.find('[data-testid="move-ready-summary"]').exists()).toBe(true)
    const targetBoxSelect = wrapper.find('[data-testid="move-row-target-box-box_1"]')
    await targetBoxSelect.setValue('box_2')
    await flushPromises()
    expect(wrapper.find('[data-testid="move-warning-banner"]').exists()).toBe(true)
    const toggleSwapBtn = wrapper.find('[data-testid="move-toggle-swap-btn"]')
    expect(toggleSwapBtn.exists()).toBe(true)
    await toggleSwapBtn.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="move-ready-summary"]').text()).toContain('互换')

    // 切回普通模式再多选 box_2 并顺序分配空槽位
    await wrapper.find('[data-testid="move-toggle-swap-btn"]').trigger('click')
    await wrapper.find('[data-testid="move-select-all-source-btn"]').trigger('click')
    await wrapper.find('[data-testid="move-auto-assign-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="move-selected-count-badge"]').text()).toContain('2')

    // 2) 确认挪盒并点击在 3D 冰箱中定位新位置
    await wrapper.find('[data-testid="move-confirm-btn"]').trigger('click')
    await flushPromises()
    expect(mockBridge.commitMoveFreezerBoxes).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="move-commit-success"]').exists()).toBe(true)

    await wrapper.find('[data-testid="move-launch-3d-tour-btn"]').trigger('click')
    expect(strain.pendingLocateRequest?.mode).toBe('batch_tour')
    expect(onClose).toHaveBeenCalled()
  })

  it('5. removeRecord / removeRecordsBatch 兼容旧式 callback mock 并正确同步选区与总数', async () => {
    const strain = useStrainStore()
    strain.records = buildTestRecords()
    strain.filteredRecords = [...strain.records]
    strain.serverTotalCount = 4
    strain.selectedRecords = new Set(['rec-1', 'rec-2'])
    strain.activeRecord = strain.records[0] ?? null

    // 默认 mockBridge.db_delete_record 只同步调用 cb(true) 并返回 undefined
    const singleRes = await strain.removeRecord('rec-1')
    expect(singleRes.success).toBe(true)
    expect(strain.records.map((r) => r.id)).toEqual(['rec-2', 'rec-3', 'rec-4'])
    expect(strain.selectedRecords.has('rec-1')).toBe(false)
    expect(strain.activeRecord).toBeNull()
    expect(strain.serverTotalCount).toBe(3)

    // 旧式 callback 返回 false 时不移除本地记录
    mockBridge.db_delete_records_batch.mockImplementationOnce(
      (_ids: string[], cb?: (ok: boolean) => void) => cb?.(false),
    )
    const failBatchRes = await strain.removeRecordsBatch(['rec-2', 'rec-3'])
    expect(failBatchRes.success).toBe(false)
    expect(strain.records.map((r) => r.id)).toEqual(['rec-2', 'rec-3', 'rec-4'])
    expect(strain.selectedRecords.has('rec-2')).toBe(true)
    expect(strain.serverTotalCount).toBe(3)
  })

  it('6. 远端同步清理失败时防误删：本地列表、选区与详情弹窗均保持不关闭并提示错误', async () => {
    const strain = useStrainStore()
    const appStore = useAppStore()
    strain.records = buildTestRecords()
    strain.filteredRecords = [...strain.records]
    strain.selectedRecords = new Set(['rec-1', 'rec-2'])
    strain.activeRecord = strain.records[0] ?? null

    // 列表容器行删除失败
    mockBridge.db_delete_record.mockResolvedValueOnce({
      success: false,
      message: '远端在线表格权限不足，拒绝清理',
    })
    const listWrapper = mount(StrainListContainer)
    await flushPromises()

    const deleteBtns = listWrapper.findAll('button.action-btn-mini.delete')
    await deleteBtns[0]!.trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledWith(
      expect.objectContaining({
        message: expect.stringContaining(
          '删除本地台账时，将同步清空在线共享表格对应菌株行内容（保留预铺保存位置孔位），确认继续？',
        ),
      }),
    )
    expect(strain.records.length).toBe(4)
    expect(strain.selectedRecords.has('rec-1')).toBe(true)
    expect(appStore.notifications.some((n) => n.type === 'error' && n.message.includes('远端在线表格权限不足'))).toBe(
      true,
    )

    // 详情页删除失败：不触发 deleted/close，保留记录
    mockBridge.db_delete_record.mockResolvedValueOnce({
      success: false,
      message: '远端行已锁定',
    })
    const DetailHarness = defineComponent({
      props: {
        record: {
          type: Object as () => StrainRecord,
          required: true,
        },
      },
      emits: ['close', 'deleted'],
      setup(props, { emit }) {
        return useSampleDetail(props, emit)
      },
      template: '<button type="button" data-testid="detail-del-trigger" @click="handleDelete">del</button>',
    })
    const detailWrapper = mount(DetailHarness, {
      props: { record: strain.records[0]! },
    })
    await flushPromises()
    await detailWrapper.find('[data-testid="detail-del-trigger"]').trigger('click')
    await flushPromises()

    expect(detailWrapper.emitted('deleted')).toBeUndefined()
    expect(detailWrapper.emitted('close')).toBeUndefined()
    expect(strain.records.length).toBe(4)
    expect(appStore.notifications.some((n) => n.type === 'error' && n.message.includes('远端行已锁定'))).toBe(true)
  })

  it('7. 远端成功时从列表移除记录、同步扣减选中集并提示远端同步清理株数', async () => {
    const strain = useStrainStore()
    const appStore = useAppStore()
    strain.records = buildTestRecords()
    strain.filteredRecords = [...strain.records]
    strain.serverTotalCount = 4
    strain.selectedRecords = new Set(['rec-1', 'rec-2'])

    mockBridge.db_delete_records_batch.mockResolvedValueOnce({
      success: true,
      deletedCount: 2,
      deletedIds: ['rec-1', 'rec-2'],
      remoteClearedCodes: ['HJBV0001', 'HJBV0002'],
    })

    const wrapper = mount(StrainListContainer)
    await flushPromises()
    await wrapper.find('button.btn-action.danger').trigger('click')
    await flushPromises()

    expect(mockConfirm).toHaveBeenCalledWith(
      expect.objectContaining({
        message: expect.stringContaining(
          '删除本地台账时，将同步清空在线共享表格对应菌株行内容（保留预铺保存位置孔位），确认继续？',
        ),
      }),
    )
    expect(strain.records.map((r) => r.id)).toEqual(['rec-3', 'rec-4'])
    expect(strain.selectedRecords.size).toBe(0)
    expect(strain.serverTotalCount).toBe(2)
    expect(
      appStore.notifications.some((n) => n.type === 'success' && n.message.includes('同步清理远端 2 株')),
    ).toBe(true)
  })

  it('8. 批量删除部分成功时仅移除已删子集并提示远端失败信息', async () => {
    const strain = useStrainStore()
    const appStore = useAppStore()
    strain.records = buildTestRecords()
    strain.filteredRecords = [...strain.records]
    strain.serverTotalCount = 4
    strain.selectedRecords = new Set(['rec-1', 'rec-2'])

    mockBridge.db_delete_records_batch.mockResolvedValueOnce({
      success: true,
      partial: true,
      deletedCount: 1,
      deletedIds: ['rec-1'],
      remoteClearedCodes: ['HJBV0001'],
      failedRemote: [{ sample_code: 'HJBV0002', sheet_name: '海洋细菌台账', reason: '行被锁定' }],
      message: '部分远端记录清理失败',
    })

    const wrapper = mount(StrainListContainer)
    await flushPromises()
    await wrapper.find('button.btn-action.danger').trigger('click')
    await flushPromises()

    expect(strain.records.map((r) => r.id)).toEqual(['rec-2', 'rec-3', 'rec-4'])
    expect(strain.selectedRecords.has('rec-1')).toBe(false)
    expect(strain.selectedRecords.has('rec-2')).toBe(true)
    expect(strain.serverTotalCount).toBe(3)
    expect(
      appStore.notifications.some(
        (n) =>
          n.type === 'warning' &&
          n.message.includes('部分删除成功') &&
          n.message.includes('HJBV0002(海洋细菌台账): 行被锁定'),
      ),
    ).toBe(true)
  })

  it('9. MoveBoxesModal 置顶展示已申领属新增待放盒，支持一键勾选并提交 logical_box_code 落位', async () => {
    const strain = useStrainStore()
    strain.freezers = buildTestFreezers()
    strain.records = [
      ...buildTestRecords(),
      {
        id: 'rec-new-ac',
        name: 'HJBV0067',
        sampleCode: 'HJBV0067',
        accession: '',
        species: 'Vibrio parahaemolyticus',
        strain: 'S-NEW',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '海水',
        host: '',
        country: '中国',
        collectionDate: '2026-12-01',
        metadata: { boxCode: 'HJBV-AC', tubeSlots: ['01', '02', '03'], pendingPhysicalPlacement: true },
        freezerId: '',
        shelfId: '',
        cabinetId: '',
        drawerId: '',
        boxId: 'HJBV-AC',
        position: 'HJBV-AC-01~03',
        addedAt: '2026-12-01T00:00:00Z',
      },
    ]

    mockBridge.previewMoveFreezerBoxes.mockResolvedValue({
      mode: 'move',
      can_commit: true,
      can_swap: false,
      warnings: [],
      total_moved_boxes: 1,
      total_affected_records: 1,
      total_affected_tubes: 3,
      items: [
        {
          source: { freezer_id: '', shelf_id: '', cabinet_id: '', drawer_id: '', box_id: '', logical_box_code: 'HJBV-AC' },
          target: { freezer_id: 'frz_1', shelf_id: 'shf_1', cabinet_id: 'cab_1', drawer_id: 'drw_1', box_id: 'box_empty_1' },
          source_box_name: 'HJBV-AC',
          target_box_name: 'AC',
          source_path: '新增待分配（未入冰箱）',
          target_path: 'A1 主力冰箱 / 第1层 / HJBV / 抽屉-01 / AC',
          record_count: 1,
          tube_count: 3,
          target_occupied_count: 0,
          source_reset_name: '',
          conflict: false,
          conflict_reason: null,
          is_unplaced_new: true,
        },
      ],
    })
    mockBridge.commitMoveFreezerBoxes.mockResolvedValue({
      ok: true,
      mode: 'move',
      moved_box_count: 1,
      updated_record_count: 1,
      affected_freezer_ids: ['frz_1'],
      moved_summary: [],
      physical_tour_stops: [],
    })

    const wrapper = mount(MoveBoxesModal, {
      props: { open: true, initialBoxes: [], initialFreezerId: 'frz_1' },
    })
    await flushPromises()

    // 未申领属 QDBA-AA / SMBS-AA 不应出现在待放新盒提示里
    const selectPendingBtn = wrapper.find('[data-testid="move-select-pending-unplaced-btn"]')
    expect(selectPendingBtn.exists()).toBe(true)
    expect(selectPendingBtn.text()).toContain('1')
    expect(wrapper.find('[data-testid="move-source-row-unplaced-HJBV-AC"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="move-source-row-unplaced-QDBA-AA"]').exists()).toBe(false)

    // 源列表中新增待放盒置顶
    const rows = wrapper.findAll('.source-box-row')
    expect(rows[0]?.attributes('data-testid')).toBe('move-source-row-unplaced-HJBV-AC')

    await selectPendingBtn.trigger('click')
    await flushPromises()

    expect(mockBridge.previewMoveFreezerBoxes).toHaveBeenCalled()
    expect(wrapper.find('[data-testid="move-toggle-swap-btn"]').exists()).toBe(false)

    await wrapper.find('[data-testid="move-confirm-btn"]').trigger('click')
    await flushPromises()

    expect(mockBridge.commitMoveFreezerBoxes).toHaveBeenCalledWith({
      mode: 'move',
      moves: [
        expect.objectContaining({
          source: expect.objectContaining({ freezer_id: '', logical_box_code: 'HJBV-AC' }),
          target: expect.objectContaining({ freezer_id: 'frz_1', box_id: 'box_empty_1' }),
        }),
      ],
    })
    wrapper.unmount()
  })

  it('10. StorageModule 挪盒整理按钮显示已申领属新增待放盒数量角标', async () => {
    const { default: StorageModule } = await import('../../../views/Strain/modules/storage/StorageModule.vue')
    const strain = useStrainStore()
    strain.freezers = buildTestFreezers()
    strain.records = [
      ...buildTestRecords(),
      {
        id: 'rec-new-ac',
        name: 'HJBV0067',
        sampleCode: 'HJBV0067',
        accession: '',
        species: 'Vibrio parahaemolyticus',
        strain: '',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '',
        host: '',
        country: '',
        collectionDate: '2026-12-01',
        metadata: { boxCode: 'HJBV-AC', tubeSlots: ['01', '02', '03'] },
        freezerId: '',
        shelfId: '',
        cabinetId: '',
        drawerId: '',
        boxId: 'HJBV-AC',
        position: 'HJBV-AC-01~03',
        addedAt: '2026-12-01T00:00:00Z',
      },
      {
        id: 'rec-new-ad',
        name: 'HJBV0100',
        sampleCode: 'HJBV0100',
        accession: '',
        species: 'Vibrio parahaemolyticus',
        strain: '',
        sampleType: 'Bacteria',
        sequenceType: 'DNA',
        source: '',
        host: '',
        country: '',
        collectionDate: '2026-12-01',
        metadata: { boxCode: 'HJBV-AD', tubeSlots: ['01', '02', '03'] },
        freezerId: '',
        shelfId: '',
        cabinetId: '',
        drawerId: '',
        boxId: 'HJBV-AD',
        position: 'HJBV-AD-01~03',
        addedAt: '2026-12-01T00:00:00Z',
      },
    ]

    const wrapper = mount(StorageModule, {
      global: {
        stubs: {
          Freezer3DStage: true,
          FreezerDetailPanel: true,
          StrainSidebar: true,
          AddFreezerDialog: true,
          LegacyClaimModal: true,
          MoveBoxesModal: true,
          KeyboardShortcutsHelp: true,
        },
      },
    })
    await flushPromises()

    const badge = wrapper.find('[data-testid="storage-move-boxes-badge"]')
    expect(badge.exists()).toBe(true)
    expect(badge.text().trim()).toBe('2')
    const moveBtn = wrapper.find('[data-testid="storage-move-boxes-btn"]')
    expect(moveBtn.attributes('type')).toBe('button')
    expect(moveBtn.attributes('title')).toContain('2')
    wrapper.unmount()
  })
})
