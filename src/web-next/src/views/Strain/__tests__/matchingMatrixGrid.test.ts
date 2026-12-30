import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it } from 'vitest'
import type { MatchingMatrixResponse } from '../../../bridge/domains/biobankMatching'
import MatchingMatrixGrid from '../modules/matching/components/MatchingMatrixGrid.vue'

function buildLargeMatrix(rowCount: number, colCount: number): MatchingMatrixResponse {
  const rowIds = Array.from({ length: rowCount }, (_, i) => `ph_${i}`)
  const rowLabels = Array.from({ length: rowCount }, (_, i) => `HJPV${String(i + 1).padStart(4, '0')}`)
  const colIds = Array.from({ length: colCount }, (_, j) => `host_${j}`)
  const colLabels = Array.from({ length: colCount }, (_, j) => `HJBV${String(j + 1).padStart(4, '0')}`)
  const colGroups = Array.from({ length: colCount }, (_, j) =>
    j % 2 === 0 ? '溶藻弧菌' : '副溶血弧菌'
  )
  const values = Array.from({ length: rowCount }, (_, i) =>
    Array.from({ length: colCount }, (_, j) => ((i + j) % 5 === 0 ? 4 : 0))
  )
  const cellMeta = Array.from({ length: rowCount }, (_, i) =>
    Array.from({ length: colCount }, (_, j) => ({
      count: 1,
      lysis_score: (i + j) % 5 === 0 ? 4 : 0,
      spot_grade: (i + j) % 5 === 0 ? '+++' : '-',
      eop: null,
      growth_inhibition_pct: null,
      auc_ratio: null,
      plaque_diameter_mm: null,
      halo_diameter_mm: null,
      has_od_curve: false,
      assay_ids: [`assay_${i}_${j}`],
    }))
  )
  return {
    panel_id: 'panel_large',
    metric: 'lysis_score',
    aggregation: 'mean',
    row_ids: rowIds,
    row_labels: rowLabels,
    col_ids: colIds,
    col_labels: colLabels,
    col_groups: colGroups,
    available_species: ['溶藻弧菌', '副溶血弧菌'],
    values,
    cell_meta: cellMeta,
    row_newick: null,
    col_newick: null,
    matrix_csv: '',
    assay_count: rowCount * colCount,
  }
}

function mountGrid(matrixData: MatchingMatrixResponse, transposed = false) {
  return mount(MatchingMatrixGrid, {
    props: {
      matrixData,
      metric: 'lysis_score',
      aggregation: 'mean',
      clusterRows: false,
      clusterCols: false,
      transposed,
      hostSpeciesFilter: '',
      availableSpecies: matrixData.available_species ?? [],
      selectedPhageIds: [],
      readinessById: {},
      loading: false,
    },
  })
}

describe('MatchingMatrixGrid 行列按需窗口渲染', () => {
  it('小矩阵不显示多余的视窗分页栏并完整渲染所有单元格', () => {
    const wrapper = mountGrid(buildLargeMatrix(4, 6))
    expect(wrapper.find('[data-testid="matrix-viewport-bar"]').exists()).toBe(false)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(4)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody td')).toHaveLength(24)
  })

  it('大矩阵（45x95）默认按 30行x40列 按需分片渲染，支持行列翻页、转置与展开全部', async () => {
    const wrapper = mountGrid(buildLargeMatrix(45, 95))

    const viewportBar = wrapper.find('[data-testid="matrix-viewport-bar"]')
    expect(viewportBar.exists()).toBe(true)
    expect(viewportBar.text()).toContain('1-30 / 45')
    expect(viewportBar.text()).toContain('1-40 / 95')

    // 仅挂载 30 行 x 40 列 = 1200 格，而非 4275 格
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(30)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody td')).toHaveLength(1200)
    expect(wrapper.find('[data-testid="matrix-cell-0-0"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="matrix-cell-30-0"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="matrix-cell-0-40"]').exists()).toBe(false)

    // 翻至第 2 行页 -> 剩余 15 行，点击单元格传递真实全局行索引 30
    await wrapper.get('[data-testid="matrix-row-next"]').trigger('click')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(15)
    expect(wrapper.find('[data-testid="matrix-cell-30-0"]').exists()).toBe(true)
    await wrapper.get('[data-testid="matrix-cell-30-0"]').trigger('click')
    expect(wrapper.emitted('edit-cell')?.[0]).toEqual([30, 0])

    // 翻至第 3 列页 -> 剩余 15 列（81-95）
    await wrapper.get('[data-testid="matrix-col-next"]').trigger('click')
    await wrapper.get('[data-testid="matrix-col-next"]').trigger('click')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody td')).toHaveLength(15 * 15)
    expect(wrapper.find('[data-testid="matrix-cell-30-80"]').exists()).toBe(true)

    // 一键展开全部与恢复按需窗口
    await wrapper.get('[data-testid="matrix-show-all-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(45)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody td')).toHaveLength(45 * 95)

    await wrapper.get('[data-testid="matrix-show-all-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(30)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody td')).toHaveLength(30 * 40)

    // 转置模式下行=95、列=45，同样受 30x40 视窗保护
    await wrapper.setProps({ transposed: true })
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(30)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody td')).toHaveLength(30 * 40)
    expect(wrapper.get('[data-testid="matrix-viewport-bar"]').text()).toContain('1-30 / 95')
    expect(wrapper.get('[data-testid="matrix-viewport-bar"]').text()).toContain('1-40 / 45')
  })

  it('支持一键计算双进化树，并直接将行/列进化树嵌入数据表行列而非单独展示', async () => {
    const matrix = buildLargeMatrix(35, 50)
    const rowLeaves = matrix.row_labels.map((lbl) => `${lbl}:0.2`).join(',')
    const colLeaves = matrix.col_labels.map((lbl) => `${lbl}:0.3`).join(',')
    matrix.row_newick = `(${rowLeaves});`
    matrix.col_newick = `(${colLeaves});`

    const wrapper = mount(MatchingMatrixGrid, {
      props: {
        matrixData: matrix,
        metric: 'lysis_score',
        aggregation: 'mean',
        clusterRows: false,
        clusterCols: false,
        transposed: false,
        hostSpeciesFilter: '',
        availableSpecies: matrix.available_species ?? [],
        selectedPhageIds: [],
        readinessById: {},
        loading: false,
      },
    })

    // 点击单按钮轮换聚类树：关闭 -> 双进化树 -> 仅行树 -> 仅列树 -> 关闭
    const cycleBtn = wrapper.get('[data-testid="cluster-tree-cycle-btn"]')
    expect(cycleBtn.text()).toContain('关闭')
    await cycleBtn.trigger('click')
    expect(wrapper.emitted('set-cluster-mode')?.[0]).toEqual([{ rows: true, cols: true }])

    // 模拟后端返回双聚类后的状态：不再展示独立上方树卡片，而是直接嵌在矩阵表内部行列中
    await wrapper.setProps({ clusterRows: true, clusterCols: true })
    expect(cycleBtn.text()).toContain('双进化树')
    expect(wrapper.find('[data-testid="matching-dual-tree-panel"]').exists()).toBe(false)

    // 再次点击轮换到仅行树 -> 仅列树 -> 关闭
    await cycleBtn.trigger('click')
    expect(wrapper.emitted('set-cluster-mode')?.[1]).toEqual([{ rows: true, cols: false }])
    await wrapper.setProps({ clusterRows: true, clusterCols: false })
    expect(cycleBtn.text()).toContain('仅行树')

    await cycleBtn.trigger('click')
    expect(wrapper.emitted('set-cluster-mode')?.[2]).toEqual([{ rows: false, cols: true }])
    await wrapper.setProps({ clusterRows: false, clusterCols: true })
    expect(cycleBtn.text()).toContain('仅列树')

    await cycleBtn.trigger('click')
    expect(wrapper.emitted('set-cluster-mode')?.[3]).toEqual([{ rows: false, cols: false }])

    // 恢复双树后检查对齐与转置
    await wrapper.setProps({ clusterRows: true, clusterCols: true })

    const table = wrapper.get('[data-testid="matching-matrix-table"]')
    const rowTreeSvg = table.get('[data-testid="inline-row-tree-svg"]')
    const colTreeSvg = table.get('[data-testid="inline-col-tree-svg"]')

    // 分页模式下（30行 x 40列）内嵌诱导子树叶数应与当前可见行列数严格对齐
    expect(rowTreeSvg.attributes('data-leaf-count')).toBe('30')
    expect(colTreeSvg.attributes('data-leaf-count')).toBe('40')

    // 展开全部单元格后，内嵌双树自动对齐完整 35 行 x 50 列
    await wrapper.get('[data-testid="matrix-show-all-btn"]').trigger('click')
    expect(table.get('[data-testid="inline-row-tree-svg"]').attributes('data-leaf-count')).toBe('35')
    expect(table.get('[data-testid="inline-col-tree-svg"]').attributes('data-leaf-count')).toBe('50')

    // 转置模式下，左右行树与顶部列树自动互换（50 行 x 35 列）
    await wrapper.setProps({ transposed: true })
    expect(table.get('[data-testid="inline-row-tree-svg"]').attributes('data-leaf-count')).toBe('50')
    expect(table.get('[data-testid="inline-col-tree-svg"]').attributes('data-leaf-count')).toBe('35')
  })

  it('单元格根据 cell_meta.has_halo 与 is_turbid 渲染 H/T 微角标并在悬停提示中展示', () => {
    const matrix = buildLargeMatrix(2, 2)
    matrix.cell_meta[0]![0] = {
      ...matrix.cell_meta[0]![0]!,
      halo_diameter_mm: null,
      has_halo: true,
      is_turbid: true,
    }
    const wrapper = mountGrid(matrix)
    const cell = wrapper.get('[data-testid="matrix-cell-0-0"]')
    expect(cell.find('.micro-badge.halo').exists()).toBe(true)
    expect(cell.find('.micro-badge.turbid').exists()).toBe(true)
    const title = cell.attributes('title') || ''
    expect(title).toContain('有晕环')
    expect(title).toContain('中心混浊')
  })

  it('稀疏空单元格 cell_meta 为 null 时渲染空白未测定状态而不报错', () => {
    const matrix = buildLargeMatrix(2, 2)
    matrix.values[0]![1] = null
    matrix.cell_meta[0]![1] = null
    const wrapper = mountGrid(matrix)
    const emptyCell = wrapper.get('[data-testid="matrix-cell-0-1"]')
    expect(emptyCell.find('.micro-badge').exists()).toBe(false)
    expect(emptyCell.attributes('title')).toContain('尚未测定')
  })
})

describe('MatchingMatrixGrid 行/列搜索、选择与仅展示已勾选', () => {
  it('支持行与列独立搜索（关键词、物种与编号区间），点击过滤后的单元格仍传递原始全局索引', async () => {
    const matrix = buildLargeMatrix(10, 12)
    const wrapper = mount(MatchingMatrixGrid, {
      props: {
        matrixData: matrix,
        metric: 'lysis_score',
        aggregation: 'mean',
        clusterRows: false,
        clusterCols: false,
        transposed: false,
        hostSpeciesFilter: '',
        availableSpecies: matrix.available_species ?? [],
        selectedPhageIds: [],
        selectedHostIds: [],
        readinessById: {},
        loading: false,
      },
    })

    // 搜索行：编号区间 HJPV0003-HJPV0005 -> 仅剩 3 行（原始索引 2, 3, 4）
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('HJPV0003-HJPV0005')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(3)

    // 搜索列：输入物种「副溶血弧菌」 -> 奇数索引共 6 列（1, 3, 5, 7, 9, 11）
    await wrapper.get('[data-testid="matrix-col-search-input"]').setValue('副溶血弧菌')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(6)

    // 点击原始索引 (3, 5) 对应的单元格，回传的仍是全局 (3, 5)
    await wrapper.get('[data-testid="matrix-cell-3-5"]').trigger('click')
    expect(wrapper.emitted('edit-cell')?.[0]).toEqual([3, 5])

    // 搜索无匹配时展示 BioEmptyState 并可一键重置
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('NON_EXISTENT_CODE')
    expect(wrapper.find('[data-testid="matching-matrix-table"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="matrix-filter-empty-state"]').exists()).toBe(true)
    await wrapper.get('[data-testid="matrix-empty-reset-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(10)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(12)
  })

  it('支持表头/行头双轴勾选、搜索后批量勾选匹配项及仅展示已勾选（含双轴/单轴/无勾选与转置对齐）', async () => {
    const matrix = buildLargeMatrix(6, 8)
    const wrapper = mount(MatchingMatrixGrid, {
      props: {
        matrixData: matrix,
        metric: 'lysis_score',
        aggregation: 'mean',
        clusterRows: false,
        clusterCols: false,
        transposed: false,
        hostSpeciesFilter: '',
        availableSpecies: matrix.available_species ?? [],
        selectedPhageIds: [],
        selectedHostIds: [],
        readinessById: {},
        loading: false,
      },
    })

    // 表格直接勾选行与列复选框
    await wrapper.get('[data-testid="row-check-ph_1"]').setValue(true)
    expect(wrapper.emitted('toggle-phage')?.[0]).toEqual(['ph_1'])
    await wrapper.get('[data-testid="col-check-host_2"]').setValue(true)
    expect(wrapper.emitted('toggle-host')?.[0]).toEqual(['host_2'])

    // 搜索后点击「勾选匹配」触发 set-selected-phages / set-selected-hosts，不误伤外部已选项
    await wrapper.setProps({ selectedPhageIds: ['ph_5'], selectedHostIds: ['host_7'] })
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('HJPV0001, HJPV0002')
    await wrapper.get('[data-testid="matrix-row-select-matched-btn"]').trigger('click')
    expect(wrapper.emitted('set-selected-phages')?.[0]).toEqual([['ph_5', 'ph_0', 'ph_1']])

    await wrapper.get('[data-testid="matrix-col-search-input"]').setValue('HJBV0001-HJBV0002')
    await wrapper.get('[data-testid="matrix-col-select-matched-btn"]').trigger('click')
    expect(wrapper.emitted('set-selected-hosts')?.[0]).toEqual([['host_7', 'host_0', 'host_1']])

    // 清除搜索词，更新已勾选 props，开启「仅展示已勾选」-> 只展示 2 行 x 3 列
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('')
    await wrapper.get('[data-testid="matrix-col-search-input"]').setValue('')
    await wrapper.setProps({
      selectedPhageIds: ['ph_0', 'ph_4'],
      selectedHostIds: ['host_1', 'host_3', 'host_6'],
    })

    const onlyBtn = wrapper.get('[data-testid="matrix-show-selected-only-btn"]')
    expect(onlyBtn.attributes('aria-pressed')).toBe('false')
    await onlyBtn.trigger('click')
    expect(onlyBtn.attributes('aria-pressed')).toBe('true')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(3)

    // 仅勾选行（未勾选列）时，列保留全部 8 列且表体展示 2 行
    await wrapper.setProps({ selectedHostIds: [] })
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(8)

    // 仅勾选列（未勾选行）时，行保留全部 6 行且列展示 2 列
    await wrapper.setProps({ selectedPhageIds: [], selectedHostIds: ['host_0', 'host_5'] })
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(6)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(2)

    // 转置模式下，已选 2 个宿主成为 2 行，6 个噬菌体成为 6 列，行头宿主复选框依然可用
    await wrapper.setProps({ transposed: true })
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] thead th.host-col-header')).toHaveLength(6)
    expect(wrapper.find('[data-testid="row-check-host_0"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="col-check-ph_0"]').exists()).toBe(true)

    // 行列均未勾选且仍处于仅展示已勾选 -> 展示空态并可一键关闭
    await wrapper.setProps({ selectedPhageIds: [], selectedHostIds: [] })
    expect(wrapper.find('[data-testid="matrix-filter-empty-state"]').exists()).toBe(true)
    await wrapper.get('[data-testid="matrix-empty-exit-selected-btn"]').trigger('click')
    expect(onlyBtn.attributes('aria-pressed')).toBe('false')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(8)
  })

  it('过滤与仅展示已勾选时，内嵌双进化树叶数自动剪枝对齐可见行列，并支持批量筛选弹窗', async () => {
    setActivePinia(createPinia())
    const matrix = buildLargeMatrix(6, 6)
    matrix.row_newick = `(${matrix.row_labels.map((l) => `${l}:0.2`).join(',')});`
    matrix.col_newick = `(${matrix.col_labels.map((l) => `${l}:0.2`).join(',')});`

    const wrapper = mount(MatchingMatrixGrid, {
      props: {
        matrixData: matrix,
        metric: 'lysis_score',
        aggregation: 'mean',
        clusterRows: true,
        clusterCols: true,
        transposed: false,
        hostSpeciesFilter: '',
        availableSpecies: matrix.available_species ?? [],
        selectedPhageIds: ['ph_0', 'ph_2', 'ph_4'],
        selectedHostIds: ['host_1', 'host_3'],
        readinessById: {},
        loading: false,
      },
    })

    await wrapper.get('[data-testid="matrix-show-selected-only-btn"]').trigger('click')
    expect(wrapper.get('[data-testid="inline-row-tree-svg"]').attributes('data-leaf-count')).toBe('3')
    expect(wrapper.get('[data-testid="inline-col-tree-svg"]').attributes('data-leaf-count')).toBe('2')

    // 打开批量筛选弹窗并应用勾选
    await wrapper.get('[data-testid="matrix-open-batch-picker-btn"]').trigger('click')
    const dialog = wrapper.get('[data-testid="matrix-batch-picker-dialog"]')
    expect(dialog.exists()).toBe(true)
    await dialog.get('[data-testid="phage-check-ph_1"]').setValue(true)
    await dialog.get('[data-testid="host-check-host_5"]').setValue(true)
    await dialog.get('[data-testid="matrix-batch-apply-only-btn"]').trigger('click')

    expect(wrapper.emitted('set-selected-phages')?.at(-1)?.[0]).toEqual(['ph_0', 'ph_2', 'ph_4', 'ph_1'])
    expect(wrapper.emitted('set-selected-hosts')?.at(-1)?.[0]).toEqual(['host_1', 'host_3', 'host_5'])
  })

  it('仅展示已勾选叠加搜索隐藏部分已选数据时提示一键清除搜索，切换面板时自动重置筛选态', async () => {
    const matrixA = buildLargeMatrix(5, 5)
    matrixA.panel_id = 'panel_a'
    const matrixB = buildLargeMatrix(4, 4)
    matrixB.panel_id = 'panel_b'

    const wrapper = mount(MatchingMatrixGrid, {
      props: {
        matrixData: matrixA,
        metric: 'lysis_score',
        aggregation: 'mean',
        clusterRows: false,
        clusterCols: false,
        transposed: false,
        hostSpeciesFilter: '',
        availableSpecies: matrixA.available_species ?? [],
        selectedPhageIds: ['ph_0', 'ph_3'],
        selectedHostIds: ['host_1'],
        readinessById: {},
        loading: false,
      },
    })

    // 开启仅展示已勾选，并输入只命中 ph_0 的搜索词 -> ph_3 被隐藏，提示条给出清除搜索入口
    await wrapper.get('[data-testid="matrix-show-selected-only-btn"]').trigger('click')
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('HJPV0001')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(1)
    await wrapper.get('[data-testid="matrix-clear-search-keep-selected-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(2)

    // 切换至另一个面板 -> 搜索词与仅展示已勾选态自动重置
    await wrapper.get('[data-testid="matrix-row-search-input"]').setValue('HJPV0001')
    await wrapper.setProps({ matrixData: matrixB, selectedPhageIds: [], selectedHostIds: [] })
    expect(wrapper.get('[data-testid="matrix-show-selected-only-btn"]').attributes('aria-pressed')).toBe('false')
    expect((wrapper.get('[data-testid="matrix-row-search-input"]').element as HTMLInputElement).value).toBe('')
    expect(wrapper.findAll('[data-testid="matching-matrix-table"] tbody tr')).toHaveLength(4)
  })
})
