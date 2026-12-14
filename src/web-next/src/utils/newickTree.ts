/**
 * 轻量级 Newick 树解析、诱导子树剪枝与行列对齐直角进化树 SVG 布局工具。
 * 供配型矩阵内嵌双进化树（UPGMA）可视化复用，零重型第三方依赖。
 */

export interface NewickNode {
  name: string
  length: number
  children: NewickNode[]
}

export interface TreeSegment {
  x1: number
  y1: number
  x2: number
  y2: number
  kind: 'branch' | 'spine'
}

export interface TreeLeafLayout {
  name: string
  x: number
  y: number
  depth: number
  leafIndex: number
}

export interface TreeLayoutResult {
  width: number
  height: number
  paddingX: number
  paddingY: number
  maxDepth: number
  usedBranchLengths: boolean
  leaves: TreeLeafLayout[]
  segments: TreeSegment[]
}

function unquoteNewickLabel(raw: string): string {
  const trimmed = raw.trim()
  if (trimmed.length >= 2 && trimmed.startsWith("'") && trimmed.endsWith("'")) {
    return trimmed.slice(1, -1).replace(/''/g, "'")
  }
  return trimmed
}

/** 解析 Newick 字符串为节点树，空串或语法异常安全返回 null */
export function parseNewick(input: string | null | undefined): NewickNode | null {
  const src = (input || '').trim()
  if (!src) return null

  let pos = 0
  const len = src.length

  function skipWs(): void {
    while (pos < len && /\s/.test(src[pos]!)) pos += 1
  }

  function readLabel(): string {
    skipWs()
    if (pos >= len) return ''
    if (src[pos] === "'") {
      pos += 1
      let buf = ''
      while (pos < len) {
        const ch = src[pos]!
        if (ch === "'") {
          if (pos + 1 < len && src[pos + 1] === "'") {
            buf += "'"
            pos += 2
            continue
          }
          pos += 1
          break
        }
        buf += ch
        pos += 1
      }
      return buf
    }
    const start = pos
    while (pos < len && !'(),:;'.includes(src[pos]!)) {
      pos += 1
    }
    return unquoteNewickLabel(src.slice(start, pos))
  }

  function readLength(): number {
    skipWs()
    if (pos >= len || src[pos] !== ':') return 0
    pos += 1
    skipWs()
    const start = pos
    while (pos < len && !'(),;'.includes(src[pos]!)) {
      pos += 1
    }
    const parsed = Number.parseFloat(src.slice(start, pos).trim())
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : 0
  }

  function parseSubtree(): NewickNode {
    skipWs()
    const children: NewickNode[] = []
    if (pos < len && src[pos] === '(') {
      pos += 1
      while (pos < len) {
        children.push(parseSubtree())
        skipWs()
        if (pos < len && src[pos] === ',') {
          pos += 1
          continue
        }
        if (pos < len && src[pos] === ')') {
          pos += 1
          break
        }
        break
      }
    }
    const name = readLabel()
    const length = readLength()
    return { name, length, children }
  }

  const root = parseSubtree()
  if (root.children.length === 0 && !root.name) {
    return null
  }
  return root
}

/**
 * 计算诱导子树（Induced Subtree）：仅保留 allowedLeaves 集合中的叶节点，
 * 坍缩度为 1 的冗余内部节点并累加其分枝长度，严格保持原树拓扑与进化距离。
 */
export function pruneNewickToLeaves(
  root: NewickNode,
  allowedLeaves: ReadonlySet<string>
): NewickNode | null {
  if (root.children.length === 0) {
    return allowedLeaves.has(root.name)
      ? { name: root.name, length: root.length, children: [] }
      : null
  }

  const kept: NewickNode[] = []
  for (const child of root.children) {
    const sub = pruneNewickToLeaves(child, allowedLeaves)
    if (sub) kept.push(sub)
  }

  if (kept.length === 0) return null
  if (kept.length === 1) {
    const only = kept[0]!
    return {
      name: only.name,
      length: only.length + Math.max(0, root.length),
      children: only.children,
    }
  }

  return {
    name: root.name,
    length: root.length,
    children: kept,
  }
}

/** 计算等间距直角矩形进化树 SVG 坐标与连接线段 */
export function layoutRectangularTree(
  root: NewickNode,
  options?: {
    width?: number
    rowHeight?: number
    paddingX?: number
    paddingY?: number
  }
): TreeLayoutResult {
  const width = options?.width ?? 360
  const rowHeight = options?.rowHeight ?? 18
  const paddingX = options?.paddingX ?? 10
  const paddingY = options?.paddingY ?? 12

  let maxRawDepth = 0
  let maxTopoDepth = 0

  function measureDepth(node: NewickNode, rawDepth: number, topoDepth: number): void {
    if (rawDepth > maxRawDepth) maxRawDepth = rawDepth
    if (topoDepth > maxTopoDepth) maxTopoDepth = topoDepth
    for (const child of node.children) {
      measureDepth(child, rawDepth + Math.max(0, child.length), topoDepth + 1)
    }
  }
  measureDepth(root, 0, 0)

  const usedBranchLengths = maxRawDepth > 1e-9
  const maxDepth = usedBranchLengths ? maxRawDepth : Math.max(1, maxTopoDepth)
  const usableWidth = Math.max(40, width - paddingX * 2)

  const leaves: TreeLeafLayout[] = []
  const segments: TreeSegment[] = []

  function place(node: NewickNode, rawDepth: number, topoDepth: number): { x: number; y: number } {
    const depth = usedBranchLengths ? rawDepth : topoDepth
    const x = paddingX + (depth / maxDepth) * usableWidth

    if (node.children.length === 0) {
      const leafIndex = leaves.length
      const y = paddingY + leafIndex * rowHeight
      leaves.push({
        name: node.name,
        x,
        y,
        depth,
        leafIndex,
      })
      return { x, y }
    }

    const childPoints = node.children.map((child) =>
      place(child, rawDepth + Math.max(0, child.length), topoDepth + 1)
    )
    const minY = childPoints[0]!.y
    const maxY = childPoints[childPoints.length - 1]!.y
    const y = (minY + maxY) / 2

    if (childPoints.length > 1) {
      segments.push({ x1: x, y1: minY, x2: x, y2: maxY, kind: 'spine' })
    }
    for (const pt of childPoints) {
      segments.push({ x1: x, y1: pt.y, x2: pt.x, y2: pt.y, kind: 'branch' })
    }
    return { x, y }
  }

  place(root, 0, 0)

  const height = Math.max(rowHeight + paddingY * 2, leaves.length * rowHeight + paddingY * 2)

  return {
    width,
    height,
    paddingX,
    paddingY,
    maxDepth,
    usedBranchLengths,
    leaves,
    segments,
  }
}

export interface AlignedTreeOptions {
  /** 'left' = 表格左侧行进化树（根在左、叶在右贴行头）；'top' = 表格顶部列进化树（根在上、叶在下贴列头） */
  orientation: 'left' | 'top'
  /** 每个叶节点名对应的精确像素中心坐标（行 y 或列 x） */
  leafCentersByName: ReadonlyMap<string, number>
  /** 沿叶轴的总像素跨度（表格总行高或总列宽） */
  spanSize: number
  /** 沿进化深度轴的总像素尺寸（行树宽度或列树高度） */
  depthSize: number
  /** 深度方向起点内边距（根节点留白） */
  depthStartPad?: number
  /** 深度方向终点内边距（叶端贴边留白） */
  depthEndPad?: number
}

/**
 * 将 Newick 树精准对齐到数据表实测的每行/每列中心坐标，支持左侧行树与顶部列树。
 */
export function layoutAlignedTree(
  root: NewickNode,
  options: AlignedTreeOptions
): TreeLayoutResult {
  const { orientation, leafCentersByName, spanSize, depthSize } = options
  const depthStartPad = options.depthStartPad ?? 8
  const depthEndPad = options.depthEndPad ?? 2

  let maxRawDepth = 0
  let maxTopoDepth = 0
  function measureDepth(node: NewickNode, rawDepth: number, topoDepth: number): void {
    if (rawDepth > maxRawDepth) maxRawDepth = rawDepth
    if (topoDepth > maxTopoDepth) maxTopoDepth = topoDepth
    for (const child of node.children) {
      measureDepth(child, rawDepth + Math.max(0, child.length), topoDepth + 1)
    }
  }
  measureDepth(root, 0, 0)

  const usedBranchLengths = maxRawDepth > 1e-9
  const maxDepth = usedBranchLengths ? maxRawDepth : Math.max(1, maxTopoDepth)
  const usableDepth = Math.max(16, depthSize - depthStartPad - depthEndPad)

  const leaves: TreeLeafLayout[] = []
  const segments: TreeSegment[] = []

  function place(node: NewickNode, rawDepth: number, topoDepth: number): { dPos: number; sPos: number } {
    const depth = usedBranchLengths ? rawDepth : topoDepth
    const dPos = depthStartPad + (depth / maxDepth) * usableDepth

    if (node.children.length === 0) {
      const leafIndex = leaves.length
      const fallbackStep = spanSize / Math.max(1, leafCentersByName.size)
      const sPos = leafCentersByName.get(node.name) ?? fallbackStep * (leafIndex + 0.5)
      // 末端延伸至叶贴边线，保证不同枝长仍与表格行/列边缘衔接紧密
      const leafEnd = depthSize - depthEndPad
      if (leafEnd > dPos + 0.5) {
        if (orientation === 'left') {
          segments.push({ x1: dPos, y1: sPos, x2: leafEnd, y2: sPos, kind: 'branch' })
        } else {
          segments.push({ x1: sPos, y1: dPos, x2: sPos, y2: leafEnd, kind: 'branch' })
        }
      }
      leaves.push({
        name: node.name,
        x: orientation === 'left' ? leafEnd : sPos,
        y: orientation === 'left' ? sPos : leafEnd,
        depth,
        leafIndex,
      })
      return { dPos, sPos }
    }

    const childPoints = node.children.map((child) =>
      place(child, rawDepth + Math.max(0, child.length), topoDepth + 1)
    )
    const minS = Math.min(...childPoints.map((pt) => pt.sPos))
    const maxS = Math.max(...childPoints.map((pt) => pt.sPos))
    const sPos = (minS + maxS) / 2

    if (childPoints.length > 1) {
      if (orientation === 'left') {
        segments.push({ x1: dPos, y1: minS, x2: dPos, y2: maxS, kind: 'spine' })
      } else {
        segments.push({ x1: minS, y1: dPos, x2: maxS, y2: dPos, kind: 'spine' })
      }
    }
    for (const pt of childPoints) {
      if (orientation === 'left') {
        segments.push({ x1: dPos, y1: pt.sPos, x2: pt.dPos, y2: pt.sPos, kind: 'branch' })
      } else {
        segments.push({ x1: pt.sPos, y1: dPos, x2: pt.sPos, y2: pt.dPos, kind: 'branch' })
      }
    }

    return { dPos, sPos }
  }

  place(root, 0, 0)

  const width = orientation === 'left' ? depthSize : Math.max(1, spanSize)
  const height = orientation === 'left' ? Math.max(1, spanSize) : depthSize

  return {
    width,
    height,
    paddingX: depthStartPad,
    paddingY: depthStartPad,
    maxDepth,
    usedBranchLengths,
    leaves,
    segments,
  }
}
