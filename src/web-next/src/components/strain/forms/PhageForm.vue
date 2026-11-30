<template>
  <div class="metadata-form-grid">
    <div class="form-group">
      <label>噬菌体效价</label>
      <div class="input-with-unit">
        <input
          data-testid="phage-titer-input"
          :value="displayTiter"
          @input="handleTiterInput(($event.target as HTMLInputElement).value)"
          class="text-input"
          placeholder="如：1x10^12"
        />
        <span class="unit">PFU/mL</span>
      </div>
    </div>

    <div class="form-group">
      <label>宿主菌株 (Host)</label>
      <input
        data-testid="phage-host-input"
        :value="readFormText(modelValue, 'hostStrain')"
        @input="updateField('hostStrain', ($event.target as HTMLInputElement).value)"
        class="text-input"
        placeholder="如：E. coli MG1655"
      />
    </div>

    <div class="form-group">
      <label>生活史类型</label>
      <select
        data-testid="phage-lifestyle-select"
        :value="normalizedLifestyle"
        @change="updateField('lifestyle', ($event.target as HTMLSelectElement).value)"
        class="text-input select-native"
      >
        <option value="">请选择类型</option>
        <option v-for="opt in LIFESTYLE_OPTIONS" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </option>
      </select>
    </div>

    <div class="form-group">
      <label>形态分类 (ICTV)</label>
      <select
        data-testid="phage-morphology-select"
        :value="normalizedMorphology"
        @change="updateField('morphology', ($event.target as HTMLSelectElement).value)"
        class="text-input select-native"
      >
        <option value="">请选择形态</option>
        <option v-for="opt in MORPHOLOGY_OPTIONS" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </option>
      </select>
    </div>

    <div class="form-group">
      <label>潜伏期</label>
      <div class="input-with-unit">
        <input
          data-testid="phage-latent-input"
          :value="readFormText(modelValue, 'latentPeriod')"
          @input="updateField('latentPeriod', ($event.target as HTMLInputElement).value)"
          class="text-input"
          placeholder="如：20"
        />
        <span class="unit">min</span>
      </div>
    </div>

    <div class="form-group">
      <label>平均裂解量</label>
      <div class="input-with-unit">
        <input
          data-testid="phage-burst-input"
          :value="readFormText(modelValue, 'burstSize')"
          @input="updateField('burstSize', ($event.target as HTMLInputElement).value)"
          class="text-input"
          placeholder="如：100"
        />
        <span class="unit">PFU/cell</span>
      </div>
    </div>

    <div class="form-group full-width">
      <label>宿主范围备注</label>
      <input
        data-testid="phage-hostrange-input"
        :value="readFormText(modelValue, 'hostRange')"
        @input="updateField('hostRange', ($event.target as HTMLInputElement).value)"
        class="text-input"
        placeholder="如：E. coli O157:H7, K-12"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import {
  readFormText,
  type StrainMetadataFieldValue,
  type StrainMetadataFormModel,
} from './formTypes'

const LIFESTYLE_OPTIONS = [
  { value: 'Lytic', label: '烈性 (Lytic)' },
  { value: 'Temperate', label: '温和 (Temperate)' },
  { value: 'Uncertain', label: '不确定 (Uncertain)' },
  { value: 'Unknown', label: '未知 (Unknown)' },
] as const

const MORPHOLOGY_OPTIONS = [
  { value: 'Myovirus', label: 'Myovirus (肌尾型)' },
  { value: 'Siphovirus', label: 'Siphovirus (长尾型)' },
  { value: 'Podovirus', label: 'Podovirus (短尾型)' },
  { value: 'Filamentous', label: 'Filamentous (丝状)' },
  { value: 'Icosahedral', label: 'Icosahedral (二十面体)' },
  { value: 'Pleomorphic', label: 'Pleomorphic (多形性)' },
  { value: 'Other', label: 'Other (其他)' },
] as const

const LEGACY_MORPHOLOGY_MAP: Record<string, string> = {
  myoviridae: 'Myovirus',
  siphoviridae: 'Siphovirus',
  podoviridae: 'Podovirus',
  myovirus: 'Myovirus',
  siphovirus: 'Siphovirus',
  podovirus: 'Podovirus',
  filamentous: 'Filamentous',
  icosahedral: 'Icosahedral',
  pleomorphic: 'Pleomorphic',
  other: 'Other',
}

const LEGACY_LIFESTYLE_MAP: Record<string, string> = {
  virulent: 'Lytic',
  lytic: 'Lytic',
  temperate: 'Temperate',
  uncertain: 'Uncertain',
  unknown: 'Unknown',
}

function normalizeLifestyleValue(raw: string): string {
  const trimmed = raw.trim()
  if (!trimmed) return ''
  return LEGACY_LIFESTYLE_MAP[trimmed.toLowerCase()] || trimmed
}

function normalizeMorphologyValue(raw: string): string {
  const trimmed = raw.trim()
  if (!trimmed) return ''
  return LEGACY_MORPHOLOGY_MAP[trimmed.toLowerCase()] || 'Other'
}

const props = defineProps<{
  modelValue: StrainMetadataFormModel
}>()

const emit = defineEmits(['update:modelValue'])

const displayTiter = computed(() => {
  return readFormText(props.modelValue, 'titer') || readFormText(props.modelValue, 'potency')
})

const normalizedLifestyle = computed(() => {
  return normalizeLifestyleValue(readFormText(props.modelValue, 'lifestyle'))
})

const normalizedMorphology = computed(() => {
  return normalizeMorphologyValue(readFormText(props.modelValue, 'morphology'))
})

function updateField(key: string, value: StrainMetadataFieldValue) {
  emit('update:modelValue', { ...props.modelValue, [key]: value })
}

function handleTiterInput(val: string) {
  const next: StrainMetadataFormModel = { ...props.modelValue, titer: val, titerUnit: 'PFU/mL' }
  if ('potency' in next) {
    delete next.potency
  }
  emit('update:modelValue', next)
}

function syncNormalizedLegacyFields(): void {
  const rawLifestyle = readFormText(props.modelValue, 'lifestyle')
  const mappedLifestyle = normalizeLifestyleValue(rawLifestyle)
  const rawMorph = readFormText(props.modelValue, 'morphology')
  const mappedMorph = normalizeMorphologyValue(rawMorph)
  const rawPotency = readFormText(props.modelValue, 'potency')
  const rawTiter = readFormText(props.modelValue, 'titer')

  const next: StrainMetadataFormModel = { ...props.modelValue }
  let changed = false

  if (rawLifestyle && mappedLifestyle !== rawLifestyle) {
    next.lifestyle = mappedLifestyle
    changed = true
  }
  if (rawMorph && mappedMorph !== rawMorph) {
    next.morphology = mappedMorph
    changed = true
  }
  if (!rawTiter && rawPotency) {
    next.titer = rawPotency
    next.titerUnit = 'PFU/mL'
    changed = true
  }
  if (changed) {
    emit('update:modelValue', next)
  }
}

onMounted(() => {
  syncNormalizedLegacyFields()
})

// 读取旧记录时自动将历史词表（Virulent / *viridae / potency）规范化回写
watch(
  () => [props.modelValue.lifestyle, props.modelValue.morphology, props.modelValue.potency, props.modelValue.titer],
  () => {
    syncNormalizedLegacyFields()
  }
)
</script>

<style scoped>
.metadata-form-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px;
}
.form-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.form-group.full-width {
  grid-column: span 2;
}
.form-group label {
  font-size: 0.75rem;
  font-weight: 600;
  color: #64748b;
}
.text-input {
  padding: 8px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 0.85rem;
  width: 100%;
  background: white;
  box-sizing: border-box;
}
.select-native {
  cursor: pointer;
}
.input-with-unit {
  display: flex;
  align-items: center;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: white;
  overflow: hidden;
}
.input-with-unit .text-input {
  border: none;
  border-radius: 0;
  flex: 1;
  min-width: 0;
}
.input-with-unit .text-input:focus {
  outline: none;
}
.input-with-unit .unit {
  background: #f8fafc;
  padding: 8px 12px;
  border-left: 1px solid #e2e8f0;
  color: #64748b;
  font-size: 0.8rem;
  font-weight: 600;
  white-space: nowrap;
}
</style>
