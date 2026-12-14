import { describe, expect, it } from 'vitest'
import {
  layoutAlignedTree,
  layoutRectangularTree,
  parseNewick,
  pruneNewickToLeaves,
} from '../newickTree'

describe('newickTree Newick 解析、剪枝与对齐布局', () => {
  it('解析标准 UPGMA Newick 树（含单引号转义与分枝长度）并保持叶子顺序', () => {
    const raw = "(('Phage A':0.250000,HJPV0002:0.250000):0.500000,HJPV0003:0.750000);"
    const root = parseNewick(raw)
    expect(root).not.toBeNull()

    const layout = layoutRectangularTree(root!, { width: 320, rowHeight: 20 })
    expect(layout.leaves.map((l) => l.name)).toEqual(['Phage A', 'HJPV0002', 'HJPV0003'])
    expect(layout.maxDepth).toBeCloseTo(0.75, 5)
    expect(layout.segments.length).toBeGreaterThanOrEqual(4)
    const xs = layout.leaves.map((l) => l.x)
    expect(Math.abs(xs[0]! - xs[1]!)).toBeLessThan(0.5)
    expect(Math.abs(xs[1]! - xs[2]!)).toBeLessThan(0.5)
  })

  it('处理空字符串与全零分枝长度（自动回退为拓扑深度防止树重叠）', () => {
    expect(parseNewick('')).toBeNull()
    expect(parseNewick('   ')).toBeNull()

    const zeroRoot = parseNewick('((H1:0,H2:0):0,H3:0);')
    expect(zeroRoot).not.toBeNull()
    const layout = layoutRectangularTree(zeroRoot!, { width: 240, rowHeight: 18 })
    expect(layout.leaves).toHaveLength(3)
    expect(layout.leaves[0]!.x).toBeGreaterThan(layout.paddingX)
  })

  it('诱导子树剪枝保持拓扑与累计分枝长度，且按行列中心坐标精准对齐', () => {
    const raw = '(((A:0.2,B:0.2):0.3,C:0.5):0.5,(D:0.4,E:0.4):0.6);'
    const root = parseNewick(raw)
    expect(root).not.toBeNull()

    // 仅保留 A, C, E（模拟按需视窗当前页的可见行/列）
    const pruned = pruneNewickToLeaves(root!, new Set(['A', 'C', 'E']))
    expect(pruned).not.toBeNull()

    // 左侧行树：按指定行中心 y=[15, 45, 75] 对齐
    const rowLayout = layoutAlignedTree(pruned!, {
      orientation: 'left',
      leafCentersByName: new Map([
        ['A', 15],
        ['C', 45],
        ['E', 75],
      ]),
      spanSize: 90,
      depthSize: 88,
    })
    expect(rowLayout.leaves.map((l) => l.name)).toEqual(['A', 'C', 'E'])
    expect(rowLayout.leaves.map((l) => l.y)).toEqual([15, 45, 75])
    expect(rowLayout.segments.length).toBeGreaterThanOrEqual(4)

    // 顶部列树：按指定列中心 x=[20, 60, 100] 对齐，且零距离同簇保留最小叶茎不压死底边
    const colLayout = layoutAlignedTree(pruned!, {
      orientation: 'top',
      leafCentersByName: new Map([
        ['A', 20],
        ['C', 60],
        ['E', 100],
      ]),
      spanSize: 120,
      depthSize: 72,
      minLeafStem: 7,
    })
    expect(colLayout.leaves.map((l) => l.name)).toEqual(['A', 'C', 'E'])
    expect(colLayout.leaves.map((l) => l.x)).toEqual([20, 60, 100])
    expect(colLayout.segments.length).toBeGreaterThanOrEqual(4)

    const zeroCluster = parseNewick('((Z1:0,Z2:0):0.8,Z3:0.8);')!
    const zLayout = layoutAlignedTree(zeroCluster, {
      orientation: 'top',
      leafCentersByName: new Map([
        ['Z1', 15],
        ['Z2', 45],
        ['Z3', 75],
      ]),
      spanSize: 90,
      depthSize: 62,
      depthEndPad: 2,
      minLeafStem: 7,
    })
    const spines = zLayout.segments.filter((seg) => seg.kind === 'spine')
    expect(Math.max(...spines.map((seg) => seg.y1))).toBeLessThanOrEqual(62 - 2 - 7 + 0.1)
  })
})
