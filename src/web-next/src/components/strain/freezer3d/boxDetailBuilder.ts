/**
 * 3D 冻存盒详情惰性构建模块
 * - 在抽屉拉出展示阶段按需生成正面/顶面简标；
 * - 在开盒特写阶段按需构建三段式实体冻存管（半透明管身+浅色液柱+彩色螺纹旋盖）、
 *   行列坐标标尺、十字隔栅与空孔凹环。
 */
import * as THREE from 'three'
import type { FreezerBox, StrainRecord } from '../../../stores/strain/types'
import {
  createBoxCoordRulerTexture,
  createBoxLabelTexture,
  createBoxTopOverviewTexture,
} from './textureFactory'
import type {
  BoxDetailLayer,
  BoxRig,
  DisposableBag,
  FreezerMeshUserData,
  SharedFreezerAssets,
  SlotInstanceMeta,
} from './geometryBuilders'
import { resolveSampleColorHex } from './geometryBuilders'

const ROW_LABELS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'

function setUserData(obj: THREE.Object3D, data: FreezerMeshUserData): void {
  obj.userData = data
}

export function makeSlotLabel(rowIdx: number, colNum: number): string {
  const rowChar =
    rowIdx < ROW_LABELS.length
      ? (ROW_LABELS[rowIdx] ?? 'A')
      : `${ROW_LABELS[Math.floor(rowIdx / ROW_LABELS.length) - 1] ?? 'A'}${ROW_LABELS[rowIdx % ROW_LABELS.length] ?? 'A'}`
  return `${rowChar}${colNum}`
}

/** 抽屉拉出选盒时按需为该层内冻存盒生成正面侧标与盒盖俯视简标 */
export function ensureBoxOverviewLabelBuilt(boxRig: BoxRig, bag: DisposableBag): void {
  const boxUd: FreezerMeshUserData = {
    kind: 'box',
    freezerId: boxRig.freezerId,
    shelfId: boxRig.shelfId,
    cabinetId: boxRig.cabinetId,
    drawerId: boxRig.drawerId,
    boxId: boxRig.box.id,
  }

  if (!boxRig.labelMesh) {
    const labelTex = createBoxLabelTexture(
      boxRig.box.name,
      boxRig.box.rows,
      boxRig.box.cols,
      boxRig.occupiedCount,
    )
    if (labelTex) {
      bag.textures.add(labelTex)
      const mat = new THREE.MeshBasicMaterial({ map: labelTex })
      bag.materials.add(mat)
      const geo = new THREE.PlaneGeometry(boxRig.boxWidth * 0.88, boxRig.boxHeight * 0.56)
      bag.geometries.add(geo)
      const labelMesh = new THREE.Mesh(geo, mat)
      labelMesh.position.set(0, boxRig.boxHeight * 0.36, boxRig.boxDepth / 2 + 0.0012)
      setUserData(labelMesh, boxUd)
      boxRig.boxGroup.add(labelMesh)
      boxRig.labelMesh = labelMesh
    }
  }

  if (!boxRig.overviewLabelMesh) {
    const topTex = createBoxTopOverviewTexture(
      boxRig.box.name,
      boxRig.box.rows,
      boxRig.box.cols,
      boxRig.occupiedCount,
    )
    if (topTex) {
      bag.textures.add(topTex)
      const topMat = new THREE.MeshBasicMaterial({
        map: topTex,
        transparent: true,
        opacity: 0.94,
      })
      bag.materials.add(topMat)
      const topGeo = new THREE.PlaneGeometry(boxRig.boxWidth * 0.86, boxRig.boxDepth * 0.62)
      bag.geometries.add(topGeo)
      const topMesh = new THREE.Mesh(topGeo, topMat)
      topMesh.rotation.x = -Math.PI / 2
      // 合并盒盖的局部坐标原点在后轴 (0, baseH, -boxDepth/2)，盒盖顶面向 +Z 延伸
      topMesh.position.set(0, boxRig.boxHeight * 0.25 + 0.002, boxRig.boxDepth * 0.5)
      setUserData(topMesh, boxUd)
      boxRig.lidPivot.add(topMesh)
      boxRig.overviewLabelMesh = topMesh
    }
  }
}

/** 按需懒构建单盒 9x9 / 10x10 三段式实体管群、坐标标尺及脉冲高亮环 */
export function ensureBoxDetailsBuilt(
  boxRig: BoxRig,
  recordMap: Map<string, StrainRecord>,
  bag: DisposableBag,
  assets: SharedFreezerAssets,
  highlightPosition: string | null,
): number {
  ensureBoxOverviewLabelBuilt(boxRig, bag)

  if (boxRig.details) {
    updateBoxHighlightRing(boxRig, highlightPosition)
    return boxRig.details.renderedSlots
  }

  const rows = Math.max(1, boxRig.box.rows)
  const cols = Math.max(1, boxRig.box.cols)
  const totalSlots = rows * cols
  const baseH = boxRig.boxHeight * 0.74
  const spanW = boxRig.boxWidth * 0.82
  const spanD = boxRig.boxDepth * 0.82
  const cellPitch = Math.min(spanW / cols, spanD / rows)

  const posByCoord = new Map<string, FreezerBox['positions'][number]>()
  for (const pos of boxRig.box.positions) {
    posByCoord.set(`${pos.row}:${pos.col}`, pos)
  }

  const slotLookup: SlotInstanceMeta[] = []
  const occupiedSlots: SlotInstanceMeta[] = []
  const emptySlots: SlotInstanceMeta[] = []

  for (let r = 0; r < rows; r++) {
    for (let c = 1; c <= cols; c++) {
      const existing = posByCoord.get(`${r}:${c}`)
      const label = existing?.label ?? makeSlotLabel(r, c)
      const localX = -((cols - 1) / 2) * cellPitch + (c - 1) * cellPitch
      const localZ = -((rows - 1) / 2) * cellPitch + r * cellPitch
      const meta: SlotInstanceMeta = {
        row: r,
        col: c,
        label,
        occupied: Boolean(existing?.occupied),
        sampleId: existing?.sampleId,
        localX,
        localZ,
      }
      slotLookup.push(meta)
      if (meta.occupied) {
        occupiedSlots.push(meta)
      } else {
        emptySlots.push(meta)
      }
    }
  }

  const detailGroup = new THREE.Group()
  const matrix = new THREE.Matrix4()
  const dummy = new THREE.Object3D()
  const color = new THREE.Color()

  // 1. 三段式实体冻存管（透明磨砂管身 + 内部生物液柱 + 彩色螺纹旋盖）
  let tubeCapMesh: THREE.InstancedMesh | null = null
  let tubeBodyMesh: THREE.InstancedMesh | null = null
  let tubeLiquidMesh: THREE.InstancedMesh | null = null
  if (occupiedSlots.length > 0) {
    tubeBodyMesh = new THREE.InstancedMesh(assets.tubeBodyGeo, assets.tubeBodyMat, occupiedSlots.length)
    tubeLiquidMesh = new THREE.InstancedMesh(assets.tubeLiquidGeo, assets.tubeLiquidMat, occupiedSlots.length)
    tubeCapMesh = new THREE.InstancedMesh(assets.tubeCapGeo, assets.tubeCapInstanceMat, occupiedSlots.length)

    const tubeRadius = cellPitch * 0.84
    const tubeH = baseH * 0.68
    const liquidH = baseH * 0.4
    const capH = baseH * 0.25

    for (let i = 0; i < occupiedSlots.length; i++) {
      const slot = occupiedSlots[i]
      if (!slot) continue

      dummy.position.set(slot.localX, baseH * 0.42, slot.localZ)
      dummy.rotation.set(0, 0, 0)
      dummy.scale.set(tubeRadius, tubeH, tubeRadius)
      dummy.updateMatrix()
      tubeBodyMesh.setMatrixAt(i, dummy.matrix)

      dummy.position.set(slot.localX, baseH * 0.3, slot.localZ)
      dummy.scale.set(tubeRadius, liquidH, tubeRadius)
      dummy.updateMatrix()
      tubeLiquidMesh.setMatrixAt(i, dummy.matrix)

      dummy.position.set(slot.localX, baseH * 0.84, slot.localZ)
      dummy.scale.set(tubeRadius, capH, tubeRadius)
      dummy.updateMatrix()
      tubeCapMesh.setMatrixAt(i, dummy.matrix)

      const rec = slot.sampleId ? recordMap.get(slot.sampleId) : undefined
      color.set(resolveSampleColorHex(rec?.sampleType))
      tubeCapMesh.setColorAt(i, color)
    }

    tubeBodyMesh.instanceMatrix.needsUpdate = true
    tubeLiquidMesh.instanceMatrix.needsUpdate = true
    tubeCapMesh.instanceMatrix.needsUpdate = true
    if (tubeCapMesh.instanceColor) {
      tubeCapMesh.instanceColor.needsUpdate = true
    }
    setUserData(tubeCapMesh, {
      kind: 'tube_grid',
      freezerId: boxRig.freezerId,
      shelfId: boxRig.shelfId,
      cabinetId: boxRig.cabinetId,
      drawerId: boxRig.drawerId,
      boxId: boxRig.box.id,
    })
    detailGroup.add(tubeBodyMesh)
    detailGroup.add(tubeLiquidMesh)
    detailGroup.add(tubeCapMesh)
  }

  // 2. 空孔定位凹环
  let emptySlotMesh: THREE.InstancedMesh | null = null
  if (emptySlots.length > 0) {
    emptySlotMesh = new THREE.InstancedMesh(assets.emptySlotGeo, assets.emptySlotMat, emptySlots.length)
    const ringScale = cellPitch * 0.8
    for (let i = 0; i < emptySlots.length; i++) {
      const slot = emptySlots[i]
      if (!slot) continue
      dummy.position.set(slot.localX, baseH * 0.14, slot.localZ)
      dummy.rotation.set(0, 0, 0)
      dummy.scale.set(ringScale, 1, ringScale)
      dummy.updateMatrix()
      emptySlotMesh.setMatrixAt(i, dummy.matrix)
    }
    emptySlotMesh.instanceMatrix.needsUpdate = true
    setUserData(emptySlotMesh, {
      kind: 'tube_grid',
      freezerId: boxRig.freezerId,
      shelfId: boxRig.shelfId,
      cabinetId: boxRig.cabinetId,
      drawerId: boxRig.drawerId,
      boxId: boxRig.box.id,
    })
    detailGroup.add(emptySlotMesh)
  }

  // 3. 盒内十字隔栅
  const lineCount = Math.max(0, rows - 1) + Math.max(0, cols - 1)
  let gridLinesMesh: THREE.InstancedMesh | null = null
  if (lineCount > 0) {
    gridLinesMesh = new THREE.InstancedMesh(assets.unitBoxGeo, assets.gridDividerMat, lineCount)
    let ptr = 0
    const dividerT = Math.max(0.0005, cellPitch * 0.065)
    const dividerH = baseH * 0.48
    for (let r = 1; r < rows; r++) {
      const zPos = -((rows - 1) / 2) * cellPitch + (r - 0.5) * cellPitch
      matrix.compose(
        new THREE.Vector3(0, baseH * 0.56, zPos),
        new THREE.Quaternion(),
        new THREE.Vector3(cols * cellPitch, dividerH, dividerT),
      )
      gridLinesMesh.setMatrixAt(ptr++, matrix)
    }
    for (let c = 1; c < cols; c++) {
      const xPos = -((cols - 1) / 2) * cellPitch + (c - 0.5) * cellPitch
      matrix.compose(
        new THREE.Vector3(xPos, baseH * 0.56, 0),
        new THREE.Quaternion(),
        new THREE.Vector3(dividerT, dividerH, rows * cellPitch),
      )
      gridLinesMesh.setMatrixAt(ptr++, matrix)
    }
    gridLinesMesh.instanceMatrix.needsUpdate = true
    detailGroup.add(gridLinesMesh)
  }

  // 4. 盒口顶部边缘行列坐标刻尺（兼容新规范 01~100 数字孔位与旧字母坐标）
  const rulerDisposables: Array<{ dispose: () => void }> = []
  const isNumericBox =
    slotLookup.length > 0 && slotLookup.every((s) => /^\d+$/.test(s.label))
  const rowLabels = isNumericBox
    ? Array.from({ length: rows }, (_, idx) => {
        const startNum = idx * cols + 1
        return startNum < 100 ? String(startNum).padStart(2, '0') : String(startNum)
      })
    : Array.from({ length: rows }, (_, idx) => makeSlotLabel(idx, 1).replace(/\d+$/, ''))
  const colLabels = Array.from({ length: cols }, (_, idx) => String(idx + 1))

  const colRulerTex = createBoxCoordRulerTexture(colLabels, true)
  if (colRulerTex) {
    const colGeo = new THREE.PlaneGeometry(cols * cellPitch, boxRig.boxDepth * 0.065)
    const colMat = new THREE.MeshBasicMaterial({ map: colRulerTex })
    const colRuler = new THREE.Mesh(colGeo, colMat)
    colRuler.rotation.x = -Math.PI / 2
    colRuler.position.set(0, baseH + 0.0008, -(rows * cellPitch) / 2 - boxRig.boxDepth * 0.036)
    detailGroup.add(colRuler)
    rulerDisposables.push(colRulerTex, colGeo, colMat)
  }

  const rowRulerTex = createBoxCoordRulerTexture(rowLabels, false)
  if (rowRulerTex) {
    const rowGeo = new THREE.PlaneGeometry(boxRig.boxWidth * 0.065, rows * cellPitch)
    const rowMat = new THREE.MeshBasicMaterial({ map: rowRulerTex })
    const rowRuler = new THREE.Mesh(rowGeo, rowMat)
    rowRuler.rotation.x = -Math.PI / 2
    rowRuler.position.set(-(cols * cellPitch) / 2 - boxRig.boxWidth * 0.036, baseH + 0.0008, 0)
    detailGroup.add(rowRuler)
    rulerDisposables.push(rowRulerTex, rowGeo, rowMat)
  }

  // 5. 目标孔位高亮脉冲环
  const highlightRing = new THREE.Mesh(assets.highlightRingGeo, assets.highlightRingMat)
  highlightRing.visible = false
  highlightRing.scale.set(cellPitch * 0.96, 1, cellPitch * 0.96)
  detailGroup.add(highlightRing)

  boxRig.boxGroup.add(detailGroup)
  boxRig.details = {
    group: detailGroup,
    tubeCapMesh,
    tubeBodyMesh,
    tubeLiquidMesh,
    emptySlotMesh,
    gridLinesMesh,
    rulerDisposables,
    highlightRing,
    slotLookup,
    emptySlotLookup: emptySlots,
    occupiedSlotLookup: occupiedSlots,
    cellPitch,
    renderedSlots: totalSlots,
  } as BoxDetailLayer

  updateBoxHighlightRing(boxRig, highlightPosition)
  return totalSlots
}

/** 释放非活跃盒的孔位 InstancedMesh 与坐标标尺详情层 */
export function releaseBoxDetails(boxRig: BoxRig): void {
  if (!boxRig.details) return
  const {
    group,
    tubeCapMesh,
    tubeBodyMesh,
    tubeLiquidMesh,
    emptySlotMesh,
    gridLinesMesh,
    rulerDisposables,
  } = boxRig.details
  tubeCapMesh?.dispose()
  tubeBodyMesh?.dispose()
  tubeLiquidMesh?.dispose()
  emptySlotMesh?.dispose()
  gridLinesMesh?.dispose()
  for (const res of rulerDisposables) {
    res.dispose()
  }
  boxRig.boxGroup.remove(group)
  boxRig.details = null
}

/** 根据目标位置标签更新高亮脉冲环位置与显隐 */
export function updateBoxHighlightRing(boxRig: BoxRig, highlightPosition: string | null): void {
  if (!boxRig.details) return
  const ring = boxRig.details.highlightRing
  if (!highlightPosition) {
    ring.visible = false
    return
  }
  const normalized = highlightPosition.trim().toUpperCase()
  const matched = boxRig.details.slotLookup.find((s) => s.label.toUpperCase() === normalized)
  if (!matched) {
    ring.visible = false
    return
  }
  ring.position.set(matched.localX, boxRig.boxHeight * 0.74 + 0.004, matched.localZ)
  ring.visible = true
}
