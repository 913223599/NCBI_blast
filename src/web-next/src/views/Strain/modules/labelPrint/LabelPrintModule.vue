<script setup lang="ts">
/**
 * LabelPrintModule - 斑马 GT820 标签打印与模板设计工坊
 * 全量内嵌于菌毒种管理工作台，直连打印机硬件、设计画布与入库批次队列。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useStrainStore } from '../../../../stores/strain'
import { safeCloseDialog, safeShowModal } from '../../../../utils/dialogHelper'
import LabelDataSourcePanel from './components/LabelDataSourcePanel.vue'
import LabelDesignerCanvas from './components/LabelDesignerCanvas.vue'
import LabelInspectorPanel from './components/LabelInspectorPanel.vue'
import { useLabelPrintWorkbench } from './composables/useLabelPrintWorkbench'
import { renderBlankLabelCanvas, renderLabelCanvas } from './engine/canvasRenderer'

const strainStore = useStrainStore()
const wb = useLabelPrintWorkbench()

const previewDialogRef = ref<HTMLDialogElement | null>(null)
const zplDialogRef = ref<HTMLDialogElement | null>(null)
const mediaDialogRef = ref<HTMLDialogElement | null>(null)
const modalLeftCanvasRef = ref<HTMLCanvasElement | null>(null)
const modalRightCanvasRef = ref<HTMLCanvasElement | null>(null)

const newMediaForm = ref({
  name: '',
  width_mm: 30,
  height_mm: 15,
  columns: 2,
  col_gap_mm: 2,
  row_gap_mm: 2,
})

const currentPair = computed(
  () => wb.previewPairs.value[wb.previewPairsPage.value] ?? { left: null, right: null }
)

function redrawModalCanvases(): void {
  const spec = wb.computedSpec.value
  const opts = {
    logicalW: spec.label_width_dots,
    logicalH: spec.label_height_dots,
    is_combo: Boolean(spec.is_combo),
    spec,
  }
  if (currentPair.value.left) {
    renderLabelCanvas(modalLeftCanvasRef.value, wb.workingElements.value, currentPair.value.left, opts)
  } else {
    renderBlankLabelCanvas(modalLeftCanvasRef.value, spec.label_width_dots, spec.label_height_dots)
  }
  if (spec.columns > 1) {
    if (currentPair.value.right) {
      renderLabelCanvas(modalRightCanvasRef.value, wb.workingElements.value, currentPair.value.right, opts)
    } else {
      renderBlankLabelCanvas(modalRightCanvasRef.value, spec.label_width_dots, spec.label_height_dots)
    }
  }
}

watch(
  () => wb.previewModalOpen.value,
  async (open) => {
    await nextTick()
    if (open) {
      safeShowModal(previewDialogRef.value)
      redrawModalCanvases()
    } else {
      safeCloseDialog(previewDialogRef.value, 'cancel')
    }
  }
)

watch(
  [() => wb.previewPairsPage.value, () => wb.previewPairs.value, () => wb.computedSpec.value],
  async () => {
    if (!wb.previewModalOpen.value) return
    await nextTick()
    redrawModalCanvases()
  }
)

watch(
  () => wb.zplModalOpen.value,
  async (open) => {
    await nextTick()
    if (open) safeShowModal(zplDialogRef.value)
    else safeCloseDialog(zplDialogRef.value, 'cancel')
  }
)

function openCustomMediaModal(): void {
  newMediaForm.value = {
    name: '',
    width_mm: 30,
    height_mm: 15,
    columns: 2,
    col_gap_mm: 2,
    row_gap_mm: 2,
  }
  safeShowModal(mediaDialogRef.value)
}

function submitCustomMedia(): void {
  wb.addCustomMediaSpec({
    name: newMediaForm.value.name.trim() || `自定义 ${newMediaForm.value.width_mm}x${newMediaForm.value.height_mm}mm`,
    width_mm: Number(newMediaForm.value.width_mm) || 30,
    height_mm: Number(newMediaForm.value.height_mm) || 15,
    columns: Number(newMediaForm.value.columns) || 2,
    col_gap_mm: Number(newMediaForm.value.col_gap_mm) || 0,
    row_gap_mm: Number(newMediaForm.value.row_gap_mm) || 2,
    is_combo: false,
  })
  safeCloseDialog(mediaDialogRef.value, 'confirm')
}

onMounted(() => {
  void wb.refreshPrinters()
  void wb.loadTemplates()
})
</script>

<template>
  <div class="label-module">
    <!-- 顶部设备与模板控制台 -->
    <header class="module-toolbar">
      <div class="toolbar-row">
        <label class="ctrl-pair">
          <span>打印机</span>
          <select v-model="wb.selectedPrinterName.value" class="wb-select" data-testid="lp-printer-select">
            <option v-for="p in wb.printers.value" :key="p.name" :value="p.name">
              {{ p.name }}{{ p.is_virtual ? ' (仿真)' : '' }}
            </option>
          </select>
        </label>
        <button type="button" class="wb-btn-outline" @click="wb.refreshPrinters()">刷新设备</button>
        <button type="button" class="wb-btn-outline" @click="wb.calibratePrinter()">纸张校准</button>
        <button type="button" class="wb-btn-outline" @click="wb.printTestPage()">测试页</button>

        <label class="ctrl-pair">
          <span>耗材</span>
          <select v-model="wb.selectedMediaSpecId.value" class="wb-select" data-testid="lp-media-select">
            <option v-for="m in wb.mediaSpecs.value" :key="m.id" :value="m.id">{{ m.name }}</option>
          </select>
        </label>
        <button type="button" class="wb-btn-outline" @click="openCustomMediaModal">+ 自定义耗材</button>
      </div>

      <div class="toolbar-row">
        <label class="ctrl-pair">
          <span>模板</span>
          <select
            class="wb-select"
            :value="wb.selectedTemplateId.value"
            data-testid="lp-template-select"
            @change="wb.selectTemplate(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="t in wb.templates.value" :key="t.id" :value="t.id">
              {{ t.name }}{{ t.is_custom ? ' (自定义)' : '' }}
            </option>
          </select>
        </label>
        <input
          v-model="wb.workingTemplateName.value"
          class="wb-input tpl-name-in"
          placeholder="模板名称"
          data-testid="lp-template-name-input"
        />
        <button type="button" class="wb-btn-outline" @click="wb.createNewBlankTemplate()">新建模板</button>
        <button
          type="button"
          class="wb-btn-outline"
          :disabled="wb.savingTemplate.value"
          data-testid="lp-save-template-btn"
          @click="wb.saveCurrentTemplate()"
        >
          {{ wb.savingTemplate.value ? '保存中...' : '保存模板' }}
        </button>
        <button
          v-if="wb.activeTemplate.value?.is_custom"
          type="button"
          class="wb-btn-outline danger"
          @click="wb.deleteCurrentCustomTemplate()"
        >
          删除模板
        </button>
        <button type="button" class="wb-btn-outline" @click="wb.openZplInspector()">ZPL 源码</button>
        <button
          type="button"
          class="wb-btn-primary"
          data-testid="lp-open-print-preview-btn"
          @click="wb.openPreviewModal()"
        >
          打印预览 ({{ wb.expandedPreviewRecords.value.length }})
        </button>
      </div>
    </header>

    <!-- 运行态提示 -->
    <div v-if="wb.capabilities.value && !wb.capabilities.value.datamatrix_available" class="cap-warn">
      提示：当前环境 DataMatrix (pylibdmtx) 引擎未就绪，DM 码实际打印将降级跳过，其余文字/条码/QR 正常打印。
    </div>

    <!-- 主工作区：左画布+数据源，右检查器 -->
    <div class="module-grid">
      <div class="left-col">
        <LabelDesignerCanvas
          :elements="wb.workingElements.value"
          :sample-data="wb.previewSampleData.value"
          :spec="wb.computedSpec.value"
          :selected-index="wb.selectedElementIndex.value"
          :show-grid-dots="wb.showGridDots.value"
          :snap-to-grid="wb.snapToGrid.value"
          :zoom="wb.canvasZoom.value"
          :can-undo="wb.canUndo.value"
          :can-redo="wb.canRedo.value"
          @select="wb.selectedElementIndex.value = $event"
          @update-element="(idx, field, val, hist) => wb.updateElementField(idx, field, val, hist)"
          @add-element="wb.addElement($event)"
          @remove-element="wb.removeElement($event)"
          @align="wb.alignSelectedElement($event)"
          @undo="wb.undo()"
          @redo="wb.redo()"
          @toggle-grid="wb.showGridDots.value = !wb.showGridDots.value"
          @toggle-snap="wb.snapToGrid.value = !wb.snapToGrid.value"
          @update:zoom="wb.canvasZoom.value = $event"
        />

        <LabelDataSourcePanel
          :active-tab="wb.dataSourceTab.value"
          :fields="wb.workingTemplateFields.value"
          :queue-records="wb.queueRecords.value"
          :queue-title="strainStore.labelPrintContext?.title || ''"
          :direct-form-data="wb.directFormData.value"
          :direct-copies="wb.directCopies.value"
          :direct-auto-increment="wb.directAutoIncrement.value"
          :seq-config="wb.seqConfig.value"
          :imported-file-name="wb.importedFileName.value"
          :imported-columns="wb.importedColumns.value"
          :imported-records="wb.importedRecords.value"
          :parsing-import="wb.parsingImport.value"
          :layout-mode="wb.layoutMode.value"
          :repeat-mode="wb.repeatMode.value"
          :copies="wb.copies.value"
          @update:active-tab="wb.dataSourceTab.value = $event"
          @update-direct-field="(k, v) => { wb.directFormData.value[k] = v }"
          @update-seq-field="(k, v) => { (wb.seqConfig.value as Record<string, string | number>)[k] = v }"
          @update:direct-copies="wb.directCopies.value = $event"
          @update:direct-auto-increment="wb.directAutoIncrement.value = $event"
          @update:layout-mode="wb.layoutMode.value = $event"
          @update:repeat-mode="wb.repeatMode.value = $event"
          @update:copies="wb.copies.value = $event"
          @import-file="wb.handleImportFile($event)"
          @download-sample="wb.downloadSampleExcel()"
          @open-preview="wb.openPreviewModal()"
        />
      </div>

      <div class="right-col">
        <LabelInspectorPanel
          :elements="wb.workingElements.value"
          :fields="wb.workingTemplateFields.value"
          :selected-index="wb.selectedElementIndex.value"
          :selected-element="wb.selectedElement.value"
          @select="wb.selectedElementIndex.value = $event"
          @update-element="(idx, field, val) => wb.updateElementField(idx, field, val, true)"
          @move-layer="(idx, delta) => wb.moveElementOrder(idx, delta)"
          @toggle-lock="wb.toggleElementLock($event)"
          @toggle-hidden="wb.toggleElementHidden($event)"
          @remove-element="wb.removeElement($event)"
          @add-field="(key, label, defVal) => wb.addVariableField(key, label, defVal)"
          @remove-field="wb.removeVariableField($event)"
          @insert-macro="wb.insertMacroToSelected($event)"
        />
      </div>
    </div>

    <!-- 双列分页打印确认弹窗 -->
    <dialog ref="previewDialogRef" class="studio-dialog" closedby="any" @close="wb.previewModalOpen.value = false">
      <div v-if="wb.previewModalOpen.value" class="dialog-shell">
        <header class="wb-dialog-header">
          <div>
            <h3>打印确认与双列排版预览</h3>
            <p class="sub-txt">
              目标设备：{{ wb.selectedPrinterName.value }} · 共 {{ wb.expandedPreviewRecords.value.length }} 张
              （{{ wb.previewPairs.value.length }} 组）
            </p>
          </div>
          <button type="button" class="wb-btn-outline" @click="wb.previewModalOpen.value = false">关闭</button>
        </header>
        <div class="wb-dialog-body dialog-body">
          <div class="pager-bar">
            <div class="offset-pair">
              <label>X 偏移 <input v-model.number="wb.offsetX.value" type="number" class="wb-input mini-num" /></label>
              <label>Y 偏移 <input v-model.number="wb.offsetY.value" type="number" class="wb-input mini-num" /></label>
              <label>浓度 <input v-model.number="wb.darkness.value" type="number" min="0" max="30" class="wb-input mini-num" /></label>
              <label>速度 <input v-model.number="wb.speed.value" type="number" min="1" max="8" class="wb-input mini-num" /></label>
            </div>
            <div class="pager-btns">
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="wb.previewPairsPage.value <= 0"
                @click="wb.previewPairsPage.value--"
              >
                上一组
              </button>
              <span>第 {{ wb.previewPairsPage.value + 1 }} / {{ wb.previewPairs.value.length }} 组</span>
              <button
                type="button"
                class="wb-btn-outline"
                :disabled="wb.previewPairsPage.value >= wb.previewPairs.value.length - 1"
                @click="wb.previewPairsPage.value++"
              >
                下一组
              </button>
            </div>
          </div>
          <div class="preview-pair-stage">
            <canvas ref="modalLeftCanvasRef" class="preview-canvas" />
            <canvas v-if="wb.computedSpec.value.columns > 1" ref="modalRightCanvasRef" class="preview-canvas" />
          </div>
        </div>
        <footer class="wb-dialog-footer dialog-footer">
          <button type="button" class="wb-btn-outline" @click="wb.previewModalOpen.value = false">取消</button>
          <button
            type="button"
            class="wb-btn-primary"
            :disabled="wb.printing.value"
            data-testid="lp-confirm-send-print-btn"
            @click="wb.executePrintJob()"
          >
            {{ wb.printing.value ? '正在发送打印任务...' : '确认发送给打印机' }}
          </button>
        </footer>
      </div>
    </dialog>

    <!-- ZPL 指令预览弹窗 -->
    <dialog ref="zplDialogRef" class="studio-dialog" closedby="any" @close="wb.zplModalOpen.value = false">
      <div class="dialog-shell">
        <header class="wb-dialog-header">
          <h3>原生 ZPL II 参考指令</h3>
          <button type="button" class="wb-btn-outline" @click="wb.zplModalOpen.value = false">关闭</button>
        </header>
        <div class="wb-dialog-body">
          <pre class="zpl-pre">{{ wb.zplInspectText.value }}</pre>
        </div>
      </div>
    </dialog>

    <!-- 自定义耗材弹窗 -->
    <dialog ref="mediaDialogRef" class="studio-dialog small-dialog" closedby="any">
      <div class="dialog-shell">
        <header class="wb-dialog-header">
          <h3>新增自定义耗材规格</h3>
          <button type="button" class="wb-btn-outline" @click="safeCloseDialog(mediaDialogRef, 'cancel')">关闭</button>
        </header>
        <div class="wb-dialog-body media-form">
          <label>名称 <input v-model="newMediaForm.name" class="wb-input" placeholder="如 双列 30x15mm" /></label>
          <label>单标签宽 (mm) <input v-model.number="newMediaForm.width_mm" type="number" class="wb-input" /></label>
          <label>单标签高 (mm) <input v-model.number="newMediaForm.height_mm" type="number" class="wb-input" /></label>
          <label>列数 (1/2) <input v-model.number="newMediaForm.columns" type="number" min="1" max="3" class="wb-input" /></label>
          <label>水平列距 (mm) <input v-model.number="newMediaForm.col_gap_mm" type="number" class="wb-input" /></label>
        </div>
        <footer class="wb-dialog-footer dialog-footer">
          <button type="button" class="wb-btn-outline" @click="safeCloseDialog(mediaDialogRef, 'cancel')">取消</button>
          <button type="button" class="wb-btn-primary" @click="submitCustomMedia">确认添加</button>
        </footer>
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.label-module {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 16px;
  background: #f8fafc;
  overflow-y: auto;
}
.module-toolbar {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.toolbar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.ctrl-pair {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  font-weight: 600;
  color: #475569;
}
.tpl-name-in {
  width: 190px;
}
.cap-warn {
  padding: 8px 12px;
  border-radius: 8px;
  background: #fef3c7;
  color: #92400e;
  border: 1px solid #fcd34d;
  font-size: 0.78rem;
}
.module-grid {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 330px;
  gap: 12px;
}
.left-col {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
.right-col {
  min-width: 0;
}
.studio-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  width: min(760px, 92vw);
  background: #ffffff;
}
.small-dialog {
  width: min(440px, 92vw);
}
.studio-dialog::backdrop {
  background: rgba(15, 23, 42, 0.5);
}
.dialog-shell {
  display: flex;
  flex-direction: column;
}
.sub-txt {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}
.dialog-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.pager-bar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 0.78rem;
}
.offset-pair,
.pager-btns {
  display: flex;
  align-items: center;
  gap: 8px;
}
.mini-num {
  width: 56px;
}
.preview-pair-stage {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 16px;
  padding: 18px;
  background: #e2e8f0;
  border-radius: 8px;
}
.preview-canvas {
  border: 1px solid #94a3b8;
  background: #ffffff;
}
.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.zpl-pre {
  margin: 0;
  padding: 12px;
  background: #0f172a;
  color: #e2e8f0;
  border-radius: 8px;
  font-size: 0.78rem;
  max-height: 360px;
  overflow: auto;
}
.media-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 0.8rem;
}
.media-form label {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
@media (max-width: 1080px) {
  .module-grid {
    grid-template-columns: 1fr;
  }
}
</style>
