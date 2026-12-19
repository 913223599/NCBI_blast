<template>
  <div class="freezer3d-stage" data-testid="freezer3d-stage">
    <!-- 0 台真实冰箱空态（未进入演示模式） -->
    <div
      v-if="!hasStageContent"
      class="freezer3d-state-panel"
      data-testid="freezer3d-empty-state"
    >
      <div class="freezer3d-state-icon">
        <AppIcon name="freezer" :size="30" />
      </div>
      <h3 class="freezer3d-state-title">暂无冰箱</h3>
      <p class="freezer3d-state-desc">
        当前保藏库尚未创建超低温冰箱。您可以添加首台物理冰箱，或先开启只读演示模式预览 3D 机械开柜与孔位交互。
      </p>
      <div class="freezer3d-state-actions">
        <button
          type="button"
          class="freezer3d-btn is-primary"
          data-testid="freezer3d-add-first-btn"
          @click="emit('requestAddFreezer')"
        >
          + 添加第一台冰箱
        </button>
        <button
          type="button"
          class="freezer3d-btn"
          data-testid="freezer3d-enter-demo-btn"
          @click="enterDemoMode"
        >
          体验 3D 演示预览
        </button>
      </div>
    </div>

    <!-- WebGL 不支持降级态（保留演示水印与退出演示通道） -->
    <div
      v-else-if="!webglSupported"
      class="freezer3d-state-panel"
      data-testid="freezer3d-webgl-fallback"
    >
      <div v-if="demoMode" class="freezer3d-top-overlay is-fallback-top">
        <span></span>
        <div class="freezer3d-demo-watermark" data-testid="freezer3d-demo-watermark">
          <span>演示预览 · 非真实库存</span>
          <button
            type="button"
            class="freezer3d-exit-demo-btn"
            data-testid="freezer3d-exit-demo-btn"
            @click="exitDemoMode"
          >
            退出演示
          </button>
        </div>
      </div>
      <div class="freezer3d-state-icon is-warning">
        <AppIcon name="info" :size="30" />
      </div>
      <h3 class="freezer3d-state-title">当前环境不支持 3D WebGL 渲染</h3>
      <p class="freezer3d-state-desc">
        已自动跳过三维渲染初始化，您可以切换至 2D 平面拓扑视图完成保藏位钻取、框选与录入操作。
      </p>
      <div class="freezer3d-state-actions">
        <button
          type="button"
          class="freezer3d-btn is-primary"
          data-testid="freezer3d-fallback-2d-btn"
          @click="emit('switchTo2D')"
        >
          切换至 2D 平面视图
        </button>
      </div>
    </div>

    <!-- 3D 渲染舞台与交互浮层 -->
    <template v-else>
      <div
        ref="canvasHostRef"
        class="freezer3d-canvas-host"
        data-testid="freezer3d-canvas-host"
      ></div>

      <!-- 顶部面包屑导航与演示水印 -->
      <div class="freezer3d-top-overlay">
        <nav class="freezer3d-breadcrumb" aria-label="3D 冰箱层级路径">
          <button
            type="button"
            class="freezer3d-crumb-btn"
            :class="{ 'is-current': sceneState.stage === 'gallery' }"
            @click="handleBreadcrumbGallery"
          >
            展厅
          </button>

          <template v-if="activeFreezer">
            <span class="freezer3d-crumb-sep" aria-hidden="true">/</span>
            <button
              type="button"
              class="freezer3d-crumb-btn"
              :class="{ 'is-current': sceneState.stage === 'door_open' }"
              @click="handleBreadcrumbFreezer"
            >
              {{ activeFreezer.name }}
            </button>
          </template>

          <template v-if="activeShelf && activeCabinet">
            <span class="freezer3d-crumb-sep" aria-hidden="true">/</span>
            <button
              type="button"
              class="freezer3d-crumb-btn"
              :class="{ 'is-current': sceneState.stage === 'rack_pulled' }"
              @click="handleBreadcrumbRack"
            >
              {{ activeShelf.name }} · {{ activeCabinet.name }}
            </button>
          </template>

          <template
            v-if="
              activeDrawer &&
              (sceneState.stage === 'drawer_pulled' || sceneState.stage === 'box_open')
            "
          >
            <span class="freezer3d-crumb-sep" aria-hidden="true">/</span>
            <button
              type="button"
              class="freezer3d-crumb-btn"
              :class="{ 'is-current': sceneState.stage === 'drawer_pulled' }"
              @click="handleBreadcrumbDrawer"
            >
              {{ activeDrawer.name }}
            </button>
          </template>

          <template v-if="activeBox && sceneState.stage === 'box_open'">
            <span class="freezer3d-crumb-sep" aria-hidden="true">/</span>
            <button
              type="button"
              class="freezer3d-crumb-btn is-current"
              @click="handleBreadcrumbBox"
            >
              {{ activeBox.name }}
            </button>
          </template>
        </nav>

        <div
          v-if="demoMode"
          class="freezer3d-demo-watermark"
          data-testid="freezer3d-demo-watermark"
        >
          <span>演示预览 · 非真实库存</span>
          <button
            type="button"
            class="freezer3d-exit-demo-btn"
            data-testid="freezer3d-exit-demo-btn"
            @click="exitDemoMode"
          >
            退出演示
          </button>
        </div>
      </div>

      <!-- 3D 挪盒独立暂存区浮窗 -->
      <Freezer3DRelocateDock
        v-if="relocateMode && !demoMode"
        :staging-boxes="stagingBoxes"
        :active-staged-key="activeStagedKey"
        :active-staged-box="activeStagedBox"
        :planned-moves="plannedMoves"
        :committing="committingRelocate"
        :can-commit="canCommitRelocate"
        :can-return-all="canReturnAll"
        :can-operate-current-drawer="
          Boolean(
            sceneState.stage === 'drawer_pulled' &&
            activeFreezer &&
            activeShelf &&
            activeCabinet &&
            activeDrawer,
          )
        "
        :current-drawer-name="activeDrawer?.name"
        @select-staged="setActiveStagedKey"
        @return-staged="returnStagedBoxToOrigin"
        @unplace-move="unplacePlannedMove"
        @return-all="returnAllToOrigin"
        @take-current-drawer="
          takeDrawerBoxesToStaging(activeFreezer, activeShelf, activeCabinet, activeDrawer)
        "
        @place-to-current-drawer="
          placeStagedBoxesIntoDrawer(activeFreezer, activeShelf, activeCabinet, activeDrawer)
        "
        @commit="commitRelocateMoves"
        @open-form-modal="openFormModalFromRelocate"
        @exit="exitRelocateMode"
      />

      <!-- 批量入库 3D 巡览 HUD 浮条 -->
      <section
        v-if="batchTourStops.length > 0 && currentTourStop"
        class="freezer3d-tour-hud"
        data-testid="freezer3d-tour-hud"
        aria-label="批量入库 3D 巡览控制台"
      >
        <div class="freezer3d-tour-header">
          <div class="freezer3d-tour-title-row">
            <span class="freezer3d-tour-badge">{{ batchTourTitle || '批量入库巡览' }}</span>
            <span class="freezer3d-tour-summary" data-testid="freezer3d-tour-summary">
              第 {{ currentTourStopIndex + 1 }} / {{ batchTourStops.length }} 盒 ·
              {{ currentTourStop.freezer_name }} /
              {{ currentTourStop.cabinet_name || currentTourStop.drawer_name }} /
              {{ currentTourStop.box_name }} ·
              {{ currentTourStop.items.length }} 株 {{ currentTourStop.slots.length }} 管
            </span>
          </div>
          <div class="freezer3d-tour-actions">
            <template v-if="batchTourStops.length > 1">
              <button
                type="button"
                class="freezer3d-tour-btn"
                data-testid="freezer3d-tour-prev-btn"
                @click="prevTourStop"
              >
                上一盒
              </button>
              <button
                type="button"
                class="freezer3d-tour-btn"
                data-testid="freezer3d-tour-next-btn"
                @click="nextTourStop"
              >
                下一盒
              </button>
              <button
                type="button"
                class="freezer3d-tour-btn"
                :class="{ 'is-active': tourAutoPlaying }"
                data-testid="freezer3d-tour-autoplay-btn"
                @click="toggleTourAutoPlay"
              >
                {{ tourAutoPlaying ? '暂停' : '自动巡览' }}
              </button>
            </template>
            <button
              type="button"
              class="freezer3d-tour-btn is-danger"
              data-testid="freezer3d-tour-stop-btn"
              @click="stopBatchTour"
            >
              结束巡览
            </button>
          </div>
        </div>

        <div v-if="currentTourStop.items.length > 0" class="freezer3d-tour-chips">
          <button
            type="button"
            class="freezer3d-tour-chip"
            :class="{ 'is-active': tourFocusedRecordId === null }"
            data-testid="freezer3d-tour-all-btn"
            @click="focusTourItem(null)"
          >
            全部新管 ({{ currentTourStop.slots.length }})
          </button>
          <button
            v-for="item in currentTourStop.items"
            :key="item.record_id"
            type="button"
            class="freezer3d-tour-chip"
            :class="{ 'is-active': tourFocusedRecordId === item.record_id }"
            :title="`${item.sample_code} · ${item.species || '-'} · ${item.position}`"
            @click="focusTourItem(item)"
          >
            {{ item.sample_code }}
          </button>
        </div>
      </section>

      <!-- 左右切换冰箱悬浮按钮 -->
      <div class="freezer3d-nav-cluster is-left">
        <button
          type="button"
          class="freezer3d-side-btn"
          data-testid="freezer3d-prev-btn"
          :disabled="activeFreezers.length <= 1"
          @click="switchFreezer(-1)"
        >
          上一台冰箱
        </button>
      </div>

      <div class="freezer3d-nav-cluster is-right">
        <button
          type="button"
          class="freezer3d-side-btn"
          data-testid="freezer3d-next-btn"
          :disabled="activeFreezers.length <= 1"
          @click="switchFreezer(1)"
        >
          下一台冰箱
          <span class="freezer3d-counter-pill" data-testid="freezer3d-counter">
            {{ activeFreezerIndex + 1 }} / {{ activeFreezers.length }}
          </span>
        </button>
      </div>

      <!-- 右侧快捷层级浮栏（支持收起/展开 + 架名/盒名内联修改） -->
      <div
        v-if="sceneState.stage !== 'gallery' && activeFreezer && quickRailCollapsed"
        class="freezer3d-rail-collapsed-bar"
      >
        <button
          type="button"
          class="freezer3d-side-btn"
          data-testid="freezer3d-rail-toggle-btn"
          @click="toggleQuickRail"
        >
          展开导航
        </button>
      </div>

      <aside
        v-else-if="sceneState.stage !== 'gallery' && activeFreezer"
        class="freezer3d-quick-rail"
        aria-label="冻存架与冻存盒快捷导航"
      >
        <div class="freezer3d-rail-header">
          <h4 class="freezer3d-rail-title">隔层与冻存架</h4>
          <button
            type="button"
            class="freezer3d-rail-collapse-btn"
            data-testid="freezer3d-rail-toggle-btn"
            @click="toggleQuickRail"
          >
            收起
          </button>
        </div>

        <div
          v-for="shelf in activeFreezer.shelves"
          :key="shelf.id"
          class="freezer3d-rail-section"
        >
          <span class="freezer3d-rail-group-label">{{ shelf.name }}</span>
          <div class="freezer3d-rail-grid">
            <button
              v-for="cabinet in shelf.cabinets"
              :key="cabinet.id"
              type="button"
              class="freezer3d-rail-btn"
              :class="{
                'is-active':
                  sceneState.shelfId === shelf.id && sceneState.cabinetId === cabinet.id,
              }"
              @click="pullRack(shelf.id, cabinet.id)"
            >
              {{ cabinet.name }}
            </button>
          </div>
        </div>

        <template
          v-if="
            (sceneState.stage === 'rack_pulled' ||
              sceneState.stage === 'drawer_pulled' ||
              sceneState.stage === 'box_open') &&
            activeCabinet
          "
        >
          <div class="freezer3d-rename-card">
            <div class="freezer3d-rename-label">
              冻存架改名
              <span class="freezer3d-rename-cur">{{ activeCabinet.name }}</span>
            </div>
            <div class="freezer3d-rename-row">
              <input
                v-model="rackRenameInput"
                type="text"
                class="freezer3d-rename-input"
                placeholder="输入新架名/属码，如 HJBV"
                maxlength="32"
                @keydown.enter="handleSubmitRackRename($event)"
              />
              <button
                type="button"
                class="freezer3d-btn is-primary freezer3d-rename-save-btn"
                data-testid="freezer3d-save-rack-name-btn"
                @click="handleSubmitRackRename"
              >
                保存
              </button>
            </div>
            <label class="freezer3d-rename-check">
              <input v-model="rackSyncBoxPrefix" type="checkbox" />
              <span>同步作为本架盒号前缀</span>
            </label>
          </div>

          <h4 class="freezer3d-rail-title">单层抽屉与冻存盒</h4>
          <div
            v-for="drawer in activeCabinet.drawers"
            :key="drawer.id"
            class="freezer3d-rail-section"
          >
            <button
              type="button"
              class="freezer3d-rail-btn freezer3d-drawer-btn"
              :class="{
                'is-active':
                  sceneState.drawerId === drawer.id &&
                  (sceneState.stage === 'drawer_pulled' || sceneState.stage === 'box_open'),
              }"
              @click="pullDrawer(drawer.id, activeShelf!.id, activeCabinet.id)"
            >
              {{ drawer.name }}（{{ drawer.boxes.length }}盒）
            </button>
            <div
              v-if="relocateMode || sceneState.stage === 'rack_pulled' || sceneState.drawerId === drawer.id"
              class="freezer3d-rail-grid"
            >
              <button
                v-for="box in drawer.boxes"
                :key="box.id"
                type="button"
                class="freezer3d-rail-btn"
                :class="{
                  'is-active': sceneState.boxId === box.id,
                  'is-empty-box': isBoxEmpty(box),
                }"
                :data-testid="`freezer3d-rail-box-${box.id}`"
                @click="
                  relocateMode
                    ? handleRelocateBoxClick({
                        freezerId: activeFreezer!.id,
                        shelfId: activeShelf!.id,
                        cabinetId: activeCabinet.id,
                        drawerId: drawer.id,
                        boxId: box.id,
                      })
                    : openBox(activeShelf!.id, activeCabinet.id, drawer.id, box.id)
                "
              >
                {{ box.name }}
              </button>
            </div>
          </div>

          <div v-if="activeBox" class="freezer3d-rename-card">
            <div class="freezer3d-rename-label">
              冻存盒改名
              <span class="freezer3d-rename-cur">{{ activeBox.name }}</span>
            </div>
            <div class="freezer3d-rename-row">
              <input
                v-model="boxRenameInput"
                type="text"
                class="freezer3d-rename-input"
                placeholder="输入新盒号，如 HJBV-AA"
                maxlength="32"
                @keydown.enter="handleSubmitBoxRename($event)"
              />
              <button
                type="button"
                class="freezer3d-btn is-primary freezer3d-rename-save-btn"
                data-testid="freezer3d-save-box-name-btn"
                @click="handleSubmitBoxRename"
              >
                保存
              </button>
            </div>
          </div>
        </template>
      </aside>

      <!-- 底部状态动作条 -->
      <div class="freezer3d-bottom-bar">
        <div class="freezer3d-bottom-left">
          <template v-if="sceneState.stage === 'gallery'">
            <button
              type="button"
              class="freezer3d-btn is-primary"
              data-testid="freezer3d-open-door-btn"
              @click="openDoor()"
            >
              打开冰箱门
            </button>
            <span class="freezer3d-stage-hint">
              拖拽旋转视角，滚轮缩放，点击冰箱或按钮开门
            </span>
          </template>

          <template v-else-if="sceneState.stage === 'door_open'">
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-close-door-btn"
              @click="closeDoor"
            >
              关闭冰箱门
            </button>
            <span class="freezer3d-stage-hint">
              点击腔内冻存架抽出；点击空白处或按 Esc 关门
            </span>
          </template>

          <template v-else-if="sceneState.stage === 'rack_pulled'">
            <button
              type="button"
              class="freezer3d-btn is-primary"
              data-testid="freezer3d-push-rack-btn"
              @click="pushRack"
            >
              送回冻存架
            </button>
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-close-door-btn"
              @click="closeDoor"
            >
              关闭冰箱门
            </button>
            <span class="freezer3d-stage-hint">
              点击任意单层抽屉拉出展示冻存盒；点击空白处或按 Esc 返回上一步
            </span>
          </template>

          <template v-else-if="sceneState.stage === 'drawer_pulled'">
            <button
              type="button"
              class="freezer3d-btn is-primary"
              data-testid="freezer3d-push-drawer-btn"
              @click="pushDrawer"
            >
              送回该层抽屉
            </button>
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-push-rack-btn"
              @click="pushRack"
            >
              送回冻存架
            </button>
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-close-door-btn"
              @click="closeDoor"
            >
              关闭冰箱门
            </button>
            <span class="freezer3d-stage-hint">
              点击展示出的冻存盒开盖；点击空白处或按 Esc 收回抽屉
            </span>
          </template>

          <template v-else-if="sceneState.stage === 'box_open'">
            <button
              type="button"
              class="freezer3d-btn is-primary"
              data-testid="freezer3d-close-box-btn"
              @click="closeBox"
            >
              合盖放回抽屉
            </button>
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-push-drawer-btn"
              @click="pushDrawer"
            >
              送回该层抽屉
            </button>
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-push-rack-btn"
              @click="pushRack"
            >
              送回冻存架
            </button>
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-close-door-btn"
              @click="closeDoor"
            >
              关闭冰箱门
            </button>
            <button
              type="button"
              class="freezer3d-btn"
              data-testid="freezer3d-switch-2d-box-btn"
              @click="handleSwitchTo2DFromBox"
            >
              在 2D 网格框选
            </button>
          </template>
        </div>

        <div class="freezer3d-bottom-right">
          <button
            type="button"
            class="freezer3d-btn is-subtle"
            data-testid="freezer3d-reset-camera-btn"
            @click="resetCamera"
          >
            复位视角
          </button>
          <button
            type="button"
            class="freezer3d-btn is-subtle"
            data-testid="freezer3d-toggle-pause-btn"
            @click="togglePause"
          >
            {{ userPaused ? '继续动画' : '暂停动画' }}
          </button>
        </div>
      </div>

      <!-- 跟随鼠标指针的悬浮预览浮窗 -->
      <div
        v-if="hoverInfo"
        class="freezer3d-hover-tooltip"
        :style="tooltipStyle"
      >
        <template v-if="hoverInfo.kind === 'tube'">
          <div class="freezer3d-tooltip-title">
            {{ hoverInfo.sample?.name || '已占用孔位' }}
          </div>
          <div class="freezer3d-tooltip-meta">
            编号：{{ hoverInfo.sample?.sampleCode || hoverInfo.sample?.accession || '-' }}
          </div>
          <div class="freezer3d-tooltip-meta">
            物种：{{ hoverInfo.sample?.species || '-' }}
          </div>
          <div class="freezer3d-tooltip-meta">
            原编号：{{ hoverInfo.sample?.strain || '-' }}
          </div>
          <div class="freezer3d-tooltip-badge">孔位 {{ hoverInfo.position || '-' }}</div>
        </template>

        <template v-else-if="hoverInfo.kind === 'empty_slot'">
          <div class="freezer3d-tooltip-title">
            {{ hoverInfo.boxName || '冻存盒' }} · {{ hoverInfo.position || '-' }}
          </div>
          <div class="freezer3d-tooltip-meta">空闲孔位</div>
          <div class="freezer3d-tooltip-badge">点击单孔入库</div>
        </template>

        <template v-else-if="hoverInfo.kind === 'box'">
          <div class="freezer3d-tooltip-title">{{ hoverInfo.boxName || '冻存盒' }}</div>
          <div class="freezer3d-tooltip-meta">{{ hoverInfo.freezerName }}</div>
          <div v-if="relocateHoverHint" class="freezer3d-tooltip-badge">
            {{ relocateHoverHint }}
          </div>
          <div
            v-else-if="sceneState.stage === 'box_open' && hoverInfo.boxId === sceneState.boxId"
            class="freezer3d-tooltip-badge"
          >
            已开盒 · 移至空孔位点击入库
          </div>
          <div
            v-else-if="(hoverInfo.occupiedCount ?? 0) === 0"
            class="freezer3d-tooltip-badge"
          >
            空盒位（默认空置）· 点击放置并开盒入库
          </div>
          <div v-else-if="hoverInfo.totalCount" class="freezer3d-tooltip-badge">
            已用 {{ hoverInfo.occupiedCount ?? 0 }} / {{ hoverInfo.totalCount }}
          </div>
        </template>

        <template v-else-if="hoverInfo.kind === 'drawer'">
          <div class="freezer3d-tooltip-title">
            {{ hoverInfo.drawerName || '单层抽屉' }}
          </div>
          <div class="freezer3d-tooltip-meta">
            {{ hoverInfo.freezerName }} · 共 {{ hoverInfo.boxCount ?? 0 }} 盒
          </div>
          <div v-if="hoverInfo.totalCount" class="freezer3d-tooltip-badge">
            已用 {{ hoverInfo.occupiedCount ?? 0 }} / {{ hoverInfo.totalCount }}（点击抽出选盒）
          </div>
        </template>

        <template v-else-if="hoverInfo.kind === 'rack'">
          <div class="freezer3d-tooltip-title">{{ hoverInfo.boxName || '冻存架' }}</div>
          <div class="freezer3d-tooltip-meta">{{ hoverInfo.freezerName }}</div>
        </template>

        <template v-else>
          <div class="freezer3d-tooltip-title">{{ hoverInfo.freezerName }}</div>
          <div v-if="hoverInfo.totalCount" class="freezer3d-tooltip-badge">
            {{ hoverInfo.sampleCount ?? 0 }} 株 · {{ hoverInfo.usedBoxCount ?? 0 }}/{{ hoverInfo.totalBoxCount ?? 0 }} 盒 · {{ hoverInfo.occupiedCount ?? 0 }}/{{ hoverInfo.totalCount }} 孔位
          </div>
        </template>
      </div>
    </template>

    <!-- 单孔入库对话框 -->
    <SampleEntryDialog
      v-if="showEntryDialog && entryPosition"
      :key="`${entryPosition.boxId}_${entryPosition.position}`"
      :freezer-id="entryPosition.freezerId"
      :shelf-id="entryPosition.shelfId"
      :cabinet-id="entryPosition.cabinetId"
      :drawer-id="entryPosition.drawerId"
      :box-id="entryPosition.boxId"
      :position="entryPosition.position"
      @close="showEntryDialog = false"
      @saved="handleSampleSaved"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * Freezer3DStage - 3D 超低温冰箱数字孪生交互舞台组件
 * 负责 WebGL 检测降级、0 台冰箱空态与演示预览、机械级联浮层、指针悬浮预览与业务入库联动。
 */
import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  ref,
  watch,
} from 'vue'
import type {
  BoxLocationRef,
  PreservationTourStop,
  PreservationTourStopItem,
} from '../../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../../stores/app'
import { useStrainStore } from '../../../stores/strain'
import { shouldSubmitOnEnter } from '../../../utils/ime'
import { createLogger } from '../../../utils/logger'
import type {
  Freezer,
  FreezerBox,
  FreezerCabinet,
  FreezerDrawer,
  FreezerShelf,
  StrainRecord,
} from '../../../stores/strain/types'
import AppIcon from '../../common/AppIcon.vue'
import SampleEntryDialog from '../SampleEntryDialog.vue'
import Freezer3DRelocateDock from './Freezer3DRelocateDock.vue'
import { useFreezer3DRelocate } from './useFreezer3DRelocate'
import {
  computeFreezer3DTransition,
  createDemoFreezers,
  createInitialFreezer3DState,
} from './animationEngine'
import { Freezer3DSceneController } from './Freezer3DSceneController'
import type {
  Freezer3DAction,
  Freezer3DEmptySlotPayload,
  Freezer3DHoverInfo,
  Freezer3DState,
} from './types'

export interface LocateSampleTarget {
  freezerId: string
  shelfId?: string
  cabinetId?: string
  drawerId?: string
  boxId: string
  position?: string
  positions?: string[]
  sampleCode?: string
  species?: string
}

const props = defineProps<{
  initialTarget?: LocateSampleTarget | null
}>()

const emit = defineEmits<{
  (
    e: 'switchTo2D',
    location?: { shelfId?: string; cabinetId?: string; drawerId?: string; boxId?: string },
  ): void
  (e: 'requestAddFreezer'): void
  (e: 'requestMoveBoxes', boxes: BoxLocationRef[]): void
  (e: 'relocateModeChange', active: boolean): void
  (e: 'clearInitialTarget'): void
}>()

const strain = useStrainStore()
const appStore = useAppStore()
const log = createLogger('Freezer3DStage')

const webglSupported = ref(Freezer3DSceneController.isWebGLSupported())
const demoMode = ref(false)
const demoBundle = ref<{ freezers: Freezer[]; records: StrainRecord[] } | null>(null)

const canvasHostRef = ref<HTMLElement | null>(null)
const hoverInfo = ref<Freezer3DHoverInfo | null>(null)
const showEntryDialog = ref(false)
const entryPosition = ref<Freezer3DEmptySlotPayload | null>(null)
const userPaused = ref(false)
const prefersReducedMotion = ref(false)
const quickRailCollapsed = ref(false)
const rackRenameInput = ref('')
const rackSyncBoxPrefix = ref(false)
const boxRenameInput = ref('')

const batchTourStops = ref<PreservationTourStop[]>([])
const batchTourTitle = ref('')
const currentTourStopIndex = ref(0)
const tourFocusedRecordId = ref<string | null>(null)
const tourAutoPlaying = ref(false)

let controller: Freezer3DSceneController | null = null
let motionMediaQuery: MediaQueryList | null = null
let isKeyboardBound = false
let tourTimerId: ReturnType<typeof setInterval> | null = null
let pendingTourDropIn = false
let syncScheduled = false
let stageActive = true
let pendingRenderModeRebuild = false

const activeFreezers = computed<Freezer[]>(() => {
  if (demoMode.value && demoBundle.value) {
    return demoBundle.value.freezers
  }
  return strain.freezers
})

const activeRecords = computed<StrainRecord[]>(() => {
  if (demoMode.value && demoBundle.value) {
    return demoBundle.value.records
  }
  return strain.records
})

const hasStageContent = computed(() => demoMode.value || strain.freezers.length > 0)

const sceneState = ref<Freezer3DState>(
  createInitialFreezer3DState(strain.activeFreezerId ?? strain.freezers[0]?.id ?? null),
)

const activeFreezerIndex = computed(() => {
  if (activeFreezers.value.length === 0) return 0
  const idx = activeFreezers.value.findIndex((f) => f.id === sceneState.value.freezerId)
  return idx >= 0 ? idx : 0
})

const activeFreezer = computed<Freezer | null>(() => {
  if (activeFreezers.value.length === 0) return null
  return activeFreezers.value[activeFreezerIndex.value] ?? null
})

const activeShelf = computed<FreezerShelf | null>(() => {
  if (!activeFreezer.value || !sceneState.value.shelfId) return null
  return activeFreezer.value.shelves.find((s) => s.id === sceneState.value.shelfId) ?? null
})

const activeCabinet = computed<FreezerCabinet | null>(() => {
  if (!activeShelf.value || !sceneState.value.cabinetId) return null
  return activeShelf.value.cabinets.find((c) => c.id === sceneState.value.cabinetId) ?? null
})

const activeDrawer = computed<FreezerDrawer | null>(() => {
  if (!activeCabinet.value || !sceneState.value.drawerId) return null
  return activeCabinet.value.drawers.find((d) => d.id === sceneState.value.drawerId) ?? null
})

const activeBox = computed<FreezerBox | null>(() => {
  if (!activeDrawer.value || !sceneState.value.boxId) return null
  return activeDrawer.value.boxes.find((b) => b.id === sceneState.value.boxId) ?? null
})

const {
  relocateMode,
  stagingBoxes,
  activeStagedKey,
  activeStagedBox,
  plannedMoves,
  committingRelocate,
  canCommitRelocate,
  canReturnAll,
  relocateOverlay,
  enterRelocateMode,
  exitRelocateMode,
  takeBoxToStaging,
  setActiveStagedKey,
  returnStagedBoxToOrigin,
  unplacePlannedMove,
  returnAllToOrigin,
  handleRelocateBoxClick,
  takeDrawerBoxesToStaging,
  placeStagedBoxesIntoDrawer,
  commitRelocateMoves,
  getRelocateHoverHint,
} = useFreezer3DRelocate({
  getFreezers: () => activeFreezers.value,
  getRecords: () => activeRecords.value,
  getPendingUnplacedBoxes: () => (demoMode.value ? [] : strain.pendingUnplacedBoxes),
  isDemoMode: () => demoMode.value,
  onCommitted: () => {
    syncSceneData()
  },
})

const relocateHoverHint = computed(() => getRelocateHoverHint(hoverInfo.value))

const currentTourStop = computed<PreservationTourStop | null>(() => {
  if (batchTourStops.value.length === 0) return null
  return batchTourStops.value[currentTourStopIndex.value] ?? null
})

const tooltipStyle = computed(() => {
  if (!hoverInfo.value || !canvasHostRef.value) {
    return { left: '0px', top: '0px' }
  }
  const rect = canvasHostRef.value.getBoundingClientRect()
  const rawLeft = rect.left + hoverInfo.value.screenX + 16
  const rawTop = rect.top + hoverInfo.value.screenY + 16
  const maxLeft = typeof window !== 'undefined' ? Math.max(12, window.innerWidth - 296) : rawLeft
  const maxTop = typeof window !== 'undefined' ? Math.max(12, window.innerHeight - 160) : rawTop
  return {
    left: `${Math.min(rawLeft, maxLeft)}px`,
    top: `${Math.min(rawTop, maxTop)}px`,
  }
})

function dispatchAction(action: Freezer3DAction): void {
  const next = computeFreezer3DTransition(sceneState.value, action, activeFreezers.value)
  sceneState.value = next
  controller?.setState(next)
  if (!demoMode.value && next.freezerId && next.freezerId !== strain.activeFreezerId) {
    strain.setActiveFreezer(next.freezerId)
  }
}

function enterDemoMode(): void {
  demoBundle.value = createDemoFreezers()
  demoMode.value = true
  hoverInfo.value = null
  const firstDemoId = demoBundle.value.freezers[0]?.id ?? null
  sceneState.value = createInitialFreezer3DState(firstDemoId)
  void nextTick(() => {
    ensureControllerReady()
  })
}

function exitDemoMode(): void {
  demoMode.value = false
  demoBundle.value = null
  hoverInfo.value = null
  const realId = strain.activeFreezerId ?? strain.freezers[0]?.id ?? null
  sceneState.value = createInitialFreezer3DState(realId)
  if (!hasStageContent.value) {
    disposeController()
  } else {
    void nextTick(() => {
      syncSceneData()
    })
  }
}

function switchFreezer(direction: 1 | -1): void {
  dispatchAction({ type: 'switch_freezer', direction })
}

function openDoor(freezerId?: string): void {
  dispatchAction({ type: 'open_door', freezerId })
}

function closeDoor(): void {
  dispatchAction({ type: 'close_door' })
}

function toggleRelocateMode(): void {
  if (demoMode.value) return
  if (relocateMode.value) {
    exitRelocateMode()
  } else {
    enterRelocateMode([])
  }
}

function openFormModalFromRelocate(): void {
  const collected: BoxLocationRef[] = [
    ...stagingBoxes.value.map((s) => ({ ...s.ref })),
    ...plannedMoves.value.map((m) => ({ ...m.source.ref })),
  ]
  exitRelocateMode()
  emit('requestMoveBoxes', collected)
}

function pullRack(shelfId: string, cabinetId: string, drawerId: string | null = null): void {
  dispatchAction({ type: 'pull_rack', shelfId, cabinetId, drawerId })
}

function pushRack(): void {
  dispatchAction({ type: 'push_rack' })
}

function pullDrawer(drawerId: string, shelfId?: string, cabinetId?: string): void {
  dispatchAction({ type: 'pull_drawer', drawerId, shelfId, cabinetId })
}

function pushDrawer(): void {
  dispatchAction({ type: 'push_drawer' })
}

function openBox(shelfId: string, cabinetId: string, drawerId: string, boxId: string): void {
  dispatchAction({ type: 'open_box', shelfId, cabinetId, drawerId, boxId })
}

function closeBox(): void {
  dispatchAction({ type: 'close_box' })
}

function resetCamera(): void {
  controller?.resetCamera()
}

function togglePause(): void {
  userPaused.value = !userPaused.value
  controller?.setPaused(userPaused.value)
}

function isBoxEmpty(box: FreezerBox): boolean {
  return !occupiedBoxIdSet.value.has(box.id)
}

const occupiedBoxIdSet = computed<Set<string>>(() => {
  const set = new Set<string>()
  const cabinet = activeCabinet.value
  if (!cabinet) return set
  for (const drawer of cabinet.drawers) {
    for (const box of drawer.boxes) {
      if (box.positions.some((p) => p.occupied)) {
        set.add(box.id)
      }
    }
  }
  return set
})

function toggleQuickRail(): void {
  quickRailCollapsed.value = !quickRailCollapsed.value
  controller?.setRightPanelCollapsed(quickRailCollapsed.value)
}

function handleSubmitRackRename(ev?: Event): void {
  if (ev instanceof KeyboardEvent && !shouldSubmitOnEnter(ev)) return
  if (!activeFreezer.value || !activeShelf.value || !activeCabinet.value) return
  const nextName = rackRenameInput.value.trim()
  if (!nextName) return
  if (demoMode.value) {
    activeCabinet.value.name = nextName
    syncSceneData()
    appStore.showNotification(`演示模式已临时修改架名为“${nextName}”`, 'info')
    return
  }
  const ok = strain.renameCabinet(
    activeFreezer.value.id,
    activeShelf.value.id,
    activeCabinet.value.id,
    nextName,
    rackSyncBoxPrefix.value,
  )
  if (ok) {
    appStore.showNotification(`已更新冻存架名为“${nextName}”`, 'success')
  }
}

function handleSubmitBoxRename(ev?: Event): void {
  if (ev instanceof KeyboardEvent && !shouldSubmitOnEnter(ev)) return
  if (!activeFreezer.value || !activeShelf.value || !activeCabinet.value || !activeDrawer.value || !activeBox.value) return
  const nextName = boxRenameInput.value.trim()
  if (!nextName) return
  if (demoMode.value) {
    activeBox.value.name = nextName
    syncSceneData()
    appStore.showNotification(`演示模式已临时修改盒号为“${nextName}”`, 'info')
    return
  }
  const ok = strain.renameBox(
    activeFreezer.value.id,
    activeShelf.value.id,
    activeCabinet.value.id,
    activeDrawer.value.id,
    activeBox.value.id,
    nextName,
  )
  if (ok) {
    appStore.showNotification(`已更新冻存盒号为“${nextName}”`, 'success')
  }
}

function handleBreadcrumbGallery(): void {
  if (sceneState.value.stage !== 'gallery') {
    closeDoor()
  }
}

function handleBreadcrumbFreezer(): void {
  if (sceneState.value.stage === 'gallery') {
    openDoor()
  } else if (
    sceneState.value.stage === 'rack_pulled' ||
    sceneState.value.stage === 'drawer_pulled' ||
    sceneState.value.stage === 'box_open'
  ) {
    pushRack()
  }
}

function handleBreadcrumbRack(): void {
  if (sceneState.value.stage === 'box_open' || sceneState.value.stage === 'drawer_pulled') {
    pushDrawer()
  }
}

function handleBreadcrumbDrawer(): void {
  if (sceneState.value.stage === 'box_open') {
    closeBox()
  }
}

function handleBreadcrumbBox(): void {
  if (
    sceneState.value.stage === 'box_open' &&
    (sceneState.value.highlightPosition || (sceneState.value.highlightPositions?.length ?? 0) > 0)
  ) {
    dispatchAction({
      type: 'open_box',
      shelfId: sceneState.value.shelfId ?? '',
      cabinetId: sceneState.value.cabinetId ?? '',
      drawerId: sceneState.value.drawerId ?? '',
      boxId: sceneState.value.boxId ?? '',
      highlightPosition: null,
    })
  }
}

function handleSwitchTo2DFromBox(): void {
  emit('switchTo2D', {
    shelfId: sceneState.value.shelfId ?? undefined,
    cabinetId: sceneState.value.cabinetId ?? undefined,
    drawerId: sceneState.value.drawerId ?? undefined,
    boxId: sceneState.value.boxId ?? undefined,
  })
}

function handleSampleSaved(): void {
  strain.refreshFreezerOccupancy(false)
  syncSceneData()
}

function locateSample(target: LocateSampleTarget): void {
  if (!target.freezerId || !target.boxId) return

  if (demoMode.value && strain.freezers.some((f) => f.id === target.freezerId)) {
    demoMode.value = false
    demoBundle.value = null
  }

  if (!demoMode.value) {
    strain.setActiveFreezer(target.freezerId)
  }

  dispatchAction({
    type: 'locate_sample',
    freezerId: target.freezerId,
    shelfId: target.shelfId ?? null,
    cabinetId: target.cabinetId ?? null,
    drawerId: target.drawerId ?? null,
    boxId: target.boxId,
    position: target.position ?? null,
    positions: target.positions,
  })
}

function clearTourTimer(): void {
  if (tourTimerId !== null) {
    clearInterval(tourTimerId)
    tourTimerId = null
  }
}

function focusTourStop(stopIndex: number, triggerDrop = true): void {
  const total = batchTourStops.value.length
  if (total === 0) return
  const safeIdx = ((stopIndex % total) + total) % total
  currentTourStopIndex.value = safeIdx
  tourFocusedRecordId.value = null

  const stop = batchTourStops.value[safeIdx]
  if (!stop) return

  locateSample({
    freezerId: stop.freezer_id,
    shelfId: stop.shelf_id || undefined,
    cabinetId: stop.cabinet_id || undefined,
    drawerId: stop.drawer_id || undefined,
    boxId: stop.box_id,
    position: stop.slots[0],
    positions: [...stop.slots],
  })

  if (triggerDrop) {
    if (controller) {
      controller.triggerBatchDropIn()
    } else {
      pendingTourDropIn = true
    }
  }
}

function focusTourItem(item: PreservationTourStopItem | null): void {
  const stop = currentTourStop.value
  if (!stop) return
  if (!item) {
    tourFocusedRecordId.value = null
    locateSample({
      freezerId: stop.freezer_id,
      shelfId: stop.shelf_id || undefined,
      cabinetId: stop.cabinet_id || undefined,
      drawerId: stop.drawer_id || undefined,
      boxId: stop.box_id,
      position: stop.slots[0],
      positions: [...stop.slots],
    })
    return
  }

  tourFocusedRecordId.value = item.record_id
  const slots =
    item.tube_slots.length > 0
      ? [...item.tube_slots]
      : item.position
        ? [item.position]
        : []
  locateSample({
    freezerId: stop.freezer_id,
    shelfId: stop.shelf_id || undefined,
    cabinetId: stop.cabinet_id || undefined,
    drawerId: stop.drawer_id || undefined,
    boxId: stop.box_id,
    position: slots[0] ?? item.position,
    positions: slots,
    sampleCode: item.sample_code,
    species: item.species,
  })
}

function prevTourStop(): void {
  focusTourStop(currentTourStopIndex.value - 1, true)
}

function nextTourStop(): void {
  focusTourStop(currentTourStopIndex.value + 1, true)
}

function toggleTourAutoPlay(): void {
  if (batchTourStops.value.length <= 1) return
  if (tourAutoPlaying.value) {
    clearTourTimer()
    tourAutoPlaying.value = false
    return
  }
  tourAutoPlaying.value = true
  clearTourTimer()
  tourTimerId = setInterval(() => {
    focusTourStop(currentTourStopIndex.value + 1, true)
  }, 4200)
}

function stopBatchTour(): void {
  clearTourTimer()
  tourAutoPlaying.value = false
  tourFocusedRecordId.value = null
  batchTourStops.value = []
  batchTourTitle.value = ''
  currentTourStopIndex.value = 0
  pendingTourDropIn = false
}

function startBatchTour(stops: PreservationTourStop[], title?: string): void {
  clearTourTimer()
  tourAutoPlaying.value = false
  tourFocusedRecordId.value = null
  pendingTourDropIn = false
  if (!Array.isArray(stops) || stops.length === 0) {
    batchTourStops.value = []
    batchTourTitle.value = ''
    currentTourStopIndex.value = 0
    return
  }
  batchTourStops.value = stops
  batchTourTitle.value = String(title || '').trim() || '批量入库巡览'
  focusTourStop(0, true)
}

function stepBackStage(): boolean {
  if (sceneState.value.stage === 'gallery') {
    return false
  }
  dispatchAction({ type: 'step_back' })
  return true
}

function ensureControllerReady(): void {
  if (!webglSupported.value || !hasStageContent.value || !canvasHostRef.value) return
  if (!controller) {
    try {
      controller = new Freezer3DSceneController(
        canvasHostRef.value,
        {
          onSelectFreezer: (freezerId) => {
            dispatchAction({ type: 'select_freezer', freezerId })
          },
          onOpenDoor: (freezerId) => {
            openDoor(freezerId)
          },
          onCloseDoor: () => {
            closeDoor()
          },
          onPullRack: (shelfId, cabinetId, drawerId) => {
            pullRack(shelfId, cabinetId, drawerId)
          },
          onPushRack: () => {
            pushRack()
          },
          onPullDrawer: (drawerId, shelfId, cabinetId) => {
            pullDrawer(drawerId, shelfId, cabinetId)
          },
          onPushDrawer: () => {
            pushDrawer()
          },
          onSelectDrawer: (drawerId) => {
            pullDrawer(drawerId)
          },
          onOpenBox: (shelfId, cabinetId, drawerId, boxId) => {
            openBox(shelfId, cabinetId, drawerId, boxId)
          },
          onRelocateClickBox: (payload) => {
            handleRelocateBoxClick(payload)
          },
          onCloseBox: () => {
            closeBox()
          },
          onStepBack: () => {
            stepBackStage()
          },
          onClickTube: (sample) => {
            if (demoMode.value) {
              appStore.showNotification('演示预览模式仅限浏览交互，请添加真实冰箱后操作', 'info')
              return
            }
            strain.setActiveRecord(sample)
          },
          onClickEmptySlot: (payload) => {
            if (demoMode.value) {
              appStore.showNotification('演示预览模式仅限浏览交互，无法录入样本', 'info')
              return
            }
            entryPosition.value = payload
            showEntryDialog.value = true
          },
          onHoverChange: (info) => {
            hoverInfo.value = info
          },
        },
        { renderMode: appStore.freezer3dRenderMode },
      )
      controller.setReducedMotion(prefersReducedMotion.value)
      controller.setPaused(userPaused.value)
      controller.setRightPanelCollapsed(quickRailCollapsed.value)
      controller.setRelocateOverlay(relocateOverlay.value)
    } catch (err) {
      log.warn('3D 冰箱视图初始化失败，已自动降级至 2D 视图:', err)
      controller = null
      canvasHostRef.value.replaceChildren()
      webglSupported.value = false
      appStore.showNotification('当前设备或远程桌面环境暂不支持 3D 渲染，已切换为 2D 降级提示', 'warning')
      return
    }
  }
  syncSceneData()
  if (pendingTourDropIn && controller) {
    pendingTourDropIn = false
    controller.triggerBatchDropIn()
  }
}

function syncSceneData(): void {
  if (!controller) return
  controller.setFreezers(activeFreezers.value, activeRecords.value)
  controller.setState(sceneState.value)
}

function scheduleSyncSceneData(): void {
  if (!controller || syncScheduled) return
  syncScheduled = true
  void nextTick(() => {
    syncScheduled = false
    if (!demoMode.value && controller) {
      syncSceneData()
    }
  })
}

function rebuildControllerForRenderMode(): void {
  if (!webglSupported.value || !hasStageContent.value || !canvasHostRef.value) {
    return
  }
  disposeController()
  ensureControllerReady()
}

function disposeController(): void {
  if (controller) {
    controller.dispose()
    controller = null
  }
  hoverInfo.value = null
}

function handleMotionChange(ev: MediaQueryListEvent): void {
  prefersReducedMotion.value = ev.matches
  controller?.setReducedMotion(ev.matches)
}

function initReducedMotionObserver(): void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
  motionMediaQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
  prefersReducedMotion.value = motionMediaQuery.matches
  if (typeof motionMediaQuery.addEventListener === 'function') {
    motionMediaQuery.addEventListener('change', handleMotionChange)
  }
}

function cleanupReducedMotionObserver(): void {
  if (motionMediaQuery && typeof motionMediaQuery.removeEventListener === 'function') {
    motionMediaQuery.removeEventListener('change', handleMotionChange)
  }
  motionMediaQuery = null
}

function handleStageKeyDown(ev: KeyboardEvent): void {
  if (
    ev.target instanceof HTMLInputElement ||
    ev.target instanceof HTMLTextAreaElement ||
    ev.target instanceof HTMLSelectElement
  ) {
    return
  }

  if (ev.key === 'Escape') {
    if (showEntryDialog.value) {
      showEntryDialog.value = false
      return
    }
    if (
      strain.activeRecord ||
      (typeof document !== 'undefined' &&
        document.querySelector('.dialog-overlay, .shortcuts-help, dialog[open]'))
    ) {
      return
    }
    stepBackStage()
    return
  }

  if (!hasStageContent.value || !webglSupported.value) return

  if (ev.key === 'ArrowLeft') {
    if (activeFreezers.value.length > 1) {
      ev.preventDefault()
      switchFreezer(-1)
    }
  } else if (ev.key === 'ArrowRight') {
    if (activeFreezers.value.length > 1) {
      ev.preventDefault()
      switchFreezer(1)
    }
  }
}

function bindKeyboard(): void {
  if (isKeyboardBound || typeof document === 'undefined') return
  document.addEventListener('keydown', handleStageKeyDown)
  isKeyboardBound = true
}

function unbindKeyboard(): void {
  if (!isKeyboardBound || typeof document === 'undefined') return
  document.removeEventListener('keydown', handleStageKeyDown)
  isKeyboardBound = false
}

watch(
  () => props.initialTarget,
  (target) => {
    if (!target) return
    locateSample(target)
    emit('clearInitialTarget')
  },
  { immediate: true },
)

watch(
  () => strain.activeFreezerId,
  (newId) => {
    if (demoMode.value || !newId) return
    if (newId !== sceneState.value.freezerId) {
      dispatchAction({ type: 'select_freezer', freezerId: newId })
    }
  },
)

watch(
  () => strain.freezers.length,
  (newLen, oldLen) => {
    if (oldLen === 0 && newLen > 0 && demoMode.value) {
      demoMode.value = false
      demoBundle.value = null
      sceneState.value = createInitialFreezer3DState(
        strain.activeFreezerId ?? strain.freezers[0]?.id ?? null,
      )
    }
    if (newLen === 0 && !demoMode.value) {
      disposeController()
    } else if (hasStageContent.value && webglSupported.value) {
      void nextTick(() => {
        ensureControllerReady()
      })
    }
  },
)

watch(
  [() => strain.freezers, () => strain.records],
  () => {
    if (!demoMode.value && controller) {
      scheduleSyncSceneData()
    }
  },
)

watch(
  relocateMode,
  (active) => {
    emit('relocateModeChange', active)
  },
  { immediate: true },
)

watch(relocateOverlay, (overlay) => {
  controller?.setRelocateOverlay(overlay)
})

watch(
  () => appStore.freezer3dRenderMode,
  () => {
    if (!webglSupported.value || !hasStageContent.value) return
    if (!stageActive) {
      pendingRenderModeRebuild = true
      return
    }
    void nextTick(() => {
      rebuildControllerForRenderMode()
    })
  },
)

watch(
  () => activeCabinet.value?.id,
  () => {
    rackRenameInput.value = activeCabinet.value?.name ?? ''
  },
  { immediate: true },
)

watch(
  () => activeBox.value?.id,
  () => {
    boxRenameInput.value = activeBox.value?.name ?? ''
  },
  { immediate: true },
)

onMounted(() => {
  stageActive = true
  initReducedMotionObserver()
  bindKeyboard()
  if (webglSupported.value && hasStageContent.value) {
    void nextTick(() => {
      ensureControllerReady()
    })
  }
})

onActivated(() => {
  stageActive = true
  bindKeyboard()
  if (pendingRenderModeRebuild) {
    pendingRenderModeRebuild = false
    void nextTick(() => {
      rebuildControllerForRenderMode()
    })
    return
  }
  if (controller) {
    controller.setPaused(userPaused.value)
    controller.resize()
  } else if (webglSupported.value && hasStageContent.value) {
    void nextTick(() => {
      ensureControllerReady()
    })
  }
})

onDeactivated(() => {
  stageActive = false
  unbindKeyboard()
  clearTourTimer()
  tourAutoPlaying.value = false
  hoverInfo.value = null
  controller?.setPaused(true)
})

onBeforeUnmount(() => {
  stageActive = false
  syncScheduled = false
  pendingRenderModeRebuild = false
  unbindKeyboard()
  clearTourTimer()
  tourAutoPlaying.value = false
  cleanupReducedMotionObserver()
  disposeController()
})

defineExpose({
  locateSample,
  startBatchTour,
  enterRelocateMode,
  exitRelocateMode,
  toggleRelocateMode,
  takeBoxToStaging,
})
</script>

<style scoped src="./freezer3d.css"></style>

<style scoped>
.freezer3d-tour-hud {
  position: absolute;
  top: 64px;
  left: 14px;
  max-width: min(600px, calc(100% - 280px));
  padding: 8px 12px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.94);
  backdrop-filter: blur(8px);
  border: 1px solid #cbd5e1;
  box-shadow: 0 6px 18px rgba(15, 23, 42, 0.1);
  z-index: 12;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.freezer3d-tour-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.freezer3d-tour-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.freezer3d-tour-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: 999px;
  background: #dbeafe;
  color: #1d4ed8;
  font-size: 0.72rem;
  font-weight: 700;
}

.freezer3d-tour-summary {
  font-size: 0.78rem;
  font-weight: 600;
  color: #1e293b;
}

.freezer3d-tour-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.freezer3d-tour-btn {
  min-block-size: 24px;
  padding: 2px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #f8fafc;
  color: #334155;
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
}

.freezer3d-tour-btn:hover {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.freezer3d-tour-btn.is-active {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
}

.freezer3d-tour-btn.is-danger:hover {
  background: #fef2f2;
  border-color: #fca5a5;
  color: #b91c1c;
}

.freezer3d-tour-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.freezer3d-tour-chip {
  min-block-size: 22px;
  padding: 2px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  background: #ffffff;
  color: #334155;
  font-size: 0.72rem;
  font-weight: 600;
  cursor: pointer;
}

.freezer3d-tour-chip:hover {
  border-color: #38bdf8;
  color: #0369a1;
}

.freezer3d-tour-chip.is-active {
  background: #0ea5e9;
  border-color: #0284c7;
  color: #ffffff;
}

.freezer3d-rail-btn.is-empty-box {
  border-style: dashed;
  border-color: #cbd5e1;
  background: rgba(248, 250, 252, 0.72);
  color: #64748b;
}

.freezer3d-rail-btn.is-empty-box:hover {
  border-color: #93c5fd;
  background: #eff6ff;
  color: #1d4ed8;
}

.freezer3d-rail-btn.is-empty-box.is-active {
  border-style: solid;
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.freezer3d-drawer-btn {
  width: 100%;
  text-align: left;
}
</style>
