<template>
  <div class="import-panel">
    <h3 class="panel-title">数据导入</h3>

    <!-- 导入模式切换 -->
    <div class="mode-tabs">
      <button type="button" class="mode-tab" :class="{ active: strain.inputMode === 'file' }" @click="strain.switchInputMode('file')">
        文件上传
      </button>
      <button type="button" class="mode-tab" :class="{ active: strain.inputMode === 'text' }" @click="strain.switchInputMode('text')">
        文本输入
      </button>
      <button type="button" class="mode-tab" :class="{ active: strain.inputMode === 'ncbi' }" @click="strain.switchInputMode('ncbi')">
        NCBI下载
      </button>
    </div>

    <!-- 文件上传模式 -->
    <div v-if="strain.inputMode === 'file'" class="input-section">
      <UniversalUpload type="fasta" accept=".fasta,.fas,.fa,.fna,.seq,.ab1,.abi,.zip,.gb,.gbk,.embl" label="上传或拖入新的菌种序列"
        @success="onFilesUploaded" />
    </div>

    <!-- 文本输入模式 -->
    <div v-if="strain.inputMode === 'text'" class="input-section">
      <div class="inline-meta-row">
        <div class="form-group">
          <label>默认样本类型</label>
          <select v-model="defaultSampleType" data-testid="import-sample-type" class="text-input">
            <option value="Phage">噬菌体 (Phage)</option>
            <option value="Bacteria">细菌 (Bacteria)</option>
            <option value="Virus">病毒 (Virus)</option>
            <option value="Plasmid">质粒 (Plasmid)</option>
            <option value="Other">其他 (Other)</option>
          </select>
        </div>
        <div class="form-group">
          <label>序列类型</label>
          <select v-model="defaultSeqType" data-testid="import-seq-type" class="text-input">
            <option value="DNA">DNA</option>
            <option value="RNA">RNA</option>
            <option value="Protein">Protein</option>
          </select>
        </div>
      </div>
      <textarea
        v-model="strain.importText"
        data-testid="import-text-area"
        class="sequence-input"
        placeholder="粘贴FASTA格式序列...&#10;&#10;>Sequence1&#10;ATCGATCGATCG&#10;&#10;>Sequence2&#10;GCTAGCTAGCTA"
      />
      <button
        type="button"
        data-testid="import-text-submit"
        class="btn-primary"
        @click="handleImportText"
        :disabled="isImportingText || !strain.importText.trim()"
      >
        {{ isImportingText ? '正在导入...' : '导入序列' }}
      </button>
    </div>

    <!-- NCBI下载模式 -->
    <div v-if="strain.inputMode === 'ncbi'" class="input-section">
      <div class="inline-meta-row">
        <div class="form-group">
          <label>NCBI 数据库</label>
          <select v-model="ncbiDb" data-testid="ncbi-db-select" class="text-input">
            <option value="nuccore">Nucleotide (nuccore)</option>
            <option value="protein">Protein (protein)</option>
          </select>
        </div>
        <div class="form-group">
          <label>样本类型</label>
          <select v-model="defaultSampleType" class="text-input">
            <option value="Phage">噬菌体 (Phage)</option>
            <option value="Bacteria">细菌 (Bacteria)</option>
            <option value="Virus">病毒 (Virus)</option>
            <option value="Plasmid">质粒 (Plasmid)</option>
            <option value="Other">其他 (Other)</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label>NCBI Accession / 登录号</label>
        <input
          v-model="ncbiAccession"
          data-testid="ncbi-accession-input"
          class="text-input"
          placeholder="例如：NC_045512.2, MN908947.3"
        />
      </div>
      <div class="form-group">
        <label>批量导入（每行一个）</label>
        <textarea
          v-model="ncbiBatchAccessions"
          data-testid="ncbi-batch-input"
          class="sequence-input"
          placeholder="NC_045512.2&#10;MN908947.3&#10;MT019530.1"
          rows="6"
        />
      </div>
      <button
        type="button"
        data-testid="ncbi-download-submit"
        class="btn-primary"
        @click="handleNCBIDownload"
        :disabled="isImportingNcbi || !canDownloadNCBI"
      >
        {{ isImportingNcbi ? '正在从 NCBI 下载...' : '从NCBI下载' }}
      </button>
    </div>

    <!-- 导入统计 -->
    <div v-if="strain.importTasks.length > 0" class="import-stats">
      <div class="stat-item">
        <span class="stat-label">待处理</span>
        <span class="stat-value">{{ pendingTasks }}</span>
      </div>
      <div class="stat-item">
        <span class="stat-label">已完成</span>
        <span class="stat-value">{{ completedTasks }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { useStrainStore, type SampleCategory } from '../../stores/strain'
import { normalizeSampleType } from '../../stores/strain/sampleTypeUtils'
import { useAppStore } from '../../stores/app'
import { getBridge } from '../../bridge'
import { createLogger } from '../../utils/logger'
import UniversalUpload from '../common/UniversalUpload.vue'

const props = defineProps<{
  defaultSampleType?: SampleCategory
}>()

const logger = createLogger('StrainImportPanel')
const strain = useStrainStore()
const appStore = useAppStore()

type ImportableSampleType = 'Phage' | 'Bacteria' | 'Virus' | 'Plasmid' | 'Other'
function toImportableSampleType(raw?: SampleCategory): ImportableSampleType {
  const norm = normalizeSampleType(raw)
  if (norm === 'Bacteria' || norm === 'Phage' || norm === 'Virus' || norm === 'Plasmid') {
    return norm
  }
  return 'Phage'
}

const defaultSampleType = ref<ImportableSampleType>(toImportableSampleType(props.defaultSampleType))

watch(
  () => props.defaultSampleType,
  (nextType) => {
    if (nextType) {
      defaultSampleType.value = toImportableSampleType(nextType)
    }
  },
)
const defaultSeqType = ref<'DNA' | 'RNA' | 'Protein'>('DNA')
const ncbiDb = ref<'nuccore' | 'protein'>('nuccore')
const ncbiAccession = ref('')
const ncbiBatchAccessions = ref('')
const isImportingText = ref(false)
const isImportingNcbi = ref(false)

const canDownloadNCBI = computed(() => {
  return Boolean(ncbiAccession.value.trim() || ncbiBatchAccessions.value.trim())
})

const pendingTasks = computed(() => {
  return strain.importTasks.filter(t => ['queued', 'running'].includes(t.status)).length
})

const completedTasks = computed(() => {
  return strain.importTasks.filter(t => t.status === 'done').length
})

async function onFilesUploaded(filePaths: string[]) {
  if (filePaths.length === 0) return

  appStore.showNotification(`正在从 ${filePaths.length} 个文件中提取菌种信息...`, 'info')
  try {
    const bridge = getBridge()
    if (typeof bridge.import_sequences_to_strains === 'function') {
      const res = await bridge.import_sequences_to_strains(filePaths, defaultSampleType.value)
      if (res && res.success) {
        appStore.showNotification(`导入成功: 新增 ${res.count} 条记录`, 'success')
        await strain.initFromDatabase(true)
      } else {
        appStore.showNotification(`导入失败: ${res?.error || '处理异常'}`, 'error')
      }
    } else {
      appStore.showNotification('后端批量导入接口对接中，请先使用文本模式', 'warning')
    }
  } catch (err) {
    logger.error('文件路径批量导入失败:', err)
    appStore.showNotification(`导入过程出错: ${err instanceof Error ? err.message : String(err)}`, 'error')
  }
}

async function handleImportText() {
  const rawText = strain.importText.trim()
  if (!rawText) {
    appStore.showNotification('请输入序列数据', 'warning')
    return
  }
  if (isImportingText.value) return

  isImportingText.value = true
  try {
    const result = await strain.importStrainText({
      text: rawText,
      sampleType: defaultSampleType.value,
      sequenceType: defaultSeqType.value,
      source: 'text_import',
    })
    if (result.success) {
      appStore.showNotification(`成功导入 ${result.count} 条样本序列`, 'success')
      strain.clearImportInput()
    } else {
      appStore.showNotification(`文本导入失败: ${result.error || '请检查序列格式'}`, 'error')
    }
  } catch (err) {
    logger.error('文本导入执行异常:', err)
    appStore.showNotification(`文本导入异常: ${err instanceof Error ? err.message : String(err)}`, 'error')
  } finally {
    isImportingText.value = false
  }
}

function collectNcbiAccessions(): string[] {
  const combined = `${ncbiAccession.value}\n${ncbiBatchAccessions.value}`
  const tokens = combined
    .split(/[\r\n,;\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)
  return Array.from(new Set(tokens))
}

async function handleNCBIDownload() {
  const accessions = collectNcbiAccessions()
  if (accessions.length === 0) {
    appStore.showNotification('请输入NCBI登录号', 'warning')
    return
  }
  if (isImportingNcbi.value) return

  isImportingNcbi.value = true
  let totalImported = 0
  const failedItems: Array<{ acc: string; reason: string }> = []

  try {
    for (const acc of accessions) {
      const result = await strain.importStrainNcbi({
        accession: acc,
        db: ncbiDb.value,
        sampleType: defaultSampleType.value,
        seqType: ncbiDb.value === 'protein' ? 'Protein' : defaultSeqType.value,
        source: 'NCBI',
      })
      if (result.success) {
        totalImported += result.count || 1
      } else {
        failedItems.push({ acc, reason: result.error || '下载或入库失败' })
      }
    }

    if (failedItems.length === 0) {
      appStore.showNotification(`NCBI 下载并入库成功：共导入 ${totalImported} 条样本`, 'success')
      ncbiAccession.value = ''
      ncbiBatchAccessions.value = ''
    } else if (totalImported > 0) {
      const failedSummary = failedItems.map((f) => `${f.acc}(${f.reason})`).join('；')
      appStore.showNotification(
        `部分导入完成：成功 ${totalImported} 条，失败 ${failedItems.length} 条：${failedSummary}`,
        'warning'
      )
    } else {
      const failedSummary = failedItems.map((f) => `${f.acc}: ${f.reason}`).join('；')
      appStore.showNotification(`NCBI 下载失败：${failedSummary}`, 'error')
    }
  } catch (err) {
    logger.error('NCBI 下载导入异常:', err)
    appStore.showNotification(`NCBI 下载异常: ${err instanceof Error ? err.message : String(err)}`, 'error')
  } finally {
    isImportingNcbi.value = false
  }
}
</script>

<style scoped>
.import-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.panel-title {
  font-size: 1rem;
  font-weight: 700;
  color: #1e293b;
  margin: 0 0 8px 0;
}

.mode-tabs {
  display: flex;
  gap: 4px;
  background: #f1f5f9;
  padding: 4px;
  border-radius: 10px;
}

.mode-tab {
  flex: 1;
  padding: 8px 12px;
  border: none;
  background: transparent;
  border-radius: 8px;
  font-size: 0.82rem;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
  transition: transform 0.2s, opacity 0.2s;
  backface-visibility: hidden;
  -webkit-backface-visibility: hidden;
}

.mode-tab:hover {
  color: #1e293b;
}

.mode-tab.active {
  background: white;
  color: #2563eb;

}

.input-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.inline-meta-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.drop-zone {
  border: 2px dashed #cbd5e1;
  border-radius: 12px;
  padding: 32px 20px;
  text-align: center;
  cursor: pointer;
  transition: transform 0.2s, opacity 0.2s;
  backface-visibility: hidden;
  -webkit-backface-visibility: hidden;
  background: #f8fafc;
}

.drop-zone:hover {
  border-color: #2563eb;
  background: #eff6ff;
}

.drop-icon {
  font-size: 2rem;
  display: block;
  margin-bottom: 8px;
}

.drop-text {
  display: block;
  font-size: 0.9rem;
  font-weight: 600;
  color: #475569;
  margin-bottom: 4px;
}

.drop-hint {
  display: block;
  font-size: 0.75rem;
  color: #94a3b8;
}

.sequence-input {
  width: 100%;
  min-height: 200px;
  padding: 12px;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  font-family: 'Consolas', 'Monaco', monospace;
  font-size: 0.85rem;
  line-height: 1.6;
  resize: vertical;
  transition: border-color 0.2s;
  backface-visibility: hidden;
  -webkit-backface-visibility: hidden;
}

.sequence-input:focus {
  outline: none;
  border-color: #2563eb;
}

.text-input {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  font-size: 0.85rem;
  transition: border-color 0.2s;
  backface-visibility: hidden;
  -webkit-backface-visibility: hidden;
}

.text-input:focus {
  outline: none;
  border-color: #2563eb;
}

.form-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.form-group label {
  font-size: 0.75rem;
  font-weight: 700;
  color: #64748b;
  text-transform: uppercase;
  letter-spacing: 0.02em;
}

.btn-primary {
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  color: white;
  padding: 10px 20px;
  border: none;
  border-radius: 10px;
  font-weight: 700;
  font-size: 0.85rem;
  cursor: pointer;
  transition: transform 0.2s, opacity 0.2s;
  backface-visibility: hidden;
  -webkit-backface-visibility: hidden;

}

.btn-primary:hover:not(:disabled) {
  transform: translateY(-1px);

}

.btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.import-stats {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px;
  padding: 16px;
  background: #f8fafc;
  border-radius: 10px;
}

.stat-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}

.stat-label {
  font-size: 0.7rem;
  color: #94a3b8;
  text-transform: uppercase;
}

.stat-value {
  font-size: 1.25rem;
  font-weight: 700;
  color: #1e293b;
}
</style>