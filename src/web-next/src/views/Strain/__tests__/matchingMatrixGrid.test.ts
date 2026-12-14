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

  it('支持一键计算双进化树、直接绘制行/列 SVG 进化树并点击叶节点联动跳转视窗页高亮', async () => {
    const matrix = buildLargeMatrix(35, 50)
    matrix.row_newick = '((HJPV0001:0.2,HJPV0033:0.2):0.4,HJPV0002:0.6);'
    matrix.col_newick = '((HJBV0001:0.3,HJBV0045:0.3):0.5,HJBV0002:0.8);'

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

    // 点击「双进化树 (UPGMA)」按钮应触发 toggle-dual-tree(true)
    await wrapper.get('[data-testid="dual-tree-btn"]').trigger('click')
    expect(wrapper.emitted('toggle-dual-tree')?.[0]).toEqual([true])

    // 模拟后端返回双聚类后的状态：应直接展示双进化树面板及左右两棵 SVG 树
    await wrapper.setProps({ clusterRows: true, clusterCols: true })
    expect(wrapper.find('[data-testid="matching-dual-tree-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="row-dendrogram-svg"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="col-dendrogram-svg"]').exists()).toBe(true)

    // 点击位于第 2 行页（索引 32）的噬菌体叶节点 HJPV0033，自动切换行页并高亮该行
    await wrapper.get('[data-testid="row-tree-leaf-HJPV0033"]').trigger('click')
    expect(wrapper.get('[data-testid="matrix-viewport-bar"]').text()).toContain('31-35 / 35')
    expect(wrapper.find('[data-testid="matrix-cell-32-0"]').exists()).toBe(true)

    // 点击位于第 2 列页（索引 44）的宿主菌叶节点 HJBV0045，自动切换列页
    await wrapper.get('[data-testid="col-tree-leaf-HJBV0045"]').trigger('click')
    expect(wrapper.get('[data-testid="matrix-viewport-bar"]').text()).toContain('41-50 / 50')
    expect(wrapper.find('[data-testid="matrix-cell-32-44"]').exists()).toBe(true)

    // 支持收起和重新展开树图
    await wrapper.get('[data-testid="dual-tree-close-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="matching-dual-tree-panel"]').exists()).toBe(false)
    await wrapper.get('[data-testid="dual-tree-expand-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="matching-dual-tree-panel"]').exists()).toBe(true)
  })
})
