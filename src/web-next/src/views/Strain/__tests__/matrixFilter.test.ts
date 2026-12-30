import { describe, expect, it } from 'vitest'
import {
  filterMatrixAxisIndices,
  matchesMatrixSearch,
  mergeAxisSelection,
  parseMatrixSearchTokens,
  resolveVisibleMatrixIndices,
  type MatrixAxisItem,
} from '../modules/matching/utils/matrixFilter'
import { filterPickerRecords, type RangePickerRecord } from '../modules/matching/utils/rangePicker'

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

    // 纯数字区间按序号范围精准匹配
    expect(filterMatrixAxisIndices(PHAGES, '2-5')).toEqual([1, 2, 4])
    expect(filterMatrixAxisIndices(PHAGES, '01~02')).toEqual([0, 1])
  })

  it('不匹配隐藏的内部主键 UUID，纯数字搜索按序号段精确匹配不因补零错位误命中', () => {
    const realPhages: MatrixAxisItem[] = [
      { index: 0, id: 'rec_9a8b7c6d5e4f', label: 'HJPV0016' },
      { index: 1, id: 'rec_16f0a2b3c4d5', label: 'HJPV0026' },
      { index: 2, id: 'rec_aa16bb22cc33', label: 'HJPV0034' },
      { index: 3, id: 'rec_ff0011223316', label: 'HJPV0065' },
      { index: 4, id: 'rec_123456160000', label: 'SMPS0005' },
      { index: 5, id: 'rec_778899aabbcc', label: 'SMPS0016' },
      { index: 6, id: 'rec_deadbeef0001', label: 'HJPV0160' },
      { index: 7, id: 'rec_deadbeef0002', label: 'HJPV0061' },
    ]
    // 搜 16 仅应匹配序号为 16 的 HJPV0016 与 SMPS0016，不应匹配 UUID 含 16、顺序颠倒 61 或 160
    expect(filterMatrixAxisIndices(realPhages, '16')).toEqual([0, 5])
    expect(filterMatrixAxisIndices(realPhages, '0016')).toEqual([0, 5])

    const realHosts: MatrixAxisItem[] = [
      { index: 0, id: 'rec_111122223333', label: 'HJBV0005', species: '溶藻弧菌' },
      { index: 1, id: 'rec_05aabbccddee', label: 'HJBV0015', species: '溶藻弧菌' },
      { index: 2, id: 'rec_990588776655', label: 'HJBV0038', species: '溶藻弧菌' },
      { index: 3, id: 'rec_445566778899', label: 'HJBV0050', species: '溶藻弧菌' },
      { index: 4, id: 'rec_4455667788aa', label: 'HJBV0055', species: '溶藻弧菌' },
      { index: 5, id: 'rec_4455667788bb', label: 'HJBV0105', species: '溶藻弧菌' },
      { index: 6, id: 'rec_aa00bb00cc05', label: 'HJBV0144', species: '溶藻弧菌' },
      { index: 7, id: 'rec_ccddeeff0011', label: 'SMBS0005', species: '沙门氏菌' },
    ]
    // 搜 05 仅匹配 05 号菌株，不命中 UUID 含 05 的菌株，也不命中 0050/0055（前导零拼凑 05）或 0105
    expect(filterMatrixAxisIndices(realHosts, '05')).toEqual([0, 7])
    expect(filterMatrixAxisIndices(realHosts, '5')).toEqual([0, 7])
    // 搜 50 精准匹配 HJBV0050
    expect(filterMatrixAxisIndices(realHosts, '50')).toEqual([3])
    // 带字母前缀的渐进搜索（如 HJBV005）仍按严格连续子串匹配 0050/0055，不命中 0005
    expect(filterMatrixAxisIndices(realHosts, 'HJBV005')).toEqual([3, 4])

    // 批量筛选器（filterPickerRecords）与矩阵搜索框保持一致的纯数字精准匹配语义
    const pickerRecords: RangePickerRecord[] = realHosts.map((h) => ({
      id: h.id,
      name: h.label,
      sampleCode: h.label,
      species: h.species ?? '',
    }))
    expect(filterPickerRecords(pickerRecords, '05').map((r) => r.name)).toEqual([
      'HJBV0005',
      'SMBS0005',
    ])
    expect(filterPickerRecords(pickerRecords, 'HJBV005').map((r) => r.name)).toEqual([
      'HJBV0050',
      'HJBV0055',
    ])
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
