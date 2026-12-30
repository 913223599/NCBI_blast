<script setup lang="ts">
/**
 * BioStatusBadge - 全站统一语义状态徽章原语
 * 覆盖任务生命周期（completed/running/queued/pending/failed/cancelled/paused）与通用信息态。
 */
import { computed } from 'vue'

export type BioStatusTone =
  | 'completed'
  | 'running'
  | 'queued'
  | 'failed'
  | 'cancelled'
  | 'paused'
  | 'info'
  | 'warning'
  | 'neutral'

const props = withDefaults(
  defineProps<{
    status?: string
    label?: string
    size?: 'xs' | 'sm' | 'md'
    pulse?: boolean
    pill?: boolean
  }>(),
  {
    status: 'neutral',
    label: '',
    size: 'sm',
    pulse: undefined,
    pill: true,
  }
)

const normalizedTone = computed<BioStatusTone>(() => {
  const s = (props.status || '').toLowerCase()
  if (s === 'completed' || s === 'success' || s === 'done' || s === 'ready') return 'completed'
  if (s === 'running' || s === 'processing' || s === 'active') return 'running'
  if (s === 'queued' || s === 'pending' || s === 'waiting') return 'queued'
  if (s === 'failed' || s === 'error' || s === 'danger') return 'failed'
  if (s === 'cancelled' || s === 'canceled' || s === 'aborted') return 'cancelled'
  if (s === 'paused' || s === 'suspended') return 'paused'
  if (s === 'warning' || s === 'warn') return 'warning'
  if (s === 'info') return 'info'
  return 'neutral'
})

const displayLabel = computed(() => {
  if (props.label) return props.label
  const map: Record<BioStatusTone, string> = {
    completed: '已完成',
    running: '运行中',
    queued: '排队中',
    failed: '失败',
    cancelled: '已取消',
    paused: '已挂起',
    info: '提示',
    warning: '注意',
    neutral: props.status || '等待中',
  }
  return map[normalizedTone.value]
})

const showDot = computed(() => {
  if (typeof props.pulse === 'boolean') return props.pulse
  return normalizedTone.value === 'running'
})
</script>

<template>
  <span
    class="bio-status-badge"
    :class="[`tone-${normalizedTone}`, `size-${size}`, { 'is-pill': pill }]"
  >
    <span v-if="showDot" class="bio-status-dot" aria-hidden="true"></span>
    <slot>{{ displayLabel }}</slot>
  </span>
</template>

<style scoped>
.bio-status-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-weight: 600;
  line-height: 1.25;
  white-space: nowrap;
  flex-shrink: 0;
  border-radius: var(--radius-xs);
  border: 1px solid transparent;
  box-sizing: border-box;
  font-variant-numeric: tabular-nums;
}
.bio-status-badge.is-pill {
  border-radius: var(--radius-pill);
}
.bio-status-badge.size-xs {
  font-size: 10px;
  padding: 1.5px 6px;
}
.bio-status-badge.size-sm {
  font-size: 11px;
  padding: 2.5px 9px;
}
.bio-status-badge.size-md {
  font-size: 12px;
  padding: 4px 12px;
}

.bio-status-badge.tone-completed {
  background: var(--status-completed-bg);
  color: var(--status-completed-fg);
  border-color: var(--status-completed-border);
}
.bio-status-badge.tone-running {
  background: var(--status-running-bg);
  color: var(--status-running-fg);
  border-color: var(--status-running-border);
}
.bio-status-badge.tone-queued,
.bio-status-badge.tone-warning {
  background: var(--status-queued-bg);
  color: var(--status-queued-fg);
  border-color: var(--status-queued-border);
}
.bio-status-badge.tone-failed {
  background: var(--status-failed-bg);
  color: var(--status-failed-fg);
  border-color: var(--status-failed-border);
}
.bio-status-badge.tone-paused {
  background: var(--status-paused-bg);
  color: var(--status-paused-fg);
  border-color: var(--status-paused-border);
}
.bio-status-badge.tone-cancelled,
.bio-status-badge.tone-neutral {
  background: var(--status-cancelled-bg);
  color: var(--status-cancelled-fg);
  border-color: var(--status-cancelled-border);
}
.bio-status-badge.tone-info {
  background: var(--tone-info-bg);
  color: var(--accent-blue);
  border-color: var(--tone-info-border);
}

.bio-status-dot {
  position: relative;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  animation: bio-pulse 1.6s ease-in-out infinite;
}
</style>
