<script setup lang="ts">
/**
 * BioTabs - 遵循 Modern Web Guidance 的无障碍单行标签页导航条
 * 特性：
 * - role="tablist" + <button type="button" role="tab" :aria-selected>
 * - 单行水平滚动作溢出兜底，不折行；选中态以伪元素 border-block-end 渲染，兼容高对比模式且无尺寸抖动
 */
export interface BioTabItem {
  value: string
  label: string
  count?: number
  testId?: string
  disabled?: boolean
}

withDefaults(
  defineProps<{
    modelValue: string
    items: BioTabItem[]
    ariaLabel?: string
    variant?: 'underline' | 'pill'
    size?: 'sm' | 'md'
    tabClass?: string
  }>(),
  {
    ariaLabel: '选项切换',
    variant: 'underline',
    size: 'md',
    tabClass: '',
  }
)

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
  (e: 'change', value: string): void
}>()

function selectTab(item: BioTabItem): void {
  if (item.disabled) return
  emit('update:modelValue', item.value)
  emit('change', item.value)
}
</script>

<template>
  <div class="bio-tabs-bar" :class="[`variant-${variant}`, `size-${size}`]">
    <div class="bio-tablist" role="tablist" :aria-label="ariaLabel">
      <button
        v-for="item in items"
        :key="item.value"
        type="button"
        role="tab"
        :data-testid="item.testId"
        class="bio-tab-btn"
        :class="[tabClass, { active: modelValue === item.value }]"
        :aria-selected="modelValue === item.value ? 'true' : 'false'"
        :disabled="item.disabled"
        @click="selectTab(item)"
      >
        <span class="bio-tab-label">{{ item.label }}</span>
        <span v-if="typeof item.count === 'number'" class="bio-tab-count">({{ item.count }})</span>
      </button>
    </div>
    <div v-if="$slots.extra" class="bio-tabs-extra">
      <slot name="extra" />
    </div>
  </div>
</template>

<style scoped>
.bio-tabs-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  width: 100%;
  box-sizing: border-box;
}
.bio-tabs-bar.variant-underline {
  border-bottom: 1px solid var(--border-color);
}
.bio-tablist {
  display: flex;
  align-items: center;
  gap: 2px;
  overflow-x: auto;
  overflow-y: hidden;
  min-width: 0;
  scrollbar-width: none;
  scroll-snap-type: inline proximity;
}
.bio-tablist::-webkit-scrollbar {
  display: none;
}
.bio-tabs-bar.variant-pill .bio-tablist {
  display: inline-flex;
  max-width: 100%;
  padding: 3px;
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  gap: 2px;
}
.bio-tab-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: none;
  border: none;
  background: transparent;
  padding: 8px 13px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-muted);
  cursor: pointer;
  white-space: nowrap;
  scroll-snap-align: start;
  transition: color var(--bio-transition-fast), background-color var(--bio-transition-fast), box-shadow var(--bio-transition-fast);
}
.bio-tabs-bar.size-sm .bio-tab-btn {
  padding: 5px 10px;
  font-size: 12px;
}
.bio-tab-btn:hover:not(:disabled) {
  color: var(--text-primary);
}
.bio-tab-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.bio-tabs-bar.variant-underline .bio-tab-btn {
  border-radius: var(--radius-sm) var(--radius-sm) 0 0;
}
.bio-tabs-bar.variant-underline .bio-tab-btn:hover:not(:disabled):not([aria-selected='true']) {
  background: var(--bg-surface);
}
.bio-tabs-bar.variant-underline .bio-tab-btn[aria-selected='true'] {
  color: var(--accent-blue);
}
.bio-tabs-bar.variant-underline .bio-tab-btn[aria-selected='true']::after {
  content: '';
  position: absolute;
  inset: auto 8px 0;
  border-block-end: 2.5px solid currentColor;
  border-radius: 2px 2px 0 0;
}
.bio-tabs-bar.variant-pill .bio-tab-btn {
  padding: 5px 11px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
}
.bio-tabs-bar.size-sm.variant-pill .bio-tab-btn {
  padding: 4px 9px;
  font-size: 11.5px;
}
.bio-tabs-bar.variant-pill .bio-tab-btn:hover:not(:disabled):not([aria-selected='true']) {
  color: var(--text-strong);
  background: rgba(255, 255, 255, 0.55);
}
.bio-tabs-bar.variant-pill .bio-tab-btn[aria-selected='true'] {
  background: var(--bg-card);
  border-color: var(--border-color);
  color: var(--accent-blue);
  box-shadow: var(--shadow-xs);
}
.bio-tab-count {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  opacity: 0.78;
}
.bio-tabs-bar .bio-tab-btn[aria-selected='true'] .bio-tab-count {
  opacity: 0.92;
}
.bio-tabs-extra {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
</style>
