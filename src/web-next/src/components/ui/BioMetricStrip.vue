<script setup lang="ts">
/**
 * BioMetricStrip - 全站统一 KPI / 统计指标卡条
 * 严格使用 minmax(0, 1fr) 防溢出，并支持自适应响应式列数与可选点击联动。
 */
export type BioMetricTone = 'blue' | 'green' | 'teal' | 'amber' | 'red' | 'purple' | 'slate'

export interface BioMetricItem {
  key?: string
  label: string
  value: string | number
  sub?: string
  tone?: BioMetricTone
  clickable?: boolean
  active?: boolean
  testId?: string
  valueTestId?: string
}

withDefaults(
  defineProps<{
    items: BioMetricItem[]
    columns?: number
    compact?: boolean
  }>(),
  {
    columns: 0,
    compact: false,
  }
)

const emit = defineEmits<{
  (e: 'select', item: BioMetricItem, index: number): void
}>()
</script>

<template>
  <div
    class="bio-metric-strip"
    :class="{ 'is-compact': compact, 'has-fixed-cols': columns > 0 }"
    :style="columns > 0 ? { '--bio-metric-cols': String(columns) } : undefined"
  >
    <template v-for="(item, idx) in items" :key="item.key ?? `${item.label}-${idx}`">
      <button
        v-if="item.clickable"
        type="button"
        :data-testid="item.testId"
        class="bio-metric-card is-clickable"
        :class="[`tone-${item.tone || 'blue'}`, { 'is-active': item.active }]"
        @click="emit('select', item, idx)"
      >
        <div class="bio-metric-head">
          <slot name="icon" :item="item" />
          <span class="bio-metric-label">{{ item.label }}</span>
        </div>
        <strong class="bio-metric-value" :data-testid="item.valueTestId">{{ item.value }}</strong>
        <small v-if="item.sub" class="bio-metric-sub">{{ item.sub }}</small>
      </button>
      <div
        v-else
        :data-testid="item.testId"
        class="bio-metric-card"
        :class="[`tone-${item.tone || 'blue'}`, { 'is-active': item.active }]"
      >
        <div class="bio-metric-head">
          <slot name="icon" :item="item" />
          <span class="bio-metric-label">{{ item.label }}</span>
        </div>
        <strong class="bio-metric-value" :data-testid="item.valueTestId">{{ item.value }}</strong>
        <small v-if="item.sub" class="bio-metric-sub">{{ item.sub }}</small>
      </div>
    </template>
  </div>
</template>

<style scoped>
.bio-metric-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.bio-metric-strip.has-fixed-cols {
  grid-template-columns: repeat(var(--bio-metric-cols, 4), minmax(0, 1fr));
}
@media (max-width: 1080px) {
  .bio-metric-strip.has-fixed-cols {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.bio-metric-card {
  --_metric-accent: var(--tone-info-accent);
  --_metric-bg: var(--tone-info-bg);

  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-inline-start: 3px solid var(--_metric-accent);
  border-radius: var(--radius-md);
  padding: 11px 14px;
  display: flex;
  flex-direction: column;
  gap: 3px;
  text-align: left;
  min-width: 0;
  box-sizing: border-box;
  box-shadow: var(--shadow-xs);
  transition: border-color var(--bio-transition-fast), background-color var(--bio-transition-fast), box-shadow var(--bio-transition-fast), transform var(--bio-transition-fast);
}
.bio-metric-head {
  display: flex;
  align-items: center;
  gap: 6px;
}
.bio-metric-strip.is-compact .bio-metric-card {
  padding: 8px 11px;
  gap: 2px;
}
.bio-metric-card.is-clickable {
  cursor: pointer;
}
.bio-metric-card.is-clickable:hover {
  border-color: var(--bio-blue-300);
  border-inline-start-color: var(--_metric-accent);
  box-shadow: var(--shadow-sm);
  transform: translateY(-1px);
}
.bio-metric-card.is-active {
  background: var(--_metric-bg);
  border-color: var(--_metric-accent);
  box-shadow: var(--shadow-xs);
}

.bio-metric-card.tone-blue { --_metric-accent: var(--tone-info-accent); --_metric-bg: var(--tone-info-bg); }
.bio-metric-card.tone-green { --_metric-accent: var(--tone-success-accent); --_metric-bg: var(--tone-success-bg); }
.bio-metric-card.tone-teal { --_metric-accent: var(--tone-teal-accent); --_metric-bg: var(--tone-teal-bg); }
.bio-metric-card.tone-amber { --_metric-accent: var(--tone-warning-accent); --_metric-bg: var(--tone-warning-bg); }
.bio-metric-card.tone-red { --_metric-accent: var(--tone-error-accent); --_metric-bg: var(--tone-error-bg); }
.bio-metric-card.tone-purple { --_metric-accent: var(--tone-purple-accent); --_metric-bg: var(--tone-purple-bg); }
.bio-metric-card.tone-slate { --_metric-accent: var(--tone-neutral-accent); --_metric-bg: var(--tone-neutral-bg); }

.bio-metric-label {
  font-size: 11.5px;
  color: var(--text-muted);
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.bio-metric-value {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.25;
  color: var(--text-strong);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.bio-metric-strip.is-compact .bio-metric-value {
  font-size: 16.5px;
}
.bio-metric-sub {
  font-size: 11px;
  color: var(--text-subtle);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
