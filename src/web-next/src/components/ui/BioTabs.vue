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
  border-bottom: 1px solid var(--border-color, #e2e8f0);
}
.bio-tabs-bar.size-sm .bio-tab-btn {
  padding: 5px 10px;
  font-size: 12px;
}
.bio-tablist {
  display: flex;
  align-items: center;
  gap: 4px;
  overflow-x: auto;
  overflow-y: hidden;
  min-width: 0;
  scrollbar-width: none;
  scroll-snap-type: inline proximity;
}
.bio-tablist::-webkit-scrollbar {
  display: none;
}
.bio-tab-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  border: none;
  background: transparent;
  padding: 8px 12px;
  font-size: 12.5px;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
  white-space: nowrap;
  scroll-snap-align: start;
  transition: color 0.15s, background-color 0.15s;
}
.bio-tab-btn:hover:not(:disabled) {
  color: #1e293b;
}
.bio-tab-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.bio-tabs-bar.variant-underline .bio-tab-btn[aria-selected='true'] {
  color: #2563eb;
}
.bio-tabs-bar.variant-underline .bio-tab-btn[aria-selected='true']::after {
  content: '';
  position: absolute;
  inset: auto 6px 0;
  border-block-end: 2.5px solid currentColor;
}
.bio-tabs-bar.variant-pill .bio-tab-btn {
  padding: 5px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
}
.bio-tabs-bar.variant-pill .bio-tab-btn[aria-selected='true'] {
  background: #0f766e;
  border-color: #0f766e;
  color: #ffffff;
}
.bio-tab-count {
  font-size: 11px;
  opacity: 0.85;
}
.bio-tabs-extra {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
</style>
