/**
 * Three.js 静态部件 BufferGeometry 合并与共享精细化部件几何体工厂
 * - 将多部件复合体合并为单一 BufferGeometry，将千级 DrawCall 压缩至十余次；
 * - 所有临时部件几何体在合并后立即释放，仅保留最终合并几何体。
 */
import * as THREE from 'three'
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js'
import type { DisposableBag } from './geometryBuilders'

export interface PrimitivePartSpec {
  kind?: 'box' | 'cylinder'
  pos: [number, number, number]
  scale: [number, number, number]
  rot?: [number, number, number]
  segments?: number
  radiusTop?: number
  radiusBottom?: number
  openEnded?: boolean
}

export const CRYO_BOX_CHAMFER_SPAN = 0.075

const MERGE_FALLBACK_GEO = new THREE.BoxGeometry(1, 1, 1)

/** 生成前左角（-x, +z）45 度防呆切角的五边形 XZ 点集 */
function makeChamferedRectXZ(
  halfW: number,
  halfD: number,
  chamfer: number,
  zOffset = 0,
): Array<[number, number]> {
  const c = Math.max(0.001, Math.min(chamfer, halfW * 0.9, halfD * 0.9))
  return [
    [-halfW, zOffset - halfD],
    [-halfW, zOffset + halfD - c],
    [-halfW + c, zOffset + halfD],
    [halfW, zOffset + halfD],
    [halfW, zOffset - halfD],
  ]
}

/** 将 XZ 平面二维点集转换为 ShapeUtils 可用的 Vector2 数组（映射 (x, z) -> (x, -z)）并强制绕序 */
function buildOriented2DPoints(
  pointsXZ: Array<[number, number]>,
  wantClockWise: boolean,
): THREE.Vector2[] {
  const pts = pointsXZ.map(([x, z]) => new THREE.Vector2(x, -z))
  const isCW = THREE.ShapeUtils.isClockWise(pts)
  if (isCW !== wantClockWise) {
    pts.reverse()
  }
  return pts
}

/** 确保几何体为非索引、去除 UV 差异并具有法线属性，保证合批绝不返回 null */
function normalizeGeometryForMerge(geo: THREE.BufferGeometry): THREE.BufferGeometry {
  const nonIndexed = geo.index ? geo.toNonIndexed() : geo
  if (nonIndexed !== geo) {
    geo.dispose()
  }
  if (nonIndexed.getAttribute('uv')) {
    nonIndexed.deleteAttribute('uv')
  }
  if (!nonIndexed.getAttribute('normal')) {
    nonIndexed.computeVertexNormals()
  }
  return nonIndexed
}

/** 基于外轮廓与可选内孔点集创建 XZ 平面挤出非索引几何体（映射至 y ∈ [yBottom, yTop]） */
function createExtrudedPolygonGeo(
  outerXZ: Array<[number, number]>,
  holesXZ: Array<Array<[number, number]>>,
  yBottom: number,
  yTop: number,
): THREE.BufferGeometry {
  const outerPts = buildOriented2DPoints(outerXZ, false)
  const shape = new THREE.Shape(outerPts)
  for (const holeXZ of holesXZ) {
    const holePts = buildOriented2DPoints(holeXZ, true)
    shape.holes.push(new THREE.Path(holePts))
  }
  const depth = Math.max(0.0005, yTop - yBottom)
  const extruded = new THREE.ExtrudeGeometry(shape, {
    depth,
    bevelEnabled: false,
    steps: 1,
  })
  extruded.rotateX(-Math.PI / 2)
  extruded.translate(0, yBottom, 0)
  return normalizeGeometryForMerge(extruded)
}

/** 围绕 Y 轴生成中空圆柱环壁分段，用于冻存管站立裙边与旋盖外裙 */
function appendHollowRingParts(
  parts: PrimitivePartSpec[],
  yCenter: number,
  height: number,
  rInner: number,
  rOuter: number,
  segments = 12,
): void {
  const thickness = Math.max(0.01, rOuter - rInner)
  const rMid = (rOuter + rInner) / 2
  const segWidth = 2 * rOuter * Math.sin(Math.PI / segments) * 1.03
  for (let i = 0; i < segments; i++) {
    const theta = (i / segments) * Math.PI * 2
    parts.push({
      pos: [Math.sin(theta) * rMid, yCenter, Math.cos(theta) * rMid],
      scale: [segWidth, height, thickness],
      rot: [0, theta, 0],
    })
  }
}

/** 将原始挤出几何体与基本体 spec 按先后顺序合并为单个非索引 BufferGeometry 并释放临时部件 */
function mergeRawGeometriesAndParts(
  rawGeos: THREE.BufferGeometry[],
  parts: PrimitivePartSpec[],
  bag?: DisposableBag,
): THREE.BufferGeometry {
  if (rawGeos.length === 0 && parts.length === 0) {
    const emptyClone = MERGE_FALLBACK_GEO.clone()
    bag?.geometries.add(emptyClone)
    return emptyClone
  }

  const transformed: THREE.BufferGeometry[] = []
  for (const rawGeo of rawGeos) {
    transformed.push(normalizeGeometryForMerge(rawGeo))
  }

  const euler = new THREE.Euler()
  const quat = new THREE.Quaternion()
  const matrix = new THREE.Matrix4()
  const posVec = new THREE.Vector3()
  const scaleVec = new THREE.Vector3()

  for (const part of parts) {
    const rawGeo =
      part.kind === 'cylinder'
        ? new THREE.CylinderGeometry(
            part.radiusTop ?? 0.5,
            part.radiusBottom ?? 0.5,
            1,
            part.segments ?? 12,
            1,
            part.openEnded ?? false,
          )
        : new THREE.BoxGeometry(1, 1, 1)
    const normalized = normalizeGeometryForMerge(rawGeo)

    posVec.set(part.pos[0], part.pos[1], part.pos[2])
    scaleVec.set(part.scale[0], part.scale[1], part.scale[2])
    if (part.rot) {
      euler.set(part.rot[0], part.rot[1], part.rot[2])
      quat.setFromEuler(euler)
    } else {
      quat.identity()
    }
    matrix.compose(posVec, quat, scaleVec)
    normalized.applyMatrix4(matrix)
    transformed.push(normalized)
  }

  const merged = mergeGeometries(transformed, false)
  for (const g of transformed) {
    g.dispose()
  }

  const result = merged ?? MERGE_FALLBACK_GEO.clone()
  result.computeBoundingBox()
  result.computeBoundingSphere()
  if (bag) {
    bag.geometries.add(result)
  }
  return result
}

/** 将一组基本体按变换合并为单个非索引 BufferGeometry 并释放临时部件 */
export function mergePartsToGeometry(
  parts: PrimitivePartSpec[],
  bag?: DisposableBag,
): THREE.BufferGeometry {
  return mergeRawGeometriesAndParts([], parts, bag)
}

/** 归一化精细凹腔冻存盒体（1x1x1 包络：无缝五边形挤出底板、腔壁、前左 45 度防呆倒角、底裙边与侧抓握竖筋） */
export function createUnitCryoBoxBaseGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const rawGeos: THREE.BufferGeometry[] = [
    // 1. 实心五边形底托板（y ∈ [0, 0.14]）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.5, 0.5, CRYO_BOX_CHAMFER_SPAN),
      [],
      0,
      0.14,
    ),
    // 2. 中空五边形盒壁（y ∈ [0.14, 1.0]）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.5, 0.5, CRYO_BOX_CHAMFER_SPAN),
      [makeChamferedRectXZ(0.458, 0.458, CRYO_BOX_CHAMFER_SPAN * 0.85)],
      0.14,
      1.0,
    ),
    // 3. 底部加强裙边外框（y ∈ [0, 0.085]，切角外延线不超出盒体包络）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.512, 0.512, CRYO_BOX_CHAMFER_SPAN + 0.02),
      [makeChamferedRectXZ(0.498, 0.498, CRYO_BOX_CHAMFER_SPAN)],
      0,
      0.085,
    ),
    // 4. 顶部防滑收口唇边（y ∈ [0.925, 1.0]）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.51, 0.51, CRYO_BOX_CHAMFER_SPAN + 0.018),
      [makeChamferedRectXZ(0.496, 0.496, CRYO_BOX_CHAMFER_SPAN)],
      0.925,
      1.0,
    ),
  ]

  // 5. 左右侧面 2 对细腻抓握竖筋（避开前左切角区）
  const parts: PrimitivePartSpec[] = [
    { pos: [-0.509, 0.5, -0.18], scale: [0.018, 0.68, 0.056] },
    { pos: [-0.509, 0.5, 0.16], scale: [0.018, 0.68, 0.056] },
    { pos: [0.509, 0.5, -0.18], scale: [0.018, 0.68, 0.056] },
    { pos: [0.509, 0.5, 0.16], scale: [0.018, 0.68, 0.056] },
  ]
  return mergeRawGeometriesAndParts(rawGeos, parts, bag)
}

/** 归一化卡扣透明盒盖（后轴 z=0 对齐铰链轴；前左防呆角与盒体对齐，顶标区中央 100% 平整让空，前侧含避让掀盖指抠凹缘） */
export function createUnitCryoBoxLidGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const lidChamfer = CRYO_BOX_CHAMFER_SPAN + 0.019
  const rawGeos: THREE.BufferGeometry[] = [
    // 1. 顶盖平整五边形主板（y ∈ [0.64, 0.90]）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.515, 0.515, lidChamfer, 0.5),
      [],
      0.64,
      0.9,
    ),
    // 2. 翻盖中空五边形裙边（y ∈ [0.06, 0.64]）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.515, 0.515, lidChamfer, 0.5),
      [makeChamferedRectXZ(0.479, 0.479, CRYO_BOX_CHAMFER_SPAN, 0.5)],
      0.06,
      0.64,
    ),
    // 3. 盖顶最外缘中空五边形防堆叠定位围框（y ∈ [0.90, 0.985]，中央区域完整平整无十字筋遮挡）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.498, 0.498, CRYO_BOX_CHAMFER_SPAN + 0.008, 0.5),
      [makeChamferedRectXZ(0.46, 0.46, CRYO_BOX_CHAMFER_SPAN * 0.85, 0.5)],
      0.9,
      0.985,
    ),
  ]

  const parts: PrimitivePartSpec[] = [
    // 前侧细腻掀盖指抠凹缘护肩与微翘掀盖舌（位于 x ∈ [-0.26, +0.34] 向右微避前左防呆角）
    { pos: [-0.2, 0.25, 1.028], scale: [0.12, 0.34, 0.028] },
    { pos: [0.28, 0.25, 1.028], scale: [0.12, 0.34, 0.028] },
    { pos: [0.04, 0.36, 1.022], scale: [0.36, 0.11, 0.022] },
    { pos: [0.04, 0.11, 1.045], scale: [0.34, 0.075, 0.065], rot: [-0.16, 0, 0] },
    { pos: [0.04, 0.145, 1.058], scale: [0.24, 0.02, 0.014] },
    // 后缘双金属感合页凸耳
    { kind: 'cylinder', pos: [-0.28, 0.08, 0], scale: [0.075, 0.13, 0.075], rot: [0, 0, Math.PI / 2], segments: 8 },
    { kind: 'cylinder', pos: [0.28, 0.08, 0], scale: [0.075, 0.13, 0.075], rot: [0, 0, Math.PI / 2], segments: 8 },
  ]
  return mergeRawGeometriesAndParts(rawGeos, parts, bag)
}

/** 归一化空盒位低矮定位占位标记（1x1 包络底面 y ∈ [0, 0.008]，含四角 L 型定位卡角与微凸防呆底框） */
export function createUnitEmptyBayMarkerGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const rawGeos: THREE.BufferGeometry[] = [
    // 微凸防呆定位底框（y ∈ [0, 0.0025]）
    createExtrudedPolygonGeo(
      makeChamferedRectXZ(0.475, 0.475, CRYO_BOX_CHAMFER_SPAN * 0.9),
      [makeChamferedRectXZ(0.452, 0.452, CRYO_BOX_CHAMFER_SPAN * 0.85)],
      0,
      0.0025,
    ),
  ]

  const armLen = 0.16
  const armW = 0.026
  const armH = 0.0055
  const armY = 0.00525
  const shortLen = armLen - armW
  const shortCenterOffset = 0.5 - armW - shortLen / 2
  const longCenterOffset = 0.5 - armLen / 2
  const edgeOffset = 0.5 - armW / 2

  const parts: PrimitivePartSpec[] = [
    // 前左 L 型卡角
    { pos: [-longCenterOffset, armY, edgeOffset], scale: [armLen, armH, armW] },
    { pos: [-edgeOffset, armY, shortCenterOffset], scale: [armW, armH, shortLen] },
    // 前右 L 型卡角
    { pos: [longCenterOffset, armY, edgeOffset], scale: [armLen, armH, armW] },
    { pos: [edgeOffset, armY, shortCenterOffset], scale: [armW, armH, shortLen] },
    // 后左 L 型卡角
    { pos: [-longCenterOffset, armY, -edgeOffset], scale: [armLen, armH, armW] },
    { pos: [-edgeOffset, armY, -shortCenterOffset], scale: [armW, armH, shortLen] },
    // 后右 L 型卡角
    { pos: [longCenterOffset, armY, -edgeOffset], scale: [armLen, armH, armW] },
    { pos: [edgeOffset, armY, -shortCenterOffset], scale: [armW, armH, shortLen] },
  ]
  return mergeRawGeometriesAndParts(rawGeos, parts, bag)
}

/** 归一化单层抽屉托盘（集成双侧凹槽不锈钢导轨翼边、强化底盘横向盒位限位筋与下部内凹拉手/上部错位铭牌区） */
export function createUnitDrawerTrayGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const parts: PrimitivePartSpec[] = [
    // 底托板
    { pos: [0, 0.08, 0], scale: [1, 0.16, 1] },
    // 托盘内部两侧盒位纵向定位导向筋
    { pos: [-0.435, 0.21, 0], scale: [0.018, 0.1, 0.92] },
    { pos: [0.435, 0.21, 0], scale: [0.018, 0.1, 0.92] },
    // 底部划分盒位的横向限位筋条（强化轮廓与底脚加强座，高度控制于盒底之下不穿底）
    { pos: [0, 0.188, -0.43], scale: [0.85, 0.056, 0.018] },
    { pos: [0, 0.166, -0.43], scale: [0.855, 0.012, 0.028] },
    { pos: [0, 0.188, -0.215], scale: [0.85, 0.056, 0.016] },
    { pos: [0, 0.166, -0.215], scale: [0.855, 0.012, 0.024] },
    { pos: [0, 0.188, 0], scale: [0.85, 0.056, 0.016] },
    { pos: [0, 0.166, 0], scale: [0.855, 0.012, 0.024] },
    { pos: [0, 0.188, 0.215], scale: [0.85, 0.056, 0.016] },
    { pos: [0, 0.166, 0.215], scale: [0.855, 0.012, 0.024] },
    { pos: [0, 0.188, 0.43], scale: [0.85, 0.056, 0.018] },
    { pos: [0, 0.166, 0.43], scale: [0.855, 0.012, 0.028] },
    // 左右侧壁与集成不锈钢导轨翼边（双道外翻导轨唇 + 凹槽导轨细筋条）
    { pos: [-0.49, 0.38, 0], scale: [0.022, 0.62, 1] },
    { pos: [0.49, 0.38, 0], scale: [0.022, 0.62, 1] },
    { pos: [-0.515, 0.67, 0], scale: [0.05, 0.044, 0.98] },
    { pos: [-0.508, 0.61, 0], scale: [0.022, 0.016, 0.96] },
    { pos: [-0.515, 0.55, 0], scale: [0.044, 0.038, 0.96] },
    { pos: [-0.533, 0.684, 0], scale: [0.014, 0.016, 0.96] },
    { pos: [-0.533, 0.536, 0], scale: [0.014, 0.016, 0.96] },
    { pos: [0.515, 0.67, 0], scale: [0.05, 0.044, 0.98] },
    { pos: [0.508, 0.61, 0], scale: [0.022, 0.016, 0.96] },
    { pos: [0.515, 0.55, 0], scale: [0.044, 0.038, 0.96] },
    { pos: [0.533, 0.684, 0], scale: [0.014, 0.016, 0.96] },
    { pos: [0.533, 0.536, 0], scale: [0.014, 0.016, 0.96] },
    // 后挡板
    { pos: [0, 0.38, -0.49], scale: [1, 0.62, 0.022] },
    // 前挡面板上部平整铭牌区（y ∈ [0.46, 0.94]）与上方插卡沿、分隔折边
    { pos: [0, 0.7, 0.49], scale: [1, 0.48, 0.026] },
    { pos: [0, 0.955, 0.502], scale: [0.96, 0.04, 0.016] },
    { pos: [0, 0.46, 0.502], scale: [0.98, 0.032, 0.02] },
    // 前挡板下部（y ∈ [0.04, 0.44]）：左右护肩 + 下凹嵌入式折弯拉手框（与上方铭牌区完全错位不遮挡）
    { pos: [-0.36, 0.24, 0.49], scale: [0.28, 0.4, 0.026] },
    { pos: [0.36, 0.24, 0.49], scale: [0.28, 0.4, 0.026] },
    { pos: [0, 0.24, 0.455], scale: [0.48, 0.4, 0.022] },
    { pos: [-0.22, 0.24, 0.474], scale: [0.02, 0.4, 0.05] },
    { pos: [0.22, 0.24, 0.474], scale: [0.02, 0.4, 0.05] },
    { pos: [0, 0.07, 0.485], scale: [0.46, 0.055, 0.075] },
    { pos: [0, 0.12, 0.516], scale: [0.46, 0.065, 0.018] },
  ]
  return mergePartsToGeometry(parts, bag)
}

/** 归一化精密自站立微缩冻存管管身（局部 y ∈ [0, 1]：站立裙边环、锥形圆底缓冲段、磨砂书写微圈、平滑管颈及顶口微凸边沿） */
export function createTubeBodyGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const parts: PrimitivePartSpec[] = []

  // 1. 底端独立站立裙边环（y ∈ [0, 0.14]，中空环壁+底部卡槽微凸肋）
  appendHollowRingParts(parts, 0.07, 0.14, 0.28, 0.36, 12)
  appendHollowRingParts(parts, 0.016, 0.032, 0.34, 0.37, 12)

  // 2. 锥形圆底缓冲段（y ∈ [0.05, 0.24]）
  parts.push({
    kind: 'cylinder',
    pos: [0, 0.095, 0],
    scale: [1, 0.09, 1],
    radiusTop: 0.26,
    radiusBottom: 0.11,
    segments: 16,
  })
  parts.push({
    kind: 'cylinder',
    pos: [0, 0.19, 0],
    scale: [1, 0.1, 1],
    radiusTop: 0.355,
    radiusBottom: 0.26,
    segments: 16,
  })

  // 3. 主体管身（y ∈ [0.24, 0.72]）与磨砂书写区微圈
  parts.push({ kind: 'cylinder', pos: [0, 0.48, 0], scale: [0.71, 0.48, 0.71], segments: 16 })
  parts.push({ kind: 'cylinder', pos: [0, 0.34, 0], scale: [0.735, 0.018, 0.735], segments: 16 })
  parts.push({ kind: 'cylinder', pos: [0, 0.5, 0], scale: [0.728, 0.16, 0.728], segments: 16 })
  parts.push({ kind: 'cylinder', pos: [0, 0.66, 0], scale: [0.735, 0.018, 0.735], segments: 16 })

  // 4. 上部平滑收肩与管颈（y ∈ [0.72, 0.94]）
  parts.push({
    kind: 'cylinder',
    pos: [0, 0.75, 0],
    scale: [1, 0.06, 1],
    radiusTop: 0.335,
    radiusBottom: 0.355,
    segments: 16,
  })
  parts.push({ kind: 'cylinder', pos: [0, 0.86, 0], scale: [0.67, 0.16, 0.67], segments: 16 })

  // 5. 顶口微凸密封边沿与顶倒角（y ∈ [0.94, 1.0]）
  parts.push({ kind: 'cylinder', pos: [0, 0.968, 0], scale: [0.72, 0.056, 0.72], segments: 16 })
  parts.push({
    kind: 'cylinder',
    pos: [0, 0.992, 0],
    scale: [1, 0.016, 1],
    radiusTop: 0.33,
    radiusBottom: 0.36,
    segments: 16,
  })

  return mergePartsToGeometry(parts, bag)
}

/** 归一化高细节冻存管螺纹旋盖（局部 y ∈ [0, 1]：外裙套筒、内圈密封颈缘、多阶梯肩台、防滑竖纹与顶冠） */
export function createTubeCapGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const parts: PrimitivePartSpec[] = []

  // 1. 旋盖下外裙套筒壁（y ∈ [0, 0.48]，严密包覆管颈外径）
  appendHollowRingParts(parts, 0.24, 0.48, 0.365, 0.425, 14)
  appendHollowRingParts(parts, 0.025, 0.05, 0.415, 0.44, 14)

  // 2. 内圈密封颈缘塞柱（y ∈ [0.10, 0.48]，深入管口内部密封）
  parts.push({ kind: 'cylinder', pos: [0, 0.29, 0], scale: [0.56, 0.38, 0.56], segments: 14 })
  parts.push({ kind: 'cylinder', pos: [0, 0.44, 0], scale: [0.64, 0.08, 0.64], segments: 14 })

  // 3. 多阶梯握持肩台（y ∈ [0.46, 0.82]）
  parts.push({ kind: 'cylinder', pos: [0, 0.61, 0], scale: [0.85, 0.3, 0.85], segments: 16 })
  parts.push({
    kind: 'cylinder',
    pos: [0, 0.79, 0],
    scale: [1, 0.06, 1],
    radiusTop: 0.38,
    radiusBottom: 0.425,
    segments: 16,
  })

  // 4. 周向 16 条防滑竖纹筋（y ∈ [0.08, 0.72]）
  const knurlCount = 16
  for (let i = 0; i < knurlCount; i++) {
    const theta = (i / knurlCount) * Math.PI * 2
    parts.push({
      pos: [Math.sin(theta) * 0.425, 0.4, Math.cos(theta) * 0.425],
      scale: [0.04, 0.64, 0.045],
      rot: [0, theta, 0],
    })
  }

  // 5. 顶部加高标识冠与内凹书写台（y ∈ [0.82, 1.0]）
  parts.push({ kind: 'cylinder', pos: [0, 0.9, 0], scale: [0.74, 0.16, 0.74], segments: 16 })
  parts.push({ kind: 'cylinder', pos: [0, 0.985, 0], scale: [0.6, 0.03, 0.6], segments: 16 })

  return mergePartsToGeometry(parts, bag)
}
