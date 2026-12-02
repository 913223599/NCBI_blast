/**
 * 3D 冰箱物理阻尼插值、级联状态机与演示数据集生成器
 * - 纯函数核心，不依赖 DOM / WebGL，可直接用于离线单元测试。
 */
import type {
  Freezer,
  FreezerBox,
  FreezerCabinet,
  FreezerDrawer,
  FreezerShelf,
  SampleCategory,
  StrainRecord,
} from '../../../stores/strain/types'
import {
  formatBoxCode,
  formatRackCode,
  generateBoxPositions,
  normalizeSlotLabel,
  parseTubeSlotLabels,
} from '../../../stores/strain/freezerNaming'
import type { Freezer3DAction, Freezer3DClickIntent, Freezer3DState } from './types'
import type { FreezerMeshUserData } from './geometryBuilders'

const MAX_FRAME_DT = 0.1
const SETTLE_THRESHOLD = 1e-5

/** 生成初始默认状态 */
export function createInitialFreezer3DState(freezerId: string | null = null): Freezer3DState {
  return {
    freezerId,
    stage: 'gallery',
    shelfId: null,
    cabinetId: null,
    drawerId: null,
    boxId: null,
    highlightPosition: null,
    highlightPositions: [],
  }
}

/** 合并并展开单孔/区间高亮孔位标签，去重并保留顺序 */
export function resolveHighlightSlotLabels(
  highlightPosition: string | null,
  highlightPositions?: string[],
): string[] {
  const inputs: string[] = []
  if (highlightPosition) {
    inputs.push(highlightPosition)
  }
  if (Array.isArray(highlightPositions)) {
    for (const item of highlightPositions) {
      if (item) {
        inputs.push(item)
      }
    }
  }
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of inputs) {
    const expanded = parseTubeSlotLabels(item)
    for (const rawLabel of expanded) {
      const normalized = normalizeSlotLabel(rawLabel)
      if (!normalized || seen.has(normalized)) continue
      seen.add(normalized)
      result.push(normalized)
    }
  }
  return result
}

/** 帧率无关指数阻尼插值 */
export function damp(
  current: number,
  target: number,
  lambda: number,
  dt: number,
  reducedMotion = false,
): number {
  if (reducedMotion || Math.abs(target - current) < SETTLE_THRESHOLD) {
    return target
  }
  const clampedDt = Math.max(0, Math.min(dt, MAX_FRAME_DT))
  if (clampedDt === 0 || lambda <= 0) {
    return current
  }
  const factor = 1 - Math.exp(-lambda * clampedDt)
  return current + (target - current) * factor
}

/** 角度最短弧帧率无关指数阻尼插值 */
export function dampAngle(
  current: number,
  target: number,
  lambda: number,
  dt: number,
  reducedMotion = false,
): number {
  if (reducedMotion) {
    return target
  }
  let diff = (target - current) % (Math.PI * 2)
  if (diff > Math.PI) diff -= Math.PI * 2
  if (diff < -Math.PI) diff += Math.PI * 2

  if (Math.abs(diff) < SETTLE_THRESHOLD) {
    return target
  }
  const clampedDt = Math.max(0, Math.min(dt, MAX_FRAME_DT))
  if (clampedDt === 0 || lambda <= 0) {
    return current
  }
  const factor = 1 - Math.exp(-lambda * clampedDt)
  return current + diff * factor
}

/** 判断数值是否已收敛至目标容差内 */
export function isSettled(current: number, target: number, epsilon = 0.002): boolean {
  return Math.abs(current - target) <= epsilon
}

function resetHierarchyForFreezer(freezerId: string | null): Freezer3DState {
  return {
    freezerId,
    stage: 'gallery',
    shelfId: null,
    cabinetId: null,
    drawerId: null,
    boxId: null,
    highlightPosition: null,
    highlightPositions: [],
  }
}

function findCabinet(
  freezer: Freezer | undefined,
  shelfId: string,
  cabinetId: string,
): FreezerCabinet | null {
  if (!freezer) return null
  const shelf = freezer.shelves.find((s) => s.id === shelfId)
  if (!shelf) return null
  return shelf.cabinets.find((c) => c.id === cabinetId) ?? null
}

function resolveBoxPath(
  freezer: Freezer,
  boxId: string,
  preferredShelfId?: string | null,
  preferredCabinetId?: string | null,
  preferredDrawerId?: string | null,
): { shelfId: string; cabinetId: string; drawerId: string; boxId: string } | null {
  const targetId = String(boxId || '').trim()
  if (!targetId) return null
  const targetUpper = targetId.toUpperCase()
  const hasPreferred = Boolean(preferredShelfId || preferredCabinetId || preferredDrawerId)

  // 1. 优先按传入的局部提示范围精确匹配 box.id，避免跨抽屉重名歧义
  if (hasPreferred) {
    for (const shelf of freezer.shelves) {
      if (preferredShelfId && shelf.id !== preferredShelfId) continue
      for (const cabinet of shelf.cabinets) {
        if (preferredCabinetId && cabinet.id !== preferredCabinetId) continue
        for (const drawer of cabinet.drawers) {
          if (preferredDrawerId && drawer.id !== preferredDrawerId) continue
          const matched = drawer.boxes.find((b) => b.id === targetId)
          if (matched) {
            return { shelfId: shelf.id, cabinetId: cabinet.id, drawerId: drawer.id, boxId: matched.id }
          }
        }
      }
    }
  }

  // 2. 局部未命中时全机精确匹配 box.id
  for (const shelf of freezer.shelves) {
    for (const cabinet of shelf.cabinets) {
      for (const drawer of cabinet.drawers) {
        const matched = drawer.boxes.find((b) => b.id === targetId)
        if (matched) {
          return { shelfId: shelf.id, cabinetId: cabinet.id, drawerId: drawer.id, boxId: matched.id }
        }
      }
    }
  }

  // 3. 局部提示范围按规范盒号名称兜底反查
  if (hasPreferred) {
    for (const shelf of freezer.shelves) {
      if (preferredShelfId && shelf.id !== preferredShelfId) continue
      for (const cabinet of shelf.cabinets) {
        if (preferredCabinetId && cabinet.id !== preferredCabinetId) continue
        for (const drawer of cabinet.drawers) {
          if (preferredDrawerId && drawer.id !== preferredDrawerId) continue
          const matched = drawer.boxes.find((b) => b.name.trim().toUpperCase() === targetUpper)
          if (matched) {
            return { shelfId: shelf.id, cabinetId: cabinet.id, drawerId: drawer.id, boxId: matched.id }
          }
        }
      }
    }
  }

  // 4. 全机按规范盒号名称兜底反查
  for (const shelf of freezer.shelves) {
    for (const cabinet of shelf.cabinets) {
      for (const drawer of cabinet.drawers) {
        const matched = drawer.boxes.find((b) => b.name.trim().toUpperCase() === targetUpper)
        if (matched) {
          return { shelfId: shelf.id, cabinetId: cabinet.id, drawerId: drawer.id, boxId: matched.id }
        }
      }
    }
  }
  return null
}

/** 3D 冰箱交互层级纯函数状态机 */
export function computeFreezer3DTransition(
  prev: Freezer3DState,
  action: Freezer3DAction,
  freezers: Freezer[],
): Freezer3DState {
  switch (action.type) {
    case 'switch_freezer': {
      if (freezers.length === 0) {
        return resetHierarchyForFreezer(null)
      }
      const step = action.direction ?? 1
      const curIdx = freezers.findIndex((f) => f.id === prev.freezerId)
      let nextIdx = 0
      if (curIdx >= 0) {
        nextIdx = (curIdx + step + freezers.length) % freezers.length
      } else {
        nextIdx = step >= 0 ? 0 : freezers.length - 1
      }
      const targetFreezer = freezers[nextIdx]
      return resetHierarchyForFreezer(targetFreezer ? targetFreezer.id : null)
    }

    case 'select_freezer': {
      const target = freezers.find((f) => f.id === action.freezerId)
      if (!target) {
        return prev
      }
      if (prev.freezerId === target.id) {
        return prev
      }
      return resetHierarchyForFreezer(target.id)
    }

    case 'open_door': {
      const targetId = action.freezerId ?? prev.freezerId ?? freezers[0]?.id ?? null
      if (!targetId) {
        return resetHierarchyForFreezer(null)
      }
      return {
        freezerId: targetId,
        stage: 'door_open',
        shelfId: null,
        cabinetId: null,
        drawerId: null,
        boxId: null,
        highlightPosition: null,
        highlightPositions: [],
      }
    }

    case 'close_door': {
      return resetHierarchyForFreezer(prev.freezerId)
    }

    case 'pull_rack': {
      const freezerId = prev.freezerId ?? freezers[0]?.id ?? null
      const freezer = freezers.find((f) => f.id === freezerId)
      const cabinet = findCabinet(freezer, action.shelfId, action.cabinetId)
      const defaultDrawerId =
        action.drawerId && cabinet?.drawers.some((d) => d.id === action.drawerId)
          ? action.drawerId
          : (cabinet?.drawers[0]?.id ?? action.drawerId ?? null)

      return {
        freezerId,
        stage: 'rack_pulled',
        shelfId: action.shelfId,
        cabinetId: action.cabinetId,
        drawerId: defaultDrawerId,
        boxId: null,
        highlightPosition: null,
        highlightPositions: [],
      }
    }

    case 'push_rack': {
      return {
        freezerId: prev.freezerId,
        stage: 'door_open',
        shelfId: null,
        cabinetId: null,
        drawerId: null,
        boxId: null,
        highlightPosition: null,
        highlightPositions: [],
      }
    }

    case 'pull_drawer':
    case 'select_drawer': {
      const shelfId = action.type === 'pull_drawer' && action.shelfId ? action.shelfId : prev.shelfId
      const cabinetId =
        action.type === 'pull_drawer' && action.cabinetId ? action.cabinetId : prev.cabinetId
      return {
        ...prev,
        stage: 'drawer_pulled',
        shelfId,
        cabinetId,
        drawerId: action.drawerId,
        boxId: null,
        highlightPosition: null,
        highlightPositions: [],
      }
    }

    case 'push_drawer': {
      if (prev.stage === 'drawer_pulled' || prev.stage === 'box_open') {
        return {
          ...prev,
          stage: 'rack_pulled',
          boxId: null,
          highlightPosition: null,
          highlightPositions: [],
        }
      }
      return prev
    }

    case 'open_box': {
      return {
        freezerId: prev.freezerId ?? freezers[0]?.id ?? null,
        stage: 'box_open',
        shelfId: action.shelfId,
        cabinetId: action.cabinetId,
        drawerId: action.drawerId,
        boxId: action.boxId,
        highlightPosition: action.highlightPosition ?? null,
        highlightPositions: [],
      }
    }

    case 'close_box': {
      return {
        ...prev,
        stage: prev.drawerId ? 'drawer_pulled' : 'rack_pulled',
        boxId: null,
        highlightPosition: null,
        highlightPositions: [],
      }
    }

    case 'step_back': {
      if (prev.stage === 'box_open') {
        return {
          ...prev,
          stage: prev.drawerId ? 'drawer_pulled' : 'rack_pulled',
          boxId: null,
          highlightPosition: null,
          highlightPositions: [],
        }
      }
      if (prev.stage === 'drawer_pulled') {
        return {
          ...prev,
          stage: 'rack_pulled',
          boxId: null,
          highlightPosition: null,
          highlightPositions: [],
        }
      }
      if (prev.stage === 'rack_pulled') {
        return {
          freezerId: prev.freezerId,
          stage: 'door_open',
          shelfId: null,
          cabinetId: null,
          drawerId: null,
          boxId: null,
          highlightPosition: null,
          highlightPositions: [],
        }
      }
      if (prev.stage === 'door_open') {
        return resetHierarchyForFreezer(prev.freezerId)
      }
      return prev
    }

    case 'locate_sample': {
      const freezer = freezers.find((f) => f.id === action.freezerId)
      if (!freezer) {
        return prev
      }
      const resolved = resolveBoxPath(
        freezer,
        action.boxId,
        action.shelfId,
        action.cabinetId,
        action.drawerId,
      )
      if (!resolved) {
        return {
          freezerId: freezer.id,
          stage: 'door_open',
          shelfId: null,
          cabinetId: null,
          drawerId: null,
          boxId: null,
          highlightPosition: null,
          highlightPositions: [],
        }
      }
      return {
        freezerId: freezer.id,
        stage: 'box_open',
        shelfId: resolved.shelfId,
        cabinetId: resolved.cabinetId,
        drawerId: resolved.drawerId,
        boxId: resolved.boxId,
        highlightPosition: action.position ?? null,
        highlightPositions: action.positions ? [...action.positions] : [],
      }
    }
  }
}

export interface SceneHitPayload {
  userData: FreezerMeshUserData
  slotMeta?: {
    occupied: boolean
    sampleId?: string
    label: string
  } | null
}

/** 统一判定 3D 画布非拖拽点击后的业务意图（含防误点冻存盒门禁与空白处回退上一步） */
export function resolveSceneClickIntent(
  state: Freezer3DState,
  hit: SceneHitPayload | null,
  freezers: Freezer[],
): Freezer3DClickIntent {
  if (!hit) {
    return state.stage === 'gallery' ? { type: 'none' } : { type: 'step_back' }
  }

  const { userData, slotMeta } = hit

  if (userData.freezerId !== state.freezerId) {
    return { type: 'select_freezer', freezerId: userData.freezerId }
  }

  // 门未打开且未展开冻存架时：gallery 仅允许点击机身/门开门
  if (state.stage === 'gallery') {
    if (userData.kind === 'door' || userData.kind === 'freezer') {
      return { type: 'open_door', freezerId: userData.freezerId }
    }
    return { type: 'none' }
  }

  // 仅开门阶段：严禁点击盒、孔位、抽屉，仅允许点击冻存架抽出或点外围/门收回
  if (state.stage === 'door_open') {
    if (userData.kind === 'rack') {
      const freezer = freezers.find((f) => f.id === userData.freezerId)
      const cabinet = findCabinet(freezer, userData.shelfId, userData.cabinetId)
      return {
        type: 'pull_rack',
        shelfId: userData.shelfId,
        cabinetId: userData.cabinetId,
        drawerId: cabinet?.drawers[0]?.id ?? null,
      }
    }
    if (userData.kind === 'door' || userData.kind === 'freezer') {
      return { type: 'step_back' }
    }
    return { type: 'none' }
  }

  // 以下处于 rack_pulled / drawer_pulled / box_open 深层交互阶段
  if (userData.kind === 'door' || userData.kind === 'freezer') {
    return { type: 'step_back' }
  }

  if (userData.kind === 'rack') {
    const isSameRack =
      state.shelfId === userData.shelfId && state.cabinetId === userData.cabinetId
    if (isSameRack) {
      return { type: 'none' }
    }
    // 点击其他冻存架直接触发并发同步换架
    const freezer = freezers.find((f) => f.id === userData.freezerId)
    const cabinet = findCabinet(freezer, userData.shelfId, userData.cabinetId)
    return {
      type: 'pull_rack',
      shelfId: userData.shelfId,
      cabinetId: userData.cabinetId,
      drawerId: cabinet?.drawers[0]?.id ?? null,
    }
  }

  if (userData.kind === 'drawer') {
    const isSameRack =
      state.shelfId === userData.shelfId && state.cabinetId === userData.cabinetId
    if (!isSameRack) {
      return { type: 'none' }
    }
    // 已处于该抽屉抽出态或开盒态时，点击当前抽屉托盘边框/盒隙不发生穿透回退或重复重拉
    if (
      (state.stage === 'drawer_pulled' || state.stage === 'box_open') &&
      userData.drawerId === state.drawerId
    ) {
      return { type: 'none' }
    }
    return {
      type: 'pull_drawer',
      shelfId: userData.shelfId,
      cabinetId: userData.cabinetId,
      drawerId: userData.drawerId,
    }
  }

  if (userData.kind === 'box') {
    const isSameRack =
      state.shelfId === userData.shelfId && state.cabinetId === userData.cabinetId
    if (!isSameRack) {
      return { type: 'none' }
    }
    if (state.stage === 'rack_pulled') {
      return {
        type: 'pull_drawer',
        shelfId: userData.shelfId,
        cabinetId: userData.cabinetId,
        drawerId: userData.drawerId,
      }
    }
    if (userData.drawerId !== state.drawerId) {
      return { type: 'none' }
    }
    if (state.stage === 'box_open' && userData.boxId === state.boxId) {
      return { type: 'none' }
    }
    return {
      type: 'open_box',
      shelfId: userData.shelfId,
      cabinetId: userData.cabinetId,
      drawerId: userData.drawerId,
      boxId: userData.boxId,
    }
  }

  if (userData.kind === 'tube_grid' && slotMeta) {
    if (state.stage !== 'box_open' || userData.boxId !== state.boxId) {
      return { type: 'none' }
    }
    if (slotMeta.occupied && slotMeta.sampleId) {
      return { type: 'click_tube', sampleId: slotMeta.sampleId }
    }
    return {
      type: 'click_empty_slot',
      freezerId: userData.freezerId,
      shelfId: userData.shelfId,
      cabinetId: userData.cabinetId,
      drawerId: userData.drawerId,
      boxId: userData.boxId,
      position: slotMeta.label,
    }
  }

  return { type: 'none' }
}

export interface BoxShowcaseLayoutParams {
  rackRestX: number
  rackRestY: number
  rackRestZ: number
  rackMaxPull: number
  drawerLocalY: number
  drawerMaxPull: number
  trayDepth: number
  bodyDepth: number
}

export interface BoxShowcaseLayout {
  x: number
  y: number
  z: number
  drawerFrontZ: number
  tiltX: number
}

/** 计算绝对无空间干涉的冻存盒特写悬停位（基于抽屉实际前缘向前保留安全净空） */
export function computeBoxShowcaseLayout(params: BoxShowcaseLayoutParams): BoxShowcaseLayout {
  const drawerFrontZ =
    params.rackRestZ + params.rackMaxPull + params.drawerMaxPull + params.trayDepth / 2
  const z = Math.max(params.bodyDepth / 2 + 1.32, drawerFrontZ + 0.38)
  const y = Math.max(0.92, Math.min(1.48, params.rackRestY + params.drawerLocalY + 0.16))
  const x = Math.max(-0.18, Math.min(0.18, params.rackRestX * 0.45))

  return {
    x,
    y,
    z,
    drawerFrontZ,
    tiltX: 0.48,
  }
}

/** 计算冻存盒取出/放回的抛物拱起高度，确保飞出轨迹越过相邻盒与抽屉围挡 */
export function computeBoxArcLift(flyProgress: number, peakHeight = 0.15): number {
  const clamped = Math.max(0, Math.min(1, flyProgress))
  if (clamped <= 0 || clamped >= 1) {
    return 0
  }
  return Math.sin(clamped * Math.PI) * peakHeight
}

function buildDemoFreezerSkeleton(params: {
  id: string
  name: string
  model: string
  location: string
  shelfCount: number
  cabinetCount: number
  drawerCount: number
  boxCount: number
  rows: number
  cols: number
  timestamp: string
}): Freezer {
  const shelves: FreezerShelf[] = []
  for (let s = 1; s <= params.shelfCount; s++) {
    const cabinets: FreezerCabinet[] = []
    for (let c = 1; c <= params.cabinetCount; c++) {
      const drawers: FreezerDrawer[] = []
      const boxPrefix = s === 1 && c === 1 ? 'HJBV' : s === 1 && c === 2 ? 'QDBA' : ''
      let rackBoxIndex = 0
      for (let d = 1; d <= params.drawerCount; d++) {
        const boxes: FreezerBox[] = []
        for (let b = 1; b <= params.boxCount; b++) {
          boxes.push({
            id: `${params.id}_box_${s}_${c}_${d}_${b}`,
            name: formatBoxCode(rackBoxIndex, boxPrefix),
            rows: params.rows,
            cols: params.cols,
            positions: generateBoxPositions(params.rows, params.cols),
          })
          rackBoxIndex += 1
        }
        drawers.push({
          id: `${params.id}_drawer_${s}_${c}_${d}`,
          name: `抽屉-${String(d).padStart(2, '0')}`,
          boxes,
        })
      }
      cabinets.push({
        id: `${params.id}_cabinet_${s}_${c}`,
        name: formatRackCode(params.name, s, c),
        drawers,
      })
    }
    shelves.push({
      id: `${params.id}_shelf_${s}`,
      name: `第${s}层`,
      cabinets,
    })
  }
  return {
    id: params.id,
    name: params.name,
    model: params.model,
    location: params.location,
    shelves,
    createdAt: params.timestamp,
    updatedAt: params.timestamp,
  }
}

interface DemoTemplate {
  name: string
  species: string
  strain: string
  sampleType: SampleCategory
  sequenceType: 'DNA' | 'RNA' | 'Protein'
  source: string
  host: string
}

const DEMO_TEMPLATES: DemoTemplate[] = [
  {
    name: '大肠杆菌 DH5α 感受态原种',
    species: 'Escherichia coli',
    strain: 'DH5alpha',
    sampleType: 'Bacteria',
    sequenceType: 'DNA',
    source: '实验室保存株',
    host: 'N/A',
  },
  {
    name: '铜绿假单胞菌 PAO1 临床分离株',
    species: 'Pseudomonas aeruginosa',
    strain: 'PAO1',
    sampleType: 'Bacteria',
    sequenceType: 'DNA',
    source: '样本分离库',
    host: 'Human',
  },
  {
    name: 'T4 烈性噬菌体标准裂解株',
    species: 'Enterobacteria phage T4',
    strain: 'T4-WT',
    sampleType: 'Phage',
    sequenceType: 'DNA',
    source: '污水富集纯化',
    host: 'Escherichia coli B',
  },
  {
    name: '假单胞菌裂解噬菌体 PhiKZ-L1',
    species: 'Pseudomonas phage phiKZ',
    strain: 'PhiKZ-L1',
    sampleType: 'Phage',
    sequenceType: 'DNA',
    source: '水体分离纯化',
    host: 'Pseudomonas aeruginosa PAO1',
  },
  {
    name: '慢病毒包装辅助载体 VSV-G',
    species: 'Vesicular stomatitis virus',
    strain: 'VSV-G-Pseudotyped',
    sampleType: 'Virus',
    sequenceType: 'RNA',
    source: '载体库扩增',
    host: 'HEK293T',
  },
  {
    name: '酿酒酵母 BY4741 野生型',
    species: 'Saccharomyces cerevisiae',
    strain: 'BY4741',
    sampleType: 'Fungi',
    sequenceType: 'DNA',
    source: '真核表达库',
    host: 'N/A',
  },
  {
    name: 'pET-28a(+) 原核表达空载体',
    species: 'Cloning vector pET-28a',
    strain: 'pET28a-Kan',
    sampleType: 'Plasmid',
    sequenceType: 'DNA',
    source: '分子克隆库',
    host: 'Escherichia coli BL21(DE3)',
  },
  {
    name: '金黄色葡萄球菌 Newman',
    species: 'Staphylococcus aureus',
    strain: 'Newman',
    sampleType: 'Bacteria',
    sequenceType: 'DNA',
    source: '病原微生物室',
    host: 'Human',
  },
]

/**
 * 创建 2 台结构真实且规格有差异的演示超低温冰箱及占用样本数据
 * - 仅在用户 0 台真实冰箱或显式开启演示预览时使用
 */
export function createDemoFreezers(): { freezers: Freezer[]; records: StrainRecord[] } {
  const now = '2026-01-15T08:00:00.000Z'

  const freezer1 = buildDemoFreezerSkeleton({
    id: 'demo_freezer_1',
    name: 'A1超低温库 (演示)',
    model: 'Thermo Forma 900 (-80°C)',
    location: '微生物菌毒种保藏室 A-101',
    shelfCount: 3,
    cabinetCount: 4,
    drawerCount: 4,
    boxCount: 3,
    rows: 10,
    cols: 10,
    timestamp: now,
  })

  const freezer2 = buildDemoFreezerSkeleton({
    id: 'demo_freezer_2',
    name: 'B2高通量库 (演示)',
    model: 'Haier DW-86L828J (-80°C)',
    location: '噬菌体与病毒保藏室 B-204',
    shelfCount: 4,
    cabinetCount: 5,
    drawerCount: 5,
    boxCount: 3,
    rows: 10,
    cols: 10,
    timestamp: now,
  })

  const freezers = [freezer1, freezer2]
  const records: StrainRecord[] = []

  // 在两台演示冰箱的多个层、架、抽屉和盒中分布 42 条样本以呈现丰富的可视化分布
  let serial = 1
  for (const freezer of freezers) {
    const shelfLimit = Math.min(freezer.shelves.length, 3)
    for (let sIdx = 0; sIdx < shelfLimit; sIdx++) {
      const shelf = freezer.shelves[sIdx]
      if (!shelf) continue
      const cabLimit = Math.min(shelf.cabinets.length, 3)
      for (let cIdx = 0; cIdx < cabLimit; cIdx++) {
        const cabinet = shelf.cabinets[cIdx]
        if (!cabinet) continue
        const drawer = cabinet.drawers[0]
        const box = drawer?.boxes[0]
        if (!drawer || !box) continue

        // 每盒填充 3 个不同生物类型的示例孔位（总计约 54 条以内）
        const sampleSlotIndices = [0, 10, 22, 34].slice(0, sIdx === 0 && cIdx === 0 ? 4 : 2)
        for (const slotIdx of sampleSlotIndices) {
          const pos = box.positions[slotIdx]
          if (!pos) continue
          const tpl = DEMO_TEMPLATES[(serial - 1) % DEMO_TEMPLATES.length]
          if (!tpl) continue

          const sampleId = `demo_sample_${String(serial).padStart(3, '0')}`
          pos.occupied = true
          pos.sampleId = sampleId

          records.push({
            id: sampleId,
            name: `${tpl.name} #${serial}`,
            accession: `DEMO-${tpl.sampleType.slice(0, 3).toUpperCase()}-${String(serial).padStart(3, '0')}`,
            species: tpl.species,
            strain: tpl.strain,
            sampleType: tpl.sampleType,
            sequenceType: tpl.sequenceType,
            source: tpl.source,
            host: tpl.host,
            country: 'Demo',
            collectionDate: '2026-01-10',
            metadata: {
              biosafetyLevel: tpl.sampleType === 'Virus' ? 'BSL-2' : 'BSL-1',
              storageMedium: tpl.sampleType === 'Phage' ? 'SM Buffer + 15% Glycerol' : '25% Glycerol',
              passageNumber: 'P2',
              isDemo: true,
            },
            freezerId: freezer.id,
            shelfId: shelf.id,
            cabinetId: cabinet.id,
            drawerId: drawer.id,
            boxId: box.id,
            position: pos.label,
            sampleCode: `DEMO-${String(serial).padStart(4, '0')}`,
            addedAt: now,
          })
          serial += 1
        }
      }
    }
  }

  return { freezers, records }
}
