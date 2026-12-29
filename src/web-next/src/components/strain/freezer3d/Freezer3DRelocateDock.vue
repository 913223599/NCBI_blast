<script setup lang="ts">
/**
 * Freezer3DRelocateDock - 3D 场景直接挪盒的独立「暂存区」工作浮窗
 * 在 3D 舞台内独立托管已取出的冻存盒，支持跨抽屉/架/冰箱导航后点击空槽落位或批量提交。
 */
import { ref } from 'vue'
import { BioEmptyState } from '../../ui'
import type {
  PlannedRelocateMove,
  StagedRelocateBox,
} from './useFreezer3DRelocate'

defineProps<{
  stagingBoxes: StagedRelocateBox[]
  activeStagedKey: string | null
  activeStagedBox: StagedRelocateBox | null
  plannedMoves: PlannedRelocateMove[]
  committing: boolean
  canCommit: boolean
  canReturnAll: boolean
  canOperateCurrentDrawer: boolean
  currentDrawerName?: string
}>()

const emit = defineEmits<{
  (e: 'selectStaged', sourceKey: string): void
  (e: 'returnStaged', sourceKey: string): void
  (e: 'unplaceMove', sourceKey: string): void
  (e: 'returnAll'): void
  (e: 'takeCurrentDrawer'): void
  (e: 'placeToCurrentDrawer'): void
  (e: 'commit'): void
  (e: 'openFormModal'): void
  (e: 'exit'): void
}>()

const collapsed = ref(false)
</script>

<template>
  <section
    class="relocate-dock"
    :class="{ 'is-collapsed': collapsed }"
    data-testid="freezer3d-relocate-dock"
    aria-label="3D 挪盒暂存区"
  >
    <header class="dock-header">
      <div class="dock-title-row">
        <span class="dock-dot" aria-hidden="true"></span>
        <strong class="dock-title">挪盒暂存区</strong>
        <span class="dock-badge is-staging" data-testid="relocate-staging-count">
          暂存 {{ stagingBoxes.length }}
        </span>
        <span class="dock-badge is-planned" data-testid="relocate-planned-count">
          待保存 {{ plannedMoves.length }}
        </span>
      </div>
      <div class="dock-head-actions">
        <button
          type="button"
          class="dock-mini-btn"
          data-testid="relocate-open-form-btn"
          @click="emit('openFormModal')"
        >
          表单挪盒
        </button>
        <button
          type="button"
          class="dock-mini-btn"
          data-testid="relocate-collapse-btn"
          @click="collapsed = !collapsed"
        >
          {{ collapsed ? '展开' : '收起' }}
        </button>
        <button
          type="button"
          class="dock-mini-btn is-danger"
          data-testid="relocate-exit-btn"
          @click="emit('exit')"
        >
          退出
        </button>
      </div>
    </header>

    <template v-if="!collapsed">
      <div class="dock-guide-bar" data-testid="relocate-guide-bar">
        <template v-if="activeStagedBox && activeStagedBox.kind === 'unplaced_new'">
          当前手持新增冻存盒 <strong>{{ activeStagedBox.boxName }}</strong>：请打开抽屉并点击任意空槽位放入。
        </template>
        <template v-else-if="activeStagedBox">
          当前手持 <strong>{{ activeStagedBox.boxName }}</strong>：请在 3D 抽屉中点击任意空槽位放入（支持切换架/层/冰箱）。
        </template>
        <template v-else-if="plannedMoves.length > 0">
          所有暂存盒已选定新槽位，可继续取出其他盒，或点击下方「保存挪盒」。
        </template>
        <template v-else>
          拉开任意抽屉，点击 3D 实体冻存盒即可取出至本暂存区。
        </template>
      </div>

      <div v-if="canOperateCurrentDrawer" class="dock-drawer-ops">
        <span class="drawer-ops-label">{{ currentDrawerName || '当前抽屉' }}：</span>
        <button
          type="button"
          class="dock-mini-btn"
          data-testid="relocate-take-drawer-btn"
          @click="emit('takeCurrentDrawer')"
        >
          取出本层实体盒
        </button>
        <button
          type="button"
          class="dock-mini-btn is-primary-outline"
          :disabled="stagingBoxes.length === 0"
          data-testid="relocate-place-drawer-btn"
          @click="emit('placeToCurrentDrawer')"
        >
          放入本层空位
        </button>
      </div>

      <!-- 暂存区（未落位冻存盒队列） -->
      <div class="dock-block">
        <div class="dock-block-title">暂存区待放置 ({{ stagingBoxes.length }})</div>
        <div v-if="stagingBoxes.length > 0" class="dock-list">
          <div
            v-for="item in stagingBoxes"
            :key="item.sourceKey"
            class="staged-card"
            :class="{
              'is-active': activeStagedKey === item.sourceKey,
              'is-unplaced-new': item.kind === 'unplaced_new',
            }"
            :data-testid="
              item.kind === 'unplaced_new'
                ? `relocate-staged-card-unplaced-${item.boxName}`
                : `relocate-staged-card-${item.ref.box_id}`
            "
            @click="emit('selectStaged', item.sourceKey)"
          >
            <div class="staged-main" :class="{ 'no-return-btn': item.kind === 'unplaced_new' }">
              <span class="staged-code">{{ item.boxName }}</span>
              <span v-if="item.kind === 'unplaced_new'" class="new-pending-tag">新增待放</span>
              <span class="staged-meta">
                {{
                  item.kind === 'unplaced_new'
                    ? `${item.sampleCount ?? 0} 株 · ${item.occupiedCount} 管`
                    : `${item.occupiedCount}/${item.totalCount} 孔`
                }}
              </span>
              <span v-if="activeStagedKey === item.sourceKey" class="holding-tag">当前手持</span>
            </div>
            <div class="staged-sub" :title="item.originPath">
              {{ item.kind === 'unplaced_new' ? item.originPath : `原位：${item.originPath}` }}
            </div>
            <button
              v-if="item.kind === 'physical'"
              type="button"
              class="dock-mini-btn staged-return-btn"
              :data-testid="`relocate-return-btn-${item.ref.box_id}`"
              @click.stop="emit('returnStaged', item.sourceKey)"
            >
              放回原位
            </button>
          </div>
        </div>
        <BioEmptyState v-else title="暂存区为空" :compact="true" icon="inbox" />
      </div>

      <!-- 已放置待提交移位列表 -->
      <div v-if="plannedMoves.length > 0" class="dock-block">
        <div class="dock-block-title">已选新位置待保存 ({{ plannedMoves.length }})</div>
        <div class="dock-list">
          <div
            v-for="move in plannedMoves"
            :key="move.sourceKey"
            class="planned-row"
            :data-testid="
              move.source.kind === 'unplaced_new'
                ? `relocate-planned-row-unplaced-${move.source.boxName}`
                : `relocate-planned-row-${move.source.ref.box_id}`
            "
          >
            <div class="planned-main">
              <span class="staged-code">{{ move.source.boxName }}</span>
              <span class="planned-arrow">-&gt;</span>
              <span class="planned-target" :title="move.targetPath">{{ move.targetPath }}</span>
            </div>
            <button
              type="button"
              class="dock-mini-btn"
              :data-testid="
                move.source.kind === 'unplaced_new'
                  ? `relocate-unplace-btn-unplaced-${move.source.boxName}`
                  : `relocate-unplace-btn-${move.source.ref.box_id}`
              "
              @click="emit('unplaceMove', move.sourceKey)"
            >
              撤回
            </button>
          </div>
        </div>
      </div>

      <footer class="dock-footer">
        <button
          type="button"
          class="dock-mini-btn"
          :disabled="!canReturnAll"
          data-testid="relocate-return-all-btn"
          @click="emit('returnAll')"
        >
          全部放回
        </button>
        <button
          type="button"
          class="dock-commit-btn"
          :disabled="!canCommit"
          data-testid="relocate-commit-btn"
          @click="emit('commit')"
        >
          {{ committing ? '正在保存...' : `保存挪盒 (${plannedMoves.length})` }}
        </button>
      </footer>
    </template>
  </section>
</template>

<style scoped>
.relocate-dock {
  position: absolute;
  top: 56px;
  left: 14px;
  width: min(360px, calc(100% - 280px));
  max-height: calc(100% - 130px);
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(8px);
  border: 1px solid #93c5fd;
  box-shadow: 0 10px 26px rgba(15, 23, 42, 0.14);
  z-index: 14;
  overflow-y: auto;
}

.relocate-dock.is-collapsed {
  width: auto;
  max-width: 380px;
}

.dock-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.dock-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.dock-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  background: #0284c7;
}

.dock-title {
  font-size: 0.84rem;
  color: #0f172a;
}

.dock-badge {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 0.7rem;
  font-weight: 700;
}

.dock-badge.is-staging {
  background: #fef3c7;
  color: #b45309;
}

.dock-badge.is-planned {
  background: #dcfce7;
  color: #15803d;
}

.dock-head-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.dock-mini-btn {
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.72rem;
  font-weight: 600;
  cursor: pointer;
}

.dock-mini-btn:hover:not(:disabled) {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.dock-mini-btn.is-primary-outline {
  border-color: #93c5fd;
  color: #1d4ed8;
  background: #eff6ff;
}

.dock-mini-btn.is-danger:hover {
  background: #fef2f2;
  border-color: #fca5a5;
  color: #b91c1c;
}

.dock-mini-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.dock-guide-bar {
  padding: 6px 8px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #dbeafe;
  color: #1e40af;
  font-size: 0.74rem;
  line-height: 1.4;
}

.dock-drawer-ops {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.drawer-ops-label {
  font-size: 0.72rem;
  font-weight: 600;
  color: #475569;
}

.dock-block {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.dock-block-title {
  font-size: 0.72rem;
  font-weight: 700;
  color: #475569;
}

.dock-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 145px;
  overflow-y: auto;
}

.staged-card {
  position: relative;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.staged-card.is-unplaced-new {
  border-color: #fdba74;
  background: #fff7ed;
}

.staged-card.is-active {
  border-color: #2563eb;
  background: #eff6ff;
}

.staged-main {
  display: flex;
  align-items: center;
  gap: 6px;
  padding-right: 68px;
}

.staged-main.no-return-btn {
  padding-right: 0;
  flex-wrap: wrap;
}

.new-pending-tag {
  padding: 1px 6px;
  border-radius: 999px;
  background: #ea580c;
  color: #ffffff;
  font-size: 0.64rem;
  font-weight: 700;
}

.staged-code {
  padding: 1px 6px;
  border-radius: 4px;
  background: #1e293b;
  color: #ffffff;
  font-family: monospace;
  font-size: 0.72rem;
  font-weight: 700;
}

.staged-meta {
  font-size: 0.72rem;
  color: #64748b;
}

.holding-tag {
  padding: 1px 6px;
  border-radius: 999px;
  background: #2563eb;
  color: #ffffff;
  font-size: 0.66rem;
  font-weight: 700;
}

.staged-sub {
  font-size: 0.7rem;
  color: #64748b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.staged-return-btn {
  position: absolute;
  top: 6px;
  right: 6px;
}

.dock-empty-hint {
  padding: 8px;
  border-radius: 6px;
  background: #f8fafc;
  color: #94a3b8;
  font-size: 0.74rem;
  text-align: center;
}

.planned-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border-radius: 7px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
}

.planned-main {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  flex: 1;
}

.planned-arrow {
  font-size: 0.72rem;
  font-weight: 700;
  color: #16a34a;
}

.planned-target {
  font-size: 0.72rem;
  color: #166534;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dock-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 4px;
  border-top: 1px solid #e2e8f0;
}

.dock-commit-btn {
  padding: 5px 12px;
  border-radius: 7px;
  border: 1px solid #2563eb;
  background: #2563eb;
  color: #ffffff;
  font-size: 0.76rem;
  font-weight: 700;
  cursor: pointer;
}

.dock-commit-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
