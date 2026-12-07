/**
 * 3D 超低温冰箱纯代码工业建模总装、双模式 LOD 与资源生命周期管理
 * - 严格基于真实 Freezer -> Shelf -> Cabinet -> Drawer -> Box -> Position 拓扑构建；
 * - 未抽出架使用 2 个 InstancedMesh 渲染全部盒体与盒盖；抽出时切换精细合并抽屉组并按需懒建标签；
 * - 关门后通过 interiorGroup.visible = false 剔除全部内部几何绘制，保证极高渲染帧率。
 */
import * as THREE from 'three'
import type {
  Freezer,
  FreezerBox,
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
  releaseBoxOverviewLabels,
  releaseEmptyBayLabel,
  releasePhysicalBoxLabels,
  updateBoxHighlightRing,
  updateBoxHoverGhostTube,
} from './boxDetailBuilder'
import {
  createTubeBodyGeometry,
  createTubeCapGeometry,
  createUnitCryoBoxBaseGeometry,
  createUnitCryoBoxLidGeometry,
  createUnitDrawerTrayGeometry,
  createUnitEmptyBayMarkerGeometry,
  mergePartsToGeometry,
  type PrimitivePartSpec,
} from './geometryMergeUtils'
import {
  createBrushedMetalRoughnessMap,
  createContactShadowTexture,
  createDrawerLabelTexture,
  createEmptyBaySlotTexture,
  createFreezerLcdTexture,
  createInnerDoorBadgeTexture,
  createPowderCoatBumpMap,
  createRackLabelTexture,
} from './textureFactory'
import type { Freezer3DSceneStats } from './types'
import { getFreezerOccupancySummary } from '../../../stores/strain/freezerStats'

export {
  FREEZER_DIMS,
  ensureBoxDetailsBuilt,
  ensureBoxOverviewLabelBuilt,
  releaseBoxDetails,
  releaseBoxOverviewLabels,
  releaseEmptyBayLabel,
  releasePhysicalBoxLabels,
  updateBoxHighlightRing,
  updateBoxHoverGhostTube,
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

export type FreezerSurfaceMaterial = THREE.MeshStandardMaterial | THREE.MeshLambertMaterial

export interface SharedFreezerAssetOptions {
  useLightweightMaterials?: boolean
  enableSurfaceMaps?: boolean
  enableContactShadowDecal?: boolean
}

interface SurfaceMatParams {
  color: THREE.ColorRepresentation
  emissive?: THREE.ColorRepresentation
  emissiveIntensity?: number
  roughness?: number
  metalness?: number
  transparent?: boolean
  opacity?: number
  depthWrite?: boolean
  bumpMap?: THREE.Texture
  bumpScale?: number
  roughnessMap?: THREE.Texture
}

function createSurfaceMaterial(
  useLight: boolean,
  params: SurfaceMatParams,
): FreezerSurfaceMaterial {
  if (useLight) {
    return new THREE.MeshLambertMaterial({
      color: params.color,
      ...(params.emissive !== undefined ? { emissive: params.emissive } : {}),
      ...(params.emissiveIntensity !== undefined ? { emissiveIntensity: params.emissiveIntensity } : {}),
      ...(params.transparent !== undefined ? { transparent: params.transparent } : {}),
      ...(params.opacity !== undefined ? { opacity: params.opacity } : {}),
      ...(params.depthWrite !== undefined ? { depthWrite: params.depthWrite } : {}),
    })
  }
  return new THREE.MeshStandardMaterial(params)
}

/** 跨冰箱共享的基础几何体与材质模板（降低 DrawCall 与显存） */
export interface SharedFreezerAssets {
  unitBoxGeo: THREE.BoxGeometry
  unitCylinderGeo: THREE.CylinderGeometry
  unitCryoBoxBaseGeo: THREE.BufferGeometry
  unitCryoBoxLidGeo: THREE.BufferGeometry
  unitDrawerTrayGeo: THREE.BufferGeometry
  unitEmptyBayMarkerGeo: THREE.BufferGeometry
  tubeBodyGeo: THREE.BufferGeometry
  tubeLiquidGeo: THREE.CylinderGeometry
  tubeCapGeo: THREE.BufferGeometry
  emptySlotGeo: THREE.RingGeometry
  emptySlotBottomGeo: THREE.CircleGeometry
  highlightRingGeo: THREE.RingGeometry
  locateHighlightRingGeo: THREE.RingGeometry
  shellWhiteMat: FreezerSurfaceMaterial
  darkFrameMat: FreezerSurfaceMaterial
  gasketMat: FreezerSurfaceMaterial
  rubberMat: FreezerSurfaceMaterial
  stainlessMat: FreezerSurfaceMaterial
  chromeMat: FreezerSurfaceMaterial
  brassLockMat: FreezerSurfaceMaterial
  ledStripMat: FreezerSurfaceMaterial
  ledIdleMat: FreezerSurfaceMaterial
  ledActiveMat: FreezerSurfaceMaterial
  rackEmptyLedMat: FreezerSurfaceMaterial
  drawerLedIdleMat: FreezerSurfaceMaterial
  drawerLedActiveMat: FreezerSurfaceMaterial
  innerDoorMat: FreezerSurfaceMaterial
  drawerTrayMat: FreezerSurfaceMaterial
  boxBaseMat: FreezerSurfaceMaterial
  boxWallMat: FreezerSurfaceMaterial
  staticBoxBodyMat: FreezerSurfaceMaterial
  staticBoxLidMat: FreezerSurfaceMaterial
  boxLidMat: FreezerSurfaceMaterial
  boxAccentHighlightMat: THREE.MeshBasicMaterial
  tubeBodyMat: FreezerSurfaceMaterial
  tubeLiquidMat: FreezerSurfaceMaterial
  tubeCapInstanceMat: FreezerSurfaceMaterial
  ghostTubeBodyMat: FreezerSurfaceMaterial
  ghostTubeCapMat: FreezerSurfaceMaterial
  emptySlotMat: FreezerSurfaceMaterial
  emptySlotBottomMat: FreezerSurfaceMaterial
  emptyBayMat: FreezerSurfaceMaterial
  emptyBayHoverMat: THREE.MeshBasicMaterial
  invisibleHitMat: THREE.MeshBasicMaterial
  highlightRingMat: THREE.MeshBasicMaterial
  gridDividerMat: FreezerSurfaceMaterial
  contactShadowMat: THREE.MeshBasicMaterial | null
}

export function createSharedFreezerAssets(
  bag: DisposableBag,
  options: SharedFreezerAssetOptions = {},
): SharedFreezerAssets {
  const useLight = Boolean(options.useLightweightMaterials)
  const enableSurfaceMaps = options.enableSurfaceMaps !== false
  const enableContactShadowDecal = Boolean(options.enableContactShadowDecal)

  const unitBoxGeo = trackGeometry(bag, new THREE.BoxGeometry(1, 1, 1))
  const unitCylinderGeo = trackGeometry(bag, new THREE.CylinderGeometry(0.5, 0.5, 1, 12))
  const unitCryoBoxBaseGeo = createUnitCryoBoxBaseGeometry(bag)
  const unitCryoBoxLidGeo = createUnitCryoBoxLidGeometry(bag)
  const unitDrawerTrayGeo = createUnitDrawerTrayGeometry(bag)
  const unitEmptyBayMarkerGeo = createUnitEmptyBayMarkerGeometry(bag)
  const tubeBodyGeo = createTubeBodyGeometry(bag)
  const tubeLiquidGeo = trackGeometry(bag, new THREE.CylinderGeometry(0.27, 0.21, 0.42, 10))
  const tubeCapGeo = createTubeCapGeometry(bag)
  const emptySlotGeo = trackGeometry(bag, new THREE.RingGeometry(0.22, 0.38, 14))
  emptySlotGeo.rotateX(-Math.PI / 2)
  const emptySlotBottomGeo = trackGeometry(bag, new THREE.CircleGeometry(0.32, 14))
  emptySlotBottomGeo.rotateX(-Math.PI / 2)
  const highlightRingGeo = trackGeometry(bag, new THREE.RingGeometry(0.42, 0.56, 20))
  highlightRingGeo.rotateX(-Math.PI / 2)
  const locateHighlightRingGeo = trackGeometry(bag, new THREE.RingGeometry(0.38, 0.60, 28))
  locateHighlightRingGeo.rotateX(-Math.PI / 2)

  const brushedRoughnessMap = enableSurfaceMaps && !useLight ? createBrushedMetalRoughnessMap() : null
  if (brushedRoughnessMap) {
    trackTexture(bag, brushedRoughnessMap)
  }
  const powderBumpMap = enableSurfaceMaps && !useLight ? createPowderCoatBumpMap() : null
  if (powderBumpMap) {
    trackTexture(bag, powderBumpMap)
  }

  let contactShadowMat: THREE.MeshBasicMaterial | null = null
  if (enableContactShadowDecal) {
    const shadowTex = createContactShadowTexture()
    if (shadowTex) {
      trackTexture(bag, shadowTex)
      contactShadowMat = trackMaterial(
        bag,
        new THREE.MeshBasicMaterial({
          map: shadowTex,
          transparent: true,
          depthWrite: false,
          toneMapped: false,
        }),
      )
    } else {
      contactShadowMat = trackMaterial(
        bag,
        new THREE.MeshBasicMaterial({
          color: '#0f172a',
          transparent: true,
          opacity: 0.18,
          depthWrite: false,
          toneMapped: false,
        }),
      )
    }
  }

  return {
    unitBoxGeo,
    unitCylinderGeo,
    unitCryoBoxBaseGeo,
    unitCryoBoxLidGeo,
    unitDrawerTrayGeo,
    unitEmptyBayMarkerGeo,
    tubeBodyGeo,
    tubeLiquidGeo,
    tubeCapGeo,
    emptySlotGeo,
    emptySlotBottomGeo,
    highlightRingGeo,
    locateHighlightRingGeo,
    shellWhiteMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#f8fafc',
        roughness: 0.3,
        metalness: 0.14,
        ...(powderBumpMap ? { bumpMap: powderBumpMap, bumpScale: 0.0007 } : {}),
      }),
    ),
    darkFrameMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#1e293b', roughness: 0.5, metalness: 0.28 }),
    ),
    gasketMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#0f172a', roughness: 0.78, metalness: 0.05 }),
    ),
    rubberMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#111827', roughness: 0.85, metalness: 0.04 }),
    ),
    stainlessMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#d4dce6',
        roughness: 0.36,
        metalness: 0.82,
        ...(brushedRoughnessMap ? { roughnessMap: brushedRoughnessMap } : {}),
      }),
    ),
    chromeMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#e8eef5', roughness: 0.14, metalness: 0.92 }),
    ),
    brassLockMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#d97706', roughness: 0.26, metalness: 0.85 }),
    ),
    ledStripMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#e0f2fe',
        emissive: '#bae6fd',
        emissiveIntensity: 0.9,
        roughness: 0.2,
      }),
    ),
    ledIdleMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#0284c7',
        emissive: '#0284c7',
        emissiveIntensity: 0.45,
        roughness: 0.2,
      }),
    ),
    ledActiveMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#10b981',
        emissive: '#10b981',
        emissiveIntensity: 0.85,
        roughness: 0.2,
      }),
    ),
    rackEmptyLedMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#334155',
        emissive: '#1e293b',
        emissiveIntensity: 0.15,
        roughness: 0.4,
      }),
    ),
    drawerLedIdleMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#38bdf8',
        emissive: '#38bdf8',
        emissiveIntensity: 0.25,
        roughness: 0.25,
      }),
    ),
    drawerLedActiveMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#10b981',
        emissive: '#10b981',
        emissiveIntensity: 0.85,
        roughness: 0.25,
      }),
    ),
    innerDoorMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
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
      createSurfaceMaterial(useLight, {
        color: '#94a3b8',
        roughness: 0.42,
        metalness: 0.72,
        ...(brushedRoughnessMap ? { roughnessMap: brushedRoughnessMap } : {}),
      }),
    ),
    boxBaseMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#ffffff',
        emissive: '#e2e8f0',
        emissiveIntensity: 0.14,
        roughness: 0.3,
        metalness: 0.02,
      }),
    ),
    boxWallMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#e2e8f0', roughness: 0.34, metalness: 0.06 }),
    ),
    staticBoxBodyMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#ffffff',
        emissive: '#e2e8f0',
        emissiveIntensity: 0.14,
        roughness: 0.3,
        metalness: 0.02,
      }),
    ),
    staticBoxLidMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#0284c7',
        emissive: '#0369a1',
        emissiveIntensity: 0.25,
        roughness: 0.18,
        metalness: 0.05,
        transparent: true,
        opacity: 0.88,
      }),
    ),
    boxLidMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#0ea5e9',
        emissive: '#0284c7',
        emissiveIntensity: 0.16,
        roughness: 0.14,
        metalness: 0.05,
        transparent: true,
        opacity: 0.62,
        depthWrite: false,
      }),
    ),
    boxAccentHighlightMat: trackMaterial(
      bag,
      new THREE.MeshBasicMaterial({ color: '#0ea5e9', transparent: true, opacity: 0.9 }),
    ),
    tubeBodyMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#e2e8f0',
        roughness: 0.2,
        metalness: 0.06,
        transparent: true,
        opacity: 0.76,
      }),
    ),
    tubeLiquidMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#bae6fd',
        roughness: 0.15,
        metalness: 0.02,
        transparent: true,
        opacity: 0.85,
      }),
    ),
    tubeCapInstanceMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#ffffff', roughness: 0.28, metalness: 0.15 }),
    ),
    ghostTubeBodyMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#7dd3fc',
        emissive: '#38bdf8',
        emissiveIntensity: 0.28,
        roughness: 0.24,
        metalness: 0.08,
        transparent: true,
        opacity: 0.42,
        depthWrite: false,
      }),
    ),
    ghostTubeCapMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#0ea5e9',
        emissive: '#38bdf8',
        emissiveIntensity: 0.45,
        roughness: 0.22,
        metalness: 0.12,
        transparent: true,
        opacity: 0.62,
        depthWrite: false,
      }),
    ),
    emptySlotMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#94a3b8',
        roughness: 0.6,
        metalness: 0.1,
        transparent: true,
        opacity: 0.72,
      }),
    ),
    emptySlotBottomMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#cbd5e1',
        roughness: 0.72,
        metalness: 0.05,
        transparent: true,
        opacity: 0.45,
      }),
    ),
    emptyBayMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, {
        color: '#94a3b8',
        roughness: 0.52,
        metalness: 0.25,
      }),
    ),
    emptyBayHoverMat: trackMaterial(
      bag,
      new THREE.MeshBasicMaterial({
        color: '#38bdf8',
        transparent: true,
        opacity: 0.88,
        side: THREE.DoubleSide,
      }),
    ),
    invisibleHitMat: trackMaterial(
      bag,
      new THREE.MeshBasicMaterial({
        transparent: true,
        opacity: 0,
        depthWrite: false,
        colorWrite: false,
      }),
    ),
    highlightRingMat: trackMaterial(
      bag,
      new THREE.MeshBasicMaterial({
        color: '#ff6b00',
        transparent: true,
        opacity: 0.96,
        toneMapped: false,
        side: THREE.DoubleSide,
      }),
    ),
    gridDividerMat: trackMaterial(
      bag,
      createSurfaceMaterial(useLight, { color: '#cbd5e1', roughness: 0.5, metalness: 0.06 }),
    ),
    contactShadowMat,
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
  emptySlotBottomMesh: THREE.InstancedMesh | null
  emptySlotHitMesh: THREE.InstancedMesh | null
  hoverGhostTubeGroup: THREE.Group | null
  hoveredEmptySlotLabel: string | null
  gridLinesMesh: THREE.InstancedMesh | null
  rulerDisposables: Array<{ dispose: () => void }>
  highlightRing: THREE.Mesh
  highlightRingsMesh: THREE.InstancedMesh | null
  highlightedSlotIndices: number[]
  highlightedTubeIndices: number[]
  highlightPulseActive: boolean
  dropAnimProgress: number
  tubeBaseMatrices: THREE.Matrix4[]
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
  box: FreezerBox
  boxGroup: THREE.Group
  physicalGroup: THREE.Group
  emptyBayGroup: THREE.Group
  hasStoredSamples: boolean
  lidPivot: THREE.Group
  labelMesh: THREE.Mesh | null
  overviewLabelMesh: THREE.Mesh | null
  emptyBayLabelMesh: THREE.Mesh | null
  emptyBayHoverMesh: THREE.Mesh | null
  overviewLabelDisposables: Array<{ dispose: () => void }>
  emptyBayLabelDisposables: Array<{ dispose: () => void }>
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
  hitProxyMesh: THREE.Mesh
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
  hitProxyMesh: THREE.Mesh
  staticBoxesGroup: THREE.Group
  detailedDrawersGroup: THREE.Group
  ledMesh: THREE.Mesh
  rackLabelMesh: THREE.Mesh | null
  rackLabelDim: { width: number; height: number }
  headerBottomY: number
  labelsBuilt: boolean
  drawersBuilt: boolean
  detailBag: DisposableBag
  slotH: number
  usableH: number
  rackWidth: number
  trayW: number
  trayD: number
  trayHeightEnvelope: number
  restPos: THREE.Vector3
  rackDepth: number
  maxPullDistance: number
  pullProgress: number
  drawers: DrawerRig[]
  _drawerMapRef?: Map<string, DrawerRig>
  _boxMapRef?: Map<string, BoxRig>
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
  interiorBuilt: boolean
  interiorBag: DisposableBag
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
  sampleCount: number
  usedBoxCount: number
  totalBoxCount: number
}

/** 判断冻存盒是否物理实体存在于冻存架上（有样本或强制激活展示） */
export function isBoxPhysicallyPresent(box: FreezerBox, forceActive = false): boolean {
  return box.positions.some((p) => p.occupied) || forceActive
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

function countFreezerOccupancy(freezer: Freezer): {
  occupied: number
  total: number
  sampleCount: number
  usedBoxes: number
  totalBoxes: number
} {
  const summary = getFreezerOccupancySummary(freezer)
  return {
    occupied: summary.occupiedSlots,
    total: summary.totalSlots,
    sampleCount: summary.sampleCount,
    usedBoxes: summary.usedBoxes,
    totalBoxes: summary.totalBoxes,
  }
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

function buildEmptyBayLabelOnRig(boxRig: BoxRig): void {
  if (boxRig.emptyBayLabelMesh) return
  const emptyTex = createEmptyBaySlotTexture(boxRig.box.name)
  if (!emptyTex) return

  const maxW = boxRig.boxWidth * 0.78
  const maxD = boxRig.boxDepth * 0.78
  const labelW = Math.min(maxW, maxD * 1.6)
  const labelD = labelW / 1.6
  const geo = new THREE.PlaneGeometry(labelW, labelD)
  const mat = new THREE.MeshBasicMaterial({
    map: emptyTex,
    transparent: true,
    depthWrite: false,
    toneMapped: false,
    polygonOffset: true,
    polygonOffsetFactor: -1,
    polygonOffsetUnits: -1,
  })
  const mesh = new THREE.Mesh(geo, mat)
  mesh.rotation.x = -Math.PI / 2
  mesh.position.set(0, 0.004, 0)
  setUserData(mesh, {
    kind: 'box',
    freezerId: boxRig.freezerId,
    shelfId: boxRig.shelfId,
    cabinetId: boxRig.cabinetId,
    drawerId: boxRig.drawerId,
    boxId: boxRig.box.id,
  })
  boxRig.emptyBayGroup.add(mesh)
  boxRig.emptyBayLabelMesh = mesh
  boxRig.emptyBayLabelDisposables.push(emptyTex, geo, mat)
}

/** 按需确保空盒位占位贴纸已生成（幂等，已有则直接跳过） */
export function ensureEmptyBayLabelBuilt(boxRig: BoxRig): void {
  buildEmptyBayLabelOnRig(boxRig)
}

/** 原地刷新冻存盒侧标、顶面简标与空位标记（改名后无闪烁更新） */
export function refreshBoxLabelTextures(
  boxRig: BoxRig,
  bag: DisposableBag,
): void {
  const hadEmptyBayLabel = Boolean(boxRig.emptyBayLabelMesh)
  const hadPhysicalLabel = Boolean(boxRig.labelMesh || boxRig.overviewLabelMesh)
  releaseBoxOverviewLabels(boxRig)
  if (boxRig.hasStoredSamples || boxRig.physicalGroup.visible || hadPhysicalLabel) {
    ensureBoxOverviewLabelBuilt(boxRig, bag)
  } else if (hadEmptyBayLabel) {
    buildEmptyBayLabelOnRig(boxRig)
  }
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
    {
      sampleCount: rig.sampleCount,
      usedBoxes: rig.usedBoxCount,
      totalBoxes: rig.totalBoxCount,
    },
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
export function ensureRackDrawerLabelsBuilt(
  rackRig: RackRig,
  bag: DisposableBag = rackRig.detailBag,
): void {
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

    trackTexture(bag, dTex)
    trackTexture(rackRig.detailBag, dTex)
    const dLabelMat = new THREE.MeshBasicMaterial({
      map: dTex,
      toneMapped: false,
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1,
    })
    trackMaterial(bag, dLabelMat)
    trackMaterial(rackRig.detailBag, dLabelMat)
    const { width, height, frontZ } = drawerRig.labelAnchor
    const texImg = dTex.image as { width?: number; height?: number } | undefined
    const texAspect =
      texImg?.width && texImg?.height && texImg.height > 0 ? texImg.width / texImg.height : 256 / 72
    const maxLabelW = width * 0.72
    const maxLabelH = height * 0.42
    const dLabelW = Math.min(maxLabelW, maxLabelH * texAspect)
    const dLabelH = dLabelW / texAspect
    const dLabelGeo = new THREE.PlaneGeometry(dLabelW, dLabelH)
    trackGeometry(bag, dLabelGeo)
    trackGeometry(rackRig.detailBag, dLabelGeo)

    const dLabel = new THREE.Mesh(dLabelGeo, dLabelMat)
    // 贴合抽屉前板上部的平整铭牌区，纵向与下部凹槽拉手错位分层且右侧避让 LED 灯
    dLabel.position.set(-width * 0.08, height * 0.7, frontZ + 0.0045)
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

/** 三级按需：为拉出抽屉内的有样本盒（或激活盒）构建侧/顶标，为空盒位贴轻量化空位标记 */
export function ensureDrawerBoxLabelsBuilt(
  drawerRig: DrawerRig,
  bag: DisposableBag,
  activeBoxId: string | null = null,
): void {
  for (const boxRig of drawerRig.boxes) {
    if (boxRig.hasStoredSamples || boxRig.box.id === activeBoxId) {
      ensureBoxOverviewLabelBuilt(boxRig, bag)
    } else if (!boxRig.emptyBayLabelMesh) {
      buildEmptyBayLabelOnRig(boxRig)
    }
  }
}

/** 对称释放抽屉内全部冻存盒的概览标签与空位标记 */
export function releaseDrawerBoxLabels(drawerRig: DrawerRig): void {
  for (const boxRig of drawerRig.boxes) {
    releaseBoxOverviewLabels(boxRig)
  }
}

function buildBoxRig(
  freezerId: string,
  shelfId: string,
  cabinetId: string,
  drawerId: string,
  box: FreezerBox,
  restLocalPos: THREE.Vector3,
  boxWidth: number,
  boxHeight: number,
  boxDepth: number,
  assets: SharedFreezerAssets,
  bag: DisposableBag,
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

  const occupiedCount = box.positions.reduce((acc, p) => (p.occupied ? acc + 1 : acc), 0)
  const hasStoredSamples = occupiedCount > 0

  // 实体盒组（仅在有样本或激活开盒时显示）
  const physicalGroup = new THREE.Group()
  physicalGroup.visible = hasStoredSamples

  // 合并后精细凹腔盒体（1 DrawCall）
  const baseH = boxHeight * 0.74
  const baseMesh = new THREE.Mesh(assets.unitCryoBoxBaseGeo, assets.boxBaseMat)
  baseMesh.scale.set(boxWidth, baseH, boxDepth)
  setUserData(baseMesh, boxUd)
  physicalGroup.add(baseMesh)

  // 悬停选中高亮底托（仅在鼠标悬停该盒时显示）
  const selectionFrameMesh = new THREE.Mesh(assets.unitBoxGeo, assets.boxAccentHighlightMat)
  selectionFrameMesh.position.set(0, baseH + 0.002, 0)
  selectionFrameMesh.scale.set(boxWidth * 1.04, 0.003, boxDepth * 1.04)
  selectionFrameMesh.visible = false
  setUserData(selectionFrameMesh, boxUd)
  physicalGroup.add(selectionFrameMesh)

  // 合并后卡扣翻盖 + 十字加强筋（1 DrawCall，原点精确对应后缘合页）
  const lidPivot = new THREE.Group()
  lidPivot.position.set(0, baseH, -boxDepth / 2)
  const lidH = boxHeight * 0.26
  const lidMesh = new THREE.Mesh(assets.unitCryoBoxLidGeo, assets.boxLidMat)
  lidMesh.scale.set(boxWidth, lidH, boxDepth)
  setUserData(lidMesh, boxUd)
  lidPivot.add(lidMesh)
  physicalGroup.add(lidPivot)
  boxGroup.add(physicalGroup)

  // 空盒位占位组（含四角定位标、隐形点击拾取底垫与悬停高亮面）
  const emptyBayGroup = new THREE.Group()
  emptyBayGroup.visible = !hasStoredSamples

  const markerMesh = new THREE.Mesh(assets.unitEmptyBayMarkerGeo, assets.emptyBayMat)
  markerMesh.position.set(0, 0.0005, 0)
  markerMesh.scale.set(boxWidth, 1, boxDepth)
  setUserData(markerMesh, boxUd)
  emptyBayGroup.add(markerMesh)

  const hitPad = new THREE.Mesh(assets.unitBoxGeo, assets.invisibleHitMat)
  hitPad.position.set(0, boxHeight * 0.325, 0)
  hitPad.scale.set(boxWidth * 1.04, boxHeight * 0.65, boxDepth * 1.04)
  setUserData(hitPad, boxUd)
  emptyBayGroup.add(hitPad)

  const hoverGeo = trackGeometry(bag, new THREE.PlaneGeometry(boxWidth * 0.96, boxDepth * 0.96))
  hoverGeo.rotateX(-Math.PI / 2)
  const emptyBayHoverMesh = new THREE.Mesh(hoverGeo, assets.emptyBayHoverMat)
  emptyBayHoverMesh.position.set(0, 0.0034, 0)
  emptyBayHoverMesh.visible = false
  setUserData(emptyBayHoverMesh, boxUd)
  emptyBayGroup.add(emptyBayHoverMesh)

  boxGroup.add(emptyBayGroup)

  return {
    freezerId,
    shelfId,
    cabinetId,
    drawerId,
    box,
    boxGroup,
    physicalGroup,
    emptyBayGroup,
    hasStoredSamples,
    lidPivot,
    labelMesh: null,
    overviewLabelMesh: null,
    emptyBayLabelMesh: null,
    emptyBayHoverMesh,
    overviewLabelDisposables: [],
    emptyBayLabelDisposables: [],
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

/** 二级按需：为指定冻存架构建全部精细抽屉托盘与盒位 Rig */
export function ensureRackDetailedDrawersBuilt(
  rackRig: RackRig,
  assets: SharedFreezerAssets,
  drawerMap?: Map<string, DrawerRig>,
  boxMap?: Map<string, BoxRig>,
): void {
  if (rackRig.drawersBuilt) return

  const targetDrawerMap = drawerMap ?? rackRig._drawerMapRef
  const targetBoxMap = boxMap ?? rackRig._boxMapRef
  if (drawerMap) rackRig._drawerMapRef = drawerMap
  if (boxMap) rackRig._boxMapRef = boxMap

  const {
    freezerId,
    shelfId,
    cabinet,
    detailedDrawersGroup,
    detailBag,
    slotH,
    usableH,
    trayW,
    trayD,
    trayHeightEnvelope,
    rackDepth,
  } = rackRig

  const drawerRigs: DrawerRig[] = []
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

    const drawerGroup = new THREE.Group()
    drawerGroup.position.set(0, drawerBaseY, 0)

    // 合并后的 U 型抽屉托盘（1 DrawCall）
    const trayMesh = new THREE.Mesh(assets.unitDrawerTrayGeo, assets.drawerTrayMat)
    trayMesh.scale.set(trayW, trayHeightEnvelope, trayD)
    setUserData(trayMesh, drawerUd)
    drawerGroup.add(trayMesh)

    // 抽屉整层实心区块代理（rack_pulled 态点击抽屉层高度范围不穿透或打空）
    const drawerHitProxyMesh = new THREE.Mesh(assets.unitBoxGeo, assets.invisibleHitMat)
    drawerHitProxyMesh.position.set(0, slotH * 0.44, 0)
    drawerHitProxyMesh.scale.set(trayW * 1.02, slotH * 0.92, trayD * 1.02)
    setUserData(drawerHitProxyMesh, drawerUd)
    drawerGroup.add(drawerHitProxyMesh)

    const dLed = new THREE.Mesh(assets.unitBoxGeo, assets.drawerLedIdleMat)
    dLed.position.set(trayW * 0.4, trayHeightEnvelope * 0.7, trayD / 2 + 0.004)
    dLed.scale.set(trayW * 0.08, trayHeightEnvelope * 0.22, 0.003)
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
    const stepD = (trayD * 0.88) / boxCount

    const boxRigs: BoxRig[] = []
    for (let bIdx = 0; bIdx < drawer.boxes.length; bIdx++) {
      const box = drawer.boxes[bIdx]
      if (!box) continue

      const boxZ = trayD * 0.43 - stepD * (bIdx + 0.5)
      const restLocalPos = new THREE.Vector3(0, 0.007, boxZ)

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
        detailBag,
      )
      drawerGroup.add(boxRig.boxGroup)
      boxRigs.push(boxRig)
      targetBoxMap?.set(box.id, boxRig)
    }

    detailedDrawersGroup.add(drawerGroup)
    const drawerRig: DrawerRig = {
      drawer,
      drawerGroup,
      trayMesh,
      hitProxyMesh: drawerHitProxyMesh,
      ledMesh: dLed,
      labelMesh: null,
      labelAnchor: { width: trayW, height: trayHeightEnvelope, frontZ: trayD / 2 },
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
    targetDrawerMap?.set(drawer.id, drawerRig)
  }

  rackRig.drawers = drawerRigs
  rackRig.drawersBuilt = true
}

/** 对称释放冻存架内全部精细抽屉、盒位标签、孔位细节及 detailBag GPU 资源 */
export function releaseRackDetailedDrawers(
  rackRig: RackRig,
  drawerMap?: Map<string, DrawerRig>,
  boxMap?: Map<string, BoxRig>,
): void {
  if (!rackRig.drawersBuilt && rackRig.drawers.length === 0) {
    return
  }

  const targetDrawerMap = drawerMap ?? rackRig._drawerMapRef
  const targetBoxMap = boxMap ?? rackRig._boxMapRef

  for (const drawerRig of rackRig.drawers) {
    releaseDrawerBoxLabels(drawerRig)
    for (const boxRig of drawerRig.boxes) {
      releaseBoxDetails(boxRig)
      targetBoxMap?.delete(boxRig.box.id)
    }
    drawerRig.labelMesh = null
    targetDrawerMap?.delete(drawerRig.drawer.id)
  }

  rackRig.detailedDrawersGroup.clear()
  disposeBag(rackRig.detailBag)
  rackRig.labelsBuilt = false
  rackRig.drawersBuilt = false
  rackRig.drawers = []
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
  slotWidth?: number,
  shelfHeight?: number,
): { rackRig: RackRig; rackPickObjects: THREE.Object3D[] } {
  const rackGroup = new THREE.Group()
  const restPos = new THREE.Vector3(rackCenterX, shelfBottomY + 0.008, 0.01)
  rackGroup.position.copy(restPos)
  const rackUd: FreezerMeshUserData = { kind: 'rack', freezerId, shelfId, cabinetId: cabinet.id }
  const rackPickObjects: THREE.Object3D[] = []

  // 未抽出冻存架的整架实心隐身区块代理，贴合层内槽位，防止点击镂空穿至斜后架或冷室内壁
  const proxyW = slotWidth ? Math.min(slotWidth * 0.98, rackWidth + 0.03) : rackWidth * 1.04
  const proxyH = shelfHeight ? Math.min(shelfHeight * 0.96, rackHeight + 0.02) : rackHeight + 0.015
  const hitProxyMesh = new THREE.Mesh(assets.unitBoxGeo, assets.invisibleHitMat)
  hitProxyMesh.position.set(0, rackHeight / 2, 0.004)
  hitProxyMesh.scale.set(proxyW, proxyH, rackDepth + 0.018)
  setUserData(hitProxyMesh, rackUd)
  rackGroup.add(hitProxyMesh)
  rackPickObjects.push(hitProxyMesh)

  const postT = 0.009
  // 独立划出顶部铭牌帽头区域 [headerBottomY, rackHeight]，保证铭牌与拉手绝对不遮挡最上层抽屉托盘
  const headerH = Math.min(0.044, Math.max(0.032, rackHeight * 0.135))
  const headerBottomY = rackHeight - headerH
  const drawerCount = Math.max(1, cabinet.drawers.length)
  const usableH = headerBottomY - 0.014
  const slotH = usableH / drawerCount

  // 1. 冻存架全部不锈钢立柱、侧护栏、顶底板与每层 L 型导轨滑槽合并为 1 个 Mesh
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
      const sideSign = railX < 0 ? -1 : 1
      frameParts.push({ pos: [railX, drawerBaseY + 0.002, 0], scale: [0.008, 0.004, rackDepth * 0.92] })
      frameParts.push({
        pos: [railX + sideSign * 0.003, drawerBaseY + 0.008, 0],
        scale: [0.003, 0.012, rackDepth * 0.92],
      })
    }
  }
  const frameMesh = new THREE.Mesh(mergePartsToGeometry(frameParts, bag), assets.stainlessMat)
  setUserData(frameMesh, rackUd)
  rackGroup.add(frameMesh)
  rackPickObjects.push(frameMesh)

  // 2. 顶部铭牌框、左右铆钉点与顶置防干涉小提手严格限于 [headerBottomY, rackHeight]
  const badgePanelH = headerH - 0.008
  const badgeCenterY = headerBottomY + headerH * 0.52
  const frontParts: PrimitivePartSpec[] = [
    { pos: [0, badgeCenterY, rackDepth / 2 + 0.004], scale: [rackWidth * 0.94, badgePanelH, 0.007] },
    // 铭牌左右铆钉点
    {
      kind: 'cylinder',
      pos: [-rackWidth * 0.455, badgeCenterY, rackDepth / 2 + 0.008],
      scale: [0.004, 0.003, 0.004],
      rot: [Math.PI / 2, 0, 0],
      segments: 8,
    },
    {
      kind: 'cylinder',
      pos: [rackWidth * 0.455, badgeCenterY, rackDepth / 2 + 0.008],
      scale: [0.004, 0.003, 0.004],
      rot: [Math.PI / 2, 0, 0],
      segments: 8,
    },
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
  // 纵横比严格贴合 4:1（对应 512x128 架标纹理），同时保证严格限制在顶部铭牌框内不遮挡最上层抽屉
  const maxLabelW = rackWidth * 0.88
  const maxLabelH = badgePanelH * 0.9
  const labelW = Math.min(maxLabelW, maxLabelH * 4)
  const labelH = labelW / 4
  if (rackTex) {
    trackTexture(bag, rackTex)
    const labelMat = trackMaterial(
      bag,
      new THREE.MeshBasicMaterial({
        map: rackTex,
        toneMapped: false,
        polygonOffset: true,
        polygonOffsetFactor: -1,
        polygonOffsetUnits: -1,
      }),
    )
    const labelGeo = trackGeometry(bag, new THREE.PlaneGeometry(labelW, labelH))
    const labelPlane = new THREE.Mesh(labelGeo, labelMat)
    labelPlane.position.set(0, badgeCenterY, rackDepth / 2 + 0.0095)
    setUserData(labelPlane, rackUd)
    rackGroup.add(labelPlane)
    rackPickObjects.push(labelPlane)
    rackLabelMesh = labelPlane
  }

  // 架底状态 LED 指示条（有货冻存架点亮翠绿灯，空架保持低饱和暗灰蓝）
  const ledMesh = new THREE.Mesh(
    assets.unitBoxGeo,
    occupied > 0 ? assets.ledActiveMat : assets.rackEmptyLedMat,
  )
  ledMesh.position.set(0, 0.006, rackDepth / 2 + 0.006)
  ledMesh.scale.set(rackWidth * 0.74, 0.004, 0.006)
  setUserData(ledMesh, rackUd)
  rackGroup.add(ledMesh)

  // 3. 双模式 LOD 容器：未抽出显示静态 InstancedMesh（仅含物理在位盒）；抽出时按需懒建精细抽屉
  const staticBoxesGroup = new THREE.Group()
  staticBoxesGroup.visible = true
  const detailedDrawersGroup = new THREE.Group()
  detailedDrawersGroup.visible = false

  const trayW = rackWidth * 0.91
  const trayD = rackDepth * 0.93
  const frontWallH = Math.min(slotH * 0.68, 0.032)
  const trayHeightEnvelope = Math.max(frontWallH, Math.min(slotH * 0.76, 0.03))

  const staticBoxInstances: Array<{ pos: THREE.Vector3; w: number; h: number; d: number }> = []
  const staticTrayInstances: THREE.Matrix4[] = []
  const dummy = new THREE.Object3D()

  for (let dIdx = 0; dIdx < cabinet.drawers.length; dIdx++) {
    const drawer = cabinet.drawers[dIdx]
    if (!drawer) continue

    const drawerBaseY = usableH - (dIdx + 1) * slotH + 0.008

    // 记录静态托盘实例变换
    dummy.position.set(0, drawerBaseY, 0)
    dummy.rotation.set(0, 0, 0)
    dummy.scale.set(trayW, trayHeightEnvelope, trayD)
    dummy.updateMatrix()
    staticTrayInstances.push(dummy.matrix.clone())

    const boxCount = Math.max(1, drawer.boxes.length)
    const maxBoxSpanW = trayW * 0.88
    const maxBoxSpanD = (trayD * 0.88) / boxCount
    const boxSide = Math.min(maxBoxSpanW, maxBoxSpanD * 0.92, 0.145)
    const boxH = Math.min(slotH * 0.78, 0.056)
    const stepD = (trayD * 0.88) / boxCount

    for (let bIdx = 0; bIdx < drawer.boxes.length; bIdx++) {
      const box = drawer.boxes[bIdx]
      if (!box || !isBoxPhysicallyPresent(box)) continue

      const boxZ = trayD * 0.43 - stepD * (bIdx + 0.5)
      staticBoxInstances.push({
        pos: new THREE.Vector3(0, drawerBaseY + 0.007, boxZ),
        w: boxSide,
        h: boxH,
        d: boxSide,
      })
    }
  }

  // 构建静态代理实例化层（架未抽出时零冗余 DrawCall，空盒位默认不渲染）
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
      hitProxyMesh,
      staticBoxesGroup,
      detailedDrawersGroup,
      ledMesh,
      rackLabelMesh,
      rackLabelDim: { width: labelW, height: labelH },
      headerBottomY,
      labelsBuilt: false,
      drawersBuilt: false,
      detailBag: createDisposableBag(),
      slotH,
      usableH,
      rackWidth,
      trayW,
      trayD,
      trayHeightEnvelope,
      restPos,
      rackDepth,
      maxPullDistance: rackDepth * 0.72,
      pullProgress: 0,
      drawers: [],
      _drawerMapRef: drawerMap,
      _boxMapRef: boxMap,
    },
    rackPickObjects,
  }
}

/** 一级按需：构建单台超低温冰箱内部隔层、双层绝热内门与冻存架静态代理层 */
export function ensureFreezerInteriorBuilt(
  rig: FreezerRig,
  assets: SharedFreezerAssets,
  eagerDrawers = false,
): void {
  if (rig.interiorBuilt) return

  const { freezer, interiorGroup, interiorBag, rackMap, drawerMap, boxMap, rackPickObjects, shelves } = rig
  const shelfCount = Math.max(1, freezer.shelves.length)
  const dividerT = FREEZER_DIMS.dividerThickness
  const shelfHeight = (INNER_HEIGHT - dividerT * (shelfCount - 1)) / shelfCount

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
      // 左右两侧支撑托耳
      dividerParts.push({
        pos: [-INNER_WIDTH / 2 + 0.014, shelfBottomY - dividerT - 0.005, 0.02],
        scale: [0.028, 0.01, INNER_DEPTH * 0.94],
      })
      dividerParts.push({
        pos: [INNER_WIDTH / 2 - 0.014, shelfBottomY - dividerT - 0.005, 0.02],
        scale: [0.028, 0.01, INNER_DEPTH * 0.94],
      })
      lipParts.push({
        pos: [0, shelfBottomY - dividerT / 2, 0.02 + INNER_DEPTH / 2],
        scale: [INNER_WIDTH, dividerT * 1.15, 0.008],
      })
    }

    // 精修双层绝热内门：外白框 + 内圈浅灰硅胶微密封框 + 亚克力视窗 + 左右铰链/按压拨锁 + 层号角标
    const innerDoorPivot = new THREE.Group()
    innerDoorPivot.position.set(-INNER_WIDTH / 2 + 0.01, shelfBottomY, INNER_DEPTH / 2 + 0.01)
    const idW = INNER_WIDTH - 0.02
    const idH = shelfHeight - 0.01
    const frameT = 0.022
    const sealT = 0.006
    const innerSpanW = idW - frameT * 2
    const innerSpanH = idH - frameT * 2
    const innerUd: FreezerMeshUserData = { kind: 'door', freezerId: freezer.id }

    const windowGlass = new THREE.Mesh(assets.unitBoxGeo, assets.innerDoorMat)
    windowGlass.position.set(idW / 2, idH / 2, 0.006)
    windowGlass.scale.set(
      Math.max(0.01, innerSpanW - sealT * 2),
      Math.max(0.01, innerSpanH - sealT * 2),
      0.008,
    )
    setUserData(windowGlass, innerUd)
    innerDoorPivot.add(windowGlass)

    const idFrames: PrimitivePartSpec[] = [
      { pos: [idW / 2, idH - frameT / 2, 0.006], scale: [idW, frameT, 0.014] },
      { pos: [idW / 2, frameT / 2, 0.006], scale: [idW, frameT, 0.014] },
      { pos: [frameT / 2, idH / 2, 0.006], scale: [frameT, idH - frameT * 2, 0.014] },
      { pos: [idW - frameT / 2, idH / 2, 0.006], scale: [frameT, idH - frameT * 2, 0.014] },
    ]
    const idFrameMesh = new THREE.Mesh(mergePartsToGeometry(idFrames, interiorBag), assets.shellWhiteMat)
    setUserData(idFrameMesh, innerUd)
    innerDoorPivot.add(idFrameMesh)

    const idSealFrames: PrimitivePartSpec[] = [
      { pos: [idW / 2, idH - frameT - sealT / 2, 0.007], scale: [innerSpanW, sealT, 0.011] },
      { pos: [idW / 2, frameT + sealT / 2, 0.007], scale: [innerSpanW, sealT, 0.011] },
      { pos: [frameT + sealT / 2, idH / 2, 0.007], scale: [sealT, Math.max(0.01, innerSpanH - sealT * 2), 0.011] },
      {
        pos: [idW - frameT - sealT / 2, idH / 2, 0.007],
        scale: [sealT, Math.max(0.01, innerSpanH - sealT * 2), 0.011],
      },
    ]
    const idSealMesh = new THREE.Mesh(mergePartsToGeometry(idSealFrames, interiorBag), assets.gridDividerMat)
    setUserData(idSealMesh, innerUd)
    innerDoorPivot.add(idSealMesh)

    const badgeTex = createInnerDoorBadgeTexture(`L${sIdx + 1}`)
    if (badgeTex) {
      trackTexture(interiorBag, badgeTex)
      const badgeMat = trackMaterial(
        interiorBag,
        new THREE.MeshBasicMaterial({
          map: badgeTex,
          toneMapped: false,
          polygonOffset: true,
          polygonOffsetFactor: -1,
          polygonOffsetUnits: -1,
        }),
      )
      const badgeGeo = trackGeometry(interiorBag, new THREE.PlaneGeometry(0.072, 0.036))
      const badgeMesh = new THREE.Mesh(badgeGeo, badgeMat)
      badgeMesh.position.set(0.068, idH - 0.042, 0.015)
      setUserData(badgeMesh, innerUd)
      innerDoorPivot.add(badgeMesh)
    }

    // 绝热内门左双小铰链销 + 右旋转按压拨锁扣手（合批为 1 Mesh）
    const idHardwareParts: PrimitivePartSpec[] = [
      { kind: 'cylinder', pos: [0.004, idH * 0.22, 0.012], scale: [0.01, 0.036, 0.01], segments: 8 },
      { kind: 'cylinder', pos: [0.004, idH * 0.78, 0.012], scale: [0.01, 0.036, 0.01], segments: 8 },
      { pos: [idW - 0.024, idH / 2, 0.016], scale: [0.022, Math.min(0.085, idH * 0.42), 0.014] },
      { pos: [idW - 0.034, idH / 2, 0.024], scale: [0.032, 0.018, 0.008] },
    ]
    const innerLatch = new THREE.Mesh(mergePartsToGeometry(idHardwareParts, interiorBag), assets.chromeMat)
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
        interiorBag,
        assets,
        boxMap,
        drawerMap,
        slotW,
        shelfHeight,
      )
      if (eagerDrawers) {
        ensureRackDetailedDrawersBuilt(rackRig, assets, drawerMap, boxMap)
      }
      interiorGroup.add(rackRig.rackGroup)
      rackRigs.push(rackRig)
      rackMap.set(`${shelf.id}::${cabinet.id}`, rackRig)
      for (const obj of cabPicks) {
        rackPickObjects.push(obj)
      }
    }

    shelves.push({
      shelf,
      innerDoorPivot,
      innerDoorAngle: 0,
      racks: rackRigs,
    })
  }

  // 所有层间不锈钢隔板合并为 1 个 Mesh + 卷边 1 个 Mesh
  if (dividerParts.length > 0) {
    const divMesh = new THREE.Mesh(mergePartsToGeometry(dividerParts, interiorBag), assets.stainlessMat)
    setUserData(divMesh, { kind: 'freezer', freezerId: freezer.id })
    interiorGroup.add(divMesh)
  }
  if (lipParts.length > 0) {
    const lipMesh = new THREE.Mesh(mergePartsToGeometry(lipParts, interiorBag), assets.chromeMat)
    setUserData(lipMesh, { kind: 'freezer', freezerId: freezer.id })
    interiorGroup.add(lipMesh)
  }

  rig.interiorBuilt = true
}

/** 对称释放整台冰箱内部隔层、内门、冻存架及全部下级抽屉与盒位资源 */
export function releaseFreezerInterior(rig: FreezerRig): void {
  if (!rig.interiorBuilt) return

  for (const shelf of rig.shelves) {
    for (const rack of shelf.racks) {
      releaseRackDetailedDrawers(rack, rig.drawerMap, rig.boxMap)
    }
  }

  rig.interiorGroup.traverse((obj) => {
    if (obj instanceof THREE.InstancedMesh) {
      obj.dispose()
    }
  })

  rig.interiorGroup.clear()
  rig.shelves.length = 0
  rig.rackMap.clear()
  rig.drawerMap.clear()
  rig.boxMap.clear()
  rig.rackPickObjects.length = 0
  disposeBag(rig.interiorBag)
  rig.interiorBuilt = false
}

/** 构建单台超低温冰箱完整机械拓扑树（支持按需懒建内部结构与兼容全量构建） */
export function buildFreezerUnit(
  freezer: Freezer,
  _recordMap: Map<string, StrainRecord>,
  bag: DisposableBag,
  sharedAssets?: SharedFreezerAssets,
  options?: { lazyInterior?: boolean },
): FreezerRig {
  const assets = sharedAssets ?? createSharedFreezerAssets(bag)
  const rootGroup = new THREE.Group()
  const interiorGroup = new THREE.Group()
  interiorGroup.visible = false
  rootGroup.add(interiorGroup)

  const { occupied, total, sampleCount, usedBoxes, totalBoxes } = countFreezerOccupancy(freezer)

  const { shellPickObjects: bodyPickObjects } = buildOuterCabinetBody(freezer.id, rootGroup, assets, bag)
  if (assets.contactShadowMat) {
    const contactGeo = trackGeometry(
      bag,
      new THREE.PlaneGeometry(FREEZER_DIMS.bodyWidth * 1.34, FREEZER_DIMS.bodyDepth * 1.34),
    )
    contactGeo.rotateX(-Math.PI / 2)
    const contactMesh = new THREE.Mesh(contactGeo, assets.contactShadowMat)
    contactMesh.position.set(0, 0.002, 0.02)
    contactMesh.raycast = (): void => undefined
    rootGroup.add(contactMesh)
  }
  const { doorPivot, handleLeverPivot, doorPickObjects } = buildOuterDoor(
    freezer,
    occupied,
    total,
    bag,
    assets,
    { sampleCount, usedBoxes, totalBoxes },
  )
  rootGroup.add(doorPivot)
  const lcdScreenMesh =
    (doorPickObjects.find(
      (obj) => obj instanceof THREE.Mesh && obj.geometry instanceof THREE.PlaneGeometry,
    ) as THREE.Mesh | undefined) ?? null

  const shellPickObjects = [...bodyPickObjects, ...doorPickObjects]

  const rig: FreezerRig = {
    freezer,
    rootGroup,
    interiorGroup,
    interiorBuilt: false,
    interiorBag: createDisposableBag(),
    doorPivot,
    handleLeverPivot,
    lcdScreenMesh,
    shellPickObjects,
    rackPickObjects: [],
    doorAngle: 0,
    shelves: [],
    rackMap: new Map<string, RackRig>(),
    drawerMap: new Map<string, DrawerRig>(),
    boxMap: new Map<string, BoxRig>(),
    occupiedCount: occupied,
    totalCount: total,
    sampleCount,
    usedBoxCount: usedBoxes,
    totalBoxCount: totalBoxes,
  }

  if (options?.lazyInterior !== true) {
    ensureFreezerInteriorBuilt(rig, assets, true)
  }

  return rig
}
