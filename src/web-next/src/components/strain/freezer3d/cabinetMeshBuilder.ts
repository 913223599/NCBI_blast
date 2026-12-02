/**
 * 3D 超低温冰箱机身外壳、门体铰链、压杆锁扣与门内绝热凸台建模模块
 * - 利用 mergePartsToGeometry 合并机身与门体部件，大幅压低 DrawCall；
 * - 显式返回 shellPickObjects 供按阶段 Raycaster 精准拾取与防误触隔离。
 */
import * as THREE from 'three'
import type { Freezer } from '../../../stores/strain/types'
import { createFreezerLcdTexture } from './textureFactory'
import type {
  DisposableBag,
  FreezerMeshUserData,
  SharedFreezerAssets,
} from './geometryBuilders'
import { mergePartsToGeometry, type PrimitivePartSpec } from './geometryMergeUtils'

/** 物理外壳常量（单位：米） */
export const FREEZER_DIMS = {
  bodyWidth: 0.96,
  bodyHeight: 1.92,
  bodyDepth: 0.88,
  baseHeight: 0.14,
  topCrownHeight: 0.12,
  wallThickness: 0.055,
  backThickness: 0.06,
  doorThickness: 0.072,
  dividerThickness: 0.018,
} as const

export const INNER_WIDTH = FREEZER_DIMS.bodyWidth - FREEZER_DIMS.wallThickness * 2
export const INNER_DEPTH = FREEZER_DIMS.bodyDepth - FREEZER_DIMS.backThickness - 0.04
export const CAVITY_BOTTOM = FREEZER_DIMS.baseHeight + 0.04
export const CAVITY_TOP = FREEZER_DIMS.bodyHeight - FREEZER_DIMS.topCrownHeight - 0.04
export const INNER_HEIGHT = CAVITY_TOP - CAVITY_BOTTOM

function setUserData(obj: THREE.Object3D, data: FreezerMeshUserData): void {
  obj.userData = data
}

/** 构建合并后的精细超低温冰箱主箱体、散热百叶、脚轮及 LED 导光条 */
export function buildOuterCabinetBody(
  freezerId: string,
  rootGroup: THREE.Group,
  assets: SharedFreezerAssets,
  bag: DisposableBag,
): { shellPickObjects: THREE.Object3D[] } {
  const {
    bodyWidth,
    bodyHeight,
    bodyDepth,
    baseHeight,
    topCrownHeight,
    wallThickness,
    backThickness,
  } = FREEZER_DIMS

  const ud: FreezerMeshUserData = { kind: 'freezer', freezerId }
  const shellPickObjects: THREE.Object3D[] = []

  // 1. 白色绝热外箱体（顶冠+左右壁+后壁+左右检修包角饰条）合并为 1 个 Mesh
  const whiteShellParts: PrimitivePartSpec[] = [
    { pos: [0, bodyHeight - topCrownHeight / 2, 0], scale: [bodyWidth, topCrownHeight, bodyDepth] },
    {
      pos: [-bodyWidth / 2 + wallThickness / 2, CAVITY_BOTTOM + INNER_HEIGHT / 2 - 0.02, 0],
      scale: [wallThickness, INNER_HEIGHT + 0.08, bodyDepth],
    },
    {
      pos: [bodyWidth / 2 - wallThickness / 2, CAVITY_BOTTOM + INNER_HEIGHT / 2 - 0.02, 0],
      scale: [wallThickness, INNER_HEIGHT + 0.08, bodyDepth],
    },
    {
      pos: [0, CAVITY_BOTTOM + INNER_HEIGHT / 2 - 0.02, -bodyDepth / 2 + backThickness / 2],
      scale: [INNER_WIDTH, INNER_HEIGHT + 0.08, backThickness],
    },
    // 顶部前后倒角装饰檐边
    { pos: [0, bodyHeight - 0.008, bodyDepth / 2 + 0.004], scale: [bodyWidth - 0.02, 0.016, 0.012] },
    // 两侧底部防撞护板条
    { pos: [-bodyWidth / 2 - 0.003, baseHeight + 0.08, 0], scale: [0.006, 0.028, bodyDepth * 0.9] },
    { pos: [bodyWidth / 2 + 0.003, baseHeight + 0.08, 0], scale: [0.006, 0.028, bodyDepth * 0.9] },
  ]
  const whiteShellGeo = mergePartsToGeometry(whiteShellParts, bag)
  const whiteShellMesh = new THREE.Mesh(whiteShellGeo, assets.shellWhiteMat)
  whiteShellMesh.castShadow = true
  whiteShellMesh.receiveShadow = true
  setUserData(whiteShellMesh, ud)
  rootGroup.add(whiteShellMesh)
  shellPickObjects.push(whiteShellMesh)

  // 2. 深灰底座、顶部百叶、腔门磁吸贴合框、脚轮支架合并
  const darkParts: PrimitivePartSpec[] = [
    { pos: [0, baseHeight / 2, 0], scale: [bodyWidth, baseHeight, bodyDepth] },
    { pos: [0, CAVITY_TOP + 0.004, bodyDepth / 2 - 0.002], scale: [bodyWidth - 0.03, 0.024, 0.01] },
    { pos: [0, CAVITY_BOTTOM - 0.004, bodyDepth / 2 - 0.002], scale: [bodyWidth - 0.03, 0.024, 0.01] },
    { pos: [-bodyWidth / 2 + 0.022, CAVITY_BOTTOM + INNER_HEIGHT / 2, bodyDepth / 2 - 0.002], scale: [0.022, INNER_HEIGHT + 0.03, 0.01] },
    { pos: [bodyWidth / 2 - 0.022, CAVITY_BOTTOM + INNER_HEIGHT / 2, bodyDepth / 2 - 0.002], scale: [0.022, INNER_HEIGHT + 0.03, 0.01] },
  ]
  for (let i = 0; i < 5; i++) {
    darkParts.push({
      pos: [-bodyWidth * 0.14, bodyHeight - topCrownHeight + 0.035 + i * 0.014, bodyDepth / 2 + 0.003],
      scale: [bodyWidth * 0.42, 0.005, 0.006],
    })
  }
  const darkMesh = new THREE.Mesh(mergePartsToGeometry(darkParts, bag), assets.darkFrameMat)
  darkMesh.castShadow = true
  darkMesh.receiveShadow = true
  setUserData(darkMesh, ud)
  rootGroup.add(darkMesh)
  shellPickObjects.push(darkMesh)

  // 3. 不锈钢内胆（后衬板+腔底+腔顶+腔壁导风筋）、底部进风百叶、调平支脚螺杆与真空泄压阀合并
  const stainlessParts: PrimitivePartSpec[] = [
    {
      pos: [0, CAVITY_BOTTOM + INNER_HEIGHT / 2 - 0.02, -bodyDepth / 2 + backThickness + 0.004],
      scale: [INNER_WIDTH - 0.01, INNER_HEIGHT, 0.008],
    },
    { pos: [0, CAVITY_BOTTOM - 0.02, 0.02], scale: [INNER_WIDTH, 0.04, INNER_DEPTH] },
    { pos: [0, CAVITY_TOP + 0.02, 0.02], scale: [INNER_WIDTH, 0.04, INNER_DEPTH] },
    // 腔体内壁左右竖向冷风导流筋
    { pos: [-INNER_WIDTH / 2 + 0.004, CAVITY_BOTTOM + INNER_HEIGHT / 2, -0.14], scale: [0.006, INNER_HEIGHT * 0.9, 0.018] },
    { pos: [INNER_WIDTH / 2 - 0.004, CAVITY_BOTTOM + INNER_HEIGHT / 2, -0.14], scale: [0.006, INNER_HEIGHT * 0.9, 0.018] },
    // 机顶前右真空平衡泄压阀圆盘
    { kind: 'cylinder', pos: [-bodyWidth * 0.36, bodyHeight - topCrownHeight * 0.44, bodyDepth / 2 + 0.005], scale: [0.034, 0.01, 0.034], rot: [Math.PI / 2, 0, 0], segments: 12 },
  ]
  for (let i = 0; i < 5; i++) {
    stainlessParts.push({
      pos: [0, baseHeight * 0.25 + i * 0.018, bodyDepth / 2 + 0.003],
      scale: [bodyWidth * 0.72, 0.007, 0.006],
    })
  }
  const wheelOffsets: Array<[number, number]> = [
    [-bodyWidth / 2 + 0.09, bodyDepth / 2 - 0.09],
    [bodyWidth / 2 - 0.09, bodyDepth / 2 - 0.09],
    [-bodyWidth / 2 + 0.09, -bodyDepth / 2 + 0.09],
    [bodyWidth / 2 - 0.09, -bodyDepth / 2 + 0.09],
  ]
  const wheelParts: PrimitivePartSpec[] = []
  for (const [wx, wz] of wheelOffsets) {
    stainlessParts.push({ pos: [wx, 0.042, wz], scale: [0.056, 0.022, 0.056] })
    // 脚轮旁螺旋调平防震支脚（镀铬丝杆+防滑橡胶底垫）
    const footX = wx + (wx < 0 ? 0.068 : -0.068)
    stainlessParts.push({ kind: 'cylinder', pos: [footX, 0.028, wz], scale: [0.012, 0.045, 0.012], segments: 8 })
    wheelParts.push({ kind: 'cylinder', pos: [footX, 0.005, wz], scale: [0.034, 0.01, 0.034], segments: 10 })
    wheelParts.push({
      kind: 'cylinder',
      pos: [wx, 0.022, wz],
      scale: [0.044, 0.026, 0.044],
      rot: [0, 0, Math.PI / 2],
      segments: 12,
    })
  }
  const stainlessMesh = new THREE.Mesh(mergePartsToGeometry(stainlessParts, bag), assets.stainlessMat)
  stainlessMesh.receiveShadow = true
  setUserData(stainlessMesh, ud)
  rootGroup.add(stainlessMesh)

  const wheelMesh = new THREE.Mesh(mergePartsToGeometry(wheelParts, bag), assets.rubberMat)
  wheelMesh.castShadow = true
  rootGroup.add(wheelMesh)

  // 4. 顶部状态条 + 状态灯 + 腔内双侧 LED 灯带（合并后仅 2 Mesh）
  const topStripe = new THREE.Mesh(assets.unitBoxGeo, assets.highlightRingMat)
  topStripe.position.set(0, bodyHeight - topCrownHeight + 0.012, bodyDepth / 2 + 0.004)
  topStripe.scale.set(bodyWidth - 0.06, 0.01, 0.006)
  setUserData(topStripe, ud)
  rootGroup.add(topStripe)

  const ledParts: PrimitivePartSpec[] = [
    { pos: [-INNER_WIDTH / 2 + 0.006, CAVITY_BOTTOM + INNER_HEIGHT / 2, INNER_DEPTH / 2 - 0.06], scale: [0.008, INNER_HEIGHT * 0.86, 0.012] },
    { pos: [INNER_WIDTH / 2 - 0.006, CAVITY_BOTTOM + INNER_HEIGHT / 2, INNER_DEPTH / 2 - 0.06], scale: [0.008, INNER_HEIGHT * 0.86, 0.012] },
    { kind: 'cylinder', pos: [bodyWidth * 0.28, bodyHeight - topCrownHeight * 0.42, bodyDepth / 2 + 0.004], scale: [0.012, 0.006, 0.012], rot: [Math.PI / 2, 0, 0], segments: 10 },
    { kind: 'cylinder', pos: [bodyWidth * 0.28 + 0.036, bodyHeight - topCrownHeight * 0.42, bodyDepth / 2 + 0.004], scale: [0.012, 0.006, 0.012], rot: [Math.PI / 2, 0, 0], segments: 10 },
    { kind: 'cylinder', pos: [bodyWidth * 0.28 + 0.072, bodyHeight - topCrownHeight * 0.42, bodyDepth / 2 + 0.004], scale: [0.012, 0.006, 0.012], rot: [Math.PI / 2, 0, 0], segments: 10 },
  ]
  const ledMesh = new THREE.Mesh(mergePartsToGeometry(ledParts, bag), assets.ledStripMat)
  setUserData(ledMesh, ud)
  rootGroup.add(ledMesh)

  return { shellPickObjects }
}

/** 构建外门本体（含内衬绝热阶梯凸台）、三组折页铰链、四边胶圈与联动压杆把手 */
export function buildOuterDoor(
  freezer: Freezer,
  occupiedCount: number,
  totalCount: number,
  bag: DisposableBag,
  assets: SharedFreezerAssets,
): {
  doorPivot: THREE.Group
  handleLeverPivot: THREE.Group
  doorPickObjects: THREE.Object3D[]
} {
  const { bodyWidth, bodyHeight, bodyDepth, doorThickness } = FREEZER_DIMS
  const doorUd: FreezerMeshUserData = { kind: 'door', freezerId: freezer.id }
  const doorPickObjects: THREE.Object3D[] = []

  const doorPivot = new THREE.Group()
  doorPivot.position.set(-bodyWidth / 2, 0, bodyDepth / 2)

  // 1. 白色外门主体 + 门内侧绝热阶梯凸台（开门时极具真实结构层次）
  const doorWhiteParts: PrimitivePartSpec[] = [
    { pos: [bodyWidth / 2, bodyHeight / 2, doorThickness / 2], scale: [bodyWidth, bodyHeight - 0.04, doorThickness] },
    {
      pos: [bodyWidth / 2, CAVITY_BOTTOM + INNER_HEIGHT / 2, -0.012],
      scale: [INNER_WIDTH - 0.035, INNER_HEIGHT - 0.03, 0.024],
    },
  ]
  const doorMesh = new THREE.Mesh(mergePartsToGeometry(doorWhiteParts, bag), assets.shellWhiteMat)
  doorMesh.castShadow = true
  doorMesh.receiveShadow = true
  setUserData(doorMesh, doorUd)
  doorPivot.add(doorMesh)
  doorPickObjects.push(doorMesh)

  // 2. 3 组重型折页铰链（转轴圆柱+安装固定片）合并
  const hingeParts: PrimitivePartSpec[] = []
  for (const hingeY of [bodyHeight * 0.16, bodyHeight * 0.5, bodyHeight * 0.84]) {
    hingeParts.push({
      kind: 'cylinder',
      pos: [0, hingeY, doorThickness * 0.25],
      scale: [0.022, 0.095, 0.022],
      segments: 10,
    })
    hingeParts.push({
      pos: [0.028, hingeY, doorThickness * 0.4],
      scale: [0.055, 0.056, 0.024],
    })
  }
  const hingeMesh = new THREE.Mesh(mergePartsToGeometry(hingeParts, bag), assets.chromeMat)
  setUserData(hingeMesh, doorUd)
  doorPivot.add(hingeMesh)

  // 3. 四边双唇密封胶圈框合并（外道主密封+内道副密封）
  const gasketW = bodyWidth - 0.06
  const gasketH = bodyHeight - 0.12
  const innerGasketW = INNER_WIDTH - 0.015
  const innerGasketH = INNER_HEIGHT - 0.01
  const gasketParts: PrimitivePartSpec[] = [
    { pos: [bodyWidth / 2, bodyHeight / 2 + gasketH / 2, 0.002], scale: [gasketW, 0.022, 0.018] },
    { pos: [bodyWidth / 2, bodyHeight / 2 - gasketH / 2, 0.002], scale: [gasketW, 0.022, 0.018] },
    { pos: [bodyWidth / 2 - gasketW / 2, bodyHeight / 2, 0.002], scale: [0.022, gasketH, 0.018] },
    { pos: [bodyWidth / 2 + gasketW / 2, bodyHeight / 2, 0.002], scale: [0.022, gasketH, 0.018] },
    { pos: [bodyWidth / 2, CAVITY_BOTTOM + INNER_HEIGHT / 2 + innerGasketH / 2, -0.006], scale: [innerGasketW, 0.014, 0.012] },
    { pos: [bodyWidth / 2, CAVITY_BOTTOM + INNER_HEIGHT / 2 - innerGasketH / 2, -0.006], scale: [innerGasketW, 0.014, 0.012] },
    { pos: [bodyWidth / 2 - innerGasketW / 2, CAVITY_BOTTOM + INNER_HEIGHT / 2, -0.006], scale: [0.014, innerGasketH, 0.012] },
    { pos: [bodyWidth / 2 + innerGasketW / 2, CAVITY_BOTTOM + INNER_HEIGHT / 2, -0.006], scale: [0.014, innerGasketH, 0.012] },
  ]
  const gasketMesh = new THREE.Mesh(mergePartsToGeometry(gasketParts, bag), assets.gasketMat)
  setUserData(gasketMesh, doorUd)
  doorPivot.add(gasketMesh)

  // 4. 门锁防撬护槽底座 + 挂锁耳 + LCD 外框合并，锁芯单独黄铜渲染
  const bezelAndLockParts: PrimitivePartSpec[] = [
    { pos: [bodyWidth - 0.088, bodyHeight * 0.52, doorThickness + 0.008], scale: [0.068, 0.46, 0.016] },
    { pos: [bodyWidth - 0.125, bodyHeight * 0.52 - 0.02, doorThickness + 0.02], scale: [0.014, 0.036, 0.028] },
    { pos: [bodyWidth / 2, bodyHeight * 0.77, doorThickness + 0.005], scale: [0.5, 0.28, 0.014] },
  ]
  const bezelMesh = new THREE.Mesh(mergePartsToGeometry(bezelAndLockParts, bag), assets.darkFrameMat)
  setUserData(bezelMesh, doorUd)
  doorPivot.add(bezelMesh)
  doorPickObjects.push(bezelMesh)

  const lockCylinder = new THREE.Mesh(assets.unitCylinderGeo, assets.brassLockMat)
  lockCylinder.rotation.x = Math.PI / 2
  lockCylinder.position.set(bodyWidth - 0.088, bodyHeight * 0.52 + 0.16, doorThickness + 0.018)
  lockCylinder.scale.set(0.024, 0.012, 0.024)
  setUserData(lockCylinder, doorUd)
  doorPivot.add(lockCylinder)

  // 5. 压杆把手独立挂在 handleLeverPivot 上联动偏转（压杆+双连接臂合并）
  const handleLeverPivot = new THREE.Group()
  handleLeverPivot.position.set(bodyWidth - 0.088, bodyHeight * 0.52, doorThickness + 0.02)
  const leverParts: PrimitivePartSpec[] = [
    { pos: [0, -0.02, 0.026], scale: [0.034, 0.34, 0.02] },
    { pos: [0, 0.11, 0.012], scale: [0.028, 0.028, 0.032] },
    { pos: [0, -0.15, 0.012], scale: [0.028, 0.028, 0.032] },
  ]
  const leverMesh = new THREE.Mesh(mergePartsToGeometry(leverParts, bag), assets.chromeMat)
  leverMesh.castShadow = true
  setUserData(leverMesh, doorUd)
  handleLeverPivot.add(leverMesh)
  doorPivot.add(handleLeverPivot)
  doorPickObjects.push(leverMesh)

  // 6. 嵌入式 LCD 屏幕 + 下方 4 颗按键（按键合并）
  const lcdTex = createFreezerLcdTexture(
    freezer.name,
    freezer.model || 'ULT -80°C',
    freezer.location || 'Bio-Bank',
    occupiedCount,
    totalCount,
  )
  let lcdMat: THREE.MeshBasicMaterial
  if (lcdTex) {
    bag.textures.add(lcdTex)
    lcdMat = new THREE.MeshBasicMaterial({ map: lcdTex })
  } else {
    lcdMat = new THREE.MeshBasicMaterial({ color: '#0ea5e9' })
  }
  bag.materials.add(lcdMat)

  const lcdScreenGeo = new THREE.PlaneGeometry(0.45, 0.215)
  bag.geometries.add(lcdScreenGeo)
  const lcdScreen = new THREE.Mesh(lcdScreenGeo, lcdMat)
  lcdScreen.position.set(bodyWidth / 2, bodyHeight * 0.785, doorThickness + 0.013)
  setUserData(lcdScreen, doorUd)
  doorPivot.add(lcdScreen)
  doorPickObjects.push(lcdScreen)

  const btnParts: PrimitivePartSpec[] = []
  for (let i = 0; i < 4; i++) {
    btnParts.push({
      pos: [bodyWidth / 2 - 0.12 + i * 0.08, bodyHeight * 0.652, doorThickness + 0.013],
      scale: [0.044, 0.016, 0.006],
    })
  }
  const btnMesh = new THREE.Mesh(mergePartsToGeometry(btnParts, bag), assets.stainlessMat)
  setUserData(btnMesh, doorUd)
  doorPivot.add(btnMesh)

  return { doorPivot, handleLeverPivot, doorPickObjects }
}
