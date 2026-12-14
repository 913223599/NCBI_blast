import { describe, expect, it } from 'vitest'
import { layoutRectangularTree, parseNewick } from '../newickTree'

describe('newickTree Newick 解析与矩形进化树布局', () => {
  it('解析标准 UPGMA Newick 树（含单引号转义与分枝长度）并保持叶子顺序', () => {
    const raw = "(('Phage A':0.250000,HJPV0002:0.250000):0.500000,HJPV0003:0.750000);"
    const root = parseNewick(raw)
    expect(root).not.toBeNull()

    const layout = layoutRectangularTree(root!, { width: 320, rowHeight: 20 })
    expect(layout.leaves.map((l) => l.name)).toEqual(['Phage A', 'HJPV0002', 'HJPV0003'])
    expect(layout.maxDepth).toBeCloseTo(0.75, 5)
    expect(layout.segments.length).toBeGreaterThanOrEqual(4)
    // 所有等距 UPGMA 叶节点应落在相同的右端 x 坐标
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
})
