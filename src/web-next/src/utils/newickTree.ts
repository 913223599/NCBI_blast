/**
 * 轻量级 Newick 树解析与直角矩形进化树 SVG 布局工具。
 * 供配型矩阵即时双进化树（UPGMA）可视化复用，零重型第三方依赖。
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

/** 计算直角矩形进化树 SVG 坐标与连接线段 */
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
