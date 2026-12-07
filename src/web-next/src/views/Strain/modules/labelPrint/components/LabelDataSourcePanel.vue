<script setup lang="ts">
/**
 * LabelDataSourcePanel - 标签数据来源管理面板
 * 支持：保藏入库与台账队列 / 单条即时填充 / 批量序列号 / Excel & CSV 导入预览。
 */
import type {
  LabelPrintLayoutMode,
  LabelPrintRecord,
  LabelRepeatMode,
  LabelTemplateField,
} from '../../../../../bridge/domains/biobankLabelPrint'
import type { LabelDataSourceTab } from '../composables/useLabelPrintWorkbench'

defineProps<{
  activeTab: LabelDataSourceTab
  fields: LabelTemplateField[]
  queueRecords: LabelPrintRecord[]
  queueTitle: string
  directFormData: LabelPrintRecord
  directCopies: number
  directAutoIncrement: boolean
  seqConfig: {
    prefix: string
    startNum: number
    count: number
    step: number
    digits: number
    suffix: string
    extraName: string
    extraLatin: string
    extraLocation: string
  }
  importedFileName: string
  importedColumns: string[]
  importedRecords: LabelPrintRecord[]
  parsingImport: boolean
  layoutMode: LabelPrintLayoutMode
  repeatMode: LabelRepeatMode
  copies: number
}>()

const emit = defineEmits<{
  (e: 'update:activeTab', tab: LabelDataSourceTab): void
  (e: 'update-direct-field', key: string, val: string): void
  (
    e: 'update-seq-field',
    key: 'prefix' | 'startNum' | 'count' | 'digits' | 'extraName' | 'extraLocation',
    val: string | number
  ): void
  (e: 'update:directCopies', val: number): void
  (e: 'update:directAutoIncrement', val: boolean): void
  (e: 'update:layoutMode', val: LabelPrintLayoutMode): void
  (e: 'update:repeatMode', val: LabelRepeatMode): void
  (e: 'update:copies', val: number): void
  (e: 'import-file', file: File): void
  (e: 'download-sample'): void
  (e: 'open-preview'): void
}>()

function onFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) {
    emit('import-file', file)
    input.value = ''
  }
}
</script>

<template>
  <section class="source-panel">
    <div class="source-tabs">
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'queue' }"
        data-testid="label-src-tab-queue"
        @click="emit('update:activeTab', 'queue')"
      >
        入库与台账队列 ({{ queueRecords.length }})
      </button>
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'direct' }"
        data-testid="label-src-tab-direct"
        @click="emit('update:activeTab', 'direct')"
      >
        单条即时打印
      </button>
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'sequence' }"
        data-testid="label-src-tab-sequence"
        @click="emit('update:activeTab', 'sequence')"
      >
        批量序列号
      </button>
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'import' }"
        data-testid="label-src-tab-import"
        @click="emit('update:activeTab', 'import')"
      >
        表格导入
      </button>
    </div>

    <div class="source-body">
      <!-- 1. 入库队列 -->
      <div v-if="activeTab === 'queue'" class="tab-pane">
        <div v-if="queueRecords.length === 0" class="empty-tip">
          当前暂无从「批量保藏」或「菌株/噬菌体台账」推送的待打印标签；您可前往台账勾选样本点「打印标签」，或切换其他数据来源。
        </div>
        <div v-else class="queue-preview">
          <div class="queue-summary">
            <span>来源：<strong>{{ queueTitle || '菌毒种库推送队列' }}</strong>（共 {{ queueRecords.length }} 张标签）</span>
            <button type="button" class="wb-btn-primary" @click="emit('open-preview')">
              预览并打印队列
            </button>
          </div>
          <div class="table-wrap">
            <table class="mini-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>名称</th>
                  <th>编号</th>
                  <th>孔位</th>
                  <th>代数</th>
                  <th>管序</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(rec, idx) in queueRecords.slice(0, 50)" :key="`${rec.vial_id}-${idx}`">
                  <td>{{ idx + 1 }}</td>
                  <td>{{ rec.name }}</td>
                  <td class="mono">{{ rec.vial_id }}</td>
                  <td class="mono">{{ rec.location || '-' }}</td>
                  <td>{{ rec.passage || '-' }}</td>
                  <td>{{ rec.tube_order || '-' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- 2. 单条即时打印 -->
      <div v-else-if="activeTab === 'direct'" class="tab-pane">
        <div class="fields-grid">
          <div v-for="f in fields" :key="f.key" class="field-item">
            <label>{{ f.label }} ({{ f.key }})</label>
            <input
              :value="directFormData[f.key] ?? ''"
              class="wb-input"
              :placeholder="f.default"
              @input="emit('update-direct-field', f.key, ($event.target as HTMLInputElement).value)"
            />
          </div>
        </div>
        <div class="print-opts-row">
          <label>
            <span>打印张数:</span>
            <input
              type="number"
              min="1"
              max="2000"
              class="wb-input num-in"
              :value="directCopies"
              @input="emit('update:directCopies', parseInt(($event.target as HTMLInputElement).value || '1', 10))"
            />
          </label>
          <label class="inline-check">
            <input
              type="checkbox"
              :checked="directAutoIncrement"
              @change="emit('update:directAutoIncrement', ($event.target as HTMLInputElement).checked)"
            />
            <span>尾号自动递增</span>
          </label>
          <button type="button" class="wb-btn-primary" data-testid="src-open-preview-btn" @click="emit('open-preview')">
            预览并打印
          </button>
        </div>
      </div>

      <!-- 3. 批量序列号 -->
      <div v-else-if="activeTab === 'sequence'" class="tab-pane">
        <div class="fields-grid">
          <div class="field-item">
            <label>编号前缀</label>
            <input
              :value="seqConfig.prefix"
              class="wb-input"
              @input="emit('update-seq-field', 'prefix', ($event.target as HTMLInputElement).value)"
            />
          </div>
          <div class="field-item">
            <label>起始数值</label>
            <input
              :value="seqConfig.startNum"
              type="number"
              class="wb-input"
              @input="emit('update-seq-field', 'startNum', parseInt(($event.target as HTMLInputElement).value || '1', 10))"
            />
          </div>
          <div class="field-item">
            <label>生成数量</label>
            <input
              :value="seqConfig.count"
              type="number"
              min="1"
              max="5000"
              class="wb-input"
              @input="emit('update-seq-field', 'count', parseInt(($event.target as HTMLInputElement).value || '1', 10))"
            />
          </div>
          <div class="field-item">
            <label>补零位数</label>
            <input
              :value="seqConfig.digits"
              type="number"
              min="1"
              max="12"
              class="wb-input"
              @input="emit('update-seq-field', 'digits', parseInt(($event.target as HTMLInputElement).value || '4', 10))"
            />
          </div>
          <div class="field-item">
            <label>伴随名称</label>
            <input
              :value="seqConfig.extraName"
              class="wb-input"
              @input="emit('update-seq-field', 'extraName', ($event.target as HTMLInputElement).value)"
            />
          </div>
          <div class="field-item">
            <label>伴随盒位</label>
            <input
              :value="seqConfig.extraLocation"
              class="wb-input"
              @input="emit('update-seq-field', 'extraLocation', ($event.target as HTMLInputElement).value)"
            />
          </div>
        </div>
        <div class="print-opts-row">
          <button type="button" class="wb-btn-primary" @click="emit('open-preview')">
            预览并打印序列 ({{ seqConfig.count }} 张)
          </button>
        </div>
      </div>

      <!-- 4. 表格导入 -->
      <div v-else class="tab-pane">
        <div class="import-actions">
          <label class="wb-btn-outline upload-label">
            <span>{{ parsingImport ? '解析中...' : '选择 Excel / CSV 文件' }}</span>
            <input type="file" accept=".xlsx,.xls,.csv" hidden @change="onFileChange" />
          </label>
          <button type="button" class="wb-btn-outline" @click="emit('download-sample')">
            下载标准样表 (.xlsx)
          </button>
          <span v-if="importedFileName" class="file-hint">
            {{ importedFileName }} ({{ importedRecords.length }} 条)
          </span>
        </div>
        <div v-if="importedRecords.length > 0" class="table-wrap">
          <table class="mini-table">
            <thead>
              <tr>
                <th v-for="col in importedColumns" :key="col">{{ col }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, rIdx) in importedRecords.slice(0, 30)" :key="rIdx">
                <td v-for="col in importedColumns" :key="col">{{ row[col] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 公共双列/份数控制 -->
      <div class="common-layout-bar">
        <label>
          <span>双列排布:</span>
          <select
            class="wb-select"
            :value="layoutMode"
            @change="emit('update:layoutMode', ($event.target as HTMLSelectElement).value as LabelPrintLayoutMode)"
          >
            <option value="dual_sequential">双列顺序</option>
            <option value="dual_duplicate">双列镜像</option>
            <option value="left_only">仅左列</option>
            <option value="right_only">仅右列</option>
          </select>
        </label>
        <label v-if="activeTab === 'queue' || activeTab === 'import'">
          <span>每条份数:</span>
          <input
            type="number"
            min="1"
            max="500"
            class="wb-input num-in"
            :value="copies"
            @input="emit('update:copies', parseInt(($event.target as HTMLInputElement).value || '1', 10))"
          />
        </label>
        <label v-if="activeTab === 'queue' || activeTab === 'import'">
          <span>重复模式:</span>
          <select
            class="wb-select"
            :value="repeatMode"
            @change="emit('update:repeatMode', ($event.target as HTMLSelectElement).value as LabelRepeatMode)"
          >
            <option value="item_first">逐个重复 (A,A,B,B)</option>
            <option value="set_first">逐份重复 (A,B,A,B)</option>
          </select>
        </label>
      </div>
    </div>
  </section>
</template>

<style scoped>
.source-panel {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #ffffff;
  overflow: hidden;
}
.source-tabs {
  display: flex;
  gap: 4px;
  padding: 8px 12px 0;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
}
.source-body {
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.fields-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.field-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 0.75rem;
}
.field-item label {
  font-weight: 600;
  color: #475569;
}
.print-opts-row,
.common-layout-bar,
.import-actions,
.queue-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 0.78rem;
}
.common-layout-bar {
  padding-top: 8px;
  border-top: 1px solid #f1f5f9;
}
.common-layout-bar label,
.print-opts-row label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.num-in {
  width: 68px;
}
.upload-label {
  cursor: pointer;
}
.table-wrap {
  max-height: 150px;
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.74rem;
}
.mini-table th,
.mini-table td {
  padding: 5px 8px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
}
.mini-table th {
  background: #f8fafc;
  position: sticky;
  top: 0;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.empty-tip {
  font-size: 0.8rem;
  color: #64748b;
  padding: 10px;
  background: #f8fafc;
  border-radius: 6px;
}
</style>
