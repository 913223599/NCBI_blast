<script setup lang="ts">
/**
 * WorkbenchHistoryCard - 分析工作台左侧历史任务统一卡片底座
 * 保证 flex: 0 0 auto 防压扁、min-width: 0 防溢出、统一选中态、
 * 状态徽章（BioStatusBadge）、迷你运行进度条与灵活插槽扩展。
 */
import BioStatusBadge from '../ui/BioStatusBadge.vue'

withDefaults(
  defineProps<{
    title: string
    status?: string
    statusLabel?: string
    active?: boolean
    selected?: boolean
    progress?: number
    stepText?: string
    timeText?: string
    testId?: string
  }>(),
  {
    status: '',
    statusLabel: '',
    active: false,
    selected: false,
    progress: undefined,
    stepText: '',
    timeText: '',
    testId: undefined,
  }
)

const emit = defineEmits<{
  (e: 'select'): void
}>()

function isActiveRun(status?: string): boolean {
  const s = (status || '').toLowerCase()
  return s === 'running' || s === 'queued' || s === 'pending'
}
</script>

<template>
  <div
    :data-testid="testId"
    class="wb-hcard"
    :class="{ 'is-active': active, 'is-selected': selected }"
    @click="emit('select')"
  >
    <div class="wb-hcard-top">
      <slot name="prefix" />
      <div class="wb-hcard-title-wrap">
        <slot name="title">
          <span class="wb-hcard-title" :title="title">{{ title }}</span>
        </slot>
      </div>
      <div class="wb-hcard-top-right">
        <slot name="status">
          <BioStatusBadge
            v-if="status"
            :status="status"
            :label="statusLabel"
            size="xs"
          />
        </slot>
        <slot name="top-actions" />
      </div>
    </div>

    <div v-if="$slots.badges" class="wb-hcard-badges">
      <slot name="badges" />
    </div>

    <div v-if="$slots.metrics" class="wb-hcard-metrics">
      <slot name="metrics" />
    </div>

    <div v-if="isActiveRun(status)" class="wb-hcard-progress-wrap">
      <div class="wb-hcard-progress-track">
        <div
          class="wb-hcard-progress-fill"
          :class="`st-${(status || '').toLowerCase()}`"
          :style="{ width: `${Math.max(6, Math.min(100, progress || 8))}%` }"
        ></div>
      </div>
      <div v-if="stepText" class="wb-hcard-step" :title="stepText">{{ stepText }}</div>
    </div>

    <div v-if="timeText || $slots.footer || $slots.actions" class="wb-hcard-foot">
      <slot name="footer">
        <span class="wb-hcard-time">{{ timeText }}</span>
      </slot>
      <div v-if="$slots.actions" class="wb-hcard-actions" @click.stop>
        <slot name="actions" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.wb-hcard {
  flex: 0 0 auto;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  padding: 9px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  cursor: pointer;
  box-sizing: border-box;
  transition: border-color var(--bio-transition-fast), background-color var(--bio-transition-fast), box-shadow var(--bio-transition-fast);
}
.wb-hcard:hover {
  border-color: var(--bio-blue-300);
  background: var(--bg-card-hover);
}
.wb-hcard.is-active {
  border-color: var(--accent-blue);
  background: var(--accent-blue-soft);
  box-shadow: 0 0 0 1px var(--accent-blue) inset;
}
.wb-hcard.is-selected {
  border-color: var(--tone-teal-accent);
  background: var(--tone-teal-bg);
}
.wb-hcard-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}
.wb-hcard-title-wrap {
  flex: 1;
  min-width: 0;
}
.wb-hcard-title {
  display: block;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-hcard-top-right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.wb-hcard-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  min-width: 0;
}
.wb-hcard-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 8px;
  min-width: 0;
  max-width: 100%;
  font-size: 10.5px;
  color: var(--text-muted);
  background: var(--bg-surface);
  padding: 3px 6px;
  border-radius: var(--radius-xs);
}
.wb-hcard.is-active .wb-hcard-metrics {
  background: color-mix(in srgb, var(--bg-card) 82%, transparent);
}
.wb-hcard-progress-wrap {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  max-width: 100%;
}
.wb-hcard-progress-track {
  height: 4px;
  border-radius: var(--radius-pill);
  background: var(--border-color);
  overflow: hidden;
}
.wb-hcard-progress-fill {
  height: 100%;
  border-radius: var(--radius-pill);
  background: var(--accent-blue);
  transition: width 0.25s var(--bio-ease);
}
.wb-hcard-progress-fill.st-queued,
.wb-hcard-progress-fill.st-pending {
  background: var(--tone-warning-accent);
}
.wb-hcard-step {
  font-size: 10.5px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-hcard-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 6px;
  padding-top: 2px;
  min-width: 0;
  max-width: 100%;
}
.wb-hcard-time {
  font-size: 10.5px;
  color: var(--text-subtle);
  white-space: nowrap;
  flex-shrink: 0;
}
.wb-hcard-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 4px;
  min-width: 0;
  max-width: 100%;
  margin-inline-start: auto;
}
</style>
