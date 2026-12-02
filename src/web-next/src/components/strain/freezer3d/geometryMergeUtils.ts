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
}

const MERGE_FALLBACK_GEO = new THREE.BoxGeometry(1, 1, 1)

/** 将一组基本体按变换合并为单个非索引 BufferGeometry 并释放临时部件 */
export function mergePartsToGeometry(
  parts: PrimitivePartSpec[],
  bag?: DisposableBag,
): THREE.BufferGeometry {
  if (parts.length === 0) {
    const emptyClone = MERGE_FALLBACK_GEO.clone()
    bag?.geometries.add(emptyClone)
    return emptyClone
  }

  const transformed: THREE.BufferGeometry[] = []
  const euler = new THREE.Euler()
  const quat = new THREE.Quaternion()
  const matrix = new THREE.Matrix4()
  const posVec = new THREE.Vector3()
  const scaleVec = new THREE.Vector3()

  for (const part of parts) {
    const rawGeo =
      part.kind === 'cylinder'
        ? new THREE.CylinderGeometry(0.5, 0.5, 1, part.segments ?? 12)
        : new THREE.BoxGeometry(1, 1, 1)
    const nonIndexed = rawGeo.index ? rawGeo.toNonIndexed() : rawGeo
    if (nonIndexed !== rawGeo) {
      rawGeo.dispose()
    }
    // 统一去除切线或多余属性差异，确保 BoxGeometry 与 CylinderGeometry 无缝合拼
    if (nonIndexed.getAttribute('uv')) {
      nonIndexed.deleteAttribute('uv')
    }

    posVec.set(part.pos[0], part.pos[1], part.pos[2])
    scaleVec.set(part.scale[0], part.scale[1], part.scale[2])
    if (part.rot) {
      euler.set(part.rot[0], part.rot[1], part.rot[2])
      quat.setFromEuler(euler)
    } else {
      quat.identity()
    }
    matrix.compose(posVec, quat, scaleVec)
    nonIndexed.applyMatrix4(matrix)
    transformed.push(nonIndexed)
  }

  const merged = mergeGeometries(transformed, false)
  for (const g of transformed) {
    g.dispose()
  }

  const result = merged ?? new THREE.BoxGeometry(1, 1, 1)
  result.computeBoundingBox()
  result.computeBoundingSphere()
  if (bag) {
    bag.geometries.add(result)
  }
  return result
}

/** 归一化精细凹腔冻存盒体（1x1x1 包络：含底盘、四面腔壁、顶缘外翻边、四角防呆棱与侧防滑筋） */
export function createUnitCryoBoxBaseGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const floorT = 0.14
  const wallT = 0.042
  const parts: PrimitivePartSpec[] = [
    // 底托板
    { pos: [0, floorT / 2, 0], scale: [1, floorT, 1] },
    // 前后左右四面盒壁
    { pos: [0, 0.5, 0.5 - wallT / 2], scale: [1, 1, wallT] },
    { pos: [0, 0.5, -0.5 + wallT / 2], scale: [1, 1, wallT] },
    { pos: [-0.5 + wallT / 2, 0.5, 0], scale: [wallT, 1, 1 - wallT * 2] },
    { pos: [0.5 - wallT / 2, 0.5, 0], scale: [wallT, 1, 1 - wallT * 2] },
    // 四角外廓加强立棱 + 前左角斜向防呆标识柱
    { pos: [-0.485, 0.5, 0.485], scale: [0.06, 1.0, 0.06] },
    { pos: [0.485, 0.5, 0.485], scale: [0.06, 1.0, 0.06] },
    { pos: [-0.485, 0.5, -0.485], scale: [0.06, 1.0, 0.06] },
    { pos: [0.485, 0.5, -0.485], scale: [0.06, 1.0, 0.06] },
    // 顶部收口加强外翻唇边
    { pos: [0, 0.96, 0.5 + 0.006], scale: [1.03, 0.08, 0.02] },
    { pos: [0, 0.96, -0.5 - 0.006], scale: [1.03, 0.08, 0.02] },
    // 左右侧面 2 道垂直抓握微筋
    { pos: [-0.512, 0.5, -0.18], scale: [0.022, 0.68, 0.06] },
    { pos: [-0.512, 0.5, 0.18], scale: [0.022, 0.68, 0.06] },
    { pos: [0.512, 0.5, -0.18], scale: [0.022, 0.68, 0.06] },
    { pos: [0.512, 0.5, 0.18], scale: [0.022, 0.68, 0.06] },
  ]
  return mergePartsToGeometry(parts, bag)
}

/** 归一化卡扣透明盒盖（后轴 z=0 对齐铰链轴，新增盖顶防堆叠定位凸框与十字筋） */
export function createUnitCryoBoxLidGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const wallT = 0.036
  const parts: PrimitivePartSpec[] = [
    // 顶部透明主盖面
    { pos: [0, 0.78, 0.5], scale: [1.03, 0.28, 1.03] },
    // 四周翻盖裙边
    { pos: [0, 0.42, 1.015 - wallT / 2], scale: [1.03, 0.76, wallT] },
    { pos: [0, 0.42, -0.015 + wallT / 2], scale: [1.03, 0.76, wallT] },
    { pos: [-0.515 + wallT / 2, 0.42, 0.5], scale: [wallT, 0.76, 1.03 - wallT * 2] },
    { pos: [0.515 - wallT / 2, 0.42, 0.5], scale: [wallT, 0.76, 1.03 - wallT * 2] },
    // 盖顶四周防堆叠定位围框
    { pos: [0, 0.94, 0.08], scale: [0.92, 0.08, 0.025] },
    { pos: [0, 0.94, 0.92], scale: [0.92, 0.08, 0.025] },
    { pos: [-0.46, 0.94, 0.5], scale: [0.025, 0.08, 0.84] },
    { pos: [0.46, 0.94, 0.5], scale: [0.025, 0.08, 0.84] },
    // 盖顶十字防滑加强筋
    { pos: [0, 0.94, 0.5], scale: [0.9, 0.07, 0.024] },
    { pos: [0, 0.94, 0.5], scale: [0.024, 0.07, 0.82] },
    // 前侧扣舌与防滑按纹
    { pos: [0, 0.22, 1.03], scale: [0.3, 0.36, 0.032] },
    // 后缘双金属感合页凸耳
    { kind: 'cylinder', pos: [-0.28, 0.08, 0], scale: [0.075, 0.13, 0.075], rot: [0, 0, Math.PI / 2], segments: 8 },
    { kind: 'cylinder', pos: [0.28, 0.08, 0], scale: [0.075, 0.13, 0.075], rot: [0, 0, Math.PI / 2], segments: 8 },
  ]
  return mergePartsToGeometry(parts, bag)
}

/** 归一化单层抽屉 U 型折边托盘（增加底盘盒位定位微筋、前插卡沿与双支座前拉手） */
export function createUnitDrawerTrayGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const parts: PrimitivePartSpec[] = [
    // 底托板
    { pos: [0, 0.08, 0], scale: [1, 0.16, 1] },
    // 托盘内部纵向双定位导向筋
    { pos: [-0.22, 0.18, 0], scale: [0.014, 0.06, 0.92] },
    { pos: [0.22, 0.18, 0], scale: [0.014, 0.06, 0.92] },
    // 左右低折边侧壁 + 顶部导轨折沿
    { pos: [-0.49, 0.34, 0], scale: [0.022, 0.54, 1] },
    { pos: [0.49, 0.34, 0], scale: [0.022, 0.54, 1] },
    { pos: [-0.465, 0.6, 0], scale: [0.045, 0.055, 0.98] },
    { pos: [0.465, 0.6, 0], scale: [0.045, 0.055, 0.98] },
    // 后挡板
    { pos: [0, 0.34, -0.49], scale: [1, 0.54, 0.022] },
    // 前挡面板与上方标签插槽沿
    { pos: [0, 0.5, 0.49], scale: [1, 0.88, 0.026] },
    { pos: [0, 0.92, 0.505], scale: [0.96, 0.07, 0.016] },
    // 前侧 U 型拉手双支座与握杆
    { pos: [-0.18, 0.36, 0.525], scale: [0.036, 0.13, 0.042] },
    { pos: [0.18, 0.36, 0.525], scale: [0.036, 0.13, 0.042] },
    { pos: [0, 0.36, 0.546], scale: [0.4, 0.11, 0.026] },
  ]
  return mergePartsToGeometry(parts, bag)
}

/** 归一化高细节冻存管螺纹旋盖（主体+顶部收窄防滑帽冠，单一几何零额外 DrawCall） */
export function createTubeCapGeometry(bag: DisposableBag): THREE.BufferGeometry {
  const parts: PrimitivePartSpec[] = [
    { kind: 'cylinder', pos: [0, -0.02, 0], scale: [0.84, 0.18, 0.84], segments: 14 },
    { kind: 'cylinder', pos: [0, 0.09, 0], scale: [0.68, 0.07, 0.68], segments: 14 },
  ]
  return mergePartsToGeometry(parts, bag)
}
