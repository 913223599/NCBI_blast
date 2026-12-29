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
  background: var(--bg-card, #ffffff);
  border: 1px solid var(--border-color, #e2e8f0);
  border-left: 3px solid #2563eb;
  border-radius: var(--radius-md, 8px);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  text-align: left;
  min-width: 0;
  box-sizing: border-box;
}
.bio-metric-head {
  display: flex;
  align-items: center;
  gap: 6px;
}
.bio-metric-strip.is-compact .bio-metric-card {
  padding: 8px 10px;
}
.bio-metric-card.is-clickable {
  cursor: pointer;
  transition: border-color 0.15s, background-color 0.15s, box-shadow 0.15s;
}
.bio-metric-card.is-clickable:hover {
  border-color: #93c5fd;
  background: #fafcff;
}
.bio-metric-card.is-active {
  background: #eff6ff;
  box-shadow: 0 0 0 1px #2563eb inset;
}

.bio-metric-card.tone-blue { border-left-color: #2563eb; }
.bio-metric-card.tone-green { border-left-color: #16a34a; }
.bio-metric-card.tone-teal { border-left-color: #0d9488; }
.bio-metric-card.tone-amber { border-left-color: #d97706; }
.bio-metric-card.tone-red { border-left-color: #dc2626; }
.bio-metric-card.tone-purple { border-left-color: #7c3aed; }
.bio-metric-card.tone-slate { border-left-color: #64748b; }

.bio-metric-label {
  font-size: 11px;
  color: #64748b;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.bio-metric-value {
  font-size: 19px;
  line-height: 1.25;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.bio-metric-strip.is-compact .bio-metric-value {
  font-size: 16px;
}
.bio-metric-sub {
  font-size: 10.5px;
  color: #94a3b8;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
