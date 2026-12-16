import { mount } from '@vue/test-utils'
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
