<script setup lang="ts">
/**
 * EditFreezerDialog - 编辑冰箱信息弹窗（复用 BioDialog 原生 <dialog> 底座）
 */
import { computed, ref } from 'vue'
import { useAppStore } from '../../stores/app'
import { useStrainStore, type Freezer } from '../../stores/strain'
import AppIcon from '../common/AppIcon.vue'
import { BioDialog } from '../ui'

const props = defineProps<{
  freezer: Freezer
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'updated'): void
}>()

const strain = useStrainStore()
const appStore = useAppStore()

const form = ref({
  name: props.freezer.name,
  model: props.freezer.model,
  location: props.freezer.location,
})

const canSubmit = computed(() => form.value.name.trim().length > 0)

function handleConfirm(): void {
  if (!canSubmit.value) return
  strain.updateFreezer(props.freezer.id, {
    name: form.value.name.trim(),
    model: form.value.model.trim() || '未指定',
    location: form.value.location.trim() || '未指定',
  })
  appStore.showNotification(`已更新冰箱“${form.value.name}”`, 'success')
  emit('updated')
  emit('close')
}
</script>

<template>
  <BioDialog :open="true" size="sm" @close="emit('close')">
    <template #header>
      <div class="header-left">
        <div class="icon-wrapper"><AppIcon name="edit" :size="20" /></div>
        <div>
          <h1 class="dialog-title">编辑冰箱信息</h1>
          <p class="dialog-subtitle">修改冰箱名称、型号和存取位置</p>
        </div>
      </div>
    </template>

    <div class="form-section">
      <h4 class="section-label">基本信息</h4>

      <div class="form-group">
        <label>冰箱名称 <span class="required">*</span></label>
        <input
          v-model="form.name"
          class="text-input"
          placeholder="例如：A区-01号冰箱"
          maxlength="50"
        />
      </div>

      <div class="form-row">
        <div class="form-group">
          <label>型号</label>
          <input v-model="form.model" class="text-input" placeholder="例如：Thermo U57" />
        </div>
        <div class="form-group">
          <label>位置</label>
          <input v-model="form.location" class="text-input" placeholder="例如：实验室A区" />
        </div>
      </div>
    </div>

    <div class="form-section info-section">
      <h4 class="section-label">内部结构（只读）</h4>
      <div class="structure-info">
        <p>该冰箱包含：<strong>{{ freezer.shelves.length }} 层</strong> 基准结构。</p>
        <p class="info-hint">
          内部层级结构（层/柜/抽屉）目前不支持直接在此修改，如需调整请在管理面板操作或重新添加。
        </p>
      </div>
    </div>

    <template #footer>
      <button type="button" class="btn-cancel" @click="emit('close')">取消</button>
      <button type="button" class="btn-confirm" :disabled="!canSubmit" @click="handleConfirm">
        保存修改
      </button>
    </template>
  </BioDialog>
</template>

<style scoped>
.header-left {
  display: flex;
  align-items: center;
  gap: 12px;
}
.icon-wrapper {
  width: 38px;
  height: 38px;
  background: linear-gradient(135deg, #fef3c7, #fde68a);
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  color: #b45309;
}
.dialog-title {
  font-size: 1rem;
  font-weight: 800;
  color: #0f172a;
  margin: 0 0 2px;
}
.dialog-subtitle {
  font-size: 0.75rem;
  color: #64748b;
  margin: 0;
}
.form-section {
  margin-bottom: 18px;
}
.section-label {
  font-size: 0.8rem;
  font-weight: 700;
  color: #64748b;
  margin: 0 0 12px;
}
.form-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 14px;
  min-width: 0;
}
.form-group label {
  font-size: 0.8rem;
  font-weight: 600;
  color: #475569;
}
.required { color: #dc2626; }
.text-input {
  width: 100%;
  min-width: 0;
  padding: 9px 11px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  font-size: 0.88rem;
  box-sizing: border-box;
}
.text-input:focus {
  outline: none;
  border-color: #2563eb;
}
.form-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.info-section {
  background: #f8fafc;
  border-radius: 10px;
  padding: 14px;
  border: 1px solid #e2e8f0;
  margin-bottom: 0;
}
.structure-info p {
  margin: 0 0 6px;
  font-size: 0.86rem;
  color: #475569;
}
.info-hint {
  font-size: 0.78rem !important;
  color: #94a3b8 !important;
  margin: 8px 0 0 !important;
  line-height: 1.5;
}
.btn-cancel,
.btn-confirm {
  padding: 8px 18px;
  border-radius: 8px;
  font-size: 0.86rem;
  font-weight: 600;
  cursor: pointer;
}
.btn-cancel {
  border: 1px solid #e2e8f0;
  color: #64748b;
  background: white;
}
.btn-cancel:hover { background: #f1f5f9; }
.btn-confirm {
  border: none;
  color: white;
  background: #2563eb;
}
.btn-confirm:hover:not(:disabled) { background: #1d4ed8; }
.btn-confirm:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
