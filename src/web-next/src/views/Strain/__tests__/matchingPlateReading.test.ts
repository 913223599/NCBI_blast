import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useConfirmDialog } from '../../../composables/useConfirmDialog'

const {
  mockListMatchingPlates,
  mockGetMatchingPlate,
  mockSubmitMatchingPlateReadings,
  mockVoidMatchingPlate,
  mockUpdateMatchingPlateWells,
} = vi.hoisted(() => ({
  mockListMatchingPlates: vi.fn(),
  mockGetMatchingPlate: vi.fn(),
  mockSubmitMatchingPlateReadings: vi.fn(),
  mockVoidMatchingPlate: vi.fn(),
  mockUpdateMatchingPlateWells: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  onEvent: vi.fn(() => vi.fn()),
  getBridge: () => ({
    listMatchingPlates: mockListMatchingPlates,
    getMatchingPlate: mockGetMatchingPlate,
    submitMatchingPlateReadings: mockSubmitMatchingPlateReadings,
    voidMatchingPlate: mockVoidMatchingPlate,
    updateMatchingPlateWells: mockUpdateMatchingPlateWells,
  }),
}))

import PlateReadingBoard from '../modules/matching/components/PlateReadingBoard.vue'

const PLATE_SUMMARY = {
  id: 'plate_1',
  panel_id: 'panel_1',
  plate_no: 'E0101-01-01-01',
  host_strain_id: 'h1',
  host_name: '宿主1',
  host_species: 'Klebsiella pneumoniae',
  block_index: 1,
  replicate_index: 1,
  capacity: 4,
  status: 'designed',
  well_count: 4,
  assigned_count: 3,
  read_count: 0,
}

const WELLS = [
  { id: 'w1', plate_id: 'plate_1', well_label: 'A1', well_index: 0, row: 0, col: 0, pos_x: 0.3, pos_y: 0.3, phage_sample_id: 'p1', phage_name: '噬菌体1' },
  { id: 'w2', plate_id: 'plate_1', well_label: 'A2', well_index: 1, row: 0, col: 1, pos_x: 0.7, pos_y: 0.3, phage_sample_id: 'p2', phage_name: '噬菌体2' },
  { id: 'w3', plate_id: 'plate_1', well_label: 'B1', well_index: 2, row: 1, col: 0, pos_x: 0.3, pos_y: 0.7, phage_sample_id: 'p3', phage_name: '噬菌体3' },
  { id: 'w4', plate_id: 'plate_1', well_label: 'B2', well_index: 3, row: 1, col: 1, pos_x: 0.7, pos_y: 0.7, phage_sample_id: null, phage_name: null },
]

const EXISTING_ASSAY = {
  id: 'assay_1',
  panel_id: 'panel_1',
  phage_sample_id: 'p1',
  phage_name: '噬菌体1',
  host_strain_id: 'h1',
  host_name: '宿主1',
  host_species: 'Klebsiella pneumoniae',
  assay_type: 'spot',
  lysis_score: 3,
  eop: null,
  spot_grade: '++',
  plaque_diameter_mm: null,
  halo_diameter_mm: null,
  moi: null,
  replicate_index: 1,
  growth_inhibition_pct: null,
  auc_ratio: null,
  od_curve: null,
  assay_date: null,
  operator: null,
  notes: null,
  source_type: 'manual',
  source_connector_id: null,
  external_row_key: null,
  synced_at: null,
  is_verified: true,
  plate_id: 'plate_1',
  well_label: 'A1',
  created_at: null,
  updated_at: null,
}

function setupMocks(): void {
  mockListMatchingPlates.mockResolvedValue({ items: [PLATE_SUMMARY], total: 1 })
  mockGetMatchingPlate.mockResolvedValue({
    success: true,
    item: {
      ...PLATE_SUMMARY,
      layout: { shape: 'square', capacity: 4, points: [], warnings: [] },
      wells: WELLS,
      assays: [EXISTING_ASSAY],
      read_count: 1,
    },
  })
  mockSubmitMatchingPlateReadings.mockResolvedValue({
    success: true,
    inserted_count: 0,
    updated_count: 2,
  })
  mockVoidMatchingPlate.mockResolvedValue({ success: true })
  mockUpdateMatchingPlateWells.mockResolvedValue({ success: true })
}

/** 两块板的场景：用于验证「录完回车进入下一板」 */
function setupTwoPlates(): void {
  const second = { ...PLATE_SUMMARY, id: 'plate_2', plate_no: 'E0101-01-02-01' }
  mockListMatchingPlates.mockResolvedValue({ items: [PLATE_SUMMARY, second], total: 2 })
  mockGetMatchingPlate.mockImplementation(async (plateId: string) => ({
    success: true,
    item:
      plateId === 'plate_2'
        ? {
            ...second,
            layout: { shape: 'square', capacity: 4, points: [], warnings: [] },
            wells: WELLS.map((well) => ({ ...well, plate_id: 'plate_2' })),
            assays: [],
            read_count: 0,
          }
        : {
            ...PLATE_SUMMARY,
            layout: { shape: 'square', capacity: 4, points: [], warnings: [] },
            wells: WELLS,
            assays: [EXISTING_ASSAY],
            read_count: 1,
          },
  }))
}

async function mountBoard() {
  const wrapper = mount(PlateReadingBoard, {
    props: {
      panelId: 'panel_1',
      panel: { id: 'panel_1', name: '实验A', assay_date: '2026-12-09', operator: '张三' },
    },
  })
  await flushPromises()
  return wrapper
}

describe('PlateReadingBoard', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    setupMocks()
    vi.clearAllMocks()
    setupMocks()
  })

  it('加载实验板并回显已有读数', async () => {
    const wrapper = await mountBoard()
    expect(wrapper.text()).toContain('E0101-01-01-01')
    expect(wrapper.text()).toContain('宿主1')
    expect(wrapper.findAll('[data-testid^="board-well-"]')).toHaveLength(4)
    const a1 = wrapper.get('[data-testid="board-well-A1"]')
    expect(a1.text()).toContain('++')
    expect(a1.classes()).toContain('touched')
  })

  it('焦点从首个未读点位开始，数字键赋值后跳到下一个未读点位', async () => {
    const wrapper = await mountBoard()
    const board = wrapper.get('[data-testid="plate-board"]')
    // A1 已有读数，首个未读点位是 A2
    await board.trigger('keydown', { key: '5' })
    expect(wrapper.get('[data-testid="board-well-A2"]').text()).toContain('CL')
    // 再按 0 给下一个点位 B1 赋无裂解，空孔 B2 不参与
    await board.trigger('keydown', { key: '0' })
    expect(wrapper.get('[data-testid="board-well-B1"]').text()).toContain('-')
    expect(wrapper.find('[data-testid="plate-done-hint"]').exists()).toBe(true)
  })

  it('旋转/翻面后可一键重置回正面 0°', async () => {
    const wrapper = await mountBoard()
    const resetBtn = wrapper.get('[data-testid="reset-view-btn"]')
    expect(resetBtn.attributes('disabled')).toBeDefined()

    await wrapper.get('[data-testid="rotate-view-btn"]').trigger('click')
    await wrapper.get('[data-testid="mirror-view-btn"]').trigger('click')
    expect(wrapper.get('[data-testid="view-strip"]').text()).toContain('90°')
    expect(wrapper.get('[data-testid="view-strip"]').text()).toContain('反面')
    expect(resetBtn.attributes('disabled')).toBeUndefined()

    await resetBtn.trigger('click')
    expect(wrapper.get('[data-testid="view-strip"]').text()).toContain('0°')
    expect(wrapper.get('[data-testid="view-strip"]').text()).toContain('正面')
    expect(wrapper.get('[data-testid="reset-view-btn"]').attributes('disabled')).toBeDefined()
  })

  it('整板录完后按 Enter 逐轮跳转（0-5 → H → T → 保存进入下一块实验板）', async () => {
    setupTwoPlates()
    const wrapper = await mountBoard()
    const board = wrapper.get('[data-testid="plate-board"]')
    await wrapper.get('[data-testid="fill-all-negative-btn"]').trigger('click')
    // 0-5 轮 -> Enter 切入 H 轮 -> Enter 切入 T 轮 -> Enter 触发保存并进入下一板
    await board.trigger('keydown', { key: 'Enter' })
    expect(wrapper.get('[data-testid="phase-btn-halo"]').classes()).toContain('active')
    await board.trigger('keydown', { key: 'Enter' })
    expect(wrapper.get('[data-testid="phase-btn-turbid"]').classes()).toContain('active')
    await board.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    // 整板全阴会覆盖 A1 原值，需确认后才提交并进入下一板
    const dialog = useConfirmDialog()
    expect(dialog.activeRequest.value?.title).toBe('覆盖已有读数')
    dialog.settle(true)
    await flushPromises()

    expect(mockSubmitMatchingPlateReadings).toHaveBeenCalledTimes(1)
    expect(mockGetMatchingPlate).toHaveBeenLastCalledWith('plate_2')
    expect(wrapper.text()).toContain('E0101-01-02-01')
  })

  it('覆盖确认取消时停留在当前板，不进入下一板', async () => {
    setupTwoPlates()
    const wrapper = await mountBoard()
    const board = wrapper.get('[data-testid="plate-board"]')
    await wrapper.get('[data-testid="fill-all-negative-btn"]').trigger('click')
    await board.trigger('keydown', { key: 'Enter' })
    await board.trigger('keydown', { key: 'Enter' })
    await board.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    const dialog = useConfirmDialog()
    dialog.settle(false)
    await flushPromises()

    expect(mockSubmitMatchingPlateReadings).not.toHaveBeenCalled()
    expect(mockGetMatchingPlate).not.toHaveBeenCalledWith('plate_2')
    expect(wrapper.text()).toContain('E0101-01-01-01')
  })

  it('孔位对照表显示孔位对应的噬菌体，判读参照给出六级标准', async () => {
    const wrapper = await mountBoard()
    await wrapper.get('[data-testid="toggle-well-table"]').trigger('click')
    const rows = wrapper.get('[data-testid="well-table-panel"]').findAll('.well-table-row')
    expect(rows).toHaveLength(4)
    expect(rows[0].text()).toContain('A1')
    expect(rows[0].text()).toContain('噬菌体1')
    expect(rows[3].text()).toContain('空孔')

    await wrapper.get('[data-testid="toggle-reference-panel"]').trigger('click')
    const reference = wrapper.get('[data-testid="reference-panel"]')
    expect(reference.text()).toContain('全裂解')
    expect(reference.text()).toContain('无裂解')
    expect(reference.findAll('.ref-row')).toHaveLength(6)
  })

  it('点位编辑可标记异常，并通过板图拖拽调整单板顺序', async () => {
    const wrapper = await mountBoard()
    await wrapper.get('[data-testid="toggle-well-editor"]').trigger('click')
    expect(wrapper.get('[data-testid="well-editor-panel"]').exists()).toBe(true)

    await wrapper.get('[data-testid="well-void-A1"]').setValue(true)
    await wrapper.get('[data-testid="well-note-A1"]').setValue('双斑')

    await wrapper.get('[data-testid="open-plate-order-dialog"]').trigger('click')
    await flushPromises()
    const dialogEl = document.querySelector('[data-testid="plate-order-dialog"]') as HTMLElement
    expect(dialogEl).not.toBeNull()
    const dialog = new DOMWrapper(dialogEl)
    // 板图里显示每个点位已绑定的噬菌体
    expect(dialog.get('[data-testid="order-well-A1"]').text()).toContain('噬菌体1')

    await dialog.get('[data-testid="order-well-A2"]').trigger('dragstart')
    await dialog.get('[data-testid="order-well-A1"]').trigger('drop')
    await flushPromises()
    await dialog.get('[data-testid="order-confirm-btn"]').trigger('click')
    await flushPromises()

    expect(mockUpdateMatchingPlateWells).toHaveBeenCalledTimes(1)
    const [plateId, wells] = mockUpdateMatchingPlateWells.mock.calls[0]
    expect(plateId).toBe('plate_1')
    const order = wells.map((well: { well_label: string }) => well.well_label)
    expect(order.slice(0, 2)).toEqual(['A2', 'A1'])
    const a1 = wells.find((well: { well_label: string }) => well.well_label === 'A1')
    expect(a1.well_status).toBe('void')
    expect(a1.notes).toBe('双斑')
    expect(wells.map((well: { well_index: number }) => well.well_index)).toEqual([0, 1, 2, 3])
    wrapper.unmount()
  })

  it('孔位默认显示噬菌体编号，可一键隐藏', async () => {
    const wrapper = await mountBoard()
    expect(wrapper.get('[data-testid="board-well-A1"]').find('.well-phage').text()).toContain('噬菌体1')
    await wrapper.get('[data-testid="toggle-phage-label"]').trigger('click')
    expect(wrapper.get('[data-testid="board-well-A1"]').find('.well-phage').exists()).toBe(false)
  })

  it('覆盖已有读数前提示冲突清单，可取消或确认', async () => {
    const wrapper = await mountBoard()
    const dialog = useConfirmDialog()

    // A1 已有 '++'，改成 CL 后提交应弹出覆盖确认
    await wrapper.get('[data-testid="palette-CL"]').trigger('click')
    await wrapper.get('[data-testid="board-well-A1"]').trigger('click')
    await wrapper.get('[data-testid="submit-plate-readings-btn"]').trigger('click')
    await flushPromises()

    expect(dialog.activeRequest.value?.title).toBe('覆盖已有读数')
    expect(dialog.activeRequest.value?.message).toContain('A1')
    expect(dialog.activeRequest.value?.message).toContain('++ → CL')
    dialog.settle(false)
    await flushPromises()
    expect(mockSubmitMatchingPlateReadings).not.toHaveBeenCalled()

    // 再次提交并确认覆盖
    await wrapper.get('[data-testid="submit-plate-readings-btn"]').trigger('click')
    await flushPromises()
    dialog.settle(true)
    await flushPromises()
    expect(mockSubmitMatchingPlateReadings).toHaveBeenCalledTimes(1)
    const [, readings] = mockSubmitMatchingPlateReadings.mock.calls[0]
    expect(readings.find((r: { well_label: string }) => r.well_label === 'A1').spot_grade).toBe('CL')
    wrapper.unmount()
  })

  it('提交与已有读数相同的值时不再提示覆盖', async () => {
    const wrapper = await mountBoard()
    const dialog = useConfirmDialog()
    // A1 原值 '++'，重新标记为同样的 '++'
    await wrapper.get('[data-testid="palette-++"]').trigger('click')
    await wrapper.get('[data-testid="board-well-A1"]').trigger('click')
    await wrapper.get('[data-testid="submit-plate-readings-btn"]').trigger('click')
    await flushPromises()

    expect(dialog.activeRequest.value).toBeNull()
    expect(mockSubmitMatchingPlateReadings).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('整板全阴一键填充并提交时跳过空孔', async () => {
    const wrapper = await mountBoard()
    const dialog = useConfirmDialog()
    await wrapper.get('[data-testid="fill-all-negative-btn"]').trigger('click')
    const submit = wrapper.get('[data-testid="submit-plate-readings-btn"]')
    expect(submit.text()).toContain('3')
    await submit.trigger('click')
    await flushPromises()
    // 整板全阴会覆盖已有 A1 的 '++'，需确认
    dialog.settle(true)
    await flushPromises()

    expect(mockSubmitMatchingPlateReadings).toHaveBeenCalledTimes(1)
    const [plateId, readings] = mockSubmitMatchingPlateReadings.mock.calls[0]
    expect(plateId).toBe('plate_1')
    expect(readings.map((r: { well_label: string }) => r.well_label)).toEqual(['A1', 'A2', 'B1'])
    expect(readings.every((r: { spot_grade: string }) => r.spot_grade === '-')).toBe(true)
    expect(readings[0].assay_date).toBe('2026-12-09')
    expect(readings[0].operator).toBe('张三')
    wrapper.unmount()
  })

  it('点击调色板后点击点位即按画笔等级落值', async () => {
    const wrapper = await mountBoard()
    await wrapper.get('[data-testid="palette-+++"]').trigger('click')
    await wrapper.get('[data-testid="board-well-B1"]').trigger('click')
    expect(wrapper.get('[data-testid="board-well-B1"]').text()).toContain('+++')
  })

  it('未选择画笔时点击点位只切换焦点不写值', async () => {
    const wrapper = await mountBoard()
    await wrapper.get('[data-testid="board-well-A2"]').trigger('click')
    expect(wrapper.get('[data-testid="board-well-A2"]').classes()).toContain('active')
    expect(wrapper.get('[data-testid="board-well-A2"]').text()).toContain('-')
    expect(wrapper.get('[data-testid="board-well-A2"]').classes()).not.toContain('touched')
  })

  it('正面视图按后端 well_index 自定义顺序导航，键盘连续录数不再强行按行列序', async () => {
    mockGetMatchingPlate.mockResolvedValue({
      success: true,
      item: {
        id: 'plate_custom_order',
        panel_id: 'panel_1',
        plate_no: 'E1209-H01-01',
        host_strain_id: 'h1',
        host_name: 'HJBV0001',
        host_species: 'Vibrio',
        block_index: 1,
        replicate_index: 1,
        capacity: 4,
        layout: { shape: 'square', capacity: 4, points: [] },
        orientation: null,
        status: 'designed',
        spotted_at: null,
        read_at: null,
        notes: null,
        well_count: 3,
        assigned_count: 3,
        read_count: 0,
        created_at: '',
        updated_at: '',
        wells: [
          { id: 'w1', plate_id: 'plate_custom_order', well_label: 'A1', well_index: 2, row: 0, col: 0, pos_x: 0.2, pos_y: 0.2, phage_sample_id: 'p1', phage_name: 'P1', well_status: 'normal', notes: null },
          { id: 'w2', plate_id: 'plate_custom_order', well_label: 'B1', well_index: 0, row: 1, col: 0, pos_x: 0.2, pos_y: 0.8, phage_sample_id: 'p2', phage_name: 'P2', well_status: 'normal', notes: null },
          { id: 'w3', plate_id: 'plate_custom_order', well_label: 'A2', well_index: 1, row: 0, col: 1, pos_x: 0.8, pos_y: 0.2, phage_sample_id: 'p3', phage_name: 'P3', well_status: 'normal', notes: null },
        ],
        assays: [],
      },
    })
    const wrapper = await mountBoard()
    // 首个焦点应是 well_index=0 的 B1
    expect(wrapper.get('[data-testid="board-well-B1"]').classes()).toContain('active')
    const board = wrapper.get('[data-testid="plate-board"]')
    await board.trigger('keydown', { key: '5' })
    // 录完 B1 后按 well_index=1 应跳到 A2，而不是 A1
    expect(wrapper.get('[data-testid="board-well-A2"]').classes()).toContain('active')
    await board.trigger('keydown', { key: '3' })
    expect(wrapper.get('[data-testid="board-well-A1"]').classes()).toContain('active')
    wrapper.unmount()
  })

  it('未读筛选与下一板切换均排除已作废板，且已读板无修改按回车不重复提交', async () => {
    mockListMatchingPlates.mockResolvedValue({
      items: [
        { id: 'plate_1', panel_id: 'panel_1', plate_no: 'E1209-H01-01', host_strain_id: 'h1', host_name: 'H1', host_species: null, block_index: 1, replicate_index: 1, capacity: 4, layout: null, orientation: null, status: 'read', spotted_at: null, read_at: null, notes: null, well_count: 1, assigned_count: 1, read_count: 1, created_at: '', updated_at: '' },
        { id: 'plate_void', panel_id: 'panel_1', plate_no: 'E1209-H02-01', host_strain_id: 'h2', host_name: 'H2', host_species: null, block_index: 1, replicate_index: 1, capacity: 4, layout: null, orientation: null, status: 'void', spotted_at: null, read_at: null, notes: null, well_count: 1, assigned_count: 1, read_count: 0, created_at: '', updated_at: '' },
        { id: 'plate_3', panel_id: 'panel_1', plate_no: 'E1209-H03-01', host_strain_id: 'h3', host_name: 'H3', host_species: null, block_index: 1, replicate_index: 1, capacity: 4, layout: null, orientation: null, status: 'designed', spotted_at: null, read_at: null, notes: null, well_count: 1, assigned_count: 1, read_count: 0, created_at: '', updated_at: '' },
      ],
      total: 3,
    })
    mockGetMatchingPlate.mockImplementation(async (id: string) => ({
      success: true,
      item: {
        id,
        panel_id: 'panel_1',
        plate_no: id,
        host_strain_id: 'h1',
        host_name: 'H1',
        host_species: null,
        block_index: 1,
        replicate_index: 1,
        capacity: 4,
        layout: { shape: 'square', capacity: 4, points: [] },
        orientation: null,
        status: id === 'plate_1' ? 'read' : 'designed',
        spotted_at: null,
        read_at: null,
        notes: null,
        well_count: 1,
        assigned_count: 1,
        read_count: id === 'plate_1' ? 1 : 0,
        created_at: '',
        updated_at: '',
        wells: [{ id: 'w1', plate_id: id, well_label: 'A1', well_index: 0, row: 0, col: 0, pos_x: 0.5, pos_y: 0.5, phage_sample_id: 'p1', phage_name: 'P1', well_status: 'normal', notes: null }],
        assays: id === 'plate_1' ? [{ id: 'a1', panel_id: 'panel_1', plate_id: 'plate_1', well_label: 'A1', phage_sample_id: 'p1', phage_name: 'P1', host_strain_id: 'h1', host_name: 'H1', host_species: null, assay_type: 'spot', lysis_score: 4, spot_grade: '+++', eop: null, moi: null, replicate_index: 1, assay_date: null, operator: null, notes: null, source_type: 'manual', created_at: '', updated_at: '' }] : [],
      },
    }))
    const wrapper = await mountBoard()

    // 点「未读」筛选：不应包含 plate_void
    const unreadBtn = wrapper.findAll('.filter-tabs button').find((b) => b.text().trim() === '未读')
    expect(unreadBtn).toBeTruthy()
    await unreadBtn!.trigger('click')
    expect(wrapper.find('[data-testid="plate-item-E1209-H02-01"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="plate-item-E1209-H03-01"]').exists()).toBe(true)

    // 已读板未做任何修改，连续按 Enter 走完 0-5 -> H -> T -> 切换下一板：不应重复提交，且跳过 plate_void 直接进 plate_3
    const board = wrapper.get('[data-testid="plate-board"]')
    await board.trigger('keydown', { key: 'Enter' })
    await board.trigger('keydown', { key: 'Enter' })
    await board.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(mockSubmitMatchingPlateReadings).not.toHaveBeenCalled()
    expect(mockGetMatchingPlate).toHaveBeenLastCalledWith('plate_3')
    wrapper.unmount()
  })

  it('支持三轮循环录入（0-5 -> H -> T 均遍历全部已指派孔）、短按空格跳过、鼠标笔刷与读板时点提交', async () => {
    window.localStorage.removeItem('biobank_plate_read_timepoint')
    mockGetMatchingPlate.mockResolvedValue({
      success: true,
      item: {
        ...PLATE_SUMMARY,
        layout: { shape: 'square', capacity: 4, points: [], warnings: [] },
        wells: WELLS,
        assays: [
          {
            ...EXISTING_ASSAY,
            condition: { has_halo: true, is_turbid: false, read_timepoint: '24h' },
          },
        ],
        read_count: 1,
      },
    })
    const wrapper = await mountBoard()

    // 1. 回显既有 H 标记与读板时点，初始处于 0-5 裂解轮
    expect(wrapper.get('[data-testid="phase-btn-grade"]').classes()).toContain('active')
    expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-H-A1"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-T-A1"]').exists()).toBe(false)
    const tpSelect = wrapper.get('[data-testid="read-timepoint-select"]')
    expect((tpSelect.element as HTMLSelectElement).value).toBe('24h')

    // 2. 0-5 轮：A2 赋 4(+++) 自动跳到 B1；在 0-5 轮直接按 h 不会再偷偷回溯打给 A2
    const board = wrapper.get('[data-testid="plate-board"]')
    await board.trigger('keydown', { key: '4' })
    expect(wrapper.get('[data-testid="board-well-A2"]').text()).toContain('+++')
    expect(wrapper.get('[data-testid="board-well-B1"]').classes()).toContain('active')
    await board.trigger('keydown', { key: 'h' })
    expect(wrapper.get('[data-testid="board-well-A2"]').find('[data-testid="well-flag-H-A2"]').exists()).toBe(false)

    // 3. 给末孔 B1 赋 0(-) 后，自动循环回到首位 A1 并切入 H 轮
    await board.trigger('keydown', { key: '0' })
    expect(wrapper.get('[data-testid="phase-btn-halo"]').classes()).toContain('active')
    expect(wrapper.get('[data-testid="board-well-A1"]').classes()).toContain('active')

    // 4. H 轮遍历全部已指派孔（A1, A2, B1）：
    // A1 短按空格跳过（保留既有 H）-> 焦至 A2 -> 按 h 标 H 焦至 B1 -> B1（阴性）短按空格跳过 -> 自动循环至首位 A1 切入 T 轮
    await board.trigger('keydown', { key: ' ' })
    await board.trigger('keyup', { key: ' ' })
    expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-H-A1"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="board-well-A2"]').classes()).toContain('active')

    await board.trigger('keydown', { key: 'h' })
    expect(wrapper.get('[data-testid="board-well-A2"]').find('[data-testid="well-flag-H-A2"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="board-well-B1"]').classes()).toContain('active')

    await board.trigger('keydown', { key: ' ' })
    await board.trigger('keyup', { key: ' ' })
    expect(wrapper.get('[data-testid="phase-btn-turbid"]').classes()).toContain('active')
    expect(wrapper.get('[data-testid="board-well-A1"]').classes()).toContain('active')

    // 5. T 轮：A1 按 t 标 T -> A2 按 1 标 T -> B1 短按空格跳过完成
    await board.trigger('keydown', { key: 't' })
    expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-T-A1"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="board-well-A2"]').classes()).toContain('active')

    await board.trigger('keydown', { key: '1' })
    expect(wrapper.get('[data-testid="board-well-A2"]').find('[data-testid="well-flag-T-A2"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="board-well-B1"]').classes()).toContain('active')

    await board.trigger('keydown', { key: ' ' })
    await board.trigger('keyup', { key: ' ' })

    // 6. 鼠标笔刷仍保留可用：把 A2 改回阴性 '-' 自动清除其 H/T
    await wrapper.get('[data-testid="palette--"]').trigger('click')
    await wrapper.get('[data-testid="board-well-A2"]').trigger('click')
    expect(wrapper.get('[data-testid="board-well-A2"]').find('[data-testid="well-flag-H-A2"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="board-well-A2"]').find('[data-testid="well-flag-T-A2"]').exists()).toBe(false)

    // 7. 读板时点切换为 48h 并提交，校验 payload
    await tpSelect.setValue('48h')
    await wrapper.get('[data-testid="submit-plate-readings-btn"]').trigger('click')
    await flushPromises()
    expect(mockSubmitMatchingPlateReadings).toHaveBeenCalledTimes(1)
    const [, readings] = mockSubmitMatchingPlateReadings.mock.calls[0]
    const a1Payload = readings.find((r: { well_label: string }) => r.well_label === 'A1')
    const a2Payload = readings.find((r: { well_label: string }) => r.well_label === 'A2')
    expect(a1Payload.has_halo).toBe(true)
    expect(a1Payload.is_turbid).toBe(true)
    expect(a1Payload.read_timepoint).toBe('48h')
    expect(a2Payload.has_halo).toBe(false)
    expect(a2Payload.is_turbid).toBe(false)

    // 8. 判读参照包含自外裂解复点与 H/T 口径说明
    await wrapper.get('[data-testid="toggle-reference-panel"]').trigger('click')
    const refPanel = wrapper.get('[data-testid="reference-panel"]')
    expect(refPanel.text()).toContain('稀释复点')
    expect(refPanel.text()).toContain('H')
    expect(refPanel.text()).toContain('T')
    wrapper.unmount()
  })

  it('三轮均支持长按空格执行本步全阴并自动推进至下一轮', async () => {
    vi.useFakeTimers()
    try {
      mockGetMatchingPlate.mockResolvedValue({
        success: true,
        item: {
          ...PLATE_SUMMARY,
          layout: { shape: 'square', capacity: 4, points: [], warnings: [] },
          wells: WELLS,
          assays: [
            {
              ...EXISTING_ASSAY,
              condition: { has_halo: true, is_turbid: true },
            },
          ],
          read_count: 1,
        },
      })
      const wrapper = await mountBoard()
      const board = wrapper.get('[data-testid="plate-board"]')

      // 1. 先切到 H 轮，长按空格清掉全板 H 并自动切入 T 轮首位
      await wrapper.get('[data-testid="phase-btn-halo"]').trigger('click')
      expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-H-A1"]').exists()).toBe(true)
      await board.trigger('keydown', { key: ' ' })
      vi.advanceTimersByTime(500)
      await board.trigger('keyup', { key: ' ' })
      expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-H-A1"]').exists()).toBe(false)
      expect(wrapper.get('[data-testid="phase-btn-turbid"]').classes()).toContain('active')
      expect(wrapper.get('[data-testid="board-well-A1"]').classes()).toContain('active')

      // 2. 在 T 轮长按空格清掉全板 T
      expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-T-A1"]').exists()).toBe(true)
      await board.trigger('keydown', { key: ' ' })
      vi.advanceTimersByTime(500)
      await board.trigger('keyup', { key: ' ' })
      expect(wrapper.get('[data-testid="board-well-A1"]').find('[data-testid="well-flag-T-A1"]').exists()).toBe(false)

      // 3. 切回 0-5 轮长按空格整板全阴并自动进入 H 轮首位
      await wrapper.get('[data-testid="phase-btn-grade"]').trigger('click')
      await board.trigger('keydown', { key: ' ' })
      vi.advanceTimersByTime(500)
      await board.trigger('keyup', { key: ' ' })
      expect(wrapper.get('[data-testid="board-well-A1"]').text()).toContain('-')
      expect(wrapper.get('[data-testid="board-well-A2"]').text()).toContain('-')
      expect(wrapper.get('[data-testid="board-well-B1"]').text()).toContain('-')
      expect(wrapper.get('[data-testid="phase-btn-halo"]').classes()).toContain('active')
      expect(wrapper.get('[data-testid="board-well-A1"]').classes()).toContain('active')
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('未选面板或面板下暂无实验板时展示铺满容器的结构化空态引导，支持快捷选板与跳转设计', async () => {
    mockListMatchingPlates.mockResolvedValue({ items: [], total: 0 })
    const panels = [
      { id: 'panel_1', name: '弧菌配型实验A', assay_count: 120 },
      { id: 'panel_2', name: '沙门氏菌实验B', assay_count: 45 },
    ]
    // 场景 A：未选具体面板（全部配型记录）
    const wrapper = mount(PlateReadingBoard, {
      props: {
        panelId: null,
        panel: null,
        panels: panels as never,
      },
    })
    await flushPromises()

    const boardPanel = wrapper.get('.board-panel')
    expect(boardPanel.classes()).toContain('is-empty')
    expect(wrapper.get('[data-testid="plate-reading-empty"]').text()).toContain('尚未选择配型实验面板')
    const pickBtn = wrapper.get('[data-testid="empty-pick-panel-panel_1"]')
    await pickBtn.trigger('click')
    expect(wrapper.emitted('select-panel')?.[0]).toEqual(['panel_1'])

    await wrapper.get('[data-testid="empty-create-panel-btn"]').trigger('click')
    expect(wrapper.emitted('create-panel')).toHaveLength(1)

    // 场景 B：已选具体面板，但尚未在实验设计中生成板
    await wrapper.setProps({ panelId: 'panel_1', panel: panels[0] as never })
    await flushPromises()
    expect(wrapper.get('[data-testid="plate-reading-empty"]').text()).toContain('当前面板暂无实验板')
    await wrapper.get('[data-testid="empty-go-design-btn"]').trigger('click')
    expect(wrapper.emitted('go-design')).toHaveLength(1)
    wrapper.unmount()
  })
})
