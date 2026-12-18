<template>
  <div class="metadata-form-grid">
    <div class="form-group">
      <label>入库效价</label>
      <div class="input-with-unit">
        <input
          data-testid="phage-titer-input"
          :value="displayTiter"
          @input="handleTiterInput(($event.target as HTMLInputElement).value)"
          class="text-input"
          placeholder="如：1x10^11"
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

    <div class="form-group">
      <label>噬菌体原始编号</label>
      <input
        data-testid="phage-original-code-input"
        :value="readFormText(modelValue, 'phageOriginalCode')"
        @input="updateField('phageOriginalCode', ($event.target as HTMLInputElement).value)"
        class="text-input"
        placeholder="如：HP001"
      />
    </div>

    <div class="form-group">
      <label>初始宿主菌编号</label>
      <input
        data-testid="phage-initial-host-input"
        :value="readFormText(modelValue, 'initialHostCode')"
        @input="updateField('initialHostCode', ($event.target as HTMLInputElement).value)"
        class="text-input"
        placeholder="如：HJBV0001"
      />
    </div>

    <div class="form-group">
      <label>最适宿主菌编号</label>
      <input
        data-testid="phage-optimal-host-input"
        :value="readFormText(modelValue, 'optimalHostCode')"
        @input="updateField('optimalHostCode', ($event.target as HTMLInputElement).value)"
        class="text-input"
        placeholder="如：HJBV0005"
      />
    </div>

    <div class="form-group">
      <label>最适扩增温度</label>
      <div class="input-with-unit">
        <input
          data-testid="phage-growth-temp-input"
          :value="readFormText(modelValue, 'growthTemp')"
          @input="updateField('growthTemp', ($event.target as HTMLInputElement).value)"
          class="text-input"
          placeholder="如：36"
        />
        <span class="unit">°C</span>
      </div>
    </div>

    <div class="form-group">
      <label>最高扩增效价</label>
      <div class="input-with-unit">
        <input
          data-testid="phage-max-titer-input"
          :value="readFormText(modelValue, 'maxTiter')"
          @input="updateField('maxTiter', ($event.target as HTMLInputElement).value)"
          class="text-input"
          placeholder="如：8.5e11"
        />
        <span class="unit">PFU/mL</span>
      </div>
    </div>

    <div class="form-group">
      <label>最适培养基条件</label>
      <input
        data-testid="phage-optimal-medium-input"
        :value="readFormText(modelValue, 'optimalMedium')"
        @input="updateField('optimalMedium', ($event.target as HTMLInputElement).value)"
        class="text-input"
        placeholder="如：2XLBS+0.1mol CaCl"
      />
    </div>

    <div class="form-group">
      <label>是否有解聚环</label>
      <select
        data-testid="phage-depolymerase-select"
        :value="readFormText(modelValue, 'hasDepolymeraseHalo')"
        @change="updateField('hasDepolymeraseHalo', ($event.target as HTMLSelectElement).value)"
        class="text-input select-native"
      >
        <option value="">未填写</option>
        <option value="是">是</option>
        <option value="否">否</option>
        <option value="-">-</option>
      </select>
    </div>

    <div class="form-group">
      <label>是否为基础方</label>
      <select
        data-testid="phage-base-formula-select"
        :value="readFormText(modelValue, 'isBaseFormula')"
        @change="updateField('isBaseFormula', ($event.target as HTMLSelectElement).value)"
        class="text-input select-native"
      >
        <option value="">未填写</option>
        <option value="是">是</option>
        <option value="否">否</option>
        <option value="-">-</option>
      </select>
    </div>

    <div class="form-group">
      <label>是否验证</label>
      <select
        data-testid="phage-verified-select"
        :value="readFormText(modelValue, 'isVerified')"
        @change="updateField('isVerified', ($event.target as HTMLSelectElement).value)"
        class="text-input select-native"
      >
        <option value="">未填写</option>
        <option value="是">是</option>
        <option value="否">否</option>
        <option value="-">-</option>
      </select>
    </div>

    <div class="form-group">
      <label>是否测序</label>
      <select
        data-testid="phage-sequenced-select"
        :value="readFormText(modelValue, 'isSequenced')"
        @change="updateField('isSequenced', ($event.target as HTMLSelectElement).value)"
        class="text-input select-native"
      >
        <option value="">未填写</option>
        <option value="是">是</option>
        <option value="否">否</option>
        <option value="-">-</option>
      </select>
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
  烈性: 'Lytic',
  temperate: 'Temperate',
  温和: 'Temperate',
  溶原: 'Temperate',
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
  return (
    readFormText(props.modelValue, 'storageTiter') ||
    readFormText(props.modelValue, 'titer') ||
    readFormText(props.modelValue, 'potency')
  )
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
  const next: StrainMetadataFormModel = {
    ...props.modelValue,
    storageTiter: val,
    titer: val,
    titerUnit: 'PFU/mL',
  }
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
  const rawStorageTiter = readFormText(props.modelValue, 'storageTiter')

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
  if (!rawStorageTiter && (rawTiter || rawPotency)) {
    next.storageTiter = rawTiter || rawPotency
    next.titerUnit = 'PFU/mL'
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
