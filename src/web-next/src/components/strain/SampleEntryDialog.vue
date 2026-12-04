<template>
  <div class="dialog-overlay" @click.self="emit('close')">
    <div class="dialog-content">
      <!-- 1. 头部 -->
      <div class="dialog-header">
        <div class="header-left">
          <div class="icon-wrapper">
            <AppIcon :name="resolveSampleTypeIcon(form.sampleType)" :size="22" />
          </div>
          <div>
            <h3 class="dialog-title">{{ t('strain.dialog.entry_title') }}</h3>
            <p class="dialog-subtitle">{{ positionPath }}</p>
          </div>
        </div>
        <button type="button" class="close-btn" @click="emit('close')"><svg width="14" height="14" viewBox="0 0 24 24"
            fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"
            aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg></button>
      </div>

      <div class="dialog-body">
        <div class="dialog-layout">
          <!-- 2. 左侧：基础与位置信息 (组合模式) -->
          <div class="layout-left">
            <SamplePositionBanner :path="positionPath" :label="positionLabel" />

            <!-- 菌株编号 -->
            <div class="form-section">
              <h4 class="section-label">{{ t('strain.label.code') }}</h4>
              <div class="form-group">
                <label>{{ form.sampleType === 'Phage' ? '噬菌体编号' : '菌株编号' }}</label>
                <input
                  v-model="form.sampleCode"
                  data-testid="entry-sample-code-input"
                  class="text-input"
                  :placeholder="form.sampleType === 'Phage' ? '如 HJPV0001 或自定义编号' : '如 HJBV0001 或自定义编号'"
                />
              </div>
            </div>

            <!-- 样本核心标识 -->
            <div class="form-section">
              <h4 class="section-label">样本核心信息</h4>
              <div class="form-group required">
                <label>{{ t('strain.label.name') }} <span class="required-mark">*</span></label>
                <input
                  v-model="form.name"
                  data-testid="entry-name-input"
                  class="text-input"
                  :placeholder="t('strain.placeholder.name')"
                />
              </div>

              <div class="form-row">
                <div class="form-group required">
                  <label>{{ t('strain.label.type') }} <span class="required-mark">*</span></label>
                  <select
                    v-model="form.sampleType"
                    data-testid="entry-sample-type-select"
                    class="text-input"
                  >
                    <option value="">请选择样本类型...</option>
                    <option
                      v-for="opt in SAMPLE_TYPE_OPTIONS"
                      :key="opt.value"
                      :value="opt.value"
                    >
                      {{ opt.label }}
                    </option>
                  </select>
                </div>
                <div class="form-group">
                  <label>{{ t('strain.label.seq_type') }}</label>
                  <div class="custom-select" @click.stop="toggleDropdown('sequenceType')">
                    <div class="select-trigger">
                      {{ getSequenceTypeLabel() }}
                      <span class="arrow">▾</span>
                    </div>
                    <div v-if="openDropdown === 'sequenceType'" class="select-dropdown">
                      <div v-for="opt in SEQUENCE_TYPE_OPTIONS" :key="opt.value" class="select-option"
                        @click.stop="handleDropdownSelect('sequenceType', opt.value)">
                        {{ opt.label }}
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <div class="form-row">
                <div class="form-group">
                  <label>{{ t('strain.label.original_code') }}</label>
                  <input
                    v-model="form.strain"
                    data-testid="entry-original-code-input"
                    class="text-input"
                    :placeholder="t('strain.placeholder.original_code')"
                  />
                </div>
                <div class="form-group">
                  <label>{{ t('strain.label.accession') }}</label>
                  <input
                    v-model="form.accession"
                    data-testid="entry-accession-input"
                    class="text-input"
                    :placeholder="t('strain.placeholder.accession')"
                  />
                </div>
              </div>

              <div class="form-group">
                <label>{{ t('strain.label.species') }}</label>
                <input
                  v-model="form.species"
                  data-testid="entry-species-input"
                  class="text-input"
                  placeholder="如 溶藻弧菌 / Aeromonas veronii"
                />
              </div>
            </div>

            <div class="form-section">
              <h4 class="section-label">来源与采集</h4>
              <div class="form-row">
                <div class="form-group">
                  <label>{{ t('strain.label.country') }}</label>
                  <input
                    v-model="form.country"
                    data-testid="entry-country-input"
                    class="text-input"
                    :placeholder="t('strain.placeholder.country')"
                  />
                </div>
                <div class="form-group">
                  <label>{{ t('strain.label.source') }}</label>
                  <input
                    v-model="form.source"
                    data-testid="entry-source-input"
                    class="text-input"
                    :placeholder="t('strain.placeholder.source')"
                  />
                </div>
              </div>
              <div class="form-row">
                <div v-if="form.sampleType !== 'Phage'" class="form-group">
                  <label>{{ t('strain.label.host_only') }}</label>
                  <input
                    v-model="form.host"
                    data-testid="common-host-input"
                    class="text-input"
                    :placeholder="t('strain.placeholder.host')"
                  />
                </div>
                <div class="form-group">
                  <label>{{ t('strain.label.storage_date') }}</label>
                  <input v-model="form.collectionDate" class="text-input" type="date" />
                </div>
              </div>
            </div>
          </div>

          <!-- 3. 右侧：动态业务表单 (策略模式) -->
          <div class="layout-right">
            <div v-if="!form.sampleType" class="empty-state-panel">
              <div class="empty-icon">
                <AppIcon name="storage-grid" :size="40" />
              </div>
              <h3>暂无扩展属性</h3>
              <p>请先在左侧选择样本类型</p>
            </div>

            <template v-else>
              <div class="form-section">
                <div class="section-header-flex">
                  <h4 class="section-label">扩展属性</h4>
                </div>
                <div class="metadata-container">
                  <BaseMetadataForm v-model="form.metadata" />
                  <div class="divider"></div>
                  <div class="dynamic-metadata-area">
                    <component :is="getDynamicForm()" v-model="form.metadata" />
                  </div>
                </div>
              </div>

              <!-- 4. 序列录入子模块 (已拆分) -->
              <SequenceEntryPanel v-model="form.sequence" v-model:sync-enabled="syncToGeneDB"
                v-model:gene-seq-type="geneInfo.seqType" v-model:gene-title="geneInfo.title" />
            </template>
          </div>
        </div>
      </div>

      <!-- 5. 底部按钮与分装控制 -->
      <div class="dialog-footer">
        <div class="aliquot-control" v-if="canSubmit && (!selectedPositions || selectedPositions.length <= 1)">
          <label>分装管数：</label>
          <div class="number-input">
            <button type="button" @click="aliquotCount > 1 && aliquotCount--" class="num-btn">-</button>
            <input v-model.number="aliquotCount" type="number" class="num-text" />
            <button type="button" @click="aliquotCount < 100 && aliquotCount++" class="num-btn">+</button>
          </div>
        </div>
        <div class="batch-hint" v-else-if="selectedPositions && selectedPositions.length > 1">
          已选中 <strong>{{ selectedPositions.length }}</strong> 个孔位批量录入
        </div>
        <div class="footer-actions">
          <label class="inline-print-check">
            <input v-model="printAfterSave" type="checkbox" data-testid="entry-print-after-save" />
            <span>入库后立即打印标签</span>
          </label>
          <button type="button" class="btn-cancel" @click="emit('close')">取消</button>
          <button type="button" class="btn-confirm" @click="handleConfirm" :disabled="!canSubmit">确认录入</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { useI18n } from '../../locales'
import { useStrainStore, type SampleCategory } from '../../stores/strain'
import { normalizeSampleType, pickDefaultLabelTemplateId } from '../../stores/strain/sampleTypeUtils'
import { useAppStore } from '../../stores/app'
import { useSequenceStore } from '../../stores/sequence'
import { strainRecordsToLabelRecords } from '../../views/Strain/modules/labelPrint/engine/recordMapper'
import { SAMPLE_TYPE_OPTIONS } from './detail/useSampleDetail'

// 子组件
import AppIcon, { resolveSampleTypeIcon } from '../common/AppIcon.vue'
import SamplePositionBanner from './SamplePositionBanner.vue'
import SequenceEntryPanel from './SequenceEntryPanel.vue'
import BaseMetadataForm from './forms/BaseMetadataForm.vue'
import MicrobeForm from './forms/MicrobeForm.vue'
import GeneticForm from './forms/GeneticForm.vue'
import VirusForm from './forms/VirusForm.vue'
import ProteinForm from './forms/ProteinForm.vue'
import CellForm from './forms/CellForm.vue'
import PhageForm from './forms/PhageForm.vue'

interface Props {
  freezerId?: string
  shelfId?: string
  cabinetId?: string
  drawerId?: string
  boxId?: string
  position?: string
  selectedPositions?: string[]
  logicalMode?: boolean
  defaultSampleType?: SampleCategory
}
const props = defineProps<Props>()
const emit = defineEmits(['close', 'saved'])

const { t } = useI18n()
const strain = useStrainStore()
const appStore = useAppStore()
const sequenceStore = useSequenceStore()

// 必须定义在任何顶层调用 resolveCodeCategory 的代码之前，避免 const 暂时性死区
const SAMPLE_TYPE_TO_CODE_CATEGORY: Record<string, string> = {
  Bacteria: 'B',
  Phage: 'P',
  Virus: 'V',
  Fungi: 'F',
  Archaea: 'A',
  Plasmid: 'L',
  GenomicDNA: 'D',
  RNA: 'R',
  Protein: 'T',
  CellLine: 'C',
  CompetentCell: 'C',
}

function resolveCodeCategory(sampleType: string): string {
  return SAMPLE_TYPE_TO_CODE_CATEGORY[sampleType] || ''
}

const todayStr = new Date().toISOString().split('T')[0] || ''
const initialSampleType = props.defaultSampleType ? normalizeSampleType(props.defaultSampleType) : ('' as SampleCategory | '')
const form = ref({
  name: '', accession: '', species: '', strain: '', sampleType: initialSampleType,
  sequenceType: 'DNA' as 'DNA' | 'RNA' | 'Protein', sequence: '', source: '', host: '', country: '', collectionDate: todayStr,
  sampleCode: '', codeSource: '-', codeCategory: initialSampleType ? resolveCodeCategory(initialSampleType) : '', codeGenus: '', codeSpecies: '', codePassage: 0, codeSerial: 0,
  metadata: { storageDate: todayStr, biosafetyLevel: 'BSL-1' } as Record<string, unknown>
})

const aliquotCount = ref(1); const syncToGeneDB = ref(false); const geneInfo = ref({ seqType: '16S', title: '' })
const printAfterSave = ref(false)
const openDropdown = ref<string | null>(null)

// 常量定义
const SEQUENCE_TYPE_OPTIONS = [
  { value: 'DNA', label: 'DNA (核酸)' },
  { value: 'RNA', label: 'RNA (核酸)' },
  { value: 'Protein', label: 'Protein (蛋白)' },
] as const

function parseSampleCodeSegments(sampleCode: string): { codeGenus: string; codeSerial: number } {
  const match = /^([A-Z]{4}|ZJ)(\d{3,6})$/i.exec(sampleCode.trim())
  if (!match) {
    return { codeGenus: '', codeSerial: 0 }
  }
  return {
    codeGenus: (match[1] || '').toUpperCase(),
    codeSerial: parseInt(match[2] || '0', 10) || 0,
  }
}

// 逻辑计算
const isLogicalEntry = computed(() => {
  return Boolean(props.logicalMode || !props.freezerId || !props.boxId || !props.position)
})

const positionPath = computed(() => {
  if (isLogicalEntry.value) return '未分配冻存盒'
  const f = strain.freezers.find(f => f.id === props.freezerId); if (!f) return ''
  const s = f.shelves.find(s => s.id === props.shelfId); const b = s?.cabinets.find(c => c.id === props.cabinetId)?.drawers.find(d => d.id === props.drawerId)?.boxes.find(b => b.id === props.boxId)
  return `${f.name} → ${s?.name} → ... → ${b?.name}`
})
const positionLabel = computed(() => {
  return isLogicalEntry.value ? '位置：暂未分配盒位' : `位置：${props.position}`
})
const canSubmit = computed(() => form.value.name.trim().length > 0 && form.value.sampleType !== '')

watch(
  () => form.value.sampleType,
  (newType) => {
    form.value.codeCategory = resolveCodeCategory(newType)
    if (newType === 'Phage') {
      const nextMeta: Record<string, unknown> = {
        ...form.value.metadata,
        titerUnit: 'PFU/mL',
      }
      if (!nextMeta.hostStrain && form.value.host) {
        nextMeta.hostStrain = form.value.host
      }
      form.value.metadata = nextMeta
      if (nextMeta.hostStrain) {
        form.value.host = String(nextMeta.hostStrain)
      }
    } else if (newType === 'Virus') {
      form.value.metadata = {
        ...form.value.metadata,
        titerUnit: 'TCID50/mL',
      }
    }
  }
)

watch(
  () => form.value.metadata.hostStrain,
  (newHost) => {
    if (form.value.sampleType === 'Phage') {
      form.value.host = typeof newHost === 'string' ? newHost : String(newHost ?? '')
    }
  }
)

onMounted(() => {
  if (strain.pendingBlastDraft) {
    const draft = strain.consumePendingBlastDraft()
    if (!draft) return

    const speciesText = String(draft.species || '').trim()
    const lowerSpecies = speciesText.toLowerCase()
    let detectedType: SampleCategory = 'Bacteria'
    if (lowerSpecies.includes('phage')) {
      detectedType = 'Phage'
    } else if (lowerSpecies.includes('virus')) {
      detectedType = 'Virus'
    }

    const draftName = typeof draft.name === 'string' ? draft.name.trim() : ''
    const resolvedName = draftName || speciesText || String(draft.accession || '').trim()

    Object.assign(form.value, {
      species: speciesText,
      name: resolvedName,
      accession: String(draft.accession || ''),
      strain: String(draft.strain || ''),
      sequence: String(draft.sequence || ''),
      sampleType: detectedType,
      codeCategory: resolveCodeCategory(detectedType),
      metadata: {
        ...form.value.metadata,
        ...(draft.metadata || {}),
      }
    })

    if (form.value.sequence) {
      syncToGeneDB.value = true
      geneInfo.value.title = speciesText ? `${speciesText}_16S` : resolvedName
    }
  }
})

function getDynamicForm() {
  const type = form.value.sampleType
  if (['Bacteria', 'Fungi', 'Archaea'].includes(type)) return MicrobeForm
  if (type === 'Phage') return PhageForm
  if (['Plasmid', 'GenomicDNA', 'RNA'].includes(type)) return GeneticForm
  if (type === 'Virus') return VirusForm
  if (type === 'Protein') return ProteinForm
  if (['CellLine', 'CompetentCell'].includes(type)) return CellForm
  return null
}

async function handleConfirm() {
  if (!canSubmit.value) return

  const trimmedSampleCode = form.value.sampleCode.trim()
  const { codeGenus, codeSerial } = parseSampleCodeSegments(trimmedSampleCode)
  form.value.sampleCode = trimmedSampleCode
  form.value.codeGenus = codeGenus
  form.value.codeSerial = codeSerial
  form.value.codeSource = form.value.codeSource || '-'
  form.value.codeCategory = resolveCodeCategory(form.value.sampleType)

  // 同步 collectionDate 与 metadata.storageDate，及 Phage 唯一宿主字段与标准效价单位
  const normalizedMetadata: Record<string, unknown> = { ...form.value.metadata }
  const colDate = (form.value.collectionDate || '').trim()
  const metaDate = String(normalizedMetadata.storageDate || '').trim()
  const syncedDate = colDate || metaDate
  if (syncedDate) {
    form.value.collectionDate = syncedDate
    normalizedMetadata.storageDate = syncedDate
  }
  if (form.value.sampleType === 'Phage') {
    const resolvedHost = String(normalizedMetadata.hostStrain || normalizedMetadata.optimalHostCode || form.value.host || '').trim()
    form.value.host = resolvedHost
    normalizedMetadata.hostStrain = resolvedHost
    normalizedMetadata.titerUnit = normalizedMetadata.titerUnit || 'PFU/mL'
  } else if (form.value.sampleType === 'Virus') {
    normalizedMetadata.titerUnit = normalizedMetadata.titerUnit || 'TCID50/mL'
  }
  form.value.metadata = normalizedMetadata

  const generateUUID = () => {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
      const r = Math.random() * 16 | 0
      const v = c === 'x' ? r : (r & 0x3 | 0x8)
      return v.toString(16)
    })
  }

  if (isLogicalEntry.value) {
    const count = Math.max(1, aliquotCount.value || 1)
    const logicalRecords = Array.from({ length: count }, () => ({
      ...form.value,
      metadata: { ...normalizedMetadata },
      sampleType: (form.value.sampleType || 'Other') as SampleCategory,
      id: generateUUID(),
      freezerId: '',
      shelfId: '',
      cabinetId: '',
      drawerId: '',
      boxId: '',
      position: '',
      addedAt: new Date().toISOString(),
    }))

    const savedOk = await strain.addLogicalRecords(logicalRecords)
    if (!savedOk) {
      appStore.showNotification('保存失败，请检查本地服务连接', 'error')
      return
    }

    const firstLogical = logicalRecords[0]
    if (firstLogical && syncToGeneDB.value && form.value.sequence) {
      await sequenceStore.saveSequence({
        sampleId: firstLogical.id,
        sampleCode: form.value.sampleCode || form.value.accession,
        seqType: geneInfo.value.seqType,
        title: geneInfo.value.title || form.value.name,
        sequence: form.value.sequence,
        seqLen: form.value.sequence.length,
        metadata: { autoSynced: true, syncedAt: new Date().toISOString() }
      })
    }

    appStore.showNotification(`已录入 ${logicalRecords.length} 条样本`, 'success')
    if (printAfterSave.value) {
      const labelRecords = strainRecordsToLabelRecords(logicalRecords, true)
      strain.openLabelPrintModal({
        title: `快速入库 (${logicalRecords.length} 条)`,
        rawStrainRecords: logicalRecords,
        records: labelRecords,
        suggestedTemplateId: pickDefaultLabelTemplateId(labelRecords),
        expandTubes: true,
      })
    }
    emit('saved')
    emit('close')
    return
  }

  // 计算物理目标位置列表
  const f = strain.freezers.find(f => f.id === props.freezerId)
  const s = f?.shelves.find(s => s.id === props.shelfId)
  const c = s?.cabinets.find(c => c.id === props.cabinetId)
  const d = c?.drawers.find(d => d.id === props.drawerId)
  const box = d?.boxes.find(b => b.id === props.boxId)

  if (!box || !box.positions) return

  const targetPositions = props.selectedPositions && props.selectedPositions.length > 1 ? [...props.selectedPositions] : []
  if (targetPositions.length === 0) {
    const posStr = props.position || ''
    let idx = box.positions.findIndex(p => p.label === posStr)
    while (targetPositions.length < aliquotCount.value && idx >= 0 && idx < box.positions.length) {
      const p = box.positions[idx]
      if (p && (!p.occupied || p.label === posStr)) {
        targetPositions.push(p.label)
      }
      idx++
    }
  }

  const records = targetPositions.map(pos => ({
    ...form.value,
    metadata: { ...normalizedMetadata },
    sampleType: (form.value.sampleType || 'Other') as SampleCategory,
    id: generateUUID(),
    freezerId: props.freezerId || '',
    shelfId: props.shelfId || '',
    cabinetId: props.cabinetId || '',
    drawerId: props.drawerId || '',
    boxId: props.boxId || '',
    position: pos,
    addedAt: new Date().toISOString(),
  }))

  // 2. 提交到库
  await strain.addRecords(records)
  strain.setIsUpdating(false)

  // 3. 处理序列同步 (增加显式首条记录校验)
  const firstRecord = records[0]
  if (firstRecord && syncToGeneDB.value && form.value.sequence) {
    await sequenceStore.saveSequence({
      sampleId: firstRecord.id,
      sampleCode: form.value.sampleCode || form.value.accession,
      seqType: geneInfo.value.seqType,
      title: geneInfo.value.title || form.value.name,
      sequence: form.value.sequence,
      seqLen: form.value.sequence.length,
      metadata: { autoSynced: true, syncedAt: new Date().toISOString() }
    })
  }

  // 4. 更新位置占用
  targetPositions.forEach(p => {
    if (p && props.freezerId && props.shelfId && props.cabinetId && props.drawerId && props.boxId) {
      strain.updatePositionOccupancy(props.freezerId, props.shelfId, props.cabinetId, props.drawerId, props.boxId, p, true)
    }
  })
  appStore.showNotification(`已录入 ${records.length} 条样本`, 'success')
  if (printAfterSave.value) {
    const labelRecords = strainRecordsToLabelRecords(records, true)
    strain.openLabelPrintModal({
      title: `孔位入库 (${records.length} 孔)`,
      rawStrainRecords: records,
      records: labelRecords,
      suggestedTemplateId: pickDefaultLabelTemplateId(labelRecords),
      expandTubes: true,
    })
  }
  emit('saved'); emit('close')
}

// 基础 UI 下拉控制逻辑保留在容器
function toggleDropdown(n: string) { openDropdown.value = openDropdown.value === n ? null : n }
function handleDropdownSelect(f: 'sequenceType', v: 'DNA' | 'RNA' | 'Protein') { form.value[f] = v; openDropdown.value = null }
function getSequenceTypeLabel() { return SEQUENCE_TYPE_OPTIONS.find(o => o.value === form.value.sequenceType)?.label || 'DNA' }
</script>

<style scoped>
/* 仅保留局部布局样式，详细表单样式已由子组件继承 */
.dialog-overlay {
  position: fixed;
  top: 0;
  left: 0;
  width: 100vw;
  height: 100vh;
  background: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 9999;
}

.dialog-content {
  background: white;
  border-radius: 16px;
  width: 1000px;
  max-height: 92vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.25);
}

.dialog-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 20px 24px;
  border-bottom: 1px solid #e2e8f0;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 12px;
}

.icon-wrapper {
  width: 40px;
  height: 40px;
  background: #eff6ff;
  color: #2563eb;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.dialog-title {
  font-size: 1.1rem;
  font-weight: 800;
  margin: 0;
}

.dialog-body {
  flex: 1;
  overflow-y: auto;
}

.dialog-layout {
  display: flex;
}

.layout-left {
  flex: 1;
  padding: 24px;
  border-right: 1px solid #e2e8f0;
}

.layout-right {
  flex: 1.2;
  padding: 24px;
  background: #f8fafc;
}

.empty-state-panel {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 48px 20px;
  color: #64748b;
}

.empty-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 12px;
  color: #94a3b8;
}

.form-section {
  margin-bottom: 24px;
}

.section-label {
  font-size: 0.85rem;
  font-weight: 700;
  color: #64748b;
  margin-bottom: 16px;
}

.form-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 16px;
}

.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}

.text-input {
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.custom-select {
  position: relative;
  cursor: pointer;
}

.select-trigger {
  padding: 10px 14px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  display: flex;
  justify-content: space-between;
}

.select-dropdown {
  position: absolute;
  top: 100%;
  left: 0;
  right: 0;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  z-index: 100;
}

.select-option {
  padding: 10px 14px;
  cursor: pointer;
}

.select-option:hover {
  background: #f1f5f9;
}

.read-only-field {
  padding: 10px 14px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  color: #64748b;
}

.dialog-footer {
  display: flex;
  justify-content: space-between;
  padding: 16px 24px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.inline-print-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.82rem;
  color: #334155;
  cursor: pointer;
}

.btn-confirm {
  background: #2563eb;
  color: white;
  border: none;
  padding: 10px 24px;
  border-radius: 8px;
  cursor: pointer;
  font-weight: 600;
}

.btn-cancel {
  background: white;
  border: 1px solid #e2e8f0;
  padding: 10px 24px;
  border-radius: 8px;
  cursor: pointer;
}

.number-input {
  display: flex;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
}

.num-btn {
  width: 28px;
  height: 28px;
  border: none;
  background: #f1f5f9;
  cursor: pointer;
}

.num-text {
  width: 40px;
  text-align: center;
  border: none;
}
</style>