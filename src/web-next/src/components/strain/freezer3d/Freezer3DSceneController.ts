/**
 * 3D 超低温冰箱数字孪生 Three.js 场景与物理联锁动画控制器
 * - 负责 WebGL 场景生命周期（RoomEnvironment PMREM + ACESFilmic）、五段式并发交叉物理级联动画、
 *   按阶段裁剪 Raycaster 精准防误触拾取、零空间干涉展盒与自适应相机；
 * - 关门时剔除整机内部网格，架未抽出时采用静态 InstancedMesh，抽出后按需生成抽屉标签；
 * - 动画收敛后自动停帧省电，交互或状态变更时按需唤醒。
 */
import * as THREE from 'three'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import type { Freezer, StrainRecord } from '../../../stores/strain/types'
import { createLogger } from '../../../utils/logger'
import {
  computeBoxArcLift,
  computeBoxShowcaseLayout,
  createInitialFreezer3DState,
  damp,
  dampAngle,
  isSettled,
  resolveSceneClickIntent,
} from './animationEngine'
import {
  FREEZER_DIMS,
  buildFreezerUnit,
  computeFreezerHierarchyStats,
  createDisposableBag,
  createSharedFreezerAssets,
  disposeBag,
  ensureBoxDetailsBuilt,
  ensureBoxOverviewLabelBuilt,
  ensureDrawerBoxLabelsBuilt,
  ensureEmptyBayLabelBuilt,
  ensureFreezerInteriorBuilt,
  ensureRackDetailedDrawersBuilt,
  ensureRackDrawerLabelsBuilt,
  refreshBoxLabelTextures,
  refreshFreezerLcdTexture,
  refreshRackLabelTexture,
  releaseBoxDetails,
  releaseBoxOverviewLabels,
  releaseDrawerBoxLabels,
  releaseFreezerInterior,
  releasePhysicalBoxLabels,
  releaseRackDetailedDrawers,
  updateBoxHighlightRing,
  updateBoxHoverGhostTube,
  type BoxDetailLayer,
  type BoxRig,
  type DisposableBag,
  type FreezerMeshUserData,
  type FreezerRig,
  type RackRig,
  type SharedFreezerAssets,
  type SlotInstanceMeta,
} from './geometryBuilders'
import { configureTextureRuntimeCapabilities, createLabFloorTexture } from './textureFactory'
import {
  detectGpuHardwareProfile,
  resolveFreezer3DRenderProfile,
  type Freezer3DRenderMode,
  type Freezer3DRenderProfile,
} from './renderProfile'
import type {
  Freezer3DCallbacks,
  Freezer3DRelocateOverlay,
  Freezer3DSceneStats,
  Freezer3DState,
} from './types'

const log = createLogger('Freezer3D')

export const OUTER_DOOR_OPEN_ANGLE = -2.04 // 约 -117 度，确保与内门及侧壁凸台零碰撞
export const INNER_DOOR_OPEN_ANGLE = -1.58 // 约 -90.5 度
const BOX_LID_OPEN_ANGLE = -1.88 // 约 -108 度
const CLICK_MOVE_THRESHOLD_PX = 5
const MAX_CACHED_BOX_DETAILS = 1
const HIGHLIGHT_PULSE_HZ = 1.0 // 严格 <= 1.2 Hz，遵循 WCAG 防快闪规范

interface CameraPreset {
  target: [number, number, number]
  distance: number
  azimuth: number
  elevation: number
}

export interface Freezer3DControllerOptions {
  renderMode?: Freezer3DRenderMode
}

export class Freezer3DSceneController {
  private container: HTMLElement
  private callbacks: Freezer3DCallbacks
  private scene: THREE.Scene
  private camera: THREE.PerspectiveCamera
  private renderer: THREE.WebGLRenderer
  private envRenderTarget: THREE.WebGLRenderTarget | null = null
  private sharedCavityLight: THREE.PointLight
  private staticBag: DisposableBag
  private freezerBag: DisposableBag
  private sharedAssets: SharedFreezerAssets
  private renderProfile: Freezer3DRenderProfile

  private freezers: Freezer[] = []
  private recordMap: Map<string, StrainRecord> = new Map()
  private freezerRigs: FreezerRig[] = []
  private cachedDetailBoxes: BoxRig[] = []
  private state: Freezer3DState = createInitialFreezer3DState(null)
  private relocateOverlay: Freezer3DRelocateOverlay | null = null

  private reducedMotion = false
  private paused = false
  private disposed = false
  private shadowNeedsUpdate = true
  private rafId: number | null = null
  private lastTimestamp = 0
  private lastPulseRenderMs = 0
  private idlePulseThrottle = false
  private elapsedSeconds = 0
  private resizeObserver: ResizeObserver | null = null

  // 相机轨道参数与当前阻尼插值状态
  private userAzimuthOffset = 0
  private userElevationOffset = 0
  private userZoomScale = 1
  private autoFocusPending = false
  private rightPanelCollapsed = false
  private camCurTarget = new THREE.Vector3(0, 1.0, 0)
  private camCurAzimuth = 0.22
  private camCurElevation = 0.1
  private camCurDistance = 3.05

  // 指针交互、Raycaster 与悬停高亮反馈
  private raycaster = new THREE.Raycaster()
  private pointerNdc = new THREE.Vector2()
  private isPointerDown = false
  private pointerDragged = false
  private pointerDownX = 0
  private pointerDownY = 0
  private lastPointerX = 0
  private lastPointerY = 0
  private lastHoverCheckMs = 0
  private lastHoverKey = ''
  private hoveredDrawerId: string | null = null
  private hoveredBoxId: string | null = null
  private hoveredEmptySlotBoxId: string | null = null
  private hoveredEmptySlotLabel: string | null = null
  private tmpPulseDummy = new THREE.Object3D()
  private tmpDropMatrix = new THREE.Matrix4()

  private boundOnPointerDown: (ev: PointerEvent) => void
  private boundOnPointerMove: (ev: PointerEvent) => void
  private boundOnPointerUp: (ev: PointerEvent) => void
  private boundOnPointerLeave: () => void
  private boundOnWheel: (ev: WheelEvent) => void
  private boundOnDblClick: () => void
  private boundOnContextLost: (ev: Event) => void
  private boundOnContextRestored: () => void
  private keyLight: THREE.DirectionalLight | null = null
  private contextLost = false

  constructor(
    container: HTMLElement,
    callbacks: Freezer3DCallbacks = {},
    options: Freezer3DControllerOptions = {},
  ) {
    this.container = container
    this.callbacks = callbacks
    this.staticBag = createDisposableBag()
    this.freezerBag = createDisposableBag()

    const preferredMode: Freezer3DRenderMode = options.renderMode ?? 'auto'
    const preferPerformanceContext = preferredMode === 'performance'

    // 1. 先探测最佳可用 WebGL 上下文，避免老旧 GPU / 远程桌面在 Three.js 内反复创建失败
    const canvas = document.createElement('canvas')
    const acquired = Freezer3DSceneController.acquireBestWebGLContext(canvas, preferPerformanceContext)
    if (!acquired) {
      throw new Error('当前显卡或远程桌面环境暂不支持 WebGL 3D 渲染')
    }

    const detectedGpu = detectGpuHardwareProfile(acquired.context)
    this.renderProfile = resolveFreezer3DRenderProfile(preferredMode, detectedGpu)

    // 2. 浅亮医学实验室氛围场景
    this.scene = new THREE.Scene()
    this.scene.background = new THREE.Color('#f1f5f9')
    this.scene.fog = new THREE.Fog('#f1f5f9', 9, 24)

    const width = Math.max(1, container.clientWidth)
    const height = Math.max(1, container.clientHeight)
    this.camera = new THREE.PerspectiveCamera(42, width / height, 0.08, 60)

    this.renderer = new THREE.WebGLRenderer({
      canvas,
      context: acquired.context,
      antialias: this.renderProfile.antialias && acquired.isWebGL2,
      powerPreference:
        this.renderProfile.tier === 'quality' && acquired.isWebGL2 ? 'high-performance' : 'default',
    })
    const rendererIsWebGL2 = Boolean(this.renderer.capabilities?.isWebGL2 ?? acquired.isWebGL2)
    const maxAnisotropy =
      typeof this.renderer.capabilities?.getMaxAnisotropy === 'function'
        ? this.renderer.capabilities.getMaxAnisotropy()
        : 1
    // 必须先按真实 GPU 能力与画质档位配置纹理采样策略，再构建常驻共享材质资产（避免挪盒或重建时重复生成）
    configureTextureRuntimeCapabilities({
      isWebGL2: rendererIsWebGL2,
      maxAnisotropy: Math.min(this.renderProfile.maxAnisotropy, maxAnisotropy),
      textureScale: this.renderProfile.textureScale,
    })
    this.sharedAssets = createSharedFreezerAssets(this.staticBag, {
      useLightweightMaterials: this.renderProfile.useLightweightMaterials,
      enableSurfaceMaps: this.renderProfile.enableSurfaceMaps,
      enableContactShadowDecal: this.renderProfile.enableContactShadowDecal,
    })

    if (rendererIsWebGL2) {
      this.renderer.setPixelRatio(
        Math.min(window.devicePixelRatio || 1, this.renderProfile.pixelRatioCap),
      )
      this.renderer.shadowMap.enabled = this.renderProfile.enableShadows
      this.renderer.shadowMap.autoUpdate = false
      if (this.renderProfile.enableShadows) {
        this.renderer.shadowMap.type = THREE.PCFSoftShadowMap
      }
    } else {
      log.warn('检测到当前设备仅支持 WebGL 1（如老旧核显或远程桌面 Direct3D9Ex），已自动启用兼容渲染模式与 NPOT 贴图保护')
      this.renderer.setPixelRatio(1)
      this.renderer.shadowMap.enabled = false
    }
    this.renderer.setSize(width, height)
    this.renderer.outputColorSpace = THREE.SRGBColorSpace
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping
    this.renderer.toneMappingExposure = 1.08
    this.renderer.domElement.style.display = 'block'
    this.renderer.domElement.style.width = '100%'
    this.renderer.domElement.style.height = '100%'
    this.renderer.domElement.style.cursor = 'grab'
    this.container.appendChild(this.renderer.domElement)

    this.sharedCavityLight = new THREE.PointLight('#e0f2fe', 0, 2.4, 1.5)
    this.scene.add(this.sharedCavityLight)

    if (rendererIsWebGL2 && this.renderProfile.enableEnvironmentMap) {
      this.setupEnvironmentReflection()
    }
    this.setupLightingAndFloor(rendererIsWebGL2 && this.renderProfile.enableShadows)

    // 2. 绑定事件回调（在构造函数体内赋值以满足 TS strictPropertyInitialization）与尺寸观察器
    this.boundOnPointerDown = this.handlePointerDown.bind(this)
    this.boundOnPointerMove = this.handlePointerMove.bind(this)
    this.boundOnPointerUp = this.handlePointerUp.bind(this)
    this.boundOnPointerLeave = this.handlePointerLeave.bind(this)
    this.boundOnWheel = this.handleWheel.bind(this)
    this.boundOnDblClick = this.handleDoubleClick.bind(this)
    this.boundOnContextLost = (ev: Event) => {
      ev.preventDefault()
      this.contextLost = true
      this.stopRaf()
      log.warn('检测到 WebGL 上下文丢失，已暂停 3D 渲染循环等待恢复')
    }
    this.boundOnContextRestored = () => {
      this.contextLost = false
      if (!this.disposed && !this.paused) {
        log.info('WebGL 上下文已恢复，重新唤醒 3D 渲染')
        this.resize()
        this.wakeUp()
      }
    }

    this.setupAfterRendererInit()
  }

  private setupAfterRendererInit(): void {
    const dom = this.renderer.domElement
    dom.addEventListener('pointerdown', this.boundOnPointerDown)
    dom.addEventListener('pointermove', this.boundOnPointerMove)
    dom.addEventListener('pointerup', this.boundOnPointerUp)
    dom.addEventListener('pointerleave', this.boundOnPointerLeave)
    dom.addEventListener('wheel', this.boundOnWheel, { passive: false })
    dom.addEventListener('dblclick', this.boundOnDblClick)
    dom.addEventListener('webglcontextlost', this.boundOnContextLost, false)
    dom.addEventListener('webglcontextrestored', this.boundOnContextRestored, false)

    if (typeof ResizeObserver !== 'undefined') {
      this.resizeObserver = new ResizeObserver(() => {
        this.resize()
      })
      this.resizeObserver.observe(this.container)
    }

    this.applyCameraTransform()
    this.wakeUp()
  }

  /** 预探测当前浏览器/驱动最佳 WebGL 上下文（优先 WebGL 2，无则一次性直接降级 WebGL 1） */
  private static acquireBestWebGLContext(
    canvas: HTMLCanvasElement,
    preferPerformance = false,
  ): { context: WebGL2RenderingContext | WebGLRenderingContext; isWebGL2: boolean } | null {
    const gl2 = canvas.getContext('webgl2', {
      antialias: !preferPerformance,
      powerPreference: preferPerformance ? 'default' : 'high-performance',
    })
    if (gl2) {
      return { context: gl2, isWebGL2: true }
    }
    const gl1 =
      canvas.getContext('webgl', { antialias: false, powerPreference: 'default' }) ||
      canvas.getContext('experimental-webgl', { antialias: false })
    if (gl1) {
      return { context: gl1 as WebGLRenderingContext, isWebGL2: false }
    }
    return null
  }

  getRenderProfile(): Freezer3DRenderProfile {
    return this.renderProfile
  }

  /** 安全检测当前运行时是否支持 WebGL2/WebGL（jsdom 环境安全返回 false） */
  static isWebGLSupported(): boolean {
    if (typeof document === 'undefined') {
      return false
    }
    try {
      const canvas = document.createElement('canvas')
      const gl2 = canvas.getContext('webgl2')
      if (gl2) {
        const loseExt = gl2.getExtension('WEBGL_lose_context')
        loseExt?.loseContext()
        return true
      }
      const gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl')
      if (gl && 'getExtension' in gl) {
        const loseExt = (gl as WebGLRenderingContext).getExtension('WEBGL_lose_context')
        loseExt?.loseContext()
        return true
      }
      return false
    } catch (err) {
      log.debug('WebGL 能力检测降级:', err)
      return false
    }
  }

  private setupEnvironmentReflection(): void {
    try {
      const pmremGenerator = new THREE.PMREMGenerator(this.renderer)
      pmremGenerator.compileEquirectangularShader()
      const roomEnv = new RoomEnvironment()
      this.envRenderTarget = pmremGenerator.fromScene(roomEnv, 0.04)
      this.scene.environment = this.envRenderTarget.texture
      roomEnv.dispose()
      pmremGenerator.dispose()
    } catch (err) {
      log.debug('PMREM 环境反射初始化跳过:', err)
    }
  }

  private setupLightingAndFloor(enableShadows = true): void {
    const hemiLight = new THREE.HemisphereLight('#ffffff', '#cbd5e1', enableShadows ? 1.16 : 1.32)
    hemiLight.position.set(0, 8, 0)
    this.scene.add(hemiLight)

    const keyLight = new THREE.DirectionalLight('#ffffff', 1.42)
    keyLight.position.set(3.8, 6.2, 5.4)
    keyLight.castShadow = enableShadows
    keyLight.shadow.mapSize.set(1024, 1024)
    keyLight.shadow.radius = 2.0
    keyLight.shadow.camera.near = 1.0
    keyLight.shadow.camera.far = 16
    keyLight.shadow.camera.left = -3.0
    keyLight.shadow.camera.right = 3.0
    keyLight.shadow.camera.top = 2.6
    keyLight.shadow.camera.bottom = -0.4
    keyLight.shadow.bias = -0.0005
    keyLight.shadow.normalBias = 0.015
    this.keyLight = keyLight
    this.scene.add(keyLight)

    const fillLight = new THREE.DirectionalLight('#e0f2fe', 0.68)
    fillLight.position.set(-4.5, 3.2, -3.5)
    this.scene.add(fillLight)

    const floorGeo = new THREE.PlaneGeometry(36, 36)
    floorGeo.rotateX(-Math.PI / 2)
    this.staticBag.geometries.add(floorGeo)

    const floorTex = createLabFloorTexture()
    let floorMat: THREE.MeshStandardMaterial
    if (floorTex) {
      this.staticBag.textures.add(floorTex)
      floorMat = new THREE.MeshStandardMaterial({
        map: floorTex,
        roughness: 0.85,
        metalness: 0.05,
      })
    } else {
      floorMat = new THREE.MeshStandardMaterial({
        color: '#e2e8f0',
        roughness: 0.88,
        metalness: 0.05,
      })
    }
    this.staticBag.materials.add(floorMat)

    const floorMesh = new THREE.Mesh(floorGeo, floorMat)
    floorMesh.receiveShadow = true
    floorMesh.position.y = 0
    this.scene.add(floorMesh)
  }

  private buildStructureSignature(freezers: Freezer[]): string {
    return freezers
      .map((f) => {
        const sSig = f.shelves
          .map((s) =>
            `${s.id}:${s.cabinets
              .map(
                (c) =>
                  `${c.id}:${c.drawers
                    .map(
                      (d) =>
                        `${d.id}:${d.boxes
                          .map((b) => {
                            const occ = b.positions.reduce((n, p) => (p.occupied ? n + 1 : n), 0)
                            return `${b.id}@${b.rows}x${b.cols}#${occ}`
                          })
                          .join(',')}`,
                    )
                    .join(';')}`,
              )
              .join('|')}`,
          )
          .join('/')
        return `${f.id}[${sSig}]`
      })
      .join('||')
  }

  /** 更新冰箱列表与样本索引：仅改名时原地刷新贴图无闪烁，拓扑变更时全量重建 */
  setFreezers(freezers: Freezer[], records: StrainRecord[]): void {
    if (this.disposed) return

    const prevSig = this.buildStructureSignature(this.freezers)
    const nextSig = this.buildStructureSignature(freezers)

    this.freezers = freezers
    this.recordMap = new Map<string, StrainRecord>()
    for (const rec of records) {
      this.recordMap.set(rec.id, rec)
    }

    // 拓扑结构完全一致（如仅修改冰箱/冻存架/冻存盒名称）：原地同步数据引用与贴图，零闪烁不重置动画
    if (this.freezerRigs.length > 0 && prevSig === nextSig) {
      for (let i = 0; i < freezers.length; i++) {
        const nextF = freezers[i]!
        const rig = this.freezerRigs[i]
        if (!rig || rig.freezer.id !== nextF.id) continue

        const freezerNameChanged =
          rig.freezer.name !== nextF.name ||
          rig.freezer.model !== nextF.model ||
          rig.freezer.location !== nextF.location
        rig.freezer = nextF
        if (freezerNameChanged) {
          refreshFreezerLcdTexture(rig, this.freezerBag)
        }

        if (!rig.interiorBuilt) {
          continue
        }

        for (let sIdx = 0; sIdx < nextF.shelves.length; sIdx++) {
          const nextShelf = nextF.shelves[sIdx]!
          const shelfRig = rig.shelves[sIdx]
          if (!shelfRig) continue
          shelfRig.shelf = nextShelf
          for (let cIdx = 0; cIdx < nextShelf.cabinets.length; cIdx++) {
            const nextCab = nextShelf.cabinets[cIdx]!
            const rackRig = shelfRig.racks[cIdx]
            if (!rackRig) continue
            const cabChanged = rackRig.cabinet.name !== nextCab.name
            rackRig.cabinet = nextCab
            if (cabChanged) {
              refreshRackLabelTexture(rackRig, rig.interiorBag)
            }
            if (!rackRig.drawersBuilt) {
              continue
            }
            for (let dIdx = 0; dIdx < nextCab.drawers.length; dIdx++) {
              const nextDrawer = nextCab.drawers[dIdx]!
              const drawerRig = rackRig.drawers[dIdx]
              if (!drawerRig) continue
              drawerRig.drawer = nextDrawer
              for (let bIdx = 0; bIdx < nextDrawer.boxes.length; bIdx++) {
                const nextBox = nextDrawer.boxes[bIdx]!
                const boxRig = drawerRig.boxes[bIdx]
                if (!boxRig) continue
                const boxChanged = boxRig.box.name !== nextBox.name
                boxRig.box = nextBox
                if (boxChanged && (boxRig.labelMesh !== null || boxRig.overviewLabelMesh !== null)) {
                  refreshBoxLabelTextures(boxRig, rackRig.detailBag)
                }
              }
            }
          }
        }
      }
      this.shadowNeedsUpdate = true
      this.syncActiveBoxDetails()
      this.wakeUp()
      return
    }

    for (const rig of this.freezerRigs) {
      this.releaseFreezerWithCacheCleanup(rig)
      this.scene.remove(rig.rootGroup)
    }
    this.freezerRigs = []
    this.cachedDetailBoxes = []
    disposeBag(this.freezerBag)

    for (const freezer of freezers) {
      const rig = buildFreezerUnit(freezer, this.recordMap, this.freezerBag, this.sharedAssets, {
        lazyInterior: true,
      })
      this.freezerRigs.push(rig)
      this.scene.add(rig.rootGroup)
    }

    if (freezers.length > 0 && !freezers.some((f) => f.id === this.state.freezerId)) {
      this.state = createInitialFreezer3DState(freezers[0]?.id ?? null)
    } else if (freezers.length === 0) {
      this.state = createInitialFreezer3DState(null)
    }

    this.shadowNeedsUpdate = true
    this.syncActiveBoxDetails()
    this.wakeUp()
  }

  /** 更新当前 3D 交互状态；切换冰箱或层级时触发平滑自动视角聚焦 */
  setState(nextState: Freezer3DState): void {
    if (this.disposed) return
    if (
      nextState.freezerId !== this.state.freezerId ||
      nextState.stage !== this.state.stage ||
      nextState.cabinetId !== this.state.cabinetId ||
      nextState.drawerId !== this.state.drawerId ||
      nextState.boxId !== this.state.boxId
    ) {
      this.autoFocusPending = true
    }
    this.state = { ...nextState }
    if (nextState.stage !== 'box_open' || nextState.boxId !== this.hoveredEmptySlotBoxId) {
      this.setHoveredEmptySlot(null, null)
    }
    this.syncActiveBoxDetails()
    this.wakeUp()
  }

  setRightPanelCollapsed(collapsed: boolean): void {
    if (this.rightPanelCollapsed === collapsed) return
    this.rightPanelCollapsed = collapsed
    this.wakeUp()
  }

  setReducedMotion(enabled: boolean): void {
    this.reducedMotion = enabled
    this.wakeUp()
  }

  setPaused(paused: boolean): void {
    this.paused = paused
    if (paused) {
      this.stopRaf()
    } else {
      this.wakeUp()
    }
  }

  resetCamera(): void {
    this.userAzimuthOffset = 0
    this.userElevationOffset = 0
    this.userZoomScale = 1
    this.wakeUp()
  }

  /** 同步 3D 直接挪盒模式下的暂存腾空与预落位覆盖层 */
  setRelocateOverlay(overlay: Freezer3DRelocateOverlay | null): void {
    this.relocateOverlay = overlay
    this.shadowNeedsUpdate = true
    this.wakeUp()
  }

  /** 触发当前展开盒高亮管位从盒口上方平滑沉降入孔归位 */
  triggerBatchDropIn(): void {
    if (this.disposed) return
    const boxRig = this.getActiveBoxRig()
    const details = boxRig?.details
    if (!details) return
    if (this.reducedMotion || details.highlightedTubeIndices.length === 0) {
      details.dropAnimProgress = 1
      this.restoreDropInTubeMatrices(details)
    } else {
      details.dropAnimProgress = 0
    }
    this.wakeUp()
  }

  resize(): void {
    if (this.disposed || this.paused || this.contextLost) return
    const width = this.container.clientWidth
    const height = this.container.clientHeight
    if (width <= 0 || height <= 0) return
    this.camera.aspect = width / height
    this.camera.updateProjectionMatrix()
    this.renderer.setSize(width, height)
    this.renderer.render(this.scene, this.camera)
  }

  getSceneStats(): Freezer3DSceneStats {
    const base = computeFreezerHierarchyStats(this.freezers)
    let activeRenderedSlots = 0
    for (const boxRig of this.cachedDetailBoxes) {
      if (boxRig.details) {
        activeRenderedSlots += boxRig.details.renderedSlots
      }
    }
    return {
      freezerCount: base.freezerCount,
      shelfCount: base.shelfCount,
      rackCount: base.rackCount,
      boxCount: base.boxCount,
      renderedTubeSlots: activeRenderedSlots,
    }
  }

  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    this.stopRaf()

    if (this.resizeObserver) {
      this.resizeObserver.disconnect()
      this.resizeObserver = null
    }

    const dom = this.renderer.domElement
    dom.removeEventListener('pointerdown', this.boundOnPointerDown)
    dom.removeEventListener('pointermove', this.boundOnPointerMove)
    dom.removeEventListener('pointerup', this.boundOnPointerUp)
    dom.removeEventListener('pointerleave', this.boundOnPointerLeave)
    dom.removeEventListener('wheel', this.boundOnWheel)
    dom.removeEventListener('dblclick', this.boundOnDblClick)
    dom.removeEventListener('webglcontextlost', this.boundOnContextLost)
    dom.removeEventListener('webglcontextrestored', this.boundOnContextRestored)

    for (const rig of this.freezerRigs) {
      this.releaseFreezerWithCacheCleanup(rig)
      this.scene.remove(rig.rootGroup)
    }
    this.freezerRigs = []
    this.cachedDetailBoxes = []

    disposeBag(this.freezerBag)
    disposeBag(this.staticBag)
    if (this.keyLight) {
      this.keyLight.shadow.map?.dispose()
      this.keyLight.dispose()
      this.keyLight = null
    }
    if (this.envRenderTarget) {
      this.envRenderTarget.dispose()
      this.envRenderTarget = null
    }
    this.scene.environment = null
    this.renderer.dispose()
    try {
      this.renderer.forceContextLoss()
    } catch {
      // 某些无头测试环境或已丢失上下文时忽略
    }
    if (dom.parentElement === this.container) {
      this.container.removeChild(dom)
    }
  }

  private evictBoxDetailsFromCache(boxRig: BoxRig): void {
    if (boxRig.details) {
      releaseBoxDetails(boxRig)
    }
    const idx = this.cachedDetailBoxes.indexOf(boxRig)
    if (idx >= 0) {
      this.cachedDetailBoxes.splice(idx, 1)
    }
  }

  private releaseRackWithCacheCleanup(rackRig: RackRig): void {
    for (const drawer of rackRig.drawers) {
      for (const boxRig of drawer.boxes) {
        this.evictBoxDetailsFromCache(boxRig)
        releaseBoxOverviewLabels(boxRig)
      }
    }
    releaseRackDetailedDrawers(rackRig)
  }

  private releaseFreezerWithCacheCleanup(rig: FreezerRig): void {
    for (let i = this.cachedDetailBoxes.length - 1; i >= 0; i--) {
      const boxRig = this.cachedDetailBoxes[i]
      if (boxRig && boxRig.freezerId === rig.freezer.id) {
        if (boxRig.details) {
          releaseBoxDetails(boxRig)
        }
        this.cachedDetailBoxes.splice(i, 1)
      }
    }
    releaseFreezerInterior(rig)
  }

  private ensureTargetHierarchyBuilt(activeRig: FreezerRig | undefined): RackRig | undefined {
    if (!activeRig || this.state.stage === 'gallery') {
      return undefined
    }
    if (!activeRig.interiorBuilt) {
      ensureFreezerInteriorBuilt(activeRig, this.sharedAssets, false)
      this.shadowNeedsUpdate = true
    }
    if (this.state.shelfId && this.state.cabinetId) {
      const rackRig = activeRig.rackMap.get(`${this.state.shelfId}::${this.state.cabinetId}`)
      if (rackRig && !rackRig.drawersBuilt) {
        ensureRackDetailedDrawersBuilt(rackRig, this.sharedAssets)
      }
      return rackRig
    }
    return undefined
  }

  private syncActiveBoxDetails(): void {
    if (!this.state.freezerId) return
    const activeRig = this.freezerRigs.find((r) => r.freezer.id === this.state.freezerId)
    if (!activeRig) return

    const activeRack = this.ensureTargetHierarchyBuilt(activeRig)

    // 仅在真正进入架级展开时为该架抽屉按需绘制标签，并即时刷新区块代理显隐
    for (const shelf of activeRig.shelves) {
      for (const rack of shelf.racks) {
        const isCurrentRack =
          (this.state.stage === 'rack_pulled' ||
            this.state.stage === 'drawer_pulled' ||
            this.state.stage === 'box_open') &&
          this.state.shelfId === shelf.shelf.id &&
          this.state.cabinetId === rack.cabinet.id
        rack.hitProxyMesh.visible = !isCurrentRack && rack.pullProgress <= 0.005
        if (rack.drawersBuilt) {
          for (const drawer of rack.drawers) {
            const isActiveDrawer =
              isCurrentRack &&
              (this.state.stage === 'drawer_pulled' || this.state.stage === 'box_open') &&
              this.state.drawerId === drawer.drawer.id
            drawer.hitProxyMesh.visible = !isActiveDrawer && drawer.pullOffset <= 0.08
          }
        }
      }
    }

    if (
      (this.state.stage === 'rack_pulled' ||
        this.state.stage === 'drawer_pulled' ||
        this.state.stage === 'box_open') &&
      activeRack
    ) {
      ensureRackDrawerLabelsBuilt(activeRack, activeRack.detailBag)
    }

    // 单层抽屉拉出展示时，按需为该抽屉内的冻存盒/空盒位生成标牌
    if (
      (this.state.stage === 'drawer_pulled' || this.state.stage === 'box_open') &&
      this.state.drawerId
    ) {
      const drawerRig = activeRig.drawerMap.get(this.state.drawerId)
      if (drawerRig && activeRack) {
        ensureDrawerBoxLabelsBuilt(drawerRig, activeRack.detailBag, this.state.boxId)
      }
    }

    if (this.state.boxId) {
      const boxRig = activeRig.boxMap.get(this.state.boxId)
      if (boxRig) {
        const labelBag = activeRack ? activeRack.detailBag : activeRig.interiorBag
        if (!boxRig.hasStoredSamples) {
          boxRig.physicalGroup.visible = true
          boxRig.emptyBayGroup.visible = false
          ensureBoxOverviewLabelBuilt(boxRig, labelBag)
        }
        ensureBoxDetailsBuilt(
          boxRig,
          this.recordMap,
          labelBag,
          this.sharedAssets,
          this.state.highlightPosition,
          this.state.highlightPositions,
        )
        const existingIdx = this.cachedDetailBoxes.indexOf(boxRig)
        if (existingIdx >= 0) {
          this.cachedDetailBoxes.splice(existingIdx, 1)
        }
        this.cachedDetailBoxes.push(boxRig)
        while (this.cachedDetailBoxes.length > MAX_CACHED_BOX_DETAILS) {
          const evicted = this.cachedDetailBoxes.shift()
          if (evicted && evicted !== boxRig) {
            releaseBoxDetails(evicted)
          }
        }
        return
      }
    }

    for (const boxRig of this.cachedDetailBoxes) {
      updateBoxHighlightRing(boxRig, null, [])
    }
  }

  private getActiveBoxRig(): BoxRig | undefined {
    if (!this.state.freezerId || !this.state.boxId) return undefined
    const activeRig = this.freezerRigs.find((r) => r.freezer.id === this.state.freezerId)
    return activeRig?.boxMap.get(this.state.boxId)
  }

  private applyDropInTubeOffset(details: BoxDetailLayer, dy: number): void {
    const { tubeBodyMesh, tubeLiquidMesh, tubeCapMesh, tubeBaseMatrices, highlightedTubeIndices } =
      details
    if (!tubeBodyMesh || !tubeLiquidMesh || !tubeCapMesh) return
    for (const tubeIdx of highlightedTubeIndices) {
      const baseIdx = tubeIdx * 3
      const bodyBase = tubeBaseMatrices[baseIdx]
      const liquidBase = tubeBaseMatrices[baseIdx + 1]
      const capBase = tubeBaseMatrices[baseIdx + 2]
      if (!bodyBase || !liquidBase || !capBase) continue

      this.tmpDropMatrix.copy(bodyBase)
      this.tmpDropMatrix.elements[13] = (this.tmpDropMatrix.elements[13] ?? 0) + dy
      tubeBodyMesh.setMatrixAt(tubeIdx, this.tmpDropMatrix)

      this.tmpDropMatrix.copy(liquidBase)
      this.tmpDropMatrix.elements[13] = (this.tmpDropMatrix.elements[13] ?? 0) + dy
      tubeLiquidMesh.setMatrixAt(tubeIdx, this.tmpDropMatrix)

      this.tmpDropMatrix.copy(capBase)
      this.tmpDropMatrix.elements[13] = (this.tmpDropMatrix.elements[13] ?? 0) + dy
      tubeCapMesh.setMatrixAt(tubeIdx, this.tmpDropMatrix)
    }
    tubeBodyMesh.instanceMatrix.needsUpdate = true
    tubeLiquidMesh.instanceMatrix.needsUpdate = true
    tubeCapMesh.instanceMatrix.needsUpdate = true
  }

  private restoreDropInTubeMatrices(details: BoxDetailLayer): void {
    this.applyDropInTubeOffset(details, 0)
  }

  private wakeUp(): void {
    this.idlePulseThrottle = false
    if (this.disposed || this.paused || this.rafId !== null) return
    this.lastTimestamp = performance.now()
    this.rafId = requestAnimationFrame(this.handleAnimationFrame)
  }

  private stopRaf(): void {
    this.idlePulseThrottle = false
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId)
      this.rafId = null
    }
  }

  private handleAnimationFrame = (now: number): void => {
    this.rafId = null
    if (this.disposed || this.paused) return

    const pulseMinIntervalMs =
      this.renderProfile.pulseMaxFps < 60 ? 1000 / this.renderProfile.pulseMaxFps : 0
    if (
      this.idlePulseThrottle &&
      pulseMinIntervalMs > 0 &&
      now - this.lastPulseRenderMs < pulseMinIntervalMs
    ) {
      this.rafId = requestAnimationFrame(this.handleAnimationFrame)
      return
    }

    const dt = Math.max(0, (now - this.lastTimestamp) / 1000)
    this.lastTimestamp = now
    this.elapsedSeconds += dt

    const settled = this.stepAnimations(dt)
    if (this.shadowNeedsUpdate) {
      if (this.renderProfile.enableShadows) {
        this.renderer.shadowMap.needsUpdate = true
      }
      this.shadowNeedsUpdate = false
    }
    this.renderer.render(this.scene, this.camera)
    this.lastPulseRenderMs = now

    const activeDetails = this.getActiveBoxRig()?.details ?? null
    const needsPulseLoop =
      this.state.stage === 'box_open' &&
      Boolean(activeDetails?.highlightPulseActive) &&
      !this.reducedMotion
    const needsDropLoop =
      this.state.stage === 'box_open' &&
      Boolean(
        activeDetails &&
          activeDetails.dropAnimProgress < 1 &&
          activeDetails.highlightedTubeIndices.length > 0,
      ) &&
      !this.reducedMotion

    this.idlePulseThrottle = settled && needsPulseLoop && !needsDropLoop && pulseMinIntervalMs > 0
    if (!settled || needsPulseLoop || needsDropLoop) {
      this.rafId = requestAnimationFrame(this.handleAnimationFrame)
    }
  }

  private computeCameraPreset(): CameraPreset {
    const activeRig = this.freezerRigs.find((r) => r.freezer.id === this.state.freezerId)
    this.ensureTargetHierarchyBuilt(activeRig)
    const railOffsetX = this.rightPanelCollapsed ? 0 : 0.08

    if (
      this.state.stage === 'box_open' &&
      activeRig &&
      this.state.shelfId &&
      this.state.cabinetId &&
      this.state.drawerId
    ) {
      const rackRig = activeRig.rackMap.get(`${this.state.shelfId}::${this.state.cabinetId}`)
      const drawerRig = activeRig.drawerMap.get(this.state.drawerId)
      if (rackRig && drawerRig) {
        const layout = computeBoxShowcaseLayout({
          rackRestX: rackRig.restPos.x,
          rackRestY: rackRig.restPos.y,
          rackRestZ: rackRig.restPos.z,
          rackMaxPull: rackRig.maxPullDistance,
          drawerLocalY: drawerRig.restY,
          drawerMaxPull: drawerRig.maxPullDistance,
          trayDepth: drawerRig.trayDepth,
          bodyDepth: FREEZER_DIMS.bodyDepth,
        })
        return {
          target: [layout.x + (this.rightPanelCollapsed ? 0 : 0.06), layout.y + 0.02, layout.z],
          distance: 0.72,
          azimuth: 0.04,
          elevation: 0.68,
        }
      }
    }

    if (
      this.state.stage === 'drawer_pulled' &&
      activeRig &&
      this.state.shelfId &&
      this.state.cabinetId
    ) {
      const rackRig = activeRig.rackMap.get(`${this.state.shelfId}::${this.state.cabinetId}`)
      const drawerRig = this.state.drawerId ? activeRig.drawerMap.get(this.state.drawerId) : undefined
      if (rackRig && drawerRig) {
        const focusY = rackRig.restPos.y + drawerRig.restY + 0.032
        const focusZ = rackRig.restPos.z + rackRig.maxPullDistance + drawerRig.maxPullDistance * 0.88
        return {
          target: [rackRig.restPos.x + railOffsetX * 0.65, focusY, focusZ],
          distance: 1.02,
          azimuth: 0.36,
          elevation: 0.62,
        }
      }
    }

    if (this.state.stage === 'rack_pulled' && activeRig && this.state.shelfId && this.state.cabinetId) {
      const rackRig = activeRig.rackMap.get(`${this.state.shelfId}::${this.state.cabinetId}`)
      if (rackRig) {
        return {
          target: [
            rackRig.restPos.x * 0.45 + railOffsetX,
            rackRig.restPos.y + 0.14,
            FREEZER_DIMS.bodyDepth / 2 + 0.25,
          ],
          distance: 1.85,
          azimuth: 0.36,
          elevation: 0.18,
        }
      }
    }

    if (this.state.stage === 'door_open') {
      return {
        target: [this.rightPanelCollapsed ? 0.02 : 0.07, 1.0, 0.12],
        distance: 2.55,
        azimuth: 0.24,
        elevation: 0.12,
      }
    }

    return {
      target: [0, 0.98, 0.08],
      distance: 3.05,
      azimuth: 0.22,
      elevation: 0.1,
    }
  }

  private applyCameraTransform(): void {
    const az = Math.max(-1.1, Math.min(1.3, this.camCurAzimuth + this.userAzimuthOffset))
    const el = Math.max(-0.22, Math.min(1.05, this.camCurElevation + this.userElevationOffset))
    const dist = Math.max(0.45, Math.min(7.5, this.camCurDistance * this.userZoomScale))

    const cosEl = Math.cos(el)
    const camX = this.camCurTarget.x + dist * cosEl * Math.sin(az)
    const camY = Math.max(0.24, this.camCurTarget.y + dist * Math.sin(el))
    const camZ = this.camCurTarget.z + dist * cosEl * Math.cos(az)

    this.camera.position.set(camX, camY, camZ)
    this.camera.lookAt(this.camCurTarget)
  }

  private stepAnimations(dt: number): boolean {
    let allSettled = true
    const rm = this.reducedMotion

    // 点击切换冰箱或阶段时平滑归正用户手动视角偏移，精准聚焦选中目标
    if (this.autoFocusPending && !this.isPointerDown) {
      this.userAzimuthOffset = damp(this.userAzimuthOffset, 0, 10, dt, rm)
      this.userElevationOffset = damp(this.userElevationOffset, 0, 10, dt, rm)
      this.userZoomScale = damp(this.userZoomScale, 1, 10, dt, rm)
      if (
        isSettled(this.userAzimuthOffset, 0) &&
        isSettled(this.userElevationOffset, 0) &&
        isSettled(this.userZoomScale, 1)
      ) {
        this.userAzimuthOffset = 0
        this.userElevationOffset = 0
        this.userZoomScale = 1
        this.autoFocusPending = false
      } else {
        allSettled = false
      }
    }

    // 1. 相机阻尼跟随
    const preset = this.computeCameraPreset()
    const nextTx = damp(this.camCurTarget.x, preset.target[0], 9.2, dt, rm)
    const nextTy = damp(this.camCurTarget.y, preset.target[1], 9.2, dt, rm)
    const nextTz = damp(this.camCurTarget.z, preset.target[2], 9.2, dt, rm)
    const nextAz = dampAngle(this.camCurAzimuth, preset.azimuth, 9.2, dt, rm)
    const nextEl = dampAngle(this.camCurElevation, preset.elevation, 9.2, dt, rm)
    const nextDist = damp(this.camCurDistance, preset.distance, 9.2, dt, rm)

    if (
      !isSettled(nextTx, preset.target[0]) ||
      !isSettled(nextTy, preset.target[1]) ||
      !isSettled(nextTz, preset.target[2]) ||
      !isSettled(nextAz, preset.azimuth) ||
      !isSettled(nextEl, preset.elevation) ||
      !isSettled(nextDist, preset.distance)
    ) {
      allSettled = false
    }

    this.camCurTarget.set(nextTx, nextTy, nextTz)
    this.camCurAzimuth = nextAz
    this.camCurElevation = nextEl
    this.camCurDistance = nextDist
    this.applyCameraTransform()

    // 2. 展厅阵列位置 + 五级并发交叉物理联锁动画（无 updateMatrixWorld 热路径调用）
    const activeIdx = Math.max(
      0,
      this.freezerRigs.findIndex((r) => r.freezer.id === this.state.freezerId),
    )
    let activeLightIntensity = 0

    for (let idx = 0; idx < this.freezerRigs.length; idx++) {
      const rig = this.freezerRigs[idx]
      if (!rig) continue

      const offset = idx - activeIdx
      const targetX = offset * 1.48
      const targetZ = -Math.abs(offset) * 0.42
      const targetRotY = offset === 0 ? 0 : -Math.sign(offset) * 0.14

      rig.rootGroup.position.x = damp(rig.rootGroup.position.x, targetX, 9, dt, rm)
      rig.rootGroup.position.z = damp(rig.rootGroup.position.z, targetZ, 9, dt, rm)
      rig.rootGroup.rotation.y = dampAngle(rig.rootGroup.rotation.y, targetRotY, 9, dt, rm)

      if (
        !isSettled(rig.rootGroup.position.x, targetX) ||
        !isSettled(rig.rootGroup.position.z, targetZ) ||
        !isSettled(rig.rootGroup.rotation.y, targetRotY)
      ) {
        allSettled = false
        this.shadowNeedsUpdate = true
      }

      const isActiveFreezer = rig.freezer.id === this.state.freezerId

      // 统计整机内部当前最大伸出量，用于门控联锁
      let maxRackPull = 0
      let maxDrawerPull = 0
      let maxBoxFly = 0
      let maxLidOpen = 0
      if (rig.interiorBuilt) {
        for (const shelf of rig.shelves) {
          for (const rack of shelf.racks) {
            maxRackPull = Math.max(maxRackPull, rack.pullProgress)
            if (rack.drawersBuilt) {
              for (const drawer of rack.drawers) {
                maxDrawerPull = Math.max(maxDrawerPull, drawer.pullOffset)
                for (const boxRig of drawer.boxes) {
                  maxBoxFly = Math.max(maxBoxFly, boxRig.flyProgress)
                  maxLidOpen = Math.max(maxLidOpen, Math.abs(boxRig.lidAngle))
                }
              }
            }
          }
        }
      }

      // 外门门控 + 联动压杆把手与共享腔灯
      const wantDoorOpen = isActiveFreezer && this.state.stage !== 'gallery'
      let targetDoorAngle = rig.doorAngle
      if (wantDoorOpen) {
        targetDoorAngle = OUTER_DOOR_OPEN_ANGLE
      } else if (
        maxRackPull < 0.03 &&
        maxDrawerPull < 0.03 &&
        maxBoxFly < 0.03 &&
        maxLidOpen < 0.03
      ) {
        targetDoorAngle = 0
      }

      rig.doorAngle = dampAngle(rig.doorAngle, targetDoorAngle, 8.8, dt, rm)
      rig.doorPivot.rotation.y = rig.doorAngle
      if (!isSettled(rig.doorAngle, targetDoorAngle)) {
        allSettled = false
        this.shadowNeedsUpdate = true
      }

      // 一级按需构建与对称释放：开门或门未全闭时确保内腔构建，完全关门且内部动画收敛后立即释放内腔
      if ((wantDoorOpen || rig.doorAngle < -0.01) && !rig.interiorBuilt) {
        ensureFreezerInteriorBuilt(rig, this.sharedAssets, false)
        this.shadowNeedsUpdate = true
      }
      const hasPendingInteriorMotion =
        maxRackPull > 0.002 ||
        maxDrawerPull > 0.002 ||
        maxBoxFly > 0.0005 ||
        maxLidOpen > 0.002
      if (!wantDoorOpen && rig.doorAngle >= -0.005 && rig.interiorBuilt && !hasPendingInteriorMotion) {
        this.releaseFreezerWithCacheCleanup(rig)
        this.shadowNeedsUpdate = true
      }

      // 外门完全闭合时彻底剔除腔内网格，省去数百节点遍历与着色开销
      const interiorVisible = rig.doorAngle < -0.02
      rig.interiorGroup.visible = interiorVisible

      const openRatio = Math.min(1, Math.max(0, -rig.doorAngle / 1.5))
      const targetLeverAngle = wantDoorOpen && rig.doorAngle > -0.45 ? 0.34 : 0
      const nextLeverAngle = dampAngle(
        rig.handleLeverPivot.rotation.z,
        targetLeverAngle,
        15,
        dt,
        rm,
      )
      rig.handleLeverPivot.rotation.z = nextLeverAngle
      if (!isSettled(nextLeverAngle, targetLeverAngle)) {
        allSettled = false
        this.shadowNeedsUpdate = true
      }

      if (isActiveFreezer) {
        activeLightIntensity = openRatio * 0.85
        this.sharedCavityLight.position.set(
          rig.rootGroup.position.x,
          1.56,
          rig.rootGroup.position.z + FREEZER_DIMS.bodyDepth * 0.25,
        )
      }

      if (!interiorVisible || !rig.interiorBuilt) {
        continue
      }

      // 逐层绝热内门 + 冻存架 + 单层抽屉 + 冻存盒并发同步推进
      for (let sIdx = 0; sIdx < rig.shelves.length; sIdx++) {
        const shelf = rig.shelves[sIdx]
        if (!shelf) continue

        let shelfMaxRackPull = 0
        let shelfMaxDrawerPull = 0
        let shelfMaxBoxFly = 0
        for (const rack of shelf.racks) {
          shelfMaxRackPull = Math.max(shelfMaxRackPull, rack.pullProgress)
          if (rack.drawersBuilt) {
            for (const drawer of rack.drawers) {
              shelfMaxDrawerPull = Math.max(shelfMaxDrawerPull, drawer.pullOffset)
              for (const boxRig of drawer.boxes) {
                shelfMaxBoxFly = Math.max(shelfMaxBoxFly, boxRig.flyProgress)
              }
            }
          }
        }

        // 绝热内门逐层级联丝滑展开
        let targetInnerAngle = shelf.innerDoorAngle
        if (wantDoorOpen && rig.doorAngle < -(0.72 + sIdx * 0.08)) {
          targetInnerAngle = INNER_DOOR_OPEN_ANGLE
        } else if (
          shelfMaxRackPull < 0.03 &&
          shelfMaxDrawerPull < 0.03 &&
          shelfMaxBoxFly < 0.03
        ) {
          targetInnerAngle = 0
        }

        shelf.innerDoorAngle = dampAngle(shelf.innerDoorAngle, targetInnerAngle, 9.5, dt, rm)
        shelf.innerDoorPivot.rotation.y = shelf.innerDoorAngle
        if (!isSettled(shelf.innerDoorAngle, targetInnerAngle)) {
          allSettled = false
        }

        for (const rack of shelf.racks) {
          const isTargetRack =
            isActiveFreezer &&
            (this.state.stage === 'rack_pulled' ||
              this.state.stage === 'drawer_pulled' ||
              this.state.stage === 'box_open') &&
            this.state.shelfId === shelf.shelf.id &&
            this.state.cabinetId === rack.cabinet.id

          let rackMaxDrawerPull = 0
          let rackMaxBoxFly = 0
          let rackMaxLidOpen = 0
          if (rack.drawersBuilt) {
            for (const drawer of rack.drawers) {
              rackMaxDrawerPull = Math.max(rackMaxDrawerPull, drawer.pullOffset)
              for (const boxRig of drawer.boxes) {
                rackMaxBoxFly = Math.max(rackMaxBoxFly, boxRig.flyProgress)
                rackMaxLidOpen = Math.max(rackMaxLidOpen, Math.abs(boxRig.lidAngle))
              }
            }
          }

          // 并发换架：新架同步拉出，旧架抽屉退至一半即同步推进箱内
          let targetRackPull = rack.pullProgress
          if (isTargetRack && rig.doorAngle < -1.1 && shelf.innerDoorAngle < -0.85) {
            targetRackPull = 1
          } else if (
            !isTargetRack &&
            rackMaxDrawerPull < rack.maxPullDistance * 0.5 &&
            rackMaxBoxFly < 0.45 &&
            rackMaxLidOpen < 0.35
          ) {
            targetRackPull = 0
          }

          rack.pullProgress = damp(rack.pullProgress, targetRackPull, 10.5, dt, rm)
          const curRackZ = rack.restPos.z + rack.maxPullDistance * rack.pullProgress
          rack.rackGroup.position.z = curRackZ
          if (!isSettled(rack.pullProgress, targetRackPull)) {
            allSettled = false
          }

          // 二级按需构建与对称释放：目标架或架抽出时建精细抽屉与抽屉标，推回收敛后立即对称释放
          if (isTargetRack || rack.pullProgress > 0.005) {
            if (!rack.drawersBuilt) {
              ensureRackDetailedDrawersBuilt(rack, this.sharedAssets)
            }
            ensureRackDrawerLabelsBuilt(rack, rack.detailBag)
          } else if (!isTargetRack && rack.pullProgress <= 0.002 && rack.drawersBuilt) {
            this.releaseRackWithCacheCleanup(rack)
          }

          // 双模式 LOD 切换：未抽出架用静态 InstancedMesh，抽出后切精细抽屉组；同时互锁实心区块代理显隐
          const isRackPulledVisible = rack.pullProgress > 0.005
          rack.detailedDrawersGroup.visible = isRackPulledVisible
          rack.staticBoxesGroup.visible = !isRackPulledVisible
          rack.hitProxyMesh.visible = !isTargetRack && !isRackPulledVisible

          const targetLedMat = isTargetRack
            ? this.sharedAssets.ledActiveMat
            : this.sharedAssets.ledIdleMat
          if (rack.ledMesh.material !== targetLedMat) {
            rack.ledMesh.material = targetLedMat
          }

          if (!isRackPulledVisible || !rack.drawersBuilt) {
            continue
          }

          for (const drawer of rack.drawers) {
            const isDrawerStageActive =
              this.state.stage === 'drawer_pulled' || this.state.stage === 'box_open'
            const isTargetDrawer =
              isTargetRack && isDrawerStageActive && this.state.drawerId === drawer.drawer.id

            let drawerMaxBoxFly = 0
            let drawerMaxLidOpen = 0
            for (const b of drawer.boxes) {
              drawerMaxBoxFly = Math.max(drawerMaxBoxFly, b.flyProgress)
              drawerMaxLidOpen = Math.max(drawerMaxLidOpen, Math.abs(b.lidAngle))
            }

            // 并发切换抽屉：新层同步拉出，旧层在旧盒半数回落后同步退回
            let targetDrawerPull = drawer.pullOffset
            if (isTargetDrawer && rack.pullProgress > 0.45) {
              targetDrawerPull = drawer.maxPullDistance
            } else if (
              !isTargetDrawer &&
              drawerMaxBoxFly < 0.55 &&
              drawerMaxLidOpen < 0.45
            ) {
              const isHoverHint =
                isTargetRack &&
                this.state.stage === 'rack_pulled' &&
                this.hoveredDrawerId === drawer.drawer.id
              targetDrawerPull = isHoverHint ? 0.045 : 0
            }

            drawer.pullOffset = damp(drawer.pullOffset, targetDrawerPull, 11, dt, rm)
            const curDrawerZ = drawer.restZ + drawer.pullOffset
            drawer.drawerGroup.position.z = curDrawerZ
            drawer.hitProxyMesh.visible = !isTargetDrawer && drawer.pullOffset <= 0.08
            if (!isSettled(drawer.pullOffset, targetDrawerPull)) {
              allSettled = false
            }

            const targetDrawerLedMat = isTargetDrawer
              ? this.sharedAssets.drawerLedActiveMat
              : this.sharedAssets.drawerLedIdleMat
            if (drawer.ledMesh.material !== targetDrawerLedMat) {
              drawer.ledMesh.material = targetDrawerLedMat
            }

            // 三级按需构建与对称释放：抽屉抽出时构建盒标，收回后立即对称释放动态盒标
            if (isTargetDrawer || drawer.pullOffset > 0.005) {
              ensureDrawerBoxLabelsBuilt(drawer, rack.detailBag, this.state.boxId)
            } else if (
              !isTargetDrawer &&
              drawer.pullOffset <= 0.002 &&
              drawer.boxes.some(
                (b) =>
                  b.labelMesh !== null ||
                  b.overviewLabelMesh !== null ||
                  b.emptyBayLabelMesh !== null ||
                  b.overviewLabelDisposables.length > 0,
              )
            ) {
              releaseDrawerBoxLabels(drawer)
            }

            for (const boxRig of drawer.boxes) {
              const isTargetBox =
                isActiveFreezer &&
                this.state.stage === 'box_open' &&
                this.state.boxId === boxRig.box.id

              const isDrawerReady = drawer.pullOffset >= drawer.maxPullDistance * 0.42

              let targetFly = boxRig.flyProgress
              let targetLid = boxRig.lidAngle

              if (isTargetBox && rack.pullProgress > 0.5 && isDrawerReady) {
                targetFly = 1
                targetLid = boxRig.flyProgress > 0.5 ? BOX_LID_OPEN_ANGLE : 0
              } else {
                targetLid = 0
                // 合盖至半途即同步沿抛物弧线归位，拒绝冗长串行等待
                if (Math.abs(boxRig.lidAngle) < 0.75) {
                  targetFly = 0
                }
              }

              boxRig.flyProgress = damp(boxRig.flyProgress, targetFly, 10.5, dt, rm)
              boxRig.lidAngle = dampAngle(boxRig.lidAngle, targetLid, 13, dt, rm)
              boxRig.lidPivot.rotation.x = boxRig.lidAngle

              const boxSlotKey = `${rig.freezer.id}|${shelf.shelf.id}|${rack.cabinet.id}|${drawer.drawer.id}|${boxRig.box.id}`
              const relocateActive = Boolean(this.relocateOverlay?.active)
              const isStagedTarget =
                relocateActive && Boolean(this.relocateOverlay?.stagedTargetMap.has(boxSlotKey))
              const isVacatedSource =
                relocateActive &&
                !isStagedTarget &&
                Boolean(this.relocateOverlay?.vacatedSourceKeys.has(boxSlotKey))

              if (isStagedTarget) {
                boxRig.physicalGroup.visible = true
                boxRig.emptyBayGroup.visible = false
                ensureBoxOverviewLabelBuilt(boxRig, rack.detailBag)
              } else if (isVacatedSource) {
                this.evictBoxDetailsFromCache(boxRig)
                if (
                  boxRig.labelMesh !== null ||
                  boxRig.overviewLabelMesh !== null ||
                  boxRig.overviewLabelDisposables.length > 0
                ) {
                  releasePhysicalBoxLabels(boxRig)
                }
                ensureEmptyBayLabelBuilt(boxRig)
                boxRig.physicalGroup.visible = false
                boxRig.emptyBayGroup.visible = true
              } else if (boxRig.hasStoredSamples) {
                boxRig.physicalGroup.visible = true
                boxRig.emptyBayGroup.visible = false
              } else {
                // 未使用空盒位默认置空：仅在展开入库或动画期间临时显现物理实体盒，合盖归位后仅释放物理盒标签并保留空槽标
                const isEmptyBoxActive =
                  isTargetBox ||
                  boxRig.flyProgress > 0.0005 ||
                  Math.abs(boxRig.lidAngle) > 0.002
                if (isEmptyBoxActive) {
                  boxRig.physicalGroup.visible = true
                  boxRig.emptyBayGroup.visible = false
                  ensureBoxOverviewLabelBuilt(boxRig, rack.detailBag)
                } else {
                  this.evictBoxDetailsFromCache(boxRig)
                  if (
                    boxRig.labelMesh !== null ||
                    boxRig.overviewLabelMesh !== null ||
                    boxRig.overviewLabelDisposables.length > 0
                  ) {
                    releasePhysicalBoxLabels(boxRig)
                  }
                  boxRig.physicalGroup.visible = false
                  boxRig.emptyBayGroup.visible = true
                }
              }

              // 开盒时略微淡化顶盖俯视简标以免干扰内部冻存管查看
              if (boxRig.overviewLabelMesh) {
                const labelMat = boxRig.overviewLabelMesh.material as THREE.MeshBasicMaterial
                const targetOpacity = boxRig.flyProgress > 0.35 ? 0.25 : 0.94
                if (Math.abs(labelMat.opacity - targetOpacity) > 0.02) {
                  labelMat.opacity = damp(labelMat.opacity, targetOpacity, 10, dt, rm)
                }
              }

              // 单层抽屉拉出选盒时区分悬停：空盒位点亮空槽边框不飘浮，实体盒微抬升 + 底托高亮
              const isHoverBox =
                this.state.stage === 'drawer_pulled' &&
                isTargetDrawer &&
                this.hoveredBoxId === boxRig.box.id
              const isPhysicalVisible = boxRig.physicalGroup.visible
              const baseStagedLift = isStagedTarget ? 0.01 : 0
              const targetLift = isPhysicalVisible
                ? Math.max(baseStagedLift, isHoverBox ? 0.018 : 0)
                : 0
              boxRig.hoverLift = damp(boxRig.hoverLift, targetLift, 15, dt, rm)
              if (boxRig.selectionFrameMesh) {
                boxRig.selectionFrameMesh.visible = isPhysicalVisible && (isHoverBox || isStagedTarget)
              }
              if (boxRig.emptyBayHoverMesh) {
                boxRig.emptyBayHoverMesh.visible = isHoverBox && !isPhysicalVisible
              }

              if (
                !isSettled(boxRig.flyProgress, targetFly) ||
                !isSettled(boxRig.lidAngle, targetLid) ||
                !isSettled(boxRig.hoverLift, targetLift)
              ) {
                allSettled = false
              }

              if (boxRig.flyProgress > 0.0005) {
                // 纯局部平移差值 + 抛物拱起轨迹，零干涉跨越邻盒直达前展净空位
                const layout = computeBoxShowcaseLayout({
                  rackRestX: rack.restPos.x,
                  rackRestY: rack.restPos.y,
                  rackRestZ: rack.restPos.z,
                  rackMaxPull: rack.maxPullDistance,
                  drawerLocalY: drawer.restY,
                  drawerMaxPull: drawer.maxPullDistance,
                  trayDepth: drawer.trayDepth,
                  bodyDepth: FREEZER_DIMS.bodyDepth,
                })
                const localTargetX = layout.x - rack.rackGroup.position.x - drawer.drawerGroup.position.x
                const localTargetY = layout.y - rack.rackGroup.position.y - drawer.drawerGroup.position.y
                const localTargetZ = layout.z - curRackZ - curDrawerZ
                const arcLift = computeBoxArcLift(boxRig.flyProgress)

                const t = boxRig.flyProgress
                boxRig.boxGroup.position.set(
                  boxRig.restLocalPos.x + (localTargetX - boxRig.restLocalPos.x) * t,
                  boxRig.restLocalPos.y + (localTargetY - boxRig.restLocalPos.y) * t + arcLift,
                  boxRig.restLocalPos.z + (localTargetZ - boxRig.restLocalPos.z) * t,
                )
                const maxSpan = Math.max(boxRig.boxWidth, boxRig.boxDepth)
                const showcaseScale = maxSpan > 0 ? 0.25 / maxSpan : 1.8
                const curScale = 1 + (showcaseScale - 1) * t
                boxRig.boxGroup.scale.setScalar(curScale)
                boxRig.boxGroup.rotation.set(layout.tiltX * t, 0, 0)
              } else {
                boxRig.boxGroup.position.set(
                  boxRig.restLocalPos.x,
                  boxRig.restLocalPos.y + boxRig.hoverLift,
                  boxRig.restLocalPos.z,
                )
                boxRig.boxGroup.scale.setScalar(1)
                boxRig.boxGroup.rotation.set(0, 0, 0)
              }

              const details = boxRig.details
              if (details?.hoverGhostTubeGroup?.visible) {
                if (rm) {
                  details.hoverGhostTubeGroup.position.y = 0
                } else {
                  details.hoverGhostTubeGroup.position.y =
                    (Math.sin(this.elapsedSeconds * 4.5) * 0.5 + 0.5) * (boxRig.boxHeight * 0.05)
                  allSettled = false
                }
              }
              if (
                details?.highlightRingsMesh &&
                details.highlightRingsMesh.visible &&
                details.highlightPulseActive
              ) {
                const ringY = boxRig.boxHeight * 0.74 + 0.004
                const baseRingScale = details.cellPitch * 0.96
                const matchedIndices = details.highlightedSlotIndices
                const ringCount = Math.min(matchedIndices.length, details.highlightRingsMesh.count)

                if (rm) {
                  for (let i = 0; i < ringCount; i++) {
                    const slot = details.slotLookup[matchedIndices[i]!]
                    if (!slot) continue
                    this.tmpPulseDummy.position.set(slot.localX, ringY, slot.localZ)
                    this.tmpPulseDummy.rotation.set(0, 0, 0)
                    this.tmpPulseDummy.scale.set(baseRingScale, 1, baseRingScale)
                    this.tmpPulseDummy.updateMatrix()
                    details.highlightRingsMesh.setMatrixAt(i, this.tmpPulseDummy.matrix)
                  }
                  details.highlightRingsMesh.instanceMatrix.needsUpdate = true
                  this.sharedAssets.highlightRingMat.opacity = 0.95
                } else {
                  const basePhase = this.elapsedSeconds * Math.PI * 2 * HIGHLIGHT_PULSE_HZ
                  for (let i = 0; i < ringCount; i++) {
                    const slot = details.slotLookup[matchedIndices[i]!]
                    if (!slot) continue
                    const wave = 0.5 + 0.5 * Math.sin(basePhase - i * 0.42)
                    const s = baseRingScale * (0.94 + 0.14 * wave)
                    const floatY = ringY + boxRig.boxHeight * 0.045 * wave
                    this.tmpPulseDummy.position.set(slot.localX, floatY, slot.localZ)
                    this.tmpPulseDummy.rotation.set(0, 0, 0)
                    this.tmpPulseDummy.scale.set(s, 1, s)
                    this.tmpPulseDummy.updateMatrix()
                    details.highlightRingsMesh.setMatrixAt(i, this.tmpPulseDummy.matrix)
                  }
                  details.highlightRingsMesh.instanceMatrix.needsUpdate = true
                  const globalWave = 0.5 + 0.5 * Math.sin(basePhase)
                  this.sharedAssets.highlightRingMat.opacity = 0.72 + 0.28 * globalWave
                }
              }

              if (
                details &&
                details.dropAnimProgress < 1 &&
                details.highlightedTubeIndices.length > 0
              ) {
                if (rm) {
                  details.dropAnimProgress = 1
                  this.restoreDropInTubeMatrices(details)
                } else {
                  allSettled = false
                  const readyToDrop =
                    isTargetBox &&
                    boxRig.flyProgress >= 0.55 &&
                    Math.abs(boxRig.lidAngle) >= 0.35
                  if (readyToDrop) {
                    const clampedDt = Math.max(0, Math.min(dt, 0.1))
                    details.dropAnimProgress = Math.min(
                      1,
                      details.dropAnimProgress + clampedDt / 0.5,
                    )
                  }
                  if (details.dropAnimProgress >= 1) {
                    this.restoreDropInTubeMatrices(details)
                  } else {
                    const t = details.dropAnimProgress
                    const eased = 1 - Math.pow(1 - t, 3)
                    const dy = readyToDrop ? (1 - eased) * 0.04 : 0.04
                    this.applyDropInTubeOffset(details, dy)
                  }
                }
              }
            }
          }
        }
      }
    }

    this.sharedCavityLight.intensity = activeLightIntensity
    return allSettled
  }

  private handlePointerDown(ev: PointerEvent): void {
    if (ev.button !== 0) return
    this.isPointerDown = true
    this.autoFocusPending = false
    this.pointerDragged = false
    this.pointerDownX = ev.clientX
    this.pointerDownY = ev.clientY
    this.lastPointerX = ev.clientX
    this.lastPointerY = ev.clientY
    this.renderer.domElement.style.cursor = 'grabbing'
  }

  private handlePointerMove(ev: PointerEvent): void {
    if (this.isPointerDown) {
      const dx = ev.clientX - this.lastPointerX
      const dy = ev.clientY - this.lastPointerY
      this.lastPointerX = ev.clientX
      this.lastPointerY = ev.clientY

      const totalDist = Math.hypot(
        ev.clientX - this.pointerDownX,
        ev.clientY - this.pointerDownY,
      )
      if (totalDist >= CLICK_MOVE_THRESHOLD_PX) {
        this.pointerDragged = true
        this.clearHover()
      }

      this.userAzimuthOffset = Math.max(
        -0.95,
        Math.min(0.95, this.userAzimuthOffset - dx * 0.0055),
      )
      this.userElevationOffset = Math.max(
        -0.32,
        Math.min(0.65, this.userElevationOffset + dy * 0.0045),
      )
      this.wakeUp()
      return
    }

    const now = performance.now()
    if (now - this.lastHoverCheckMs < 40) return
    this.lastHoverCheckMs = now
    this.updateHover(ev)
  }

  private handlePointerUp(ev: PointerEvent): void {
    const wasDown = this.isPointerDown
    this.isPointerDown = false
    this.renderer.domElement.style.cursor = 'grab'

    if (!wasDown) return
    const dist = Math.hypot(ev.clientX - this.pointerDownX, ev.clientY - this.pointerDownY)
    if (dist < CLICK_MOVE_THRESHOLD_PX && !this.pointerDragged) {
      this.handleSceneClick(ev)
    }
  }

  private handlePointerLeave(): void {
    this.isPointerDown = false
    this.renderer.domElement.style.cursor = 'grab'
    this.clearHover()
  }

  private handleWheel(ev: WheelEvent): void {
    ev.preventDefault()
    const delta = Math.sign(ev.deltaY) * 0.08
    this.userZoomScale = Math.max(0.55, Math.min(1.85, this.userZoomScale + delta))
    this.wakeUp()
  }

  private handleDoubleClick(): void {
    this.resetCamera()
  }

  private clearHover(): void {
    const hoverTargetChanged = this.hoveredDrawerId !== null || this.hoveredBoxId !== null
    this.hoveredDrawerId = null
    this.hoveredBoxId = null
    this.setHoveredEmptySlot(null, null)
    if (hoverTargetChanged) {
      this.wakeUp()
    }
    if (this.lastHoverKey !== '') {
      this.lastHoverKey = ''
      this.callbacks.onHoverChange?.(null)
    }
  }

  private isMeshUserData(raw: unknown): raw is FreezerMeshUserData {
    return typeof raw === 'object' && raw !== null && typeof (raw as { kind?: unknown }).kind === 'string'
  }

  private isObjectVisibleInHierarchy(obj: THREE.Object3D): boolean {
    let cur: THREE.Object3D | null = obj
    while (cur) {
      if (!cur.visible) return false
      cur = cur.parent
    }
    return true
  }

  /** 按当前交互阶段精准裁剪 Raycaster 拾取对象集（未开架识别实心区块，消除镂空穿透与误点空白） */
  private getPickRootsForCurrentStage(): THREE.Object3D[] {
    const targets: THREE.Object3D[] = []

    if (this.state.stage === 'gallery') {
      for (const rig of this.freezerRigs) {
        targets.push(...rig.shellPickObjects)
      }
      return targets
    }

    const activeRig = this.freezerRigs.find((r) => r.freezer.id === this.state.freezerId)
    for (const rig of this.freezerRigs) {
      targets.push(...rig.shellPickObjects)
    }
    if (!activeRig) {
      return targets
    }

    this.ensureTargetHierarchyBuilt(activeRig)

    const activeRack =
      this.state.shelfId && this.state.cabinetId
        ? activeRig.rackMap.get(`${this.state.shelfId}::${this.state.cabinetId}`)
        : undefined

    // 所有未抽出冻存架均优先使用完整实心区块 hitProxyMesh 拦截射线，绝不穿透到后方邻架或冷室后壁
    for (const shelf of activeRig.shelves) {
      for (const rack of shelf.racks) {
        if (rack !== activeRack || this.state.stage === 'door_open') {
          targets.push(rack.hitProxyMesh)
        }
      }
    }

    if (this.state.stage === 'door_open' || !activeRack) {
      return targets
    }

    if (this.state.stage === 'rack_pulled') {
      // 仅允许拾取当前已抽出冻存架内的各层抽屉（含整层实心区块代理）
      for (const drawer of activeRack.drawers) {
        targets.push(drawer.drawerGroup)
      }
      return targets
    }

    // drawer_pulled / box_open：当前拉出抽屉拾取盒体及自身托盘防穿透；同架其余抽屉保持可一键切换
    for (const drawer of activeRack.drawers) {
      if (drawer.drawer.id === this.state.drawerId) {
        for (const boxRig of drawer.boxes) {
          targets.push(boxRig.boxGroup)
        }
        targets.push(drawer.trayMesh)
        if (drawer.labelMesh) {
          targets.push(drawer.labelMesh)
        }
      } else {
        targets.push(drawer.drawerGroup)
      }
    }

    return targets
  }

  private pickSceneTarget(clientX: number, clientY: number): {
    userData: FreezerMeshUserData
    slotMeta: SlotInstanceMeta | null
  } | null {
    const rect = this.renderer.domElement.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return null

    this.pointerNdc.x = ((clientX - rect.left) / rect.width) * 2 - 1
    this.pointerNdc.y = -((clientY - rect.top) / rect.height) * 2 + 1
    this.raycaster.setFromCamera(this.pointerNdc, this.camera)

    const pickRoots = this.getPickRootsForCurrentStage()
    const intersects = this.raycaster
      .intersectObjects(pickRoots, true)
      .filter((hit) => this.isObjectVisibleInHierarchy(hit.object))
    if (intersects.length === 0) return null

    if (this.state.stage === 'box_open') {
      for (const hit of intersects) {
        const rawUd: unknown = hit.object.userData
        if (
          this.isMeshUserData(rawUd) &&
          rawUd.kind === 'tube_grid' &&
          rawUd.boxId === this.state.boxId &&
          typeof hit.instanceId === 'number'
        ) {
          const slotMeta = this.resolveSlotMeta(rawUd, hit.object, hit.instanceId)
          return { userData: rawUd, slotMeta }
        }
      }
    }

    for (const hit of intersects) {
      const rawUd: unknown = hit.object.userData
      if (!this.isMeshUserData(rawUd)) continue
      if (rawUd.kind === 'tube_grid' && typeof hit.instanceId === 'number') {
        if (this.state.stage !== 'box_open' || rawUd.boxId !== this.state.boxId) {
          continue
        }
        const slotMeta = this.resolveSlotMeta(rawUd, hit.object, hit.instanceId)
        return { userData: rawUd, slotMeta }
      }
      return { userData: rawUd, slotMeta: null }
    }
    return null
  }

  private resolveSlotMeta(
    ud: Extract<FreezerMeshUserData, { kind: 'tube_grid' }>,
    hitObject: THREE.Object3D,
    instanceId: number,
  ): SlotInstanceMeta | null {
    const rig = this.freezerRigs.find((r) => r.freezer.id === ud.freezerId)
    const boxRig = rig?.boxMap.get(ud.boxId)
    const details = boxRig?.details
    if (!details) return null

    if (
      hitObject === details.tubeCapMesh ||
      hitObject === details.tubeBodyMesh ||
      hitObject === details.tubeLiquidMesh
    ) {
      return details.occupiedSlotLookup[instanceId] ?? null
    }
    if (
      hitObject === details.emptySlotMesh ||
      hitObject === details.emptySlotBottomMesh ||
      hitObject === details.emptySlotHitMesh
    ) {
      return details.emptySlotLookup[instanceId] ?? null
    }
    return null
  }

  private setHoveredEmptySlot(boxId: string | null, slotLabel: string | null): void {
    if (this.hoveredEmptySlotBoxId === boxId && this.hoveredEmptySlotLabel === slotLabel) {
      return
    }
    if (this.hoveredEmptySlotBoxId && this.hoveredEmptySlotBoxId !== boxId) {
      for (const rig of this.freezerRigs) {
        const oldBoxRig = rig.boxMap.get(this.hoveredEmptySlotBoxId)
        if (oldBoxRig) {
          updateBoxHoverGhostTube(oldBoxRig, null)
          break
        }
      }
    }
    this.hoveredEmptySlotBoxId = boxId
    this.hoveredEmptySlotLabel = slotLabel
    if (boxId) {
      for (const rig of this.freezerRigs) {
        const nextBoxRig = rig.boxMap.get(boxId)
        if (nextBoxRig) {
          updateBoxHoverGhostTube(nextBoxRig, slotLabel)
          break
        }
      }
    } else if (this.hoveredEmptySlotBoxId === null) {
      for (const cachedBox of this.cachedDetailBoxes) {
        updateBoxHoverGhostTube(cachedBox, null)
      }
    }
    this.wakeUp()
  }

  private setHoverTargets(drawerId: string | null, boxId: string | null): void {
    if (this.hoveredDrawerId !== drawerId || this.hoveredBoxId !== boxId) {
      this.hoveredDrawerId = drawerId
      this.hoveredBoxId = boxId
      this.wakeUp()
    }
  }

  private updateHover(ev: PointerEvent): void {
    const hit = this.pickSceneTarget(ev.clientX, ev.clientY)
    if (!hit) {
      this.renderer.domElement.style.cursor =
        this.state.stage === 'gallery' ? 'grab' : 'pointer'
      this.clearHover()
      return
    }

    const { userData, slotMeta } = hit
    const intent = resolveSceneClickIntent(this.state, hit, this.freezers)
    this.renderer.domElement.style.cursor = intent.type === 'none' ? 'grab' : 'pointer'

    // 非 gallery 态悬停收口：命中外围背景冰箱或机壳/门体时置空整机浮窗，避免遮挡精操作视线
    if (
      this.state.stage !== 'gallery' &&
      (userData.freezerId !== this.state.freezerId ||
        userData.kind === 'freezer' ||
        userData.kind === 'door')
    ) {
      this.clearHover()
      return
    }

    const rig = this.freezerRigs.find((r) => r.freezer.id === userData.freezerId)
    if (!rig) return

    const rect = this.renderer.domElement.getBoundingClientRect()
    const screenX = ev.clientX - rect.left
    const screenY = ev.clientY - rect.top

    if (userData.kind === 'tube_grid' && slotMeta) {
      this.setHoverTargets(userData.drawerId, userData.boxId)
      if (
        this.state.stage === 'box_open' &&
        !slotMeta.occupied &&
        userData.boxId === this.state.boxId
      ) {
        this.setHoveredEmptySlot(userData.boxId, slotMeta.label)
      } else {
        this.setHoveredEmptySlot(null, null)
      }
      this.lastHoverKey = `tube:${userData.boxId}:${slotMeta.label}`
      const boxRig = rig.boxMap.get(userData.boxId)
      const sample = slotMeta.sampleId ? (this.recordMap.get(slotMeta.sampleId) ?? null) : null
      this.callbacks.onHoverChange?.({
        kind: slotMeta.occupied ? 'tube' : 'empty_slot',
        screenX,
        screenY,
        freezerId: rig.freezer.id,
        freezerName: rig.freezer.name,
        shelfId: userData.shelfId,
        cabinetId: userData.cabinetId,
        drawerId: userData.drawerId,
        boxId: userData.boxId,
        boxName: boxRig?.box.name,
        position: slotMeta.label,
        sample,
      })
      return
    }

    this.setHoveredEmptySlot(null, null)

    if (userData.kind === 'box') {
      if (this.state.stage === 'rack_pulled') {
        // 抽架未抽单层时，悬停在架上提示所属单层抽屉，不直接剧透或触发盒操作
        this.setHoverTargets(userData.drawerId, null)
        const drawerRig = rig.drawerMap.get(userData.drawerId)
        this.lastHoverKey = `drawer:${userData.drawerId}`
        this.callbacks.onHoverChange?.({
          kind: 'drawer',
          screenX,
          screenY,
          freezerId: rig.freezer.id,
          freezerName: rig.freezer.name,
          shelfId: userData.shelfId,
          cabinetId: userData.cabinetId,
          drawerId: userData.drawerId,
          drawerName: drawerRig?.drawer.name,
          boxCount: drawerRig?.boxes.length,
          occupiedCount: drawerRig?.occupiedCount,
          totalCount: drawerRig?.totalCount,
        })
        return
      }
      this.setHoverTargets(userData.drawerId, userData.boxId)
      const boxRig = rig.boxMap.get(userData.boxId)
      this.lastHoverKey = `box:${userData.boxId}`
      this.callbacks.onHoverChange?.({
        kind: 'box',
        screenX,
        screenY,
        freezerId: rig.freezer.id,
        freezerName: rig.freezer.name,
        shelfId: userData.shelfId,
        cabinetId: userData.cabinetId,
        drawerId: userData.drawerId,
        boxId: userData.boxId,
        boxName: boxRig?.box.name,
        occupiedCount: boxRig?.occupiedCount,
        totalCount: boxRig ? boxRig.box.rows * boxRig.box.cols : undefined,
      })
      return
    }

    if (userData.kind === 'drawer') {
      this.setHoverTargets(userData.drawerId, null)
      const drawerRig = rig.drawerMap.get(userData.drawerId)
      this.lastHoverKey = `drawer:${userData.drawerId}`
      this.callbacks.onHoverChange?.({
        kind: 'drawer',
        screenX,
        screenY,
        freezerId: rig.freezer.id,
        freezerName: rig.freezer.name,
        shelfId: userData.shelfId,
        cabinetId: userData.cabinetId,
        drawerId: userData.drawerId,
        drawerName: drawerRig?.drawer.name,
        boxCount: drawerRig?.boxes.length,
        occupiedCount: drawerRig?.occupiedCount,
        totalCount: drawerRig?.totalCount,
      })
      return
    }

    if (userData.kind === 'rack') {
      this.setHoverTargets(null, null)
      const rackRig = rig.rackMap.get(`${userData.shelfId}::${userData.cabinetId}`)
      this.lastHoverKey = `rack:${userData.shelfId}:${userData.cabinetId}`
      this.callbacks.onHoverChange?.({
        kind: 'rack',
        screenX,
        screenY,
        freezerId: rig.freezer.id,
        freezerName: rig.freezer.name,
        shelfId: userData.shelfId,
        cabinetId: userData.cabinetId,
        boxName: rackRig?.cabinet.name,
      })
      return
    }

    this.setHoverTargets(null, null)
    this.lastHoverKey = `freezer:${rig.freezer.id}`
    this.callbacks.onHoverChange?.({
      kind: 'freezer',
      screenX,
      screenY,
      freezerId: rig.freezer.id,
      freezerName: rig.freezer.name,
      occupiedCount: rig.occupiedCount,
      totalCount: rig.totalCount,
      sampleCount: rig.sampleCount,
      usedBoxCount: rig.usedBoxCount,
      totalBoxCount: rig.totalBoxCount,
    })
  }

  private handleSceneClick(ev: PointerEvent): void {
    const hit = this.pickSceneTarget(ev.clientX, ev.clientY)
    const intent = resolveSceneClickIntent(this.state, hit, this.freezers)

    switch (intent.type) {
      case 'none':
        return
      case 'step_back':
        this.callbacks.onStepBack?.()
        return
      case 'select_freezer':
        this.callbacks.onSelectFreezer?.(intent.freezerId)
        return
      case 'open_door':
        this.callbacks.onOpenDoor?.(intent.freezerId)
        return
      case 'pull_rack':
        this.callbacks.onPullRack?.(intent.shelfId, intent.cabinetId, intent.drawerId)
        return
      case 'pull_drawer':
        if (this.callbacks.onPullDrawer) {
          this.callbacks.onPullDrawer(intent.drawerId, intent.shelfId, intent.cabinetId)
        } else {
          this.callbacks.onSelectDrawer?.(intent.drawerId)
        }
        return
      case 'open_box':
        if (this.relocateOverlay?.active && this.callbacks.onRelocateClickBox) {
          this.callbacks.onRelocateClickBox({
            freezerId: this.state.freezerId ?? '',
            shelfId: intent.shelfId,
            cabinetId: intent.cabinetId,
            drawerId: intent.drawerId,
            boxId: intent.boxId,
          })
          return
        }
        this.callbacks.onOpenBox?.(intent.shelfId, intent.cabinetId, intent.drawerId, intent.boxId)
        return
      case 'click_tube': {
        const sample = this.recordMap.get(intent.sampleId)
        if (sample) {
          this.callbacks.onClickTube?.(sample)
        }
        return
      }
      case 'click_empty_slot':
        this.callbacks.onClickEmptySlot?.({
          freezerId: intent.freezerId,
          shelfId: intent.shelfId,
          cabinetId: intent.cabinetId,
          drawerId: intent.drawerId,
          boxId: intent.boxId,
          position: intent.position,
        })
        return
    }
  }
}
