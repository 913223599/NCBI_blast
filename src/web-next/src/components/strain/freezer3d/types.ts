/**
 * 3D 超低温冰箱数字孪生共享类型与交互契约定义
 */
import type { StrainRecord } from '../../../stores/strain/types'

/** 3D 场景交互层级阶段 */
export type Freezer3DStageLevel =
  | 'gallery'
  | 'door_open'
  | 'rack_pulled'
  | 'drawer_pulled'
  | 'box_open'

/** 3D 场景当前导航与聚焦状态 */
export interface Freezer3DState {
  freezerId: string | null
  stage: Freezer3DStageLevel
  shelfId: string | null
  cabinetId: string | null
  drawerId: string | null
  boxId: string | null
  highlightPosition: string | null
  highlightPositions?: string[]
}

/** 3D 状态机离散动作联合类型 */
export type Freezer3DAction =
  | { type: 'switch_freezer'; direction?: 1 | -1 }
  | { type: 'select_freezer'; freezerId: string }
  | { type: 'open_door'; freezerId?: string }
  | { type: 'close_door' }
  | { type: 'pull_rack'; shelfId: string; cabinetId: string; drawerId?: string | null }
  | { type: 'push_rack' }
  | { type: 'pull_drawer'; drawerId: string; shelfId?: string; cabinetId?: string }
  | { type: 'push_drawer' }
  | { type: 'select_drawer'; drawerId: string }
  | {
      type: 'open_box'
      shelfId: string
      cabinetId: string
      drawerId: string
      boxId: string
      highlightPosition?: string | null
    }
  | { type: 'close_box' }
  | { type: 'step_back' }
  | {
      type: 'locate_sample'
      freezerId: string
      boxId: string
      shelfId?: string | null
      cabinetId?: string | null
      drawerId?: string | null
      position?: string | null
      positions?: string[]
    }

/** 悬停拾取目标类型 */
export type Freezer3DHoverKind = 'freezer' | 'rack' | 'drawer' | 'box' | 'tube' | 'empty_slot'

/** 3D 场景鼠标悬停反馈信息 */
export interface Freezer3DHoverInfo {
  kind: Freezer3DHoverKind
  screenX: number
  screenY: number
  freezerId: string
  freezerName: string
  shelfId?: string
  cabinetId?: string
  drawerId?: string
  drawerName?: string
  boxId?: string
  boxName?: string
  boxCount?: number
  position?: string
  sample?: StrainRecord | null
  occupiedCount?: number
  totalCount?: number
  sampleCount?: number
  usedBoxCount?: number
  totalBoxCount?: number
}

/** 点击空孔位时抛出的结构化载荷 */
export interface Freezer3DEmptySlotPayload {
  freezerId: string
  shelfId: string
  cabinetId: string
  drawerId: string
  boxId: string
  position: string
}

/** 3D 直接挪盒模式下点击冻存盒载荷 */
export interface Freezer3DRelocateBoxClickPayload {
  freezerId: string
  shelfId: string
  cabinetId: string
  drawerId: string
  boxId: string
}

/** 3D 直接挪盒模式场景覆盖态：已取出腾空原槽 + 已放置待保存新目标 */
export interface Freezer3DRelocateOverlay {
  active: boolean
  vacatedSourceKeys: Set<string>
  stagedTargetMap: Map<string, string>
}

/** 3D 控制器鼠标点击判定后的纯意图联合类型 */
export type Freezer3DClickIntent =
  | { type: 'none' }
  | { type: 'step_back' }
  | { type: 'select_freezer'; freezerId: string }
  | { type: 'open_door'; freezerId: string }
  | { type: 'pull_rack'; shelfId: string; cabinetId: string; drawerId: string | null }
  | { type: 'pull_drawer'; shelfId: string; cabinetId: string; drawerId: string }
  | { type: 'open_box'; shelfId: string; cabinetId: string; drawerId: string; boxId: string }
  | { type: 'click_tube'; sampleId: string }
  | {
      type: 'click_empty_slot'
      freezerId: string
      shelfId: string
      cabinetId: string
      drawerId: string
      boxId: string
      position: string
    }

/** 3D 控制器对外事件回调集合 */
export interface Freezer3DCallbacks {
  onSelectFreezer?: (freezerId: string) => void
  onOpenDoor?: (freezerId: string) => void
  onCloseDoor?: (freezerId: string) => void
  onPullRack?: (shelfId: string, cabinetId: string, drawerId: string | null) => void
  onPushRack?: () => void
  onPullDrawer?: (drawerId: string, shelfId?: string, cabinetId?: string) => void
  onPushDrawer?: () => void
  onSelectDrawer?: (drawerId: string) => void
  onOpenBox?: (shelfId: string, cabinetId: string, drawerId: string, boxId: string) => void
  onCloseBox?: () => void
  onStepBack?: () => void
  onClickTube?: (sample: StrainRecord) => void
  onClickEmptySlot?: (payload: Freezer3DEmptySlotPayload) => void
  onRelocateClickBox?: (payload: Freezer3DRelocateBoxClickPayload) => void
  onHoverChange?: (info: Freezer3DHoverInfo | null) => void
  onStageChange?: (state: Freezer3DState) => void
}

/** 3D 场景层级与实时管位渲染统计 */
export interface Freezer3DSceneStats {
  freezerCount: number
  shelfCount: number
  rackCount: number
  boxCount: number
  renderedTubeSlots: number
}
