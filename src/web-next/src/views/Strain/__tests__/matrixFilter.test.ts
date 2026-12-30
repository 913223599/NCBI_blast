import { describe, expect, it } from 'vitest'
import {
  filterMatrixAxisIndices,
  matchesMatrixSearch,
  mergeAxisSelection,
  parseMatrixSearchTokens,
  resolveVisibleMatrixIndices,
  type MatrixAxisItem,
} from '../modules/matching/utils/matrixFilter'

const PHAGES: MatrixAxisItem[] = [
  { index: 0, id: 'p_1', label: 'HJPV0001' },
  { index: 1, id: 'p_2', label: 'HJPV0002' },
  { index: 2, id: 'p_3', label: 'HJPV0005' },
  { index: 3, id: 'p_4', label: 'HJPV0012' },
  { index: 4, id: 'p_5', label: 'SMPS0003' },
]

const HOSTS: MatrixAxisItem[] = [
  { index: 0, id: 'h_1', label: 'HUBV0001', species: '溶藻弧菌' },
  { index: 1, id: 'h_2', label: 'HUBV0002', species: '溶藻弧菌' },
  { index: 2, id: 'h_3', label: 'HUBV0010', species: '副溶血弧菌' },
  { index: 3, id: 'h_4', label: 'KP-101', species: 'Klebsiella pneumoniae' },
  { index: 4, id: 'h_5', label: 'KP-102', species: 'Klebsiella pneumoniae' },
  { index: 5, id: 'h_6', label: 'KP-Refractory', species: 'Klebsiella pneumoniae' },
]

describe('matrixFilter 矩阵行/列搜索与筛选纯函数', () => {
  it('支持单关键词模糊搜索、物种搜索以及逗号/空格多词 OR 匹配', () => {
    expect(filterMatrixAxisIndices(PHAGES, '0002')).toEqual([1])
    expect(filterMatrixAxisIndices(PHAGES, 'hjpv0001, SMPS0003')).toEqual([0, 4])
    expect(filterMatrixAxisIndices(PHAGES, 'HJPV0002 HJPV0012；SMPS0003')).toEqual([1, 3, 4])

    // 宿主支持按物种名称筛选
    expect(filterMatrixAxisIndices(HOSTS, '副溶血')).toEqual([2])
    expect(filterMatrixAxisIndices(HOSTS, 'klebsiella')).toEqual([3, 4, 5])
  })

  it('带连字符的常规编号（如 KP-101、KP-Refractory）按模糊词精确匹配，不误判为区间', () => {
    const tokens = parseMatrixSearchTokens('KP-101')
    expect(tokens).toHaveLength(1)
    expect(tokens[0]?.range).toBeNull()
    expect(filterMatrixAxisIndices(HOSTS, 'KP-101')).toEqual([3])
    expect(filterMatrixAxisIndices(HOSTS, 'KP-Refractory')).toEqual([5])
  })

  it('支持编号区间匹配（完整区间、短数字后缀、波浪线与反序区间），且不跨属前缀误命中', () => {
    expect(filterMatrixAxisIndices(PHAGES, 'HJPV0001-HJPV0005')).toEqual([0, 1, 2])
    expect(filterMatrixAxisIndices(PHAGES, 'HJPV0001-5')).toEqual([0, 1, 2])
    expect(filterMatrixAxisIndices(PHAGES, 'HJPV0005~HJPV0001')).toEqual([0, 1, 2])
    expect(filterMatrixAxisIndices(PHAGES, 'HJPV0001-0002, SMPS0003')).toEqual([0, 1, 4])

    // KP-101~KP-102 显式波浪线区间
    expect(filterMatrixAxisIndices(HOSTS, 'KP-101~KP-102')).toEqual([3, 4])

    // 不跨属前缀误命中（如 SMPS0003 不应落入 HJPV 区间）
    const crossTokens = parseMatrixSearchTokens('HJPV0001-HJPV0012')
    expect(matchesMatrixSearch(PHAGES[4]!, crossTokens)).toBe(false)
  })

  it('mergeAxisSelection 支持增量添加、移除与对当前匹配集的切换全选而不误伤外部已选项', () => {
    // 已有 p_5，对 [p_1, p_2] 执行 toggle_all -> 追加 p_1, p_2，保留 p_5
    expect(mergeAxisSelection(['p_5'], ['p_1', 'p_2'], 'toggle_all')).toEqual(['p_5', 'p_1', 'p_2'])
    // 再次对 [p_1, p_2] 执行 toggle_all -> 仅取消 p_1, p_2，保留 p_5
    expect(mergeAxisSelection(['p_5', 'p_1', 'p_2'], ['p_1', 'p_2'], 'toggle_all')).toEqual(['p_5'])
    // 部分已选时执行 toggle_all -> 补齐剩余项
    expect(mergeAxisSelection(['p_1', 'p_5'], ['p_1', 'p_2'], 'toggle_all')).toEqual([
      'p_1',
      'p_5',
      'p_2',
    ])
    expect(mergeAxisSelection(['p_1', 'p_2'], ['p_2'], 'remove')).toEqual(['p_1'])
    expect(mergeAxisSelection(['p_1'], ['p_1', 'p_3'], 'add')).toEqual(['p_1', 'p_3'])
  })

  it('resolveVisibleMatrixIndices 正确处理双轴勾选、单轴勾选、无勾选及搜索叠加场景', () => {
    // 1. 未开启仅展示已勾选 -> 仅按搜索过滤
    const searchOnly = resolveVisibleMatrixIndices({
      phageItems: PHAGES,
      hostItems: HOSTS,
      phageQuery: 'HJPV',
      hostQuery: '溶藻弧菌',
      selectedPhageIds: new Set(['p_1']),
      selectedHostIds: new Set(['h_3']),
      showSelectedOnly: false,
    })
    expect(searchOnly.visiblePhageIndices).toEqual([0, 1, 2, 3])
    expect(searchOnly.visibleHostIndices).toEqual([0, 1])
    expect(searchOnly.emptyReason).toBe('none')

    // 2. 开启仅展示已勾选且行/列均有勾选 -> 取双轴已选交集
    const bothSelected = resolveVisibleMatrixIndices({
      phageItems: PHAGES,
      hostItems: HOSTS,
      phageQuery: '',
      hostQuery: '',
      selectedPhageIds: new Set(['p_1', 'p_4']),
      selectedHostIds: new Set(['h_2', 'h_4']),
      showSelectedOnly: true,
    })
    expect(bothSelected.visiblePhageIndices).toEqual([0, 3])
    expect(bothSelected.visibleHostIndices).toEqual([1, 3])
    expect(bothSelected.selectedOnlyScope).toBe('both')
    expect(bothSelected.emptyReason).toBe('none')

    // 3. 仅勾选了行（未勾选列）时开启仅展示已勾选 -> 行按勾选过滤，列保留全部匹配项
    const phageOnly = resolveVisibleMatrixIndices({
      phageItems: PHAGES,
      hostItems: HOSTS,
      phageQuery: '',
      hostQuery: '',
      selectedPhageIds: new Set(['p_2', 'p_3']),
      selectedHostIds: new Set(),
      showSelectedOnly: true,
    })
    expect(phageOnly.visiblePhageIndices).toEqual([1, 2])
    expect(phageOnly.visibleHostIndices).toEqual([0, 1, 2, 3, 4, 5])
    expect(phageOnly.selectedOnlyScope).toBe('phage_only')
    expect(phageOnly.emptyReason).toBe('none')

    // 4. 仅勾选了列（未勾选行）时开启仅展示已勾选 -> 列按勾选过滤，行保留全部匹配项
    const hostOnly = resolveVisibleMatrixIndices({
      phageItems: PHAGES,
      hostItems: HOSTS,
      phageQuery: '',
      hostQuery: '',
      selectedPhageIds: new Set(),
      selectedHostIds: new Set(['h_1', 'h_5']),
      showSelectedOnly: true,
    })
    expect(hostOnly.visiblePhageIndices).toEqual([0, 1, 2, 3, 4])
    expect(hostOnly.visibleHostIndices).toEqual([0, 4])
    expect(hostOnly.selectedOnlyScope).toBe('host_only')
    expect(hostOnly.emptyReason).toBe('none')

    // 5. 行列均未勾选且开启仅展示已勾选 -> 返回空并标记 no_selection
    const noneSelected = resolveVisibleMatrixIndices({
      phageItems: PHAGES,
      hostItems: HOSTS,
      phageQuery: '',
      hostQuery: '',
      selectedPhageIds: new Set(),
      selectedHostIds: new Set(),
      showSelectedOnly: true,
    })
    expect(noneSelected.visiblePhageIndices).toEqual([])
    expect(noneSelected.visibleHostIndices).toEqual([])
    expect(noneSelected.emptyReason).toBe('no_selection')

    // 6. 已勾选数据被当前搜索词全部排斥 -> 返回 selection_search_mismatch 并统计被隐藏的已选数
    const mismatch = resolveVisibleMatrixIndices({
      phageItems: PHAGES,
      hostItems: HOSTS,
      phageQuery: 'SMPS',
      hostQuery: '',
      selectedPhageIds: new Set(['p_1', 'p_2']),
      selectedHostIds: new Set(['h_1']),
      showSelectedOnly: true,
    })
    expect(mismatch.visiblePhageIndices).toEqual([])
    expect(mismatch.hiddenSelectedPhageBySearch).toBe(2)
    expect(mismatch.emptyReason).toBe('selection_search_mismatch')
  })
})
