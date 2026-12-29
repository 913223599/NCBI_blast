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
  line-height: 1.2;
  white-space: nowrap;
  flex-shrink: 0;
  border-radius: 5px;
  border: 1px solid transparent;
  box-sizing: border-box;
}
.bio-status-badge.is-pill {
  border-radius: 999px;
}
.bio-status-badge.size-xs {
  font-size: 10px;
  padding: 1px 6px;
}
.bio-status-badge.size-sm {
  font-size: 11px;
  padding: 2px 8px;
}
.bio-status-badge.size-md {
  font-size: 12px;
  padding: 4px 11px;
}

.bio-status-badge.tone-completed {
  background: var(--status-completed-bg, #dcfce7);
  color: var(--status-completed-fg, #15803d);
  border-color: var(--status-completed-border, #bbf7d0);
}
.bio-status-badge.tone-running {
  background: var(--status-running-bg, #dbeafe);
  color: var(--status-running-fg, #1d4ed8);
  border-color: var(--status-running-border, #bfdbfe);
}
.bio-status-badge.tone-queued,
.bio-status-badge.tone-warning {
  background: var(--status-queued-bg, #fef3c7);
  color: var(--status-queued-fg, #b45309);
  border-color: var(--status-queued-border, #fde68a);
}
.bio-status-badge.tone-failed {
  background: var(--status-failed-bg, #fee2e2);
  color: var(--status-failed-fg, #b91c1c);
  border-color: var(--status-failed-border, #fecaca);
}
.bio-status-badge.tone-paused {
  background: var(--status-paused-bg, #ffedd5);
  color: var(--status-paused-fg, #c2410c);
  border-color: var(--status-paused-border, #fed7aa);
}
.bio-status-badge.tone-cancelled,
.bio-status-badge.tone-neutral {
  background: var(--status-cancelled-bg, #f1f5f9);
  color: var(--status-cancelled-fg, #475569);
  border-color: var(--status-cancelled-border, #e2e8f0);
}
.bio-status-badge.tone-info {
  background: #eff6ff;
  color: #2563eb;
  border-color: #bfdbfe;
}

.bio-status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  animation: bio-pulse 1.5s ease-in-out infinite;
}
</style>
