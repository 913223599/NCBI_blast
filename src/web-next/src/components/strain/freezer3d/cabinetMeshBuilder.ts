/**
 * 3D 超低温冰箱机身外壳、门体铰链、压杆锁扣与门内绝热凸台建模模块
 * - 利用 mergePartsToGeometry 合并机身与门体部件，大幅压低 DrawCall；
 * - 显式返回 shellPickObjects 供按阶段 Raycaster 精准拾取与防误触隔离。
 */
import * as THREE from 'three'
import type { Freezer } from '../../../stores/strain/types'
import { createFreezerLcdTexture, type FreezerLcdCapacityStats } from './textureFactory'
import type {
  DisposableBag,
  FreezerMeshUserData,
  SharedFreezerAssets,
} from './geometryBuilders'
import { mergePartsToGeometry, type PrimitivePartSpec } from './geometryMergeUtils'

/** 物理外壳垂直分段边界基准（单位：米），严禁各段之间重叠或与地板共面 */
export const CABINET_LAYOUT_METRICS = {
  casterBottomY: 0.001,
  casterTopY: 0.058,
  baseBottomY: 0.058,
  baseTopY: 0.2,
  sideWallBottomY: 0.2,
  sideWallTopY: 1.8,
  crownBottomY: 1.8,
  crownTopY: 1.92,
} as const

/** 物理外壳常量（单位：米），与 CABINET_LAYOUT_METRICS 严格自洽 */
export const FREEZER_DIMS = {
  bodyWidth: 0.96,
  bodyHeight: CABINET_LAYOUT_METRICS.crownTopY,
  bodyDepth: 0.88,
  casterHeight: CABINET_LAYOUT_METRICS.casterTopY,
  baseHeight: Number((CABINET_LAYOUT_METRICS.baseTopY - CABINET_LAYOUT_METRICS.baseBottomY).toFixed(3)),
  topCrownHeight: Number((CABINET_LAYOUT_METRICS.crownTopY - CABINET_LAYOUT_METRICS.crownBottomY).toFixed(3)),
  wallThickness: 0.055,
  backThickness: 0.06,
  doorThickness: 0.072,
  dividerThickness: 0.018,
} as const

export const INNER_WIDTH = FREEZER_DIMS.bodyWidth - FREEZER_DIMS.wallThickness * 2
export const INNER_DEPTH = FREEZER_DIMS.bodyDepth - FREEZER_DIMS.backThickness - 0.04
export const CAVITY_BOTTOM = CABINET_LAYOUT_METRICS.sideWallBottomY + 0.04
export const CAVITY_TOP = CABINET_LAYOUT_METRICS.sideWallTopY - 0.04
export const INNER_HEIGHT = Number((CAVITY_TOP - CAVITY_BOTTOM).toFixed(3))

const DOOR_BACK_Z = 0.01
const DOOR_BOTTOM_Y = CABINET_LAYOUT_METRICS.sideWallBottomY + 0.002
const DOOR_TOP_Y = CABINET_LAYOUT_METRICS.sideWallTopY - 0.002
const DOOR_HEIGHT = DOOR_TOP_Y - DOOR_BOTTOM_Y
const DOOR_CENTER_Y = (DOOR_BOTTOM_Y + DOOR_TOP_Y) / 2
const HINGE_Y_POSITIONS = [0.34, 1.0, 1.66] as const

function setUserData(obj: THREE.Object3D, data: FreezerMeshUserData): void {
  obj.userData = data
}

/** 构建合并后的精细超低温冰箱主箱体、双阶梯顶冠、散热百叶、脚轮及 LED 导光条 */
export function buildOuterCabinetBody(
  freezerId: string,
  rootGroup: THREE.Group,
  assets: SharedFreezerAssets,
  bag: DisposableBag,
): { shellPickObjects: THREE.Object3D[] } {
  const {
    bodyWidth,
    bodyDepth,
    wallThickness,
    backThickness,
  } = FREEZER_DIMS
  const {
    casterBottomY,
    casterTopY,
    baseBottomY,
    baseTopY,
    sideWallBottomY,
    sideWallTopY,
    crownBottomY,
    crownTopY,
  } = CABINET_LAYOUT_METRICS

  const sideWallHeight = sideWallTopY - sideWallBottomY
  const sideWallCenterY = (sideWallBottomY + sideWallTopY) / 2
  const baseHeight = baseTopY - baseBottomY
  const baseCenterY = (baseBottomY + baseTopY) / 2
  const frontZ = bodyDepth / 2

  const ud: FreezerMeshUserData = { kind: 'freezer', freezerId }
  const shellPickObjects: THREE.Object3D[] = []

  // 1. 白色绝热外箱体（中段左右壁/后背板 y∈[0.200,1.800] + 双阶梯顶冠 y∈[1.800,1.920]）
  const crownLowerH = 0.088
  const crownStepH = 0.01
  const crownUpperH = crownTopY - crownBottomY - crownLowerH - crownStepH
  const whiteShellParts: PrimitivePartSpec[] = [
    // 顶冠第一阶梯（下层基座，严密对接 sideWallTopY=1.800）
    { pos: [0, crownBottomY + crownLowerH / 2, 0], scale: [bodyWidth, crownLowerH, bodyDepth] },
    // 顶冠过渡倒角收窄阶梯棱
    {
      pos: [0, crownBottomY + crownLowerH + crownStepH / 2, 0],
      scale: [bodyWidth - 0.016, crownStepH, bodyDepth - 0.016],
    },
    // 顶冠第二阶梯（上层收窄顶盖，顶面精准落在 crownTopY=1.920）
    {
      pos: [0, crownBottomY + crownLowerH + crownStepH + crownUpperH / 2, 0],
      scale: [bodyWidth - 0.036, crownUpperH, bodyDepth - 0.036],
    },
    // 中段左右侧壁（严格限制在 [0.200, 1.800]）
    {
      pos: [-bodyWidth / 2 + wallThickness / 2, sideWallCenterY, 0],
      scale: [wallThickness, sideWallHeight, bodyDepth],
    },
    {
      pos: [bodyWidth / 2 - wallThickness / 2, sideWallCenterY, 0],
      scale: [wallThickness, sideWallHeight, bodyDepth],
    },
    // 中段后背板（严密夹在左右侧壁之间，[0.200, 1.800]）
    {
      pos: [0, sideWallCenterY, -bodyDepth / 2 + backThickness / 2],
      scale: [INNER_WIDTH, sideWallHeight, backThickness],
    },
    // 两侧底部防撞护板条（位于中段侧壁外侧下沿）
    { pos: [-bodyWidth / 2 - 0.003, sideWallBottomY + 0.08, 0], scale: [0.006, 0.028, bodyDepth * 0.9] },
    { pos: [bodyWidth / 2 + 0.003, sideWallBottomY + 0.08, 0], scale: [0.006, 0.028, bodyDepth * 0.9] },
  ]
  const whiteShellGeo = mergePartsToGeometry(whiteShellParts, bag)
  const whiteShellMesh = new THREE.Mesh(whiteShellGeo, assets.shellWhiteMat)
  whiteShellMesh.castShadow = true
  whiteShellMesh.receiveShadow = true
  setUserData(whiteShellMesh, ud)
  rootGroup.add(whiteShellMesh)
  shellPickObjects.push(whiteShellMesh)

  // 2. 深灰底座 y∈[0.058,0.200]、斜向导流百叶、状态灯条槽、腔口磁吸框、顶冠控温倾角面板与泄压阀帽
  const darkParts: PrimitivePartSpec[] = [
    // 实心压缩机绝热下舱底座，严格限制在 [0.058, 0.200]
    { pos: [0, baseCenterY, 0], scale: [bodyWidth, baseHeight, bodyDepth] },
    // 底座前部散热进风口四边装饰框（z∈[0.440, 0.444]，四角零重叠）
    { pos: [0, baseTopY - 0.02, frontZ + 0.002], scale: [bodyWidth * 0.72, 0.005, 0.004] },
    { pos: [0, baseBottomY + 0.012, frontZ + 0.002], scale: [bodyWidth * 0.72, 0.005, 0.004] },
    { pos: [-bodyWidth * 0.36 + 0.003, baseCenterY - 0.004, frontZ + 0.002], scale: [0.006, baseHeight - 0.037, 0.004] },
    { pos: [bodyWidth * 0.36 - 0.003, baseCenterY - 0.004, frontZ + 0.002], scale: [0.006, baseHeight - 0.037, 0.004] },
    // 底座顶部微细状态灯条槽框（y∈[0.187, 0.194]，外凸 z∈[0.440, 0.445]）
    { pos: [0, baseTopY - 0.009, frontZ + 0.0025], scale: [bodyWidth * 0.56, 0.007, 0.005] },
    // 腔门前缘磁吸贴合框（严格位于 [0.200, 1.800] 内，外凸 z∈[0.440, 0.444]，四角零重叠）
    { pos: [0, sideWallTopY - 0.02, frontZ + 0.002], scale: [bodyWidth - 0.02, 0.024, 0.004] },
    { pos: [0, sideWallBottomY + 0.02, frontZ + 0.002], scale: [bodyWidth - 0.02, 0.024, 0.004] },
    { pos: [-bodyWidth / 2 + 0.022, sideWallCenterY, frontZ + 0.002], scale: [0.022, sideWallHeight - 0.064, 0.004] },
    { pos: [bodyWidth / 2 - 0.022, sideWallCenterY, frontZ + 0.002], scale: [0.022, sideWallHeight - 0.064, 0.004] },
    // 顶冠前倾控温操作面板背托与斜向操作面（中偏右）
    { pos: [0.11, crownBottomY + 0.048, frontZ + 0.003], scale: [0.33, 0.056, 0.006] },
    { pos: [0.11, crownBottomY + 0.048, frontZ + 0.014], scale: [0.31, 0.05, 0.012], rot: [-0.22, 0, 0] },
    // 右上方真空平衡泄压阀前端盖帽（z∈[0.458, 0.464]）
    {
      kind: 'cylinder',
      pos: [bodyWidth * 0.39, crownBottomY + 0.054, frontZ + 0.021],
      scale: [0.028, 0.006, 0.028],
      rot: [Math.PI / 2, 0, 0],
      segments: 16,
    },
  ]
  // 底座底部斜向导流百叶片（位于底座进风下部 y∈[0.077, 0.092]，绕 X 轴下倾不共面）
  for (let i = 0; i < 2; i++) {
    darkParts.push({
      pos: [0, baseBottomY + 0.022 + i * 0.009, frontZ + 0.006],
      scale: [bodyWidth * 0.68, 0.007, 0.003],
      rot: [0.48, 0, 0],
    })
  }
  // 顶冠左侧散热百叶条（y∈[1.826, 1.874]，z 明确外凸不共面）
  for (let i = 0; i < 5; i++) {
    darkParts.push({
      pos: [-bodyWidth * 0.25, crownBottomY + 0.028 + i * 0.011, frontZ + 0.0045],
      scale: [bodyWidth * 0.34, 0.005, 0.0055],
    })
  }
  // 顶冠左侧百叶区深色内凹边框与凹腔背衬（提升阴影立体感）
  darkParts.push(
    { pos: [-bodyWidth * 0.25, crownBottomY + 0.0505, frontZ + 0.0008], scale: [bodyWidth * 0.36, 0.061, 0.0016] },
    { pos: [-bodyWidth * 0.25, crownBottomY + 0.084, frontZ + 0.00325], scale: [bodyWidth * 0.38, 0.006, 0.0065] },
    { pos: [-bodyWidth * 0.25, crownBottomY + 0.017, frontZ + 0.00325], scale: [bodyWidth * 0.38, 0.006, 0.0065] },
    { pos: [-bodyWidth * 0.25 - bodyWidth * 0.185, crownBottomY + 0.0505, frontZ + 0.00325], scale: [0.01, 0.061, 0.0065] },
    { pos: [-bodyWidth * 0.25 + bodyWidth * 0.185, crownBottomY + 0.0505, frontZ + 0.00325], scale: [0.01, 0.061, 0.0065] },
  )
  // 顶冠右侧顶部检修盖板微缝饰条与抠手微槽
  darkParts.push(
    { pos: [0.25, crownTopY + 0.001, 0.298], scale: [0.32, 0.002, 0.004] },
    { pos: [0.25, crownTopY + 0.001, -0.318], scale: [0.32, 0.002, 0.004] },
    { pos: [0.092, crownTopY + 0.001, -0.01], scale: [0.004, 0.002, 0.612] },
    { pos: [0.408, crownTopY + 0.001, -0.01], scale: [0.004, 0.002, 0.612] },
    { pos: [0.25, crownTopY + 0.0012, 0.245], scale: [0.09, 0.0024, 0.014] },
  )
  // 冷室内胆后背板两列 12 组冲压冷风循环通风长孔槽（贴合内胆后衬板正面外微凸）
  const backVentZ = -bodyDepth / 2 + backThickness + 0.009
  for (let row = 0; row < 12; row++) {
    const ventY = CAVITY_BOTTOM + 0.14 + (row / 11) * (INNER_HEIGHT - 0.28)
    darkParts.push(
      { pos: [-INNER_WIDTH * 0.24, ventY, backVentZ], scale: [0.16, 0.014, 0.002] },
      { pos: [INNER_WIDTH * 0.24, ventY, backVentZ], scale: [0.16, 0.014, 0.002] },
    )
  }
  const darkMesh = new THREE.Mesh(mergePartsToGeometry(darkParts, bag), assets.darkFrameMat)
  darkMesh.castShadow = true
  darkMesh.receiveShadow = true
  setUserData(darkMesh, ud)
  rootGroup.add(darkMesh)
  shellPickObjects.push(darkMesh)

  // 3. 不锈钢内胆（腔底/腔顶/后衬板/导流筋/PT100探头罩）、底座外凸百叶、脚轮支架/调平螺杆、箱体侧铰链翼板与泄压阀体
  const cavityBottomThickness = CAVITY_BOTTOM - sideWallBottomY
  const cavityTopThickness = sideWallTopY - CAVITY_TOP
  const backPlateFrontZ = -bodyDepth / 2 + backThickness + 0.008
  const probeX = INNER_WIDTH / 2 - 0.068
  const probeY = CAVITY_TOP - 0.11
  const stainlessParts: PrimitivePartSpec[] = [
    // 内胆后衬板（严密嵌在腔底与腔顶之间，绝不重叠）
    {
      pos: [0, CAVITY_BOTTOM + INNER_HEIGHT / 2, -bodyDepth / 2 + backThickness + 0.004],
      scale: [INNER_WIDTH - 0.008, INNER_HEIGHT, 0.008],
    },
    // 右上方 PT100 不锈钢温度传感探头保护罩及传感柱体
    { pos: [probeX, probeY, backPlateFrontZ + 0.002], scale: [0.044, 0.086, 0.004] },
    { pos: [probeX - 0.018, probeY, backPlateFrontZ + 0.012], scale: [0.005, 0.072, 0.016] },
    { pos: [probeX + 0.018, probeY, backPlateFrontZ + 0.012], scale: [0.005, 0.072, 0.016] },
    { pos: [probeX, probeY + 0.0385, backPlateFrontZ + 0.012], scale: [0.041, 0.005, 0.016] },
    { pos: [probeX, probeY + 0.016, backPlateFrontZ + 0.021], scale: [0.041, 0.006, 0.004] },
    { pos: [probeX, probeY - 0.016, backPlateFrontZ + 0.021], scale: [0.041, 0.006, 0.004] },
    {
      kind: 'cylinder',
      pos: [probeX, probeY - 0.004, backPlateFrontZ + 0.012],
      scale: [0.012, 0.058, 0.012],
      segments: 12,
    },
    // 腔底板 y∈[0.200, 0.240]
    {
      pos: [0, sideWallBottomY + cavityBottomThickness / 2, 0.02],
      scale: [INNER_WIDTH, cavityBottomThickness, INNER_DEPTH],
    },
    // 腔顶板 y∈[1.760, 1.800]
    {
      pos: [0, sideWallTopY - cavityTopThickness / 2, 0.02],
      scale: [INNER_WIDTH, cavityTopThickness, INNER_DEPTH],
    },
    // 腔体内壁左右竖向冷风导流筋
    {
      pos: [-INNER_WIDTH / 2 + 0.004, CAVITY_BOTTOM + INNER_HEIGHT / 2, -0.14],
      scale: [0.006, INNER_HEIGHT * 0.9, 0.018],
    },
    {
      pos: [INNER_WIDTH / 2 - 0.004, CAVITY_BOTTOM + INNER_HEIGHT / 2, -0.14],
      scale: [0.006, INNER_HEIGHT * 0.9, 0.018],
    },
    // 右上方精密真空平衡泄压阀：六角底座（z∈[0.440,0.448]）+ 小圆柱套筒（z∈[0.448,0.458]）
    {
      kind: 'cylinder',
      pos: [bodyWidth * 0.39, crownBottomY + 0.054, frontZ + 0.004],
      scale: [0.038, 0.008, 0.038],
      rot: [Math.PI / 2, 0, 0],
      segments: 6,
    },
    {
      kind: 'cylinder',
      pos: [bodyWidth * 0.39, crownBottomY + 0.054, frontZ + 0.013],
      scale: [0.024, 0.01, 0.024],
      rot: [Math.PI / 2, 0, 0],
      segments: 16,
    },
  ]

  // 底座前部散热进风水平百叶栅条：Z 轴显式外凸 (+0.004 ~ +0.008)，绝不与前底座面板共面
  for (let i = 0; i < 5; i++) {
    stainlessParts.push({
      pos: [0, baseBottomY + 0.038 + i * 0.017, frontZ + 0.006],
      scale: [bodyWidth * 0.68, 0.006, 0.004],
    })
  }

  // 箱体左侧壁 3 组重型折页铰链安装翼板（上下双耳片，与门体中间翼板错开咬合）
  for (const hingeY of HINGE_Y_POSITIONS) {
    stainlessParts.push({
      pos: [-bodyWidth / 2 - 0.003, hingeY, frontZ - 0.018],
      scale: [0.006, 0.092, 0.044],
    })
    stainlessParts.push({
      kind: 'cylinder',
      pos: [-bodyWidth / 2 - 0.003, hingeY + 0.033, frontZ + 0.005],
      scale: [0.022, 0.024, 0.022],
      segments: 12,
    })
    stainlessParts.push({
      kind: 'cylinder',
      pos: [-bodyWidth / 2 - 0.003, hingeY - 0.033, frontZ + 0.005],
      scale: [0.022, 0.024, 0.022],
      segments: 12,
    })
  }

  // 4 组精密万向脚轮与调平螺杆支脚（严格限制在 y∈[0.001, 0.058]）
  const wheelOffsets: Array<[number, number]> = [
    [-bodyWidth / 2 + 0.095, bodyDepth / 2 - 0.095],
    [bodyWidth / 2 - 0.095, bodyDepth / 2 - 0.095],
    [-bodyWidth / 2 + 0.095, -bodyDepth / 2 + 0.095],
    [bodyWidth / 2 - 0.095, -bodyDepth / 2 + 0.095],
  ]
  const wheelParts: PrimitivePartSpec[] = []
  const wheelRadius = 0.019
  const wheelCenterY = casterBottomY + wheelRadius
  for (const [wx, wz] of wheelOffsets) {
    // 顶部安装法兰盘（严密贴合在 y=0.058 下方，y∈[0.052, 0.058]）
    stainlessParts.push({ pos: [wx, casterTopY - 0.003, wz], scale: [0.064, 0.006, 0.064] })
    // 转向滚珠轴承座（y∈[0.045, 0.052]）
    stainlessParts.push({ kind: 'cylinder', pos: [wx, casterTopY - 0.0095, wz], scale: [0.044, 0.007, 0.044], segments: 12 })
    // U 型叉顶肩连接板（y∈[0.040, 0.045]）
    stainlessParts.push({ pos: [wx, 0.0425, wz], scale: [0.046, 0.005, 0.042] })
    // U 型叉左右叉臂（避开双轮片外缘，y∈[0.016, 0.040]）
    stainlessParts.push({ pos: [wx - 0.02, 0.028, wz], scale: [0.004, 0.024, 0.024] })
    stainlessParts.push({ pos: [wx + 0.02, 0.028, wz], scale: [0.004, 0.024, 0.024] })
    // 轮轴销钉与双轮片中间轴套
    stainlessParts.push({
      kind: 'cylinder',
      pos: [wx, wheelCenterY, wz],
      scale: [0.008, 0.048, 0.008],
      rot: [0, 0, Math.PI / 2],
      segments: 10,
    })
    stainlessParts.push({
      kind: 'cylinder',
      pos: [wx, wheelCenterY, wz],
      scale: [0.018, 0.009, 0.018],
      rot: [0, 0, Math.PI / 2],
      segments: 10,
    })
    // 双轮片聚氨酯主轮（底缘严格在 y=0.001，不与地板共面）
    wheelParts.push({
      kind: 'cylinder',
      pos: [wx - 0.011, wheelCenterY, wz],
      scale: [wheelRadius * 2, 0.012, wheelRadius * 2],
      rot: [0, 0, Math.PI / 2],
      segments: 16,
    })
    wheelParts.push({
      kind: 'cylinder',
      pos: [wx + 0.011, wheelCenterY, wz],
      scale: [wheelRadius * 2, 0.012, wheelRadius * 2],
      rot: [0, 0, Math.PI / 2],
      segments: 16,
    })

    // 脚轮旁螺纹调平防震支脚（顶部锁紧螺母贴合 y=0.058，底垫底面在 y=0.001）
    const footX = wx + (wx < 0 ? 0.072 : -0.072)
    stainlessParts.push({ kind: 'cylinder', pos: [footX, casterTopY - 0.004, wz], scale: [0.028, 0.008, 0.028], segments: 6 })
    stainlessParts.push({ kind: 'cylinder', pos: [footX, 0.03, wz], scale: [0.012, 0.04, 0.012], segments: 10 })
    stainlessParts.push({ kind: 'cylinder', pos: [footX, 0.017, wz], scale: [0.022, 0.006, 0.022], segments: 6 })
    wheelParts.push({ kind: 'cylinder', pos: [footX, casterBottomY + 0.0045, wz], scale: [0.036, 0.009, 0.036], segments: 12 })
  }
  const stainlessMesh = new THREE.Mesh(mergePartsToGeometry(stainlessParts, bag), assets.stainlessMat)
  stainlessMesh.receiveShadow = true
  setUserData(stainlessMesh, ud)
  rootGroup.add(stainlessMesh)

  const wheelMesh = new THREE.Mesh(mergePartsToGeometry(wheelParts, bag), assets.rubberMat)
  wheelMesh.castShadow = true
  rootGroup.add(wheelMesh)

  // 4. 顶冠装饰金属条 + 底座微细状态灯条 + 前倾面板指示灯 + 腔内双侧 LED 灯带
  const topStripe = new THREE.Mesh(assets.unitBoxGeo, assets.chromeMat)
  topStripe.position.set(0, crownBottomY + 0.009, frontZ + 0.003)
  topStripe.scale.set(bodyWidth - 0.06, 0.008, 0.006)
  setUserData(topStripe, ud)
  rootGroup.add(topStripe)

  const ledParts: PrimitivePartSpec[] = [
    // 腔内左右双侧竖向 LED 灯带（严密在 [0.240, 1.760] 之内）
    { pos: [-INNER_WIDTH / 2 + 0.006, CAVITY_BOTTOM + INNER_HEIGHT / 2, INNER_DEPTH / 2 - 0.06], scale: [0.008, INNER_HEIGHT * 0.86, 0.012] },
    { pos: [INNER_WIDTH / 2 - 0.006, CAVITY_BOTTOM + INNER_HEIGHT / 2, INNER_DEPTH / 2 - 0.06], scale: [0.008, INNER_HEIGHT * 0.86, 0.012] },
    // 底座顶部微细状态灯条（嵌入底座状态灯条槽表面外凸）
    { pos: [0, baseTopY - 0.009, frontZ + 0.0058], scale: [bodyWidth * 0.52, 0.0025, 0.0016] },
    // 顶冠前倾控温面板 LED 数码视窗与 3 颗状态灯
    { pos: [0.05, crownBottomY + 0.049, frontZ + 0.021], scale: [0.11, 0.022, 0.003], rot: [-0.22, 0, 0] },
    { kind: 'cylinder', pos: [0.155, crownBottomY + 0.049, frontZ + 0.021], scale: [0.011, 0.004, 0.011], rot: [Math.PI / 2 - 0.22, 0, 0], segments: 10 },
    { kind: 'cylinder', pos: [0.185, crownBottomY + 0.049, frontZ + 0.021], scale: [0.011, 0.004, 0.011], rot: [Math.PI / 2 - 0.22, 0, 0], segments: 10 },
    { kind: 'cylinder', pos: [0.215, crownBottomY + 0.049, frontZ + 0.021], scale: [0.011, 0.004, 0.011], rot: [Math.PI / 2 - 0.22, 0, 0], segments: 10 },
  ]
  const ledMesh = new THREE.Mesh(mergePartsToGeometry(ledParts, bag), assets.ledStripMat)
  setUserData(ledMesh, ud)
  rootGroup.add(ledMesh)

  return { shellPickObjects }
}

/** 构建外门本体（含门内双道阶梯密封、绝热凹凸凸台、三组重型折页与防撬工业旋转压杆锁） */
export function buildOuterDoor(
  freezer: Freezer,
  occupiedCount: number,
  totalCount: number,
  bag: DisposableBag,
  assets: SharedFreezerAssets,
  capacityStats?: FreezerLcdCapacityStats,
): {
  doorPivot: THREE.Group
  handleLeverPivot: THREE.Group
  doorPickObjects: THREE.Object3D[]
} {
  const { bodyWidth, bodyHeight, bodyDepth, doorThickness } = FREEZER_DIMS
  const doorFrontZ = DOOR_BACK_Z + doorThickness
  const doorUd: FreezerMeshUserData = { kind: 'door', freezerId: freezer.id }
  const doorPickObjects: THREE.Object3D[] = []

  const doorPivot = new THREE.Group()
  doorPivot.position.set(-bodyWidth / 2, 0, bodyDepth / 2)

  // 1. 白色外门主体（y∈[0.202, 1.798]，不遮挡底座百叶与顶冠）+ 内面绝热凹凸凸台
  // 门框内壁在局部坐标 x∈[0.055, 0.905], y∈[0.240, 1.760]；以下尺寸留出 >=0.010 安全距离
  const doorWhiteParts: PrimitivePartSpec[] = [
    // 外门主壳体（z∈[0.010, 0.082]）
    { pos: [bodyWidth / 2, DOOR_CENTER_Y, DOOR_BACK_Z + doorThickness / 2], scale: [bodyWidth, DOOR_HEIGHT, doorThickness] },
    // 绝热第一级基台（x∈[0.065,0.895] 宽0.830, y∈[0.250,1.750] 高1.500, z∈[-0.004,0.010]）
    { pos: [bodyWidth / 2, DOOR_CENTER_Y, DOOR_BACK_Z - 0.007], scale: [0.83, 1.5, 0.014] },
    // 绝热第二级内凸台（x∈[0.095,0.865] 宽0.770, y∈[0.280,1.720] 高1.440, z∈[-0.018,-0.004]）
    { pos: [bodyWidth / 2, DOOR_CENTER_Y, DOOR_BACK_Z - 0.021], scale: [0.77, 1.44, 0.014] },
    // 凹凸凸台表面围边凸筋（z∈[-0.023,-0.018]，四角绝不重叠，中央形成绝热凹腔）
    { pos: [0.115, DOOR_CENTER_Y, DOOR_BACK_Z - 0.0305], scale: [0.024, 1.4, 0.005] },
    { pos: [0.845, DOOR_CENTER_Y, DOOR_BACK_Z - 0.0305], scale: [0.024, 1.4, 0.005] },
    { pos: [bodyWidth / 2, 1.688, DOOR_BACK_Z - 0.0305], scale: [0.706, 0.024, 0.005] },
    { pos: [bodyWidth / 2, 0.312, DOOR_BACK_Z - 0.0305], scale: [0.706, 0.024, 0.005] },
    // 中央横向冷桥隔离凸筋
    { pos: [bodyWidth / 2, DOOR_CENTER_Y, DOOR_BACK_Z - 0.03], scale: [0.68, 0.022, 0.004] },
  ]
  const doorMesh = new THREE.Mesh(mergePartsToGeometry(doorWhiteParts, bag), assets.shellWhiteMat)
  doorMesh.castShadow = true
  doorMesh.receiveShadow = true
  setUserData(doorMesh, doorUd)
  doorPivot.add(doorMesh)
  doorPickObjects.push(doorMesh)

  // 2. 3 组重型阶梯折页铰链的门体侧翼板与中心高光轴销（与箱体侧安装翼板严密咬合）
  const hingeParts: PrimitivePartSpec[] = []
  for (const hingeY of HINGE_Y_POSITIONS) {
    // 中心高光轴销（贯穿上下箱体耳片与中间门体耳片）
    hingeParts.push({
      kind: 'cylinder',
      pos: [-0.003, hingeY, 0.005],
      scale: [0.014, 0.096, 0.014],
      segments: 12,
    })
    // 门体侧中间套环与阶梯安装翼板
    hingeParts.push({
      kind: 'cylinder',
      pos: [-0.003, hingeY, 0.005],
      scale: [0.024, 0.038, 0.024],
      segments: 12,
    })
    hingeParts.push({
      pos: [0.026, hingeY, 0.024],
      scale: [0.056, 0.038, 0.028],
    })
  }
  const hingeMesh = new THREE.Mesh(mergePartsToGeometry(hingeParts, bag), assets.chromeMat)
  setUserData(hingeMesh, doorUd)
  doorPivot.add(hingeMesh)

  // 3. 四边双道阶梯型弹性门封条框（四角零重叠，与凸台/门框间距 >= 0.006）
  const gasketParts: PrimitivePartSpec[] = [
    // 外道主弹性密封条框（z∈[0.004, 0.010]，夹在箱体磁吸框与门内面之间）
    { pos: [0.017, DOOR_CENTER_Y, 0.007], scale: [0.014, 1.584, 0.006] },
    { pos: [0.943, DOOR_CENTER_Y, 0.007], scale: [0.014, 1.584, 0.006] },
    { pos: [bodyWidth / 2, 0.215, 0.007], scale: [0.912, 0.014, 0.006] },
    { pos: [bodyWidth / 2, 1.785, 0.007], scale: [0.912, 0.014, 0.006] },
    // 内道阶梯密封条垫座层（z∈[0.004, 0.010]）
    { pos: [0.04, DOOR_CENTER_Y, 0.007], scale: [0.016, 1.544, 0.006] },
    { pos: [0.92, DOOR_CENTER_Y, 0.007], scale: [0.016, 1.544, 0.006] },
    { pos: [bodyWidth / 2, 0.234, 0.007], scale: [0.864, 0.012, 0.006] },
    { pos: [bodyWidth / 2, 1.766, 0.007], scale: [0.864, 0.012, 0.006] },
    // 内道阶梯密封条前端密封唇（z∈[-0.002, 0.004]）
    { pos: [0.04, DOOR_CENTER_Y, 0.001], scale: [0.01, 1.54, 0.006] },
    { pos: [0.92, DOOR_CENTER_Y, 0.001], scale: [0.01, 1.54, 0.006] },
    { pos: [bodyWidth / 2, 0.234, 0.001], scale: [0.87, 0.008, 0.006] },
    { pos: [bodyWidth / 2, 1.766, 0.001], scale: [0.87, 0.008, 0.006] },
    // 双道密封圈框之间垂直磁性贴合定位微筋（z∈[0.005, 0.010]）
    { pos: [0.0285, DOOR_CENTER_Y, 0.0075], scale: [0.004, 1.51, 0.005] },
    { pos: [0.9315, DOOR_CENTER_Y, 0.0075], scale: [0.004, 1.51, 0.005] },
  ]
  const gasketMesh = new THREE.Mesh(mergePartsToGeometry(gasketParts, bag), assets.gasketMat)
  setUserData(gasketMesh, doorUd)
  doorPivot.add(gasketMesh)

  // 4. 门锁防撬防护罩 + 微缩挂锁耳 + LCD 外框 + 门正面下部水平装饰压槽条合并，锁芯单独黄铜渲染
  const lockX = bodyWidth - 0.088
  const lockY = bodyHeight * 0.52
  const bezelAndLockParts: PrimitivePartSpec[] = [
    // 防撬防护罩底板
    { pos: [lockX, lockY, doorFrontZ + 0.006], scale: [0.082, 0.48, 0.012] },
    // 防撬防护罩左右及上下凸缘围挡（z∈[0.094, 0.108]）
    { pos: [lockX - 0.036, lockY, doorFrontZ + 0.019], scale: [0.01, 0.46, 0.014] },
    { pos: [lockX + 0.036, lockY, doorFrontZ + 0.019], scale: [0.01, 0.46, 0.014] },
    { pos: [lockX, lockY + 0.235, doorFrontZ + 0.019], scale: [0.082, 0.01, 0.014] },
    { pos: [lockX, lockY - 0.235, doorFrontZ + 0.019], scale: [0.082, 0.01, 0.014] },
    // 微缩挂锁耳底座与锁定环耳
    { pos: [lockX - 0.024, lockY - 0.02, doorFrontZ + 0.024], scale: [0.012, 0.034, 0.024] },
    { pos: [lockX - 0.024, lockY - 0.02, doorFrontZ + 0.038], scale: [0.008, 0.016, 0.006] },
    // LCD 嵌入式外框（正面位于 doorFrontZ + 0.012）
    { pos: [bodyWidth / 2, bodyHeight * 0.77, doorFrontZ + 0.006], scale: [0.5, 0.28, 0.012] },
    // 外门正面下部细腻水平装饰压槽条（沿门正面外凸 +0.002）
    { pos: [bodyWidth / 2, DOOR_BOTTOM_Y + 0.145, doorFrontZ + 0.001], scale: [bodyWidth - 0.08, 0.006, 0.002] },
    { pos: [bodyWidth / 2, DOOR_BOTTOM_Y + 0.172, doorFrontZ + 0.001], scale: [bodyWidth - 0.08, 0.004, 0.002] },
  ]
  const bezelMesh = new THREE.Mesh(mergePartsToGeometry(bezelAndLockParts, bag), assets.darkFrameMat)
  setUserData(bezelMesh, doorUd)
  doorPivot.add(bezelMesh)
  doorPickObjects.push(bezelMesh)

  const lockCylinder = new THREE.Mesh(assets.unitCylinderGeo, assets.brassLockMat)
  lockCylinder.rotation.x = Math.PI / 2
  lockCylinder.position.set(lockX, lockY + 0.165, doorFrontZ + 0.018)
  lockCylinder.scale.set(0.024, 0.012, 0.024)
  setUserData(lockCylinder, doorUd)
  doorPivot.add(lockCylinder)

  // 5. 工业旋转压力执手挂在 handleLeverPivot 上联动偏转（握杆+双转臂+挂锁联动耳）
  const handleLeverPivot = new THREE.Group()
  handleLeverPivot.position.set(lockX, lockY, doorFrontZ + 0.018)
  const leverParts: PrimitivePartSpec[] = [
    { pos: [0, -0.02, 0.028], scale: [0.034, 0.34, 0.02] },
    { pos: [0, 0.11, 0.012], scale: [0.026, 0.026, 0.028] },
    { pos: [0, -0.15, 0.012], scale: [0.026, 0.026, 0.028] },
    // 与底座挂锁耳配对的执手侧锁耳凸片
    { pos: [-0.014, -0.02, 0.016], scale: [0.01, 0.024, 0.018] },
  ]
  const leverMesh = new THREE.Mesh(mergePartsToGeometry(leverParts, bag), assets.chromeMat)
  leverMesh.castShadow = true
  setUserData(leverMesh, doorUd)
  handleLeverPivot.add(leverMesh)
  doorPivot.add(handleLeverPivot)
  doorPickObjects.push(leverMesh)

  // 6. 嵌入式 LCD 屏幕（正面法线外偏移 +0.004 >= 0.003，显式关闭 toneMapped）+ 下方 4 颗按键
  const lcdTex = createFreezerLcdTexture(
    freezer.name,
    freezer.model || 'ULT -80°C',
    freezer.location || 'Bio-Bank',
    occupiedCount,
    totalCount,
    capacityStats,
  )
  let lcdMat: THREE.MeshBasicMaterial
  if (lcdTex) {
    bag.textures.add(lcdTex)
    lcdMat = new THREE.MeshBasicMaterial({ map: lcdTex, toneMapped: false })
  } else {
    lcdMat = new THREE.MeshBasicMaterial({ color: '#0ea5e9', toneMapped: false })
  }
  bag.materials.add(lcdMat)

  const lcdScreenGeo = new THREE.PlaneGeometry(0.45, 0.215)
  bag.geometries.add(lcdScreenGeo)
  const lcdScreen = new THREE.Mesh(lcdScreenGeo, lcdMat)
  // LCD 外框正面在 doorFrontZ + 0.012，屏幕沿 +Z 法线外偏移 0.004 (>=0.003) 至 doorFrontZ + 0.016
  lcdScreen.position.set(bodyWidth / 2, bodyHeight * 0.785, doorFrontZ + 0.016)
  setUserData(lcdScreen, doorUd)
  doorPivot.add(lcdScreen)
  doorPickObjects.push(lcdScreen)

  const btnParts: PrimitivePartSpec[] = [
    // 外门正面下部中央品牌铭牌金属嵌条（沿门正面外凸 +0.002）
    {
      pos: [bodyWidth / 2, DOOR_BOTTOM_Y + 0.215, doorFrontZ + 0.001],
      scale: [0.22, 0.024, 0.002],
    },
  ]
  for (let i = 0; i < 4; i++) {
    btnParts.push({
      pos: [bodyWidth / 2 - 0.12 + i * 0.08, bodyHeight * 0.652, doorFrontZ + 0.015],
      scale: [0.044, 0.016, 0.006],
    })
  }
  const btnMesh = new THREE.Mesh(mergePartsToGeometry(btnParts, bag), assets.stainlessMat)
  setUserData(btnMesh, doorUd)
  doorPivot.add(btnMesh)

  return { doorPivot, handleLeverPivot, doorPickObjects }
}
