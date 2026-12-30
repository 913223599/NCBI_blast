<script setup lang="ts">
/**
 * CopyAboveButton - 通用轻量「同上」快速填充按钮
 * 可在任意表格单元格或表单字段旁复用，显式 type="button" 防误触表单提交。
 */
withDefaults(
  defineProps<{
    label?: string
    title?: string
    disabled?: boolean
  }>(),
  {
    label: '同上',
    title: '沿用上方最近一条有效值',
    disabled: false,
  }
)

const emit = defineEmits<{
  (e: 'click'): void
}>()
</script>

<template>
  <button
    type="button"
    class="copy-above-btn"
    :title="title"
    :aria-label="label"
    :disabled="disabled"
    @click="emit('click')"
  >
    {{ label }}
  </button>
</template>

<style scoped>
.copy-above-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  height: 24px;
  padding: 0 6px;
  border: 1px solid var(--border-strong);
  border-radius: 5px;
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.copy-above-btn:hover:not(:disabled) {
  background: var(--accent-blue-soft);
  border-color: var(--bio-blue-300);
  color: var(--accent-blue-hover);
}

.copy-above-btn:focus-visible {
  outline: 2px solid var(--accent-blue);
  outline-offset: 1px;
}

.copy-above-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
