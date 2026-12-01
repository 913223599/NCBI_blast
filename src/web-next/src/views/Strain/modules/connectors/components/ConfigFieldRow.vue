<script setup lang="ts">
/**
 * ConfigFieldRow - 单个动态连接器配置字段渲染组件
 * 统一处理文本、密码（脱敏隔离）、下拉框、布尔开关、长文本与本地路径选择。
 */
import type { ConfigFieldSchema } from '../../../../../bridge/domains/biobankConnectors'

defineProps<{
  field: ConfigFieldSchema
  modelValue: string | boolean | undefined
  secretValue?: string
  placeholderText: string
  hasElectronFileDialog: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: string | boolean): void
  (e: 'update:secretValue', value: string): void
  (e: 'browse', fieldKey: string): void
}>()

function onTextInput(event: Event): void {
  const target = event.target as HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement
  emit('update:modelValue', target.value)
}

function onSecretInput(event: Event): void {
  const target = event.target as HTMLInputElement
  emit('update:secretValue', target.value)
}

function onCheckboxChange(event: Event): void {
  const target = event.target as HTMLInputElement
  emit('update:modelValue', target.checked)
}
</script>

<template>
  <div class="field-group">
    <label :for="`cfg-${field.key}`" class="field-label">
      {{ field.label }}
      <span v-if="field.required" class="required-mark">*</span>
    </label>

    <template v-if="field.field_type === 'password'">
      <input
        :id="`cfg-${field.key}`"
        :value="secretValue ?? ''"
        type="password"
        class="wb-input"
        autocomplete="new-password"
        :placeholder="placeholderText"
        :data-testid="`config-field-${field.key}`"
        @input="onSecretInput"
      />
    </template>

    <template v-else-if="field.field_type === 'select'">
      <select
        :id="`cfg-${field.key}`"
        :value="String(modelValue ?? '')"
        class="wb-select"
        :data-testid="`config-field-${field.key}`"
        @change="onTextInput"
      >
        <option v-for="opt in field.options ?? []" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </option>
      </select>
    </template>

    <template v-else-if="field.field_type === 'boolean'">
      <label class="checkbox-label">
        <input
          :id="`cfg-${field.key}`"
          :checked="Boolean(modelValue)"
          type="checkbox"
          :data-testid="`config-field-${field.key}`"
          @change="onCheckboxChange"
        />
        <span>{{ field.help_text || field.label }}</span>
      </label>
    </template>

    <template v-else-if="field.field_type === 'textarea'">
      <textarea
        :id="`cfg-${field.key}`"
        :value="String(modelValue ?? '')"
        rows="4"
        class="wb-textarea"
        :placeholder="field.placeholder || ''"
        :data-testid="`config-field-${field.key}`"
        @input="onTextInput"
      ></textarea>
    </template>

    <template v-else-if="field.field_type === 'path'">
      <div class="path-input-row">
        <input
          :id="`cfg-${field.key}`"
          :value="String(modelValue ?? '')"
          type="text"
          class="wb-input path-text-input"
          :placeholder="field.placeholder || '请输入本地文件路径或目录'"
          :data-testid="`config-field-${field.key}`"
          @input="onTextInput"
        />
        <button
          v-if="hasElectronFileDialog"
          type="button"
          class="wb-btn-outline"
          :data-testid="`browse-path-${field.key}`"
          @click="emit('browse', field.key)"
        >
          浏览文件/目录
        </button>
      </div>
    </template>

    <template v-else>
      <input
        :id="`cfg-${field.key}`"
        :value="String(modelValue ?? '')"
        :type="field.field_type === 'url' ? 'url' : 'text'"
        class="wb-input"
        :placeholder="field.placeholder || ''"
        :data-testid="`config-field-${field.key}`"
        @input="onTextInput"
      />
    </template>

    <p v-if="field.help_text && field.field_type !== 'boolean'" class="field-help">
      {{ field.help_text }}
    </p>
  </div>
</template>

<style scoped>
.field-group {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field-label {
  font-size: 0.8rem;
  font-weight: 600;
  color: #334155;
}

.required-mark {
  color: #dc2626;
}

.field-help {
  margin: 0;
  font-size: 0.74rem;
  color: #64748b;
  line-height: 1.45;
}

.checkbox-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 0.82rem;
  color: #334155;
  cursor: pointer;
}

.path-input-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.path-text-input {
  flex: 1;
}
</style>
