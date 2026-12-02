/**
 * 3D 超低温冰箱纯代码工业建模总装、双模式 LOD 与资源生命周期管理
 * - 严格基于真实 Freezer -> Shelf -> Cabinet -> Drawer -> Box -> Position 拓扑构建；
 * - 未抽出架使用 2 个 InstancedMesh 渲染全部盒体与盒盖；抽出时切换精细合并抽屉组并按需懒建标签；
 * - 关门后通过 interiorGroup.visible = false 剔除全部内部几何绘制，保证极高渲染帧率。
 */
import * as THREE from 'three'
import type {
  Freezer,
  FreezerCabinet,
  FreezerShelf,
  StrainRecord,
} from '../../../stores/strain/types'
import {
  CAVITY_TOP,
  FREEZER_DIMS,
  INNER_DEPTH,
  INNER_HEIGHT,
  INNER_WIDTH,
  buildOuterCabinetBody,
  buildOuterDoor,
} from './cabinetMeshBuilder'
import {
  ensureBoxDetailsBuilt,
  ensureBoxOverviewLabelBuilt,
  releaseBoxDetails,
  updateBoxHighlightRing,
} from './boxDetailBuilder'
import {
  createTubeCapGeometry,
  createUnitCryoBoxBaseGeometry,
  createUnitCryoBoxLidGeometry,
  createUnitDrawerTrayGeometry,
  mergePartsToGeometry,
  type PrimitivePartSpec,
} from './geometryMergeUtils'
import {
  createDrawerLabelTexture,
  createFreezerLcdTexture,
  createInnerDoorBadgeTexture,
  createRackLabelTexture,
} from './textureFactory'
import type { Freezer3DSceneStats } from './types'

export {
  FREEZER_DIMS,
  ensureBoxDetailsBuilt,
  ensureBoxOverviewLabelBuilt,
  releaseBoxDetails,
  updateBoxHighlightRing,
}

/** 样本分类与管帽着色映射 */
export const SAMPLE_TYPE_COLORS: Record<string, string> = {
  Bacteria: '#0ea5e9',
  Phage: '#10b981',
  Virus: '#f59e0b',
  Fungi: '#8b5cf6',
  Plasmid: '#ec4899',
}

export const DEFAULT_SAMPLE_COLOR = '#6366f1'

export function resolveSampleColorHex(sampleType?: string | null): string {
  if (!sampleType) return DEFAULT_SAMPLE_COLOR
  return SAMPLE_TYPE_COLORS[sampleType] ?? DEFAULT_SAMPLE_COLOR
}

/** GPU 资源统一追踪袋 */
export interface DisposableBag {
  geometries: Set<THREE.BufferGeometry>
  materials: Set<THREE.Material>
  textures: Set<THREE.Texture>
}

export function createDisposableBag(): DisposableBag {
  return {
    geometries: new Set(),
    materials: new Set(),
    textures: new Set(),
  }
}

export function trackGeometry<T extends THREE.BufferGeometry>(bag: DisposableBag, geo: T): T {
  bag.geometries.add(geo)
  return geo
}

export function trackMaterial<T extends THREE.Material>(bag: DisposableBag, mat: T): T {
  bag.materials.add(mat)
  return mat
}

export function trackTexture<T extends THREE.Texture>(bag: DisposableBag, tex: T): T {
  bag.textures.add(tex)
  return tex
}

export function disposeBag(bag: DisposableBag): void {
  for (const geo of bag.geometries) {
    geo.dispose()
  }
  for (const mat of bag.materials) {
    mat.dispose()
  }
  for (const tex of bag.textures) {
    tex.dispose()
  }
  bag.geometries.clear()
  bag.materials.clear()
  bag.textures.clear()
}

/** Raycaster 强类型交互元数据 */
export type FreezerMeshUserData =
  | { kind: 'freezer'; freezerId: string }
  | { kind: 'door'; freezerId: string }
  | { kind: 'rack'; freezerId: string; shelfId: string; cabinetId: string }
  | { kind: 'drawer'; freezerId: string; shelfId: string; cabinetId: string; drawerId: string }
  | {
      kind: 'box'
      freezerId: string
      shelfId: string
      cabinetId: string
      drawerId: string
      boxId: string
    }
  | {
      kind: 'tube_grid'
      freezerId: string
      shelfId: string
      cabinetId: string
      drawerId: string
      boxId: string
    }

/** 跨冰箱共享的基础几何体与材质模板（降低 DrawCall 与显存） */
export interface SharedFreezerAssets {
  unitBoxGeo: THREE.BoxGeometry
  unitCylinderGeo: THREE.CylinderGeometry
  unitCryoBoxBaseGeo: THREE.BufferGeometry
  unitCryoBoxLidGeo: THREE.BufferGeometry
  unitDrawerTrayGeo: THREE.BufferGeometry
  tubeBodyGeo: THREE.CylinderGeometry
  tubeLiquidGeo: THREE.CylinderGeometry
  tubeCapGeo: THREE.BufferGeometry
  emptySlotGeo: THREE.RingGeometry
  highlightRingGeo: THREE.RingGeometry
  shellWhiteMat: THREE.MeshStandardMaterial
  darkFrameMat: THREE.MeshStandardMaterial
  gasketMat: THREE.MeshStandardMaterial
  rubberMat: THREE.MeshStandardMaterial
  stainlessMat: THREE.MeshStandardMaterial
  chromeMat: THREE.MeshStandardMaterial
  brassLockMat: THREE.MeshStandardMaterial
  ledStripMat: THREE.MeshStandardMaterial
  ledIdleMat: THREE.MeshStandardMaterial
  ledActiveMat: THREE.MeshStandardMaterial
  drawerLedIdleMat: THREE.MeshStandardMaterial
  drawerLedActiveMat: THREE.MeshStandardMaterial
  innerDoorMat: THREE.MeshStandardMaterial
  drawerTrayMat: THREE.MeshStandardMaterial
  boxBaseMat: THREE.MeshStandardMaterial
  boxWallMat: THREE.MeshStandardMaterial
  staticBoxBodyMat: THREE.MeshStandardMaterial
  staticBoxLidMat: THREE.MeshStandardMaterial
  boxLidMat: THREE.MeshStandardMaterial
  boxAccentHighlightMat: THREE.MeshBasicMaterial
  tubeBodyMat: THREE.MeshStandardMaterial
  tubeLiquidMat: THREE.MeshStandardMaterial
  tubeCapInstanceMat: THREE.MeshStandardMaterial
  emptySlotMat: THREE.MeshStandardMaterial
  highlightRingMat: THREE.MeshBasicMaterial
  gridDividerMat: THREE.MeshStandardMaterial
}

export function createSharedFreezerAssets(bag: DisposableBag): SharedFreezerAssets {
  const unitBoxGeo = trackGeometry(bag, new THREE.BoxGeometry(1, 1, 1))
  const unitCylinderGeo = trackGeometry(bag, new THREE.CylinderGeometry(0.5, 0.5, 1, 12))
  const unitCryoBoxBaseGeo = createUnitCryoBoxBaseGeometry(bag)
  const unitCryoBoxLidGeo = createUnitCryoBoxLidGeometry(bag)
  const unitDrawerTrayGeo = createUnitDrawerTrayGeometry(bag)
  const tubeBodyGeo = trackGeometry(bag, new THREE.CylinderGeometry(0.35, 0.27, 0.72, 12))
  const tubeLiquidGeo = trackGeometry(bag, new THREE.CylinderGeometry(0.27, 0.21, 0.42, 10))
  const tubeCapGeo = createTubeCapGeometry(bag)
  const emptySlotGeo = trackGeometry(bag, new THREE.RingGeometry(0.22, 0.38, 14))
  emptySlotGeo.rotateX(-Math.PI / 2)
  const highlightRingGeo = trackGeometry(bag, new THREE.RingGeometry(0.42, 0.56, 20))
  highlightRingGeo.rotateX(-Math.PI / 2)

  return {
    unitBoxGeo,
    unitCylinderGeo,
    unitCryoBoxBaseGeo,
    unitCryoBoxLidGeo,
    unitDrawerTrayGeo,
    tubeBodyGeo,
    tubeLiquidGeo,
    tubeCapGeo,
    emptySlotGeo,
    highlightRingGeo,
    shellWhiteMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#f8fafc', roughness: 0.3, metalness: 0.14 }),
    ),
    darkFrameMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#1e293b', roughness: 0.5, metalness: 0.28 }),
    ),
    gasketMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#0f172a', roughness: 0.78, metalness: 0.05 }),
    ),
    rubberMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#111827', roughness: 0.85, metalness: 0.04 }),
    ),
    stainlessMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#d4dce6', roughness: 0.24, metalness: 0.82 }),
    ),
    chromeMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#e8eef5', roughness: 0.14, metalness: 0.92 }),
    ),
    brassLockMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#d97706', roughness: 0.26, metalness: 0.85 }),
    ),
    ledStripMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#e0f2fe',
        emissive: '#bae6fd',
        emissiveIntensity: 0.9,
        roughness: 0.2,
      }),
    ),
    ledIdleMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#0284c7',
        emissive: '#0284c7',
        emissiveIntensity: 0.45,
        roughness: 0.2,
      }),
    ),
    ledActiveMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#10b981',
        emissive: '#10b981',
        emissiveIntensity: 0.85,
        roughness: 0.2,
      }),
    ),
    drawerLedIdleMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#38bdf8',
        emissive: '#38bdf8',
        emissiveIntensity: 0.25,
        roughness: 0.25,
      }),
    ),
    drawerLedActiveMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#10b981',
        emissive: '#10b981',
        emissiveIntensity: 0.85,
        roughness: 0.25,
      }),
    ),
    innerDoorMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#dbeafe',
        roughness: 0.14,
        metalness: 0.08,
        transparent: true,
        opacity: 0.36,
        depthWrite: false,
      }),
    ),
    drawerTrayMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#94a3b8', roughness: 0.3, metalness: 0.72 }),
    ),
    boxBaseMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#f1f5f9', roughness: 0.4, metalness: 0.06 }),
    ),
    boxWallMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#e2e8f0', roughness: 0.38, metalness: 0.08 }),
    ),
    staticBoxBodyMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#f1f5f9', roughness: 0.42, metalness: 0.06 }),
    ),
    staticBoxLidMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#bae6fd',
        roughness: 0.18,
        metalness: 0.06,
        transparent: true,
        opacity: 0.52,
      }),
    ),
    boxLidMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#bae6fd',
        roughness: 0.12,
        metalness: 0.06,
        transparent: true,
        opacity: 0.42,
        depthWrite: false,
      }),
    ),
    boxAccentHighlightMat: trackMaterial(
      bag,
      new THREE.MeshBasicMaterial({ color: '#0ea5e9', transparent: true, opacity: 0.9 }),
    ),
    tubeBodyMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#e2e8f0',
        roughness: 0.2,
        metalness: 0.06,
        transparent: true,
        opacity: 0.76,
      }),
    ),
    tubeLiquidMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#bae6fd',
        roughness: 0.15,
        metalness: 0.02,
        transparent: true,
        opacity: 0.85,
      }),
    ),
    tubeCapInstanceMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#ffffff', roughness: 0.28, metalness: 0.15 }),
    ),
    emptySlotMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({
        color: '#94a3b8',
        roughness: 0.6,
        metalness: 0.1,
        transparent: true,
        opacity: 0.72,
      }),
    ),
    highlightRingMat: trackMaterial(
      bag,
      new THREE.MeshBasicMaterial({
        color: '#06b6d4',
        transparent: true,
        opacity: 0.92,
        side: THREE.DoubleSide,
      }),
    ),
    gridDividerMat: trackMaterial(
      bag,
      new THREE.MeshStandardMaterial({ color: '#cbd5e1', roughness: 0.5, metalness: 0.06 }),
    ),
  }
}

export interface SlotInstanceMeta {
  row: number
  col: number
  label: string
  occupied: boolean
  sampleId?: string
  localX: number
  localZ: number
}

export interface BoxDetailLayer {
  group: THREE.Group
  tubeCapMesh: THREE.InstancedMesh | null
  tubeBodyMesh: THREE.InstancedMesh | null
  tubeLiquidMesh: THREE.InstancedMesh | null
  emptySlotMesh: THREE.InstancedMesh | null
  gridLinesMesh: THREE.InstancedMesh | null
  rulerDisposables: Array<{ dispose: () => void }>
  highlightRing: THREE.Mesh
  slotLookup: SlotInstanceMeta[]
  emptySlotLookup: SlotInstanceMeta[]
  occupiedSlotLookup: SlotInstanceMeta[]
  cellPitch: number
  renderedSlots: number
}

export interface BoxRig {
  freezerId: string
  shelfId: string
  cabinetId: string
  drawerId: string
  box: Freezer['shelves'][number]['cabinets'][number]['drawers'][number]['boxes'][number]
  boxGroup: THREE.Group
  lidPivot: THREE.Group
  labelMesh: THREE.Mesh | null
  overviewLabelMesh: THREE.Mesh | null
  selectionFrameMesh: THREE.Mesh | null
  restLocalPos: THREE.Vector3
  boxWidth: number
  boxHeight: number
  boxDepth: number
  flyProgress: number
  lidAngle: number
  hoverLift: number
  details: BoxDetailLayer | null
  occupiedCount: number
}

export interface DrawerRig {
  drawer: Freezer['shelves'][number]['cabinets'][number]['drawers'][number]
  drawerGroup: THREE.Group
  trayMesh: THREE.Mesh
  ledMesh: THREE.Mesh
  labelMesh: THREE.Mesh | null
  labelAnchor: { width: number; height: number; frontZ: number }
  trayHeight: number
  trayDepth: number
  restY: number
  restZ: number
  maxPullDistance: number
  pullOffset: number
  hoverOffset: number
  occupiedCount: number
  totalCount: number
  boxes: BoxRig[]
}

export interface RackRig {
  freezerId: string
  shelfId: string
  cabinet: FreezerCabinet
  rackGroup: THREE.Group
  staticBoxesGroup: THREE.Group
  detailedDrawersGroup: THREE.Group
  ledMesh: THREE.Mesh
  rackLabelMesh: THREE.Mesh | null
  rackLabelDim: { width: number; height: number }
  headerBottomY: number
  labelsBuilt: boolean
  restPos: THREE.Vector3
  rackDepth: number
  maxPullDistance: number
  pullProgress: number
  drawers: DrawerRig[]
}

export interface ShelfRig {
  shelf: FreezerShelf
  innerDoorPivot: THREE.Group
  innerDoorAngle: number
  racks: RackRig[]
}

export interface FreezerRig {
  freezer: Freezer
  rootGroup: THREE.Group
  interiorGroup: THREE.Group
  doorPivot: THREE.Group
  handleLeverPivot: THREE.Group
  lcdScreenMesh: THREE.Mesh | null
  shellPickObjects: THREE.Object3D[]
  rackPickObjects: THREE.Object3D[]
  doorAngle: number
  shelves: ShelfRig[]
  rackMap: Map<string, RackRig>
  drawerMap: Map<string, DrawerRig>
  boxMap: Map<string, BoxRig>
  occupiedCount: number
  totalCount: number
}

/** 统计全部冰箱拓扑层级与孔位总数（纯函数，不依赖 WebGL） */
export function computeFreezerHierarchyStats(freezers: Freezer[]): Freezer3DSceneStats {
  let shelfCount = 0
  let rackCount = 0
  let boxCount = 0
  let renderedTubeSlots = 0

  for (const freezer of freezers) {
    shelfCount += freezer.shelves.length
    for (const shelf of freezer.shelves) {
      rackCount += shelf.cabinets.length
      for (const cabinet of shelf.cabinets) {
        for (const drawer of cabinet.drawers) {
          boxCount += drawer.boxes.length
          for (const box of drawer.boxes) {
            renderedTubeSlots += Math.max(0, box.rows) * Math.max(0, box.cols)
          }
        }
      }
    }
  }

  return {
    freezerCount: freezers.length,
    shelfCount,
    rackCount,
    boxCount,
    renderedTubeSlots,
  }
}

function countFreezerOccupancy(freezer: Freezer): { occupied: number; total: number } {
  let occupied = 0
  let total = 0
  for (const shelf of freezer.shelves) {
    for (const cabinet of shelf.cabinets) {
      for (const drawer of cabinet.drawers) {
        for (const box of drawer.boxes) {
          total += box.rows * box.cols
          for (const pos of box.positions) {
            if (pos.occupied) occupied += 1
          }
        }
      }
    }
  }
  return { occupied, total }
}

function countCabinetOccupancy(cabinet: FreezerCabinet): { occupied: number; total: number } {
  let occupied = 0
  let total = 0
  for (const drawer of cabinet.drawers) {
    for (const box of drawer.boxes) {
      total += box.rows * box.cols
      for (const pos of box.positions) {
        if (pos.occupied) occupied += 1
      }
    }
  }
  return { occupied, total }
}

function setUserData(obj: THREE.Object3D, data: FreezerMeshUserData): void {
  obj.userData = data
}

/** 原地刷新冻存架铭牌纹理（改名后无闪烁更新） */
export function refreshRackLabelTexture(rackRig: RackRig, bag: DisposableBag): void {
  if (!rackRig.rackLabelMesh) return
  const { occupied, total } = countCabinetOccupancy(rackRig.cabinet)
  const newTex = createRackLabelTexture(rackRig.cabinet.name, occupied, total)
  if (!newTex) return
  trackTexture(bag, newTex)
  const mat = rackRig.rackLabelMesh.material as THREE.MeshBasicMaterial
  const oldTex = mat.map
  mat.map = newTex
  mat.needsUpdate = true
  if (oldTex) {
    bag.textures.delete(oldTex)
    oldTex.dispose()
  }
}

/** 原地刷新冻存盒侧标、顶面简标与外门 LCD（改名后无闪烁更新） */
export function refreshBoxLabelTextures(
  boxRig: BoxRig,
  bag: DisposableBag,
): void {
  if (boxRig.labelMesh) {
    boxRig.boxGroup.remove(boxRig.labelMesh)
    boxRig.labelMesh = null
  }
  if (boxRig.overviewLabelMesh) {
    boxRig.lidPivot.remove(boxRig.overviewLabelMesh)
    boxRig.overviewLabelMesh = null
  }
  ensureBoxOverviewLabelBuilt(boxRig, bag)
}

/** 原地刷新冰箱 LCD 屏幕名称 */
export function refreshFreezerLcdTexture(rig: FreezerRig, bag: DisposableBag): void {
  if (!rig.lcdScreenMesh) return
  const newTex = createFreezerLcdTexture(
    rig.freezer.name,
    rig.freezer.model || 'ULT -80°C',
    rig.freezer.location || 'Bio-Bank',
    rig.occupiedCount,
    rig.totalCount,
  )
  if (!newTex) return
  trackTexture(bag, newTex)
  const mat = rig.lcdScreenMesh.material as THREE.MeshBasicMaterial
  const oldTex = mat.map
  mat.map = newTex
  mat.needsUpdate = true
  if (oldTex) {
    bag.textures.delete(oldTex)
    oldTex.dispose()
  }
}

/** 按需为当前抽出的冻存架生成各层抽屉前标签，避免初始加载生成百余张冗余 Canvas 纹理 */
export function ensureRackDrawerLabelsBuilt(rackRig: RackRig, bag: DisposableBag): void {
  if (rackRig.labelsBuilt) return
  rackRig.labelsBuilt = true

  for (const drawerRig of rackRig.drawers) {
    if (drawerRig.labelMesh) continue
    const dTex = createDrawerLabelTexture(
      drawerRig.drawer.name,
      drawerRig.boxes.length,
      drawerRig.occupiedCount,
      drawerRig.totalCount,
    )
    if (!dTex) continue

    bag.textures.add(dTex)
    const dLabelMat = new THREE.MeshBasicMaterial({ map: dTex })
    bag.materials.add(dLabelMat)
    const { width, height, frontZ } = drawerRig.labelAnchor
    const dLabelGeo = new THREE.PlaneGeometry(width * 0.72, height * 0.54)
    bag.geometries.add(dLabelGeo)

    const dLabel = new THREE.Mesh(dLabelGeo, dLabelMat)
    dLabel.position.set(-width * 0.06, height * 0.66, frontZ + 0.001)
    setUserData(dLabel, {
      kind: 'drawer',
      freezerId: rackRig.freezerId,
      shelfId: rackRig.shelfId,
      cabinetId: rackRig.cabinet.id,
      drawerId: drawerRig.drawer.id,
    })
    drawerRig.drawerGroup.add(dLabel)
    drawerRig.labelMesh = dLabel
  }
}

function buildBoxRig(
  freezerId: string,
  shelfId: string,
  cabinetId: string,
  drawerId: string,
  box: Freezer['shelves'][number]['cabinets'][number]['drawers'][number]['boxes'][number],
  restLocalPos: THREE.Vector3,
  boxWidth: number,
  boxHeight: number,
  boxDepth: number,
  assets: SharedFreezerAssets,
): BoxRig {
  const boxGroup = new THREE.Group()
  boxGroup.position.copy(restLocalPos)

  const boxUd: FreezerMeshUserData = {
    kind: 'box',
    freezerId,
    shelfId,
    cabinetId,
    drawerId,
    boxId: box.id,
  }

  // 合并后精细凹腔盒体（1 DrawCall）
  const baseH = boxHeight * 0.74
  const baseMesh = new THREE.Mesh(assets.unitCryoBoxBaseGeo, assets.boxBaseMat)
  baseMesh.scale.set(boxWidth, baseH, boxDepth)
  setUserData(baseMesh, boxUd)
  boxGroup.add(baseMesh)

  // 悬停选中高亮底托（仅在鼠标悬停该盒时显示）
  const selectionFrameMesh = new THREE.Mesh(assets.unitBoxGeo, assets.boxAccentHighlightMat)
  selectionFrameMesh.position.set(0, baseH + 0.002, 0)
  selectionFrameMesh.scale.set(boxWidth * 1.04, 0.003, boxDepth * 1.04)
  selectionFrameMesh.visible = false
  setUserData(selectionFrameMesh, boxUd)
  boxGroup.add(selectionFrameMesh)

  // 合并后卡扣翻盖 + 十字加强筋（1 DrawCall，原点精确对应后缘合页）
  const lidPivot = new THREE.Group()
  lidPivot.position.set(0, baseH, -boxDepth / 2)
  const lidH = boxHeight * 0.26
  const lidMesh = new THREE.Mesh(assets.unitCryoBoxLidGeo, assets.boxLidMat)
  lidMesh.scale.set(boxWidth, lidH, boxDepth)
  setUserData(lidMesh, boxUd)
  lidPivot.add(lidMesh)
  boxGroup.add(lidPivot)

  const occupiedCount = box.positions.reduce((acc, p) => (p.occupied ? acc + 1 : acc), 0)

  return {
    freezerId,
    shelfId,
    cabinetId,
    drawerId,
    box,
    boxGroup,
    lidPivot,
    labelMesh: null,
    overviewLabelMesh: null,
    selectionFrameMesh,
    restLocalPos: restLocalPos.clone(),
    boxWidth,
    boxHeight,
    boxDepth,
    flyProgress: 0,
    lidAngle: 0,
    hoverLift: 0,
    details: null,
    occupiedCount,
  }
}

function buildRackRig(
  freezerId: string,
  shelfId: string,
  cabinet: FreezerCabinet,
  rackCenterX: number,
  shelfBottomY: number,
  rackWidth: number,
  rackHeight: number,
  rackDepth: number,
  bag: DisposableBag,
  assets: SharedFreezerAssets,
  boxMap: Map<string, BoxRig>,
  drawerMap: Map<string, DrawerRig>,
): { rackRig: RackRig; rackPickObjects: THREE.Object3D[] } {
  const rackGroup = new THREE.Group()
  const restPos = new THREE.Vector3(rackCenterX, shelfBottomY + 0.008, 0.01)
  rackGroup.position.copy(restPos)
  const rackUd: FreezerMeshUserData = { kind: 'rack', freezerId, shelfId, cabinetId: cabinet.id }
  const rackPickObjects: THREE.Object3D[] = []

  const postT = 0.009
  // 独立划出顶部铭牌帽头区域 [headerBottomY, rackHeight]，保证铭牌与拉手绝对不遮挡最上层抽屉托盘
  const headerH = Math.min(0.044, Math.max(0.032, rackHeight * 0.135))
  const headerBottomY = rackHeight - headerH
  const drawerCount = Math.max(1, cabinet.drawers.length)
  const usableH = headerBottomY - 0.014
  const slotH = usableH / drawerCount

  // 1. 冻存架全部不锈钢立柱、侧护栏、顶底板与每层导轨滑槽合并为 1 个 Mesh
  const frameParts: PrimitivePartSpec[] = [
    { pos: [-rackWidth / 2 + postT / 2, rackHeight / 2, -rackDepth / 2 + postT / 2], scale: [postT, rackHeight, postT] },
    { pos: [rackWidth / 2 - postT / 2, rackHeight / 2, -rackDepth / 2 + postT / 2], scale: [postT, rackHeight, postT] },
    { pos: [-rackWidth / 2 + postT / 2, rackHeight / 2, rackDepth / 2 - postT / 2], scale: [postT, rackHeight, postT] },
    { pos: [rackWidth / 2 - postT / 2, rackHeight / 2, rackDepth / 2 - postT / 2], scale: [postT, rackHeight, postT] },
    { pos: [0, 0.004, 0], scale: [rackWidth, 0.008, rackDepth] },
    { pos: [0, rackHeight - 0.004, 0], scale: [rackWidth, 0.008, rackDepth] },
    // 顶帽与最上层抽屉之间的横梁隔离筋
    { pos: [0, headerBottomY, rackDepth / 2 - 0.004], scale: [rackWidth, 0.006, 0.008] },
  ]
  for (const sideX of [-rackWidth / 2 + 0.003, rackWidth / 2 - 0.003]) {
    for (const braceY of [rackHeight * 0.28, rackHeight * 0.68]) {
      frameParts.push({ pos: [sideX, braceY, 0], scale: [0.004, 0.01, rackDepth - postT * 2] })
    }
  }
  for (let dIdx = 0; dIdx < cabinet.drawers.length; dIdx++) {
    const drawerBaseY = usableH - (dIdx + 1) * slotH + 0.008
    for (const railX of [-rackWidth * 0.47, rackWidth * 0.47]) {
      frameParts.push({ pos: [railX, drawerBaseY + 0.004, 0], scale: [0.005, 0.007, rackDepth * 0.92] })
    }
  }
  const frameMesh = new THREE.Mesh(mergePartsToGeometry(frameParts, bag), assets.stainlessMat)
  setUserData(frameMesh, rackUd)
  rackGroup.add(frameMesh)
  rackPickObjects.push(frameMesh)

  // 2. 顶部铭牌框与顶置防干涉小提手严格限于 [headerBottomY, rackHeight]
  const badgePanelH = headerH - 0.008
  const badgeCenterY = headerBottomY + headerH * 0.52
  const frontParts: PrimitivePartSpec[] = [
    { pos: [0, badgeCenterY, rackDepth / 2 + 0.004], scale: [rackWidth * 0.94, badgePanelH, 0.007] },
    // 顶部上方提手横杆（上翘，完全不遮挡下方托盘）
    { pos: [0, rackHeight + 0.008, rackDepth / 2 - 0.025], scale: [rackWidth * 0.48, 0.008, 0.01] },
    { pos: [-rackWidth * 0.22, rackHeight + 0.002, rackDepth / 2 - 0.025], scale: [0.009, 0.014, 0.01] },
    { pos: [rackWidth * 0.22, rackHeight + 0.002, rackDepth / 2 - 0.025], scale: [0.009, 0.014, 0.01] },
  ]
  const frontChromeMesh = new THREE.Mesh(mergePartsToGeometry(frontParts, bag), assets.chromeMat)
  setUserData(frontChromeMesh, rackUd)
  rackGroup.add(frontChromeMesh)
  rackPickObjects.push(frontChromeMesh)

  const { occupied, total } = countCabinetOccupancy(cabinet)
  const rackTex = createRackLabelTexture(cabinet.name, occupied, total)
  let rackLabelMesh: THREE.Mesh | null = null
  const labelW = rackWidth * 0.86
  const labelH = badgePanelH * 0.82
  if (rackTex) {
    trackTexture(bag, rackTex)
    const labelMat = trackMaterial(bag, new THREE.MeshBasicMaterial({ map: rackTex }))
    const labelGeo = trackGeometry(bag, new THREE.PlaneGeometry(labelW, labelH))
    const labelPlane = new THREE.Mesh(labelGeo, labelMat)
    labelPlane.position.set(0, badgeCenterY, rackDepth / 2 + 0.0085)
    setUserData(labelPlane, rackUd)
    rackGroup.add(labelPlane)
    rackPickObjects.push(labelPlane)
    rackLabelMesh = labelPlane
  }

  // 架底状态 LED 指示条
  const ledMesh = new THREE.Mesh(assets.unitBoxGeo, assets.ledIdleMat)
  ledMesh.position.set(0, 0.006, rackDepth / 2 + 0.006)
  ledMesh.scale.set(rackWidth * 0.74, 0.004, 0.006)
  setUserData(ledMesh, rackUd)
  rackGroup.add(ledMesh)

  // 3. 双模式 LOD 容器：未抽出显示 2 个静态 InstancedMesh；抽出后显示精细抽屉与盒群
  const staticBoxesGroup = new THREE.Group()
  staticBoxesGroup.visible = true
  const detailedDrawersGroup = new THREE.Group()
  detailedDrawersGroup.visible = false

  const trayW = rackWidth * 0.91
  const trayD = rackDepth * 0.93
  const frontWallH = Math.min(slotH * 0.68, 0.032)
  const trayHeightEnvelope = Math.max(frontWallH, Math.min(slotH * 0.76, 0.03))

  const drawerRigs: DrawerRig[] = []
  const staticBoxInstances: Array<{ pos: THREE.Vector3; w: number; h: number; d: number }> = []
  const staticTrayInstances: THREE.Matrix4[] = []
  const dummy = new THREE.Object3D()

  for (let dIdx = 0; dIdx < cabinet.drawers.length; dIdx++) {
    const drawer = cabinet.drawers[dIdx]
    if (!drawer) continue

    const drawerBaseY = usableH - (dIdx + 1) * slotH + 0.008
    const drawerUd: FreezerMeshUserData = {
      kind: 'drawer',
      freezerId,
      shelfId,
      cabinetId: cabinet.id,
      drawerId: drawer.id,
    }

    // 记录静态托盘实例变换
    dummy.position.set(0, drawerBaseY, 0)
    dummy.rotation.set(0, 0, 0)
    dummy.scale.set(trayW, trayHeightEnvelope, trayD)
    dummy.updateMatrix()
    staticTrayInstances.push(dummy.matrix.clone())

    const drawerGroup = new THREE.Group()
    drawerGroup.position.set(0, drawerBaseY, 0)

    // 合并后的 U 型抽屉托盘（1 DrawCall）
    const trayMesh = new THREE.Mesh(assets.unitDrawerTrayGeo, assets.drawerTrayMat)
    trayMesh.scale.set(trayW, trayHeightEnvelope, trayD)
    setUserData(trayMesh, drawerUd)
    drawerGroup.add(trayMesh)

    const dLed = new THREE.Mesh(assets.unitBoxGeo, assets.drawerLedIdleMat)
    dLed.position.set(trayW * 0.38, frontWallH * 0.66, trayD / 2 + 0.001)
    dLed.scale.set(trayW * 0.12, frontWallH * 0.32, 0.003)
    setUserData(dLed, drawerUd)
    drawerGroup.add(dLed)

    let dOcc = 0
    let dTotal = 0
    for (const b of drawer.boxes) {
      dTotal += b.rows * b.cols
      for (const p of b.positions) {
        if (p.occupied) dOcc += 1
      }
    }

    const boxCount = Math.max(1, drawer.boxes.length)
    const maxBoxSpanW = trayW * 0.88
    const maxBoxSpanD = (trayD * 0.88) / boxCount
    const boxSide = Math.min(maxBoxSpanW, maxBoxSpanD * 0.92, 0.145)
    const boxH = Math.min(slotH * 0.78, 0.056)

    const boxRigs: BoxRig[] = []
    for (let bIdx = 0; bIdx < drawer.boxes.length; bIdx++) {
      const box = drawer.boxes[bIdx]
      if (!box) continue

      const stepD = (trayD * 0.88) / boxCount
      const boxZ = trayD * 0.43 - stepD * (bIdx + 0.5)
      const restLocalPos = new THREE.Vector3(0, 0.007, boxZ)

      staticBoxInstances.push({
        pos: new THREE.Vector3(0, drawerBaseY + 0.007, boxZ),
        w: boxSide,
        h: boxH,
        d: boxSide,
      })

      const boxRig = buildBoxRig(
        freezerId,
        shelfId,
        cabinet.id,
        drawer.id,
        box,
        restLocalPos,
        boxSide,
        boxH,
        boxSide,
        assets,
      )
      drawerGroup.add(boxRig.boxGroup)
      boxRigs.push(boxRig)
      boxMap.set(box.id, boxRig)
    }

    detailedDrawersGroup.add(drawerGroup)
    const drawerRig: DrawerRig = {
      drawer,
      drawerGroup,
      trayMesh,
      ledMesh: dLed,
      labelMesh: null,
      labelAnchor: { width: trayW, height: frontWallH, frontZ: trayD / 2 },
      trayHeight: trayHeightEnvelope,
      trayDepth: trayD,
      restY: drawerBaseY,
      restZ: 0,
      maxPullDistance: rackDepth * 0.96,
      pullOffset: 0,
      hoverOffset: 0,
      occupiedCount: dOcc,
      totalCount: dTotal,
      boxes: boxRigs,
    }
    drawerRigs.push(drawerRig)
    drawerMap.set(drawer.id, drawerRig)
  }

  // 构建静态代理实例化层（架未抽出时零冗余 DrawCall）
  if (staticTrayInstances.length > 0) {
    const staticTraysInst = new THREE.InstancedMesh(
      assets.unitDrawerTrayGeo,
      assets.drawerTrayMat,
      staticTrayInstances.length,
    )
    for (let i = 0; i < staticTrayInstances.length; i++) {
      staticTraysInst.setMatrixAt(i, staticTrayInstances[i]!)
    }
    staticTraysInst.instanceMatrix.needsUpdate = true
    setUserData(staticTraysInst, rackUd)
    staticBoxesGroup.add(staticTraysInst)
  }

  if (staticBoxInstances.length > 0) {
    const staticBodies = new THREE.InstancedMesh(
      assets.unitCryoBoxBaseGeo,
      assets.staticBoxBodyMat,
      staticBoxInstances.length,
    )
    const staticLids = new THREE.InstancedMesh(
      assets.unitCryoBoxLidGeo,
      assets.staticBoxLidMat,
      staticBoxInstances.length,
    )
    for (let i = 0; i < staticBoxInstances.length; i++) {
      const item = staticBoxInstances[i]!
      const baseH = item.h * 0.74
      const lidH = item.h * 0.26

      dummy.position.copy(item.pos)
      dummy.rotation.set(0, 0, 0)
      dummy.scale.set(item.w, baseH, item.d)
      dummy.updateMatrix()
      staticBodies.setMatrixAt(i, dummy.matrix)

      dummy.position.set(item.pos.x, item.pos.y + baseH, item.pos.z - item.d / 2)
      dummy.scale.set(item.w, lidH, item.d)
      dummy.updateMatrix()
      staticLids.setMatrixAt(i, dummy.matrix)
    }
    staticBodies.instanceMatrix.needsUpdate = true
    staticLids.instanceMatrix.needsUpdate = true
    setUserData(staticBodies, rackUd)
    setUserData(staticLids, rackUd)
    staticBoxesGroup.add(staticBodies)
    staticBoxesGroup.add(staticLids)
    rackPickObjects.push(staticBodies)
  }

  rackGroup.add(staticBoxesGroup)
  rackGroup.add(detailedDrawersGroup)

  return {
    rackRig: {
      freezerId,
      shelfId,
      cabinet,
      rackGroup,
      staticBoxesGroup,
      detailedDrawersGroup,
      ledMesh,
      rackLabelMesh,
      rackLabelDim: { width: labelW, height: labelH },
      headerBottomY,
      labelsBuilt: false,
      restPos,
      rackDepth,
      maxPullDistance: rackDepth * 0.72,
      pullProgress: 0,
      drawers: drawerRigs,
    },
    rackPickObjects,
  }
}

/** 构建单台超低温冰箱完整机械拓扑树（含内部剔除组与阶段拾取列表） */
export function buildFreezerUnit(
  freezer: Freezer,
  _recordMap: Map<string, StrainRecord>,
  bag: DisposableBag,
  sharedAssets?: SharedFreezerAssets,
): FreezerRig {
  const assets = sharedAssets ?? createSharedFreezerAssets(bag)
  const rootGroup = new THREE.Group()
  const interiorGroup = new THREE.Group()
  interiorGroup.visible = false
  rootGroup.add(interiorGroup)

  const { occupied, total } = countFreezerOccupancy(freezer)

  const { shellPickObjects: bodyPickObjects } = buildOuterCabinetBody(freezer.id, rootGroup, assets, bag)
  const { doorPivot, handleLeverPivot, doorPickObjects } = buildOuterDoor(
    freezer,
    occupied,
    total,
    bag,
    assets,
  )
  rootGroup.add(doorPivot)
  const lcdScreenMesh =
    (doorPickObjects.find(
      (obj) => obj instanceof THREE.Mesh && obj.geometry instanceof THREE.PlaneGeometry,
    ) as THREE.Mesh | undefined) ?? null

  const shellPickObjects = [...bodyPickObjects, ...doorPickObjects]
  const rackPickObjects: THREE.Object3D[] = []

  const shelfCount = Math.max(1, freezer.shelves.length)
  const dividerT = FREEZER_DIMS.dividerThickness
  const shelfHeight = (INNER_HEIGHT - dividerT * (shelfCount - 1)) / shelfCount

  const shelfRigs: ShelfRig[] = []
  const rackMap = new Map<string, RackRig>()
  const drawerMap = new Map<string, DrawerRig>()
  const boxMap = new Map<string, BoxRig>()

  const dividerParts: PrimitivePartSpec[] = []
  const lipParts: PrimitivePartSpec[] = []

  for (let sIdx = 0; sIdx < freezer.shelves.length; sIdx++) {
    const shelf = freezer.shelves[sIdx]
    if (!shelf) continue

    const shelfBottomY = CAVITY_TOP - (sIdx + 1) * shelfHeight - sIdx * dividerT

    if (sIdx < freezer.shelves.length - 1) {
      dividerParts.push({
        pos: [0, shelfBottomY - dividerT / 2, 0.02],
        scale: [INNER_WIDTH, dividerT, INNER_DEPTH],
      })
      lipParts.push({
        pos: [0, shelfBottomY - dividerT / 2, 0.02 + INNER_DEPTH / 2],
        scale: [INNER_WIDTH, dividerT * 1.15, 0.008],
      })
    }

    // 独立绝热内门（四边框合并为 1 个几何体 + 亚克力视窗 + 扣手 + 层标）
    const innerDoorPivot = new THREE.Group()
    innerDoorPivot.position.set(-INNER_WIDTH / 2 + 0.01, shelfBottomY, INNER_DEPTH / 2 + 0.01)
    const idW = INNER_WIDTH - 0.02
    const idH = shelfHeight - 0.01
    const frameT = 0.022
    const innerUd: FreezerMeshUserData = { kind: 'door', freezerId: freezer.id }

    const windowGlass = new THREE.Mesh(assets.unitBoxGeo, assets.innerDoorMat)
    windowGlass.position.set(idW / 2, idH / 2, 0.006)
    windowGlass.scale.set(idW - frameT * 2, idH - frameT * 2, 0.008)
    setUserData(windowGlass, innerUd)
    innerDoorPivot.add(windowGlass)

    const idFrames: PrimitivePartSpec[] = [
      { pos: [idW / 2, idH - frameT / 2, 0.006], scale: [idW, frameT, 0.014] },
      { pos: [idW / 2, frameT / 2, 0.006], scale: [idW, frameT, 0.014] },
      { pos: [frameT / 2, idH / 2, 0.006], scale: [frameT, idH, 0.014] },
      { pos: [idW - frameT / 2, idH / 2, 0.006], scale: [frameT, idH, 0.014] },
    ]
    const idFrameMesh = new THREE.Mesh(mergePartsToGeometry(idFrames, bag), assets.shellWhiteMat)
    setUserData(idFrameMesh, innerUd)
    innerDoorPivot.add(idFrameMesh)

    const badgeTex = createInnerDoorBadgeTexture(`L${sIdx + 1}`)
    if (badgeTex) {
      trackTexture(bag, badgeTex)
      const badgeMat = trackMaterial(bag, new THREE.MeshBasicMaterial({ map: badgeTex }))
      const badgeGeo = trackGeometry(bag, new THREE.PlaneGeometry(0.072, 0.036))
      const badgeMesh = new THREE.Mesh(badgeGeo, badgeMat)
      badgeMesh.position.set(0.068, idH - 0.042, 0.015)
      setUserData(badgeMesh, innerUd)
      innerDoorPivot.add(badgeMesh)
    }

    // 绝热内门左双小铰链销 + 右旋转拨锁扣手（合批为 1 Mesh）
    const idHardwareParts: PrimitivePartSpec[] = [
      { kind: 'cylinder', pos: [0.004, idH * 0.22, 0.012], scale: [0.01, 0.036, 0.01], segments: 8 },
      { kind: 'cylinder', pos: [0.004, idH * 0.78, 0.012], scale: [0.01, 0.036, 0.01], segments: 8 },
      { pos: [idW - 0.024, idH / 2, 0.016], scale: [0.022, Math.min(0.085, idH * 0.42), 0.014] },
      { pos: [idW - 0.034, idH / 2, 0.024], scale: [0.032, 0.018, 0.008] },
    ]
    const innerLatch = new THREE.Mesh(mergePartsToGeometry(idHardwareParts, bag), assets.chromeMat)
    setUserData(innerLatch, innerUd)
    innerDoorPivot.add(innerLatch)

    interiorGroup.add(innerDoorPivot)

    const cabCount = Math.max(1, shelf.cabinets.length)
    const slotW = INNER_WIDTH / cabCount
    const rackW = Math.min(0.18, slotW * 0.88)
    const rackH = shelfHeight * 0.92
    const rackD = INNER_DEPTH * 0.88
    const rackRigs: RackRig[] = []

    for (let cIdx = 0; cIdx < shelf.cabinets.length; cIdx++) {
      const cabinet = shelf.cabinets[cIdx]
      if (!cabinet) continue

      const rackCenterX = -INNER_WIDTH / 2 + slotW * (cIdx + 0.5)
      const { rackRig, rackPickObjects: cabPicks } = buildRackRig(
        freezer.id,
        shelf.id,
        cabinet,
        rackCenterX,
        shelfBottomY,
        rackW,
        rackH,
        rackD,
        bag,
        assets,
        boxMap,
        drawerMap,
      )
      interiorGroup.add(rackRig.rackGroup)
      rackRigs.push(rackRig)
      rackMap.set(`${shelf.id}::${cabinet.id}`, rackRig)
      for (const obj of cabPicks) {
        rackPickObjects.push(obj)
      }
    }

    shelfRigs.push({
      shelf,
      innerDoorPivot,
      innerDoorAngle: 0,
      racks: rackRigs,
    })
  }

  // 所有层间不锈钢隔板合并为 1 个 Mesh + 卷边 1 个 Mesh
  if (dividerParts.length > 0) {
    const divMesh = new THREE.Mesh(mergePartsToGeometry(dividerParts, bag), assets.stainlessMat)
    setUserData(divMesh, { kind: 'freezer', freezerId: freezer.id })
    interiorGroup.add(divMesh)
  }
  if (lipParts.length > 0) {
    const lipMesh = new THREE.Mesh(mergePartsToGeometry(lipParts, bag), assets.chromeMat)
    setUserData(lipMesh, { kind: 'freezer', freezerId: freezer.id })
    interiorGroup.add(lipMesh)
  }

  return {
    freezer,
    rootGroup,
    interiorGroup,
    doorPivot,
    handleLeverPivot,
    lcdScreenMesh,
    shellPickObjects,
    rackPickObjects,
    doorAngle: 0,
    shelves: shelfRigs,
    rackMap,
    drawerMap,
    boxMap,
    occupiedCount: occupied,
    totalCount: total,
  }
}
