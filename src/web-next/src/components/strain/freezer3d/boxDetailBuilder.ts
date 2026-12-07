/**
 * 3D 冻存盒详情惰性构建模块
 * - 在抽屉拉出展示阶段按需生成正面/顶面简标；
 * - 在开盒特写阶段按需构建三段式实体冻存管（半透明管身+浅色液柱+彩色螺纹旋盖）、
 *   行列坐标标尺、十字隔栅与空孔凹环。
 */
import * as THREE from 'three'
import { normalizeSlotLabel } from '../../../stores/strain/freezerNaming'
import type { FreezerBox, StrainRecord } from '../../../stores/strain/types'
import { resolveHighlightSlotLabels } from './animationEngine'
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

const noopRaycast: THREE.Object3D['raycast'] = () => { }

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

/** 释放实体冻存盒的正面侧标与盒盖俯视简标 GPU 资源 */
export function releasePhysicalBoxLabels(boxRig: BoxRig): void {
  if (boxRig.labelMesh) {
    boxRig.labelMesh.parent?.remove(boxRig.labelMesh)
    boxRig.labelMesh = null
  }
  if (boxRig.overviewLabelMesh) {
    boxRig.overviewLabelMesh.parent?.remove(boxRig.overviewLabelMesh)
    boxRig.overviewLabelMesh = null
  }
  for (const res of boxRig.overviewLabelDisposables) {
    res.dispose()
  }
  boxRig.overviewLabelDisposables.length = 0
}

/** 释放空槽位占位引导贴纸 GPU 资源 */
export function releaseEmptyBayLabel(boxRig: BoxRig): void {
  if (boxRig.emptyBayLabelMesh) {
    boxRig.emptyBayLabelMesh.parent?.remove(boxRig.emptyBayLabelMesh)
    boxRig.emptyBayLabelMesh = null
  }
  for (const res of boxRig.emptyBayLabelDisposables) {
    res.dispose()
  }
  boxRig.emptyBayLabelDisposables.length = 0
}

/** 释放冻存盒概览正标、顶面简标与空位贴纸的全部 GPU 资源 */
export function releaseBoxOverviewLabels(boxRig: BoxRig): void {
  releasePhysicalBoxLabels(boxRig)
  releaseEmptyBayLabel(boxRig)
}

/** 抽屉拉出选盒时按需为该层内冻存盒生成正面侧标与盒盖俯视简标（全部资源由 overviewLabelDisposables 单一托管） */
export function ensureBoxOverviewLabelBuilt(boxRig: BoxRig, _bag?: DisposableBag): void {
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
      const mat = new THREE.MeshBasicMaterial({
        map: labelTex,
        transparent: false,
        opacity: 1,
        depthWrite: true,
        toneMapped: false,
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
      })
      const baseH = boxRig.boxHeight * 0.74
      const texImg = labelTex.image as { width?: number; height?: number } | undefined
      const texAspect =
        texImg?.width && texImg?.height && texImg.height > 0 ? texImg.width / texImg.height : 1024 / 384
      const maxLabelW = boxRig.boxWidth * 0.8
      const maxLabelH = baseH * 0.74
      const labelW = Math.min(maxLabelW, maxLabelH * texAspect)
      const labelH = labelW / texAspect
      const geo = new THREE.PlaneGeometry(labelW, labelH)
      const labelMesh = new THREE.Mesh(geo, mat)
      labelMesh.renderOrder = 3
      // 避开前左角 45 度防呆倒角与底/顶围边，贴合盒前壁平整区且无前置遮挡
      labelMesh.position.set(boxRig.boxWidth * 0.05, baseH * 0.5, boxRig.boxDepth / 2 + 0.0028)
      setUserData(labelMesh, boxUd)
      boxRig.physicalGroup.add(labelMesh)
      boxRig.labelMesh = labelMesh
      boxRig.overviewLabelDisposables.push(labelTex, geo, mat)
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
      const topMat = new THREE.MeshBasicMaterial({
        map: topTex,
        transparent: false,
        opacity: 1,
        depthWrite: true,
        toneMapped: false,
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
      })
      // 严格匹配 1.6:1（1024x640）比例并居中落于四周防堆叠围框内部平整区
      const maxTopW = boxRig.boxWidth * 0.84
      const maxTopD = boxRig.boxDepth * 0.84
      const topW = Math.min(maxTopW, maxTopD * 1.6)
      const topD = topW / 1.6
      const topGeo = new THREE.PlaneGeometry(topW, topD)
      const topMesh = new THREE.Mesh(topGeo, topMat)
      topMesh.rotation.x = -Math.PI / 2
      topMesh.renderOrder = 3
      // 合并盒盖局部原点在后轴 (0, baseH, -boxDepth/2)，主盖顶面在 lidH * 0.90，沿 Y+ 抬高 >= 0.0015 避免 Z-fighting
      const lidTopLocalY = boxRig.boxHeight * 0.26 * 0.9
      topMesh.position.set(0, lidTopLocalY + 0.0025, boxRig.boxDepth * 0.5)
      setUserData(topMesh, boxUd)
      boxRig.lidPivot.add(topMesh)
      boxRig.overviewLabelMesh = topMesh
      boxRig.overviewLabelDisposables.push(topTex, topGeo, topMat)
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
  highlightPositions?: string[],
): number {
  ensureBoxOverviewLabelBuilt(boxRig, bag)

  if (boxRig.details) {
    updateBoxHighlightRing(boxRig, highlightPosition, highlightPositions)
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

  const tubeRadius = cellPitch * 0.84
  const tubeFloorY = baseH * 0.14
  const tubeH = baseH * 0.78
  const liquidScaleY = (baseH * 0.4) / 0.42
  const capH = baseH * 0.28
  const capBaseY = baseH * 0.92 - capH * 0.42

  // 1. 三段式实体冻存管（透明磨砂管身 + 内部生物液柱 + 彩色螺纹旋盖）
  let tubeCapMesh: THREE.InstancedMesh | null = null
  let tubeBodyMesh: THREE.InstancedMesh | null = null
  let tubeLiquidMesh: THREE.InstancedMesh | null = null
  const tubeBaseMatrices: THREE.Matrix4[] = []
  if (occupiedSlots.length > 0) {
    tubeBodyMesh = new THREE.InstancedMesh(assets.tubeBodyGeo, assets.tubeBodyMat, occupiedSlots.length)
    tubeLiquidMesh = new THREE.InstancedMesh(assets.tubeLiquidGeo, assets.tubeLiquidMat, occupiedSlots.length)
    tubeCapMesh = new THREE.InstancedMesh(assets.tubeCapGeo, assets.tubeCapInstanceMat, occupiedSlots.length)

    for (let i = 0; i < occupiedSlots.length; i++) {
      const slot = occupiedSlots[i]
      if (!slot) continue

      dummy.position.set(slot.localX, tubeFloorY, slot.localZ)
      dummy.rotation.set(0, 0, 0)
      dummy.scale.set(tubeRadius, tubeH, tubeRadius)
      dummy.updateMatrix()
      tubeBodyMesh.setMatrixAt(i, dummy.matrix)
      tubeBaseMatrices.push(dummy.matrix.clone())

      dummy.position.set(slot.localX, baseH * 0.48, slot.localZ)
      dummy.scale.set(tubeRadius, liquidScaleY, tubeRadius)
      dummy.updateMatrix()
      tubeLiquidMesh.setMatrixAt(i, dummy.matrix)
      tubeBaseMatrices.push(dummy.matrix.clone())

      dummy.position.set(slot.localX, capBaseY, slot.localZ)
      dummy.scale.set(tubeRadius, capH, tubeRadius)
      dummy.updateMatrix()
      tubeCapMesh.setMatrixAt(i, dummy.matrix)
      tubeBaseMatrices.push(dummy.matrix.clone())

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
    const occupiedTubeUd: FreezerMeshUserData = {
      kind: 'tube_grid',
      freezerId: boxRig.freezerId,
      shelfId: boxRig.shelfId,
      cabinetId: boxRig.cabinetId,
      drawerId: boxRig.drawerId,
      boxId: boxRig.box.id,
    }
    setUserData(tubeBodyMesh, occupiedTubeUd)
    setUserData(tubeLiquidMesh, occupiedTubeUd)
    setUserData(tubeCapMesh, occupiedTubeUd)
    detailGroup.add(tubeBodyMesh)
    detailGroup.add(tubeLiquidMesh)
    detailGroup.add(tubeCapMesh)
  }

  // 2. 空孔定位凹环、内凹定位圆底盘、隐形拾取柱及悬停占位冻存管
  let emptySlotMesh: THREE.InstancedMesh | null = null
  let emptySlotBottomMesh: THREE.InstancedMesh | null = null
  let emptySlotHitMesh: THREE.InstancedMesh | null = null
  let hoverGhostTubeGroup: THREE.Group | null = null
  if (emptySlots.length > 0) {
    emptySlotMesh = new THREE.InstancedMesh(assets.emptySlotGeo, assets.emptySlotMat, emptySlots.length)
    emptySlotBottomMesh = new THREE.InstancedMesh(
      assets.emptySlotBottomGeo,
      assets.emptySlotBottomMat,
      emptySlots.length,
    )
    emptySlotHitMesh = new THREE.InstancedMesh(
      assets.unitBoxGeo,
      assets.invisibleHitMat,
      emptySlots.length,
    )
    const ringScale = cellPitch * 0.8
    const hitSpan = cellPitch * 0.92
    const hitH = baseH * 0.84
    for (let i = 0; i < emptySlots.length; i++) {
      const slot = emptySlots[i]
      if (!slot) continue
      dummy.position.set(slot.localX, baseH * 0.14, slot.localZ)
      dummy.rotation.set(0, 0, 0)
      dummy.scale.set(ringScale, 1, ringScale)
      dummy.updateMatrix()
      emptySlotMesh.setMatrixAt(i, dummy.matrix)

      dummy.position.set(slot.localX, baseH * 0.138, slot.localZ)
      dummy.updateMatrix()
      emptySlotBottomMesh.setMatrixAt(i, dummy.matrix)

      // 拾取柱覆盖孔格高度并略高于隔栅，防止斜视角指针命中隔栅导致误显整盒空置提示
      dummy.position.set(slot.localX, baseH * 0.55, slot.localZ)
      dummy.scale.set(hitSpan, hitH, hitSpan)
      dummy.updateMatrix()
      emptySlotHitMesh.setMatrixAt(i, dummy.matrix)
    }
    emptySlotMesh.instanceMatrix.needsUpdate = true
    emptySlotBottomMesh.instanceMatrix.needsUpdate = true
    emptySlotHitMesh.instanceMatrix.needsUpdate = true
    const emptySlotUd: FreezerMeshUserData = {
      kind: 'tube_grid',
      freezerId: boxRig.freezerId,
      shelfId: boxRig.shelfId,
      cabinetId: boxRig.cabinetId,
      drawerId: boxRig.drawerId,
      boxId: boxRig.box.id,
    }
    setUserData(emptySlotMesh, emptySlotUd)
    setUserData(emptySlotBottomMesh, emptySlotUd)
    setUserData(emptySlotHitMesh, emptySlotUd)
    detailGroup.add(emptySlotBottomMesh)
    detailGroup.add(emptySlotMesh)
    detailGroup.add(emptySlotHitMesh)

    // 悬停空孔位占位冻存管：全局盒内仅复用 1 组轻量网格并禁用射线拾取
    hoverGhostTubeGroup = new THREE.Group()
    hoverGhostTubeGroup.visible = false
    hoverGhostTubeGroup.renderOrder = 12
    hoverGhostTubeGroup.raycast = noopRaycast

    const ghostBodyMesh = new THREE.Mesh(assets.tubeBodyGeo, assets.ghostTubeBodyMat)
    ghostBodyMesh.position.set(0, tubeFloorY, 0)
    ghostBodyMesh.scale.set(tubeRadius, tubeH, tubeRadius)
    ghostBodyMesh.renderOrder = 12
    ghostBodyMesh.raycast = noopRaycast

    const ghostCapMesh = new THREE.Mesh(assets.tubeCapGeo, assets.ghostTubeCapMat)
    ghostCapMesh.position.set(0, capBaseY, 0)
    ghostCapMesh.scale.set(tubeRadius, capH, tubeRadius)
    ghostCapMesh.renderOrder = 12
    ghostCapMesh.raycast = noopRaycast

    const ghostRingMesh = new THREE.Mesh(assets.highlightRingGeo, assets.ghostTubeCapMat)
    ghostRingMesh.position.set(0, baseH * 0.146, 0)
    ghostRingMesh.scale.set(cellPitch * 0.88, 1, cellPitch * 0.88)
    ghostRingMesh.renderOrder = 12
    ghostRingMesh.raycast = noopRaycast

    hoverGhostTubeGroup.add(ghostBodyMesh, ghostCapMesh, ghostRingMesh)
    detailGroup.add(hoverGhostTubeGroup)
  }

  // 3. 盒内十字隔栅（循环外预分配临时矢量，零 GC；绑定 box 元数据防止穿透落空）
  const boxFallbackUd: FreezerMeshUserData = {
    kind: 'box',
    freezerId: boxRig.freezerId,
    shelfId: boxRig.shelfId,
    cabinetId: boxRig.cabinetId,
    drawerId: boxRig.drawerId,
    boxId: boxRig.box.id,
  }
  const lineCount = Math.max(0, rows - 1) + Math.max(0, cols - 1)
  let gridLinesMesh: THREE.InstancedMesh | null = null
  if (lineCount > 0) {
    gridLinesMesh = new THREE.InstancedMesh(assets.unitBoxGeo, assets.gridDividerMat, lineCount)
    let ptr = 0
    const dividerT = Math.max(0.0005, cellPitch * 0.065)
    const dividerH = baseH * 0.48
    const tmpPos = new THREE.Vector3()
    const tmpQuat = new THREE.Quaternion()
    const tmpScale = new THREE.Vector3()
    for (let r = 1; r < rows; r++) {
      const zPos = -((rows - 1) / 2) * cellPitch + (r - 0.5) * cellPitch
      tmpPos.set(0, baseH * 0.56, zPos)
      tmpScale.set(cols * cellPitch, dividerH, dividerT)
      matrix.compose(tmpPos, tmpQuat, tmpScale)
      gridLinesMesh.setMatrixAt(ptr++, matrix)
    }
    for (let c = 1; c < cols; c++) {
      const xPos = -((cols - 1) / 2) * cellPitch + (c - 0.5) * cellPitch
      tmpPos.set(xPos, baseH * 0.56, 0)
      tmpScale.set(dividerT, dividerH, rows * cellPitch)
      matrix.compose(tmpPos, tmpQuat, tmpScale)
      gridLinesMesh.setMatrixAt(ptr++, matrix)
    }
    gridLinesMesh.instanceMatrix.needsUpdate = true
    setUserData(gridLinesMesh, boxFallbackUd)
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
    const colMat = new THREE.MeshBasicMaterial({
      map: colRulerTex,
      toneMapped: false,
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1,
    })
    const colRuler = new THREE.Mesh(colGeo, colMat)
    colRuler.rotation.x = -Math.PI / 2
    colRuler.position.set(0, baseH + 0.0016, -(rows * cellPitch) / 2 - boxRig.boxDepth * 0.036)
    setUserData(colRuler, boxFallbackUd)
    detailGroup.add(colRuler)
    rulerDisposables.push(colRulerTex, colGeo, colMat)
  }

  const rowRulerTex = createBoxCoordRulerTexture(rowLabels, false)
  if (rowRulerTex) {
    const rowGeo = new THREE.PlaneGeometry(boxRig.boxWidth * 0.065, rows * cellPitch * 0.92)
    const rowMat = new THREE.MeshBasicMaterial({
      map: rowRulerTex,
      toneMapped: false,
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1,
    })
    const rowRuler = new THREE.Mesh(rowGeo, rowMat)
    rowRuler.rotation.x = -Math.PI / 2
    rowRuler.position.set(
      -(cols * cellPitch) / 2 - boxRig.boxWidth * 0.036,
      baseH + 0.0016,
      -boxRig.boxDepth * 0.015,
    )
    setUserData(rowRuler, boxFallbackUd)
    detailGroup.add(rowRuler)
    rulerDisposables.push(rowRulerTex, rowGeo, rowMat)
  }

  // 5. 目标孔位高亮脉冲环
  const highlightRing = new THREE.Mesh(assets.locateHighlightRingGeo, assets.highlightRingMat)
  highlightRing.visible = false
  highlightRing.scale.set(cellPitch * 0.96, 1, cellPitch * 0.96)
  setUserData(highlightRing, boxFallbackUd)
  detailGroup.add(highlightRing)

  boxRig.physicalGroup.add(detailGroup)
  boxRig.details = {
    group: detailGroup,
    tubeCapMesh,
    tubeBodyMesh,
    tubeLiquidMesh,
    emptySlotMesh,
    emptySlotBottomMesh,
    emptySlotHitMesh,
    hoverGhostTubeGroup,
    hoveredEmptySlotLabel: null,
    gridLinesMesh,
    rulerDisposables,
    highlightRing,
    highlightRingsMesh: null,
    highlightedSlotIndices: [],
    highlightedTubeIndices: [],
    highlightPulseActive: false,
    dropAnimProgress: 1,
    tubeBaseMatrices,
    slotLookup,
    emptySlotLookup: emptySlots,
    occupiedSlotLookup: occupiedSlots,
    cellPitch,
    renderedSlots: totalSlots,
  }

  updateBoxHighlightRing(boxRig, highlightPosition, highlightPositions, false)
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
    emptySlotBottomMesh,
    emptySlotHitMesh,
    gridLinesMesh,
    highlightRingsMesh,
    rulerDisposables,
    tubeBaseMatrices,
  } = boxRig.details
  tubeCapMesh?.dispose()
  tubeBodyMesh?.dispose()
  tubeLiquidMesh?.dispose()
  emptySlotMesh?.dispose()
  emptySlotBottomMesh?.dispose()
  emptySlotHitMesh?.dispose()
  gridLinesMesh?.dispose()
  highlightRingsMesh?.dispose()
  tubeBaseMatrices.length = 0
  for (const res of rulerDisposables) {
    res.dispose()
  }
  group.parent?.remove(group)
  boxRig.details = null
}

function restoreHighlightedTubesToBase(details: BoxDetailLayer): void {
  const { tubeBodyMesh, tubeLiquidMesh, tubeCapMesh, tubeBaseMatrices, highlightedTubeIndices } =
    details
  if (!tubeBodyMesh || !tubeLiquidMesh || !tubeCapMesh || highlightedTubeIndices.length === 0) {
    return
  }
  let updated = false
  for (const tubeIdx of highlightedTubeIndices) {
    const baseIdx = tubeIdx * 3
    const bodyMat = tubeBaseMatrices[baseIdx]
    const liquidMat = tubeBaseMatrices[baseIdx + 1]
    const capMat = tubeBaseMatrices[baseIdx + 2]
    if (!bodyMat || !liquidMat || !capMat) continue
    tubeBodyMesh.setMatrixAt(tubeIdx, bodyMat)
    tubeLiquidMesh.setMatrixAt(tubeIdx, liquidMat)
    tubeCapMesh.setMatrixAt(tubeIdx, capMat)
    updated = true
  }
  if (updated) {
    tubeBodyMesh.instanceMatrix.needsUpdate = true
    tubeLiquidMesh.instanceMatrix.needsUpdate = true
    tubeCapMesh.instanceMatrix.needsUpdate = true
  }
}

/** 根据目标位置标签数组更新多孔脉冲高亮环实例与关联管索引 */
export function updateBoxHighlightRing(
  boxRig: BoxRig,
  highlightPosition: string | null,
  highlightPositions?: string[],
  triggerDropAnim = false,
): void {
  const details = boxRig.details
  if (!details) return

  // 切换高亮目标前先复原此前尚未归位的冻存管矩阵，防止悬空残留
  if (details.dropAnimProgress < 1 && details.highlightedTubeIndices.length > 0) {
    restoreHighlightedTubesToBase(details)
  }

  // 保留 highlightRing 仅用于元数据兼容，避免与 InstancedMesh 重叠闪烁
  details.highlightRing.visible = false

  const targetLabels = resolveHighlightSlotLabels(highlightPosition, highlightPositions)
  if (targetLabels.length === 0) {
    if (details.highlightRingsMesh) {
      details.highlightRingsMesh.count = 0
      details.highlightRingsMesh.visible = false
    }
    details.highlightedSlotIndices = []
    details.highlightedTubeIndices = []
    details.highlightPulseActive = false
    details.dropAnimProgress = 1
    return
  }

  const targetSet = new Set(targetLabels.map((label) => label.trim().toUpperCase()))
  const occupiedIndexMap = new Map<SlotInstanceMeta, number>()
  for (let i = 0; i < details.occupiedSlotLookup.length; i++) {
    const occSlot = details.occupiedSlotLookup[i]
    if (occSlot) {
      occupiedIndexMap.set(occSlot, i)
    }
  }

  const matchedSlotIndices: number[] = []
  const matchedSlots: SlotInstanceMeta[] = []
  const matchedTubeIndices: number[] = []

  for (let i = 0; i < details.slotLookup.length; i++) {
    const slot = details.slotLookup[i]
    if (!slot) continue
    const upperLabel = slot.label.trim().toUpperCase()
    const normalizedLabel = normalizeSlotLabel(slot.label)
    if (!targetSet.has(upperLabel) && !targetSet.has(normalizedLabel)) continue

    matchedSlotIndices.push(i)
    matchedSlots.push(slot)
    if (slot.occupied) {
      const occIdx = occupiedIndexMap.get(slot)
      if (occIdx !== undefined) {
        matchedTubeIndices.push(occIdx)
      }
    }
  }

  if (matchedSlots.length === 0) {
    if (details.highlightRingsMesh) {
      details.highlightRingsMesh.count = 0
      details.highlightRingsMesh.visible = false
    }
    details.highlightedSlotIndices = []
    details.highlightedTubeIndices = []
    details.highlightPulseActive = false
    details.dropAnimProgress = 1
    return
  }

  if (!details.highlightRingsMesh && details.slotLookup.length > 0) {
    const ringsMesh = new THREE.InstancedMesh(
      details.highlightRing.geometry,
      details.highlightRing.material,
      details.slotLookup.length,
    )
    setUserData(ringsMesh, {
      kind: 'box',
      freezerId: boxRig.freezerId,
      shelfId: boxRig.shelfId,
      cabinetId: boxRig.cabinetId,
      drawerId: boxRig.drawerId,
      boxId: boxRig.box.id,
    })
    details.group.add(ringsMesh)
    details.highlightRingsMesh = ringsMesh
  }

  if (details.highlightRingsMesh) {
    const dummy = new THREE.Object3D()
    const ringY = boxRig.boxHeight * 0.74 + 0.004
    const baseScale = details.cellPitch * 0.96
    for (let i = 0; i < matchedSlots.length; i++) {
      const slot = matchedSlots[i]!
      dummy.position.set(slot.localX, ringY, slot.localZ)
      dummy.rotation.set(0, 0, 0)
      dummy.scale.set(baseScale, 1, baseScale)
      dummy.updateMatrix()
      details.highlightRingsMesh.setMatrixAt(i, dummy.matrix)
    }
    details.highlightRingsMesh.count = matchedSlots.length
    details.highlightRingsMesh.visible = true
    details.highlightRingsMesh.instanceMatrix.needsUpdate = true
  }

  details.highlightedSlotIndices = matchedSlotIndices
  details.highlightedTubeIndices = matchedTubeIndices
  details.highlightPulseActive = true
  if (triggerDropAnim) {
    details.dropAnimProgress = 0
  }
}

/** 更新开盒态鼠标悬停空孔位的 3D 占位冻存管位置与显隐 */
export function updateBoxHoverGhostTube(boxRig: BoxRig, slotLabel: string | null): boolean {
  const details = boxRig.details
  const ghostGroup = details?.hoverGhostTubeGroup
  if (!details || !ghostGroup) return false

  if (!slotLabel) {
    const changed = ghostGroup.visible || details.hoveredEmptySlotLabel !== null
    ghostGroup.visible = false
    ghostGroup.position.y = 0
    details.hoveredEmptySlotLabel = null
    return changed
  }

  const rawUpper = slotLabel.trim().toUpperCase()
  const normTarget = normalizeSlotLabel(slotLabel)
  const matched = details.emptySlotLookup.find((slot) => {
    const labelUpper = slot.label.trim().toUpperCase()
    return labelUpper === rawUpper || normalizeSlotLabel(slot.label) === normTarget
  })

  if (!matched) {
    const changed = ghostGroup.visible || details.hoveredEmptySlotLabel !== null
    ghostGroup.visible = false
    ghostGroup.position.y = 0
    details.hoveredEmptySlotLabel = null
    return changed
  }

  const changed = !ghostGroup.visible || details.hoveredEmptySlotLabel !== matched.label
  ghostGroup.position.set(matched.localX, ghostGroup.position.y, matched.localZ)
  ghostGroup.visible = true
  details.hoveredEmptySlotLabel = matched.label
  return changed
}
