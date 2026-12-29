<script setup lang="ts">
/**
 * AllocationReceiptDialog - 冻存盒位分配预览与发放清单导出弹窗（复用 BioDialog）
 */
import ExcelJS from 'exceljs'
import { computed } from 'vue'
import { BioDialog } from '../../../components/ui'
import type { AllocationResult } from '../strategies/SpeciesZoningStrategy'

const props = defineProps<{
  show: boolean
  results: AllocationResult[]
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'confirm'): void
}>()

const close = () => emit('update:show', false)

const handleConfirm = () => {
  emit('confirm')
  close()
}

const handleExportManifest = async () => {
  const workbook = new ExcelJS.Workbook()
  const sheet = workbook.addWorksheet('入库清单 (Manifest)')

  sheet.columns = [
    { header: '系统编号 (System ID)', key: 'code', width: 25 },
    { header: '样本名称 (Name)', key: 'name', width: 25 },
    { header: '物种 (Species)', key: 'species', width: 30 },
    { header: '存储路径 (Full Path)', key: 'path', width: 45 },
    { header: '格位 (Pos)', key: 'pos', width: 10 },
  ]

  props.results.forEach((res) => {
    sheet.addRow({
      code: res.record?.sampleCode || '-',
      name: res.sampleName,
      species: res.species,
      path: res.allocatedPath.replace(/\//g, ' > '),
      pos: res.positionLabel,
    })
  })

  const headerRow = sheet.getRow(1)
  headerRow.font = { bold: true, size: 12, color: { argb: 'FFFFFFFF' } }
  headerRow.fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FF1E293B' } }
  headerRow.alignment = { horizontal: 'center', vertical: 'middle' }

  sheet.eachRow((row, rowNumber) => {
    row.height = 25
    row.eachCell((cell) => {
      cell.border = {
        top: { style: 'thin' },
        left: { style: 'thin' },
        bottom: { style: 'thin' },
        right: { style: 'thin' },
      }
      if (rowNumber > 1) {
        cell.alignment = { vertical: 'middle', horizontal: 'left' }
      }
    })
  })

  const buffer = await workbook.xlsx.writeBuffer()
  const blob = new Blob([buffer], {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  })
  const url = window.URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `Manifest_${new Date().toISOString().slice(0, 10)}_${props.results.length}pcs.xlsx`
  link.click()
  window.URL.revokeObjectURL(url)
}

const stats = computed(() => {
  const map: Record<string, number> = {}
  props.results.forEach((r) => {
    map[r.reason] = (map[r.reason] || 0) + 1
  })
  return map
})
</script>

<template>
  <BioDialog
    :open="show"
    title="冻存盒位分配预览"
    subtitle="已按种属分区自动分配盒位"
    size="xl"
    @close="close"
  >
    <div class="summary-bar">
      <div v-for="(count, reason) in stats" :key="reason" class="summary-item">
        <span class="label">{{ reason }}:</span>
        <span class="value">{{ count }}</span>
      </div>
    </div>

    <div class="table-frame">
      <table class="report-table">
        <thead>
          <tr>
            <th width="15%">系统编号</th>
            <th width="20%">样本名称</th>
            <th width="25%">物种 (Species)</th>
            <th width="30%">存储路径</th>
            <th width="10%">格位</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in results" :key="item.sampleId">
            <td class="cell-code">{{ item.record?.sampleCode || '-' }}</td>
            <td class="cell-name">{{ item.sampleName }}</td>
            <td class="cell-species"><span class="latin">{{ item.species }}</span></td>
            <td class="cell-path"><span class="path-text">{{ item.allocatedPath.replace(/\//g, ' > ') }}</span></td>
            <td class="cell-pos"><span class="pos-mono">{{ item.positionLabel }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>

    <template #footer>
      <div class="receipt-footer-row">
        <span class="sign-hint">请保存 [发放清单] 以备实验记录，点击 [确认入库] 完成流程。</span>
        <div class="action-group">
          <button type="button" class="btn-cancel" @click="close">取消</button>
          <button type="button" class="btn-print" @click="handleExportManifest">导出发放清单</button>
          <button type="button" class="btn-submit" @click="handleConfirm">确认入库</button>
        </div>
      </div>
    </template>
  </BioDialog>
</template>

<style scoped>
.summary-bar { display: flex; flex-wrap: wrap; gap: 20px; margin-bottom: 16px; padding: 10px 14px; background: #f1f5f9; border-radius: 6px; border: 1px solid #e2e8f0; }
.summary-item { font-size: 0.85rem; color: #475569; }
.summary-item .value { font-weight: 700; margin-left: 6px; color: #1e293b; }
.table-frame { border: 1px solid #e2e8f0; border-radius: 6px; overflow: hidden; background: white; }
.report-table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
.report-table th { background: #f8fafc; padding: 10px 14px; text-align: left; border-bottom: 2px solid #e2e8f0; color: #64748b; font-weight: 600; }
.report-table td { padding: 10px 14px; border-bottom: 1px solid #f1f5f9; vertical-align: middle; }
.cell-code { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-weight: 700; color: #2563eb; font-size: 0.8rem; }
.cell-name { font-weight: 600; color: #334155; }
.latin { font-style: italic; color: #1e293b; }
.cell-path { font-size: 0.8rem; color: #64748b; }
.pos-mono { display: inline-block; background: #f1f5f9; padding: 2px 8px; border-radius: 4px; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-weight: 700; color: #0f172a; border: 1px solid #e2e8f0; }
.receipt-footer-row { width: 100%; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.sign-hint { font-size: 0.8rem; color: #94a3b8; }
.action-group { display: flex; gap: 10px; }
button { padding: 7px 14px; font-size: 0.84rem; font-weight: 600; cursor: pointer; border-radius: 6px; }
.btn-cancel { background: white; border: 1px solid #cbd5e1; color: #64748b; }
.btn-print { background: #ffffff; border: 1px solid #3b82f6; color: #3b82f6; }
.btn-submit { background: #3b82f6; border: 1px solid #3b82f6; color: white; }
</style>
