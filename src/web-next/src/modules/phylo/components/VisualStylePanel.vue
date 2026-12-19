<script setup lang="ts">
import { usePhyloStore } from '../stores/usePhyloStore'
import type { LayoutMode } from '../types/phylo'

const emit = defineEmits<{
  (e: 'go-export'): void
}>()

const store = usePhyloStore()

const LAYOUT_OPTIONS: Array<{ value: LayoutMode; label: string }> = [
  { value: 'rect', label: '矩形' },
  { value: 'circular', label: '环形' },
  { value: 'unrooted', label: '无根' },
]

function setLayout(mode: LayoutMode): void {
  store.visual.layout = mode
}
</script>

<template>
  <div class="style-panel">
    <section class="style-group">
      <div class="group-title">拓扑与展示</div>
      <div class="seg-group">
        <button
          v-for="opt in LAYOUT_OPTIONS"
          :key="opt.value"
          type="button"
          class="seg-btn"
          :class="{ active: store.visual.layout === opt.value }"
          @click="setLayout(opt.value)"
        >
          {{ opt.label }}
        </button>
      </div>

      <div class="form-group">
        <label class="form-label">节点排序</label>
        <select v-model="store.visual.sortMode" class="neo-select" @change="store.applyLocalSort()">
          <option value="original">保持原始顺序</option>
          <option value="ladder-right">阶梯排序（大枝靠下）</option>
          <option value="ladder-left">阶梯排序（大枝靠上）</option>
          <option value="taxonomic">按名称排序</option>
          <option value="distance">按根距排序</option>
        </select>
      </div>

      <div class="chk-grid">
        <label class="chk-item">
          <input
            v-model="store.visual.useBranchLengths"
            type="checkbox"
            data-testid="phylo-style-branch-chk"
          />
          <span>按枝长绘制</span>
        </label>
        <label class="chk-item">
          <input
            v-model="store.visual.showScaleBar"
            type="checkbox"
            data-testid="phylo-style-scalebar-chk"
          />
          <span>显示比例尺</span>
        </label>
        <label class="chk-item">
          <input v-model="store.visual.alignTipLabels" type="checkbox" />
          <span>末端标签对齐</span>
        </label>
      </div>
    </section>

    <section class="style-group">
      <div class="group-title">字体与配色</div>

      <div class="form-row">
        <div class="form-group">
          <label class="form-label">字体</label>
          <select
            v-model="store.visual.fontFamily"
            class="neo-select"
            data-testid="phylo-style-font-select"
          >
            <option value="sans-serif">Sans-serif</option>
            <option value="serif">Serif (Times)</option>
            <option value="monospace">Monospace</option>
          </select>
        </div>

        <div class="form-group">
          <label class="form-label">期刊配色</label>
          <select
            v-model="store.visual.journalTheme"
            class="neo-select"
            data-testid="phylo-style-theme-select"
          >
            <option value="nature">Nature (NPG)</option>
            <option value="lancet">The Lancet</option>
            <option value="okabe_ito">Okabe-Ito</option>
            <option value="monochrome">Monochrome 黑白</option>
          </select>
        </div>
      </div>

      <div class="form-group">
        <label class="form-label">
          <span>字号</span>
          <strong>{{ store.visual.fontSize }} px</strong>
        </label>
        <input
          v-model.number="store.visual.fontSize"
          type="range"
          min="8"
          max="22"
          step="1"
          class="neo-range"
          data-testid="phylo-style-fontsize-input"
        />
      </div>

      <div class="form-group">
        <label class="form-label">
          <span>行距密度</span>
          <strong>{{ store.visual.rowSpacing }} px</strong>
        </label>
        <input
          v-model.number="store.visual.rowSpacing"
          type="range"
          min="14"
          max="48"
          step="2"
          class="neo-range"
        />
      </div>
    </section>

    <section class="style-group">
      <div class="group-title">标签与注释</div>

      <div class="form-group">
        <label class="form-label">标签格式</label>
        <select v-model="store.visual.labelFormat" class="neo-select">
          <option value="name_acc">完整名称 (编号)</option>
          <option value="name">仅显示名称</option>
          <option value="accession">仅显示编号</option>
        </select>
      </div>

      <div class="chk-grid">
        <label class="chk-item">
          <input v-model="store.visual.showLabels" type="checkbox" />
          <span>叶节点标签</span>
        </label>
        <label class="chk-item">
          <input v-model="store.visual.italicizeTaxa" type="checkbox" />
          <span>拉丁名斜体</span>
        </label>
        <label class="chk-item">
          <input
            v-model="store.visual.showSupport"
            type="checkbox"
            data-testid="phylo-style-support-chk"
          />
          <span>显示支持率</span>
        </label>
        <label class="chk-item">
          <input v-model="store.visual.highlightStrongUfboot" type="checkbox" />
          <span>高亮强支持</span>
        </label>
        <label class="chk-item">
          <input v-model="store.visual.showCladeShading" type="checkbox" />
          <span>单系支系阴影</span>
        </label>
        <label class="chk-item">
          <input v-model="store.visual.showMetadataStrips" type="checkbox" />
          <span>元数据注释轨</span>
        </label>
        <label class="chk-item">
          <input v-model="store.visual.smartLabelCull" type="checkbox" />
          <span>大树智能抽稀</span>
        </label>
      </div>

      <div v-if="store.visual.showSupport" class="form-group">
        <label class="form-label">
          <span>支持率显示阈值</span>
          <strong>>= {{ store.visual.supportThreshold }}</strong>
        </label>
        <input
          v-model.number="store.visual.supportThreshold"
          type="range"
          min="0"
          max="100"
          step="5"
          class="neo-range"
        />
      </div>
    </section>

    <div class="footer-cta">
      <div class="sync-hint">上述样式同步应用于交互树与发表级高清出图。</div>
      <button
        type="button"
        class="btn-primary-go"
        :disabled="!store.currentJob?.newick || store.isRenderingPublication"
        @click="emit('go-export')"
      >
        前往高清出图面板
      </button>
    </div>
  </div>
</template>

<style scoped>
.style-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.style-group {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.group-title {
  font-size: 12px;
  font-weight: 700;
  color: #0f172a;
}

.seg-group {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  background: #e2e8f0;
  padding: 2px;
  border-radius: 7px;
}

.seg-btn {
  border: none;
  border-radius: 5px;
  padding: 5px 6px;
  background: transparent;
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
}

.seg-btn.active {
  background: #ffffff;
  color: #0f766e;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.form-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.form-label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11px;
  font-weight: 600;
  color: #475569;
}

.neo-select {
  width: 100%;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #0f172a;
  font-size: 12px;
  padding: 5px 7px;
  box-sizing: border-box;
}

.neo-range {
  width: 100%;
  accent-color: #0f766e;
}

.chk-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px 8px;
}

.chk-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: #334155;
  cursor: pointer;
}

.footer-cta {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.sync-hint {
  font-size: 11px;
  color: #64748b;
  line-height: 1.4;
}

.btn-primary-go {
  width: 100%;
  padding: 8px 12px;
  border: none;
  border-radius: 7px;
  background: #0f766e;
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}

.btn-primary-go:hover:not(:disabled) {
  background: #0d9488;
}

.btn-primary-go:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
