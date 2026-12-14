<script setup lang="ts">
/**
 * MatchingDualTreePanel - 配型矩阵即时双进化树（UPGMA）交互预览面板
 * 直接解析后端返回的 row_newick / col_newick，绘制可滚动交互式直角系统发育树，
 * 支持点击叶节点联动跳转并高亮下方配型矩阵对应行/列，以及一键导出 .nwk 文件。
 */
import { computed, ref } from 'vue'
import { layoutRectangularTree, parseNewick, type TreeLayoutResult } from '../../../../../utils/newickTree'

interface Props {
  rowNewick: string | null
  colNewick: string | null
  activeRowLabel?: string | null
  activeColLabel?: string | null
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  activeRowLabel: null,
  activeColLabel: null,
  loading: false,
})

const emit = defineEmits<{
  (e: 'select-row', label: string): void
  (e: 'select-col', label: string): void
  (e: 'close'): void
}>()

const TREE_PLOT_WIDTH = 240
const LABEL_AREA_WIDTH = 136
const ROW_HEIGHT = 18

const searchQuery = ref('')

const rowLayout = computed<TreeLayoutResult | null>(() => {
  const root = parseNewick(props.rowNewick)
  if (!root) return null
  return layoutRectangularTree(root, {
    width: TREE_PLOT_WIDTH,
    rowHeight: ROW_HEIGHT,
    paddingX: 10,
    paddingY: 12,
  })
})

const colLayout = computed<TreeLayoutResult | null>(() => {
  const root = parseNewick(props.colNewick)
  if (!root) return null
  return layoutRectangularTree(root, {
    width: TREE_PLOT_WIDTH,
    rowHeight: ROW_HEIGHT,
    paddingX: 10,
    paddingY: 12,
  })
})

const hasAnyTree = computed(() => Boolean(rowLayout.value || colLayout.value))
const normalizedQuery = computed(() => searchQuery.value.trim().toLowerCase())

function isLeafHighlighted(name: string, activeLabel: string | null): boolean {
  if (activeLabel && name === activeLabel) return true
  if (!normalizedQuery.value) return false
  return name.toLowerCase().includes(normalizedQuery.value)
}

function downloadNewick(content: string | null, filename: string): void {
  if (!content) return
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => {
    URL.revokeObjectURL(url)
  }, 1000)
}
</script>

<template>
  <section v-if="hasAnyTree" class="dual-tree-panel" data-testid="matching-dual-tree-panel">
    <div class="dual-tree-header">
      <div class="dual-tree-title-group">
        <h5 class="dual-tree-title">即时双进化树（UPGMA 聚类）</h5>
        <span class="dual-tree-hint">
          点击任意叶节点可直接定位并高亮下方矩阵对应行或列
        </span>
      </div>
      <div class="dual-tree-actions">
        <input
          v-model="searchQuery"
          type="text"
          class="wb-input tree-search-input"
          data-testid="dual-tree-search-input"
          placeholder="高亮查找树上节点..."
        />
        <button
          type="button"
          class="wb-btn-outline tree-action-btn"
          data-testid="dual-tree-close-btn"
          @click="emit('close')"
        >
          收起树图
        </button>
      </div>
    </div>

    <div class="dual-tree-grid" :class="{ single: !(rowLayout && colLayout) }">
      <!-- 噬菌体行聚类树 -->
      <div v-if="rowLayout" class="tree-card" data-testid="row-dendrogram-card">
        <div class="tree-card-head">
          <span class="tree-card-label">
            噬菌体行进化树（{{ rowLayout.leaves.length }} 株 · 最大距离 {{ rowLayout.maxDepth.toFixed(2) }}）
          </span>
          <button
            type="button"
            class="inline-nwk-btn"
            data-testid="download-row-nwk-btn"
            @click="downloadNewick(rowNewick, 'phage_row_upgma.nwk')"
          >
            导出 .nwk
          </button>
        </div>
        <div class="tree-svg-scroll">
          <svg
            :width="TREE_PLOT_WIDTH + LABEL_AREA_WIDTH"
            :height="rowLayout.height"
            class="dendrogram-svg"
            data-testid="row-dendrogram-svg"
          >
            <g class="tree-edges">
              <line
                v-for="(seg, idx) in rowLayout.segments"
                :key="`r-seg-${idx}`"
                :x1="seg.x1"
                :y1="seg.y1"
                :x2="seg.x2"
                :y2="seg.y2"
                class="tree-edge-line"
              />
            </g>
            <g class="tree-leaves">
              <g
                v-for="leaf in rowLayout.leaves"
                :key="`r-leaf-${leaf.leafIndex}`"
                class="tree-leaf-node"
                :class="{ active: isLeafHighlighted(leaf.name, activeRowLabel) }"
                :data-testid="`row-tree-leaf-${leaf.name}`"
                @click="emit('select-row', leaf.name)"
              >
                <circle :cx="leaf.x" :cy="leaf.y" r="2.6" class="leaf-dot" />
                <text :x="leaf.x + 6" :y="leaf.y + 3.5" class="leaf-label">
                  {{ leaf.name }}
                </text>
              </g>
            </g>
          </svg>
        </div>
      </div>

      <!-- 宿主菌列聚类树 -->
      <div v-if="colLayout" class="tree-card" data-testid="col-dendrogram-card">
        <div class="tree-card-head">
          <span class="tree-card-label">
            宿主菌列进化树（{{ colLayout.leaves.length }} 株 · 最大距离 {{ colLayout.maxDepth.toFixed(2) }}）
          </span>
          <button
            type="button"
            class="inline-nwk-btn"
            data-testid="download-col-nwk-btn"
            @click="downloadNewick(colNewick, 'host_col_upgma.nwk')"
          >
            导出 .nwk
          </button>
        </div>
        <div class="tree-svg-scroll">
          <svg
            :width="TREE_PLOT_WIDTH + LABEL_AREA_WIDTH"
            :height="colLayout.height"
            class="dendrogram-svg"
            data-testid="col-dendrogram-svg"
          >
            <g class="tree-edges">
              <line
                v-for="(seg, idx) in colLayout.segments"
                :key="`c-seg-${idx}`"
                :x1="seg.x1"
                :y1="seg.y1"
                :x2="seg.x2"
                :y2="seg.y2"
                class="tree-edge-line"
              />
            </g>
            <g class="tree-leaves">
              <g
                v-for="leaf in colLayout.leaves"
                :key="`c-leaf-${leaf.leafIndex}`"
                class="tree-leaf-node"
                :class="{ active: isLeafHighlighted(leaf.name, activeColLabel) }"
                :data-testid="`col-tree-leaf-${leaf.name}`"
                @click="emit('select-col', leaf.name)"
              >
                <circle :cx="leaf.x" :cy="leaf.y" r="2.6" class="leaf-dot" />
                <text :x="leaf.x + 6" :y="leaf.y + 3.5" class="leaf-label">
                  {{ leaf.name }}
                </text>
              </g>
            </g>
          </svg>
        </div>
      </div>
    </div>

    <div v-if="loading" class="tree-loading-tip">正在重新计算 UPGMA 聚类树...</div>
  </section>
</template>

<style scoped>
.dual-tree-panel {
  border: 1px solid #dbeafe;
  border-radius: 10px;
  background: #f8fbff;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.dual-tree-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}

.dual-tree-title-group {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}

.dual-tree-title {
  margin: 0;
  font-size: 0.84rem;
  color: #0f172a;
}

.dual-tree-hint {
  font-size: 0.74rem;
  color: #64748b;
}

.dual-tree-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.tree-search-input {
  width: 170px;
  padding: 3px 8px;
  font-size: 0.75rem;
}

.tree-action-btn {
  padding: 3px 10px;
  font-size: 0.74rem;
}

.dual-tree-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.dual-tree-grid.single {
  grid-template-columns: minmax(0, 1fr);
}

.tree-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.tree-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
}

.tree-card-label {
  font-size: 0.75rem;
  font-weight: 600;
  color: #334155;
}

.inline-nwk-btn {
  border: none;
  background: transparent;
  padding: 0;
  color: #2563eb;
  font-size: 0.73rem;
  font-weight: 600;
  cursor: pointer;
}

.inline-nwk-btn:hover {
  text-decoration: underline;
}

.tree-svg-scroll {
  max-height: 260px;
  overflow: auto;
  padding: 4px 6px;
}

.dendrogram-svg {
  display: block;
}

.tree-edge-line {
  stroke: #475569;
  stroke-width: 1.2;
  fill: none;
}

.tree-leaf-node {
  cursor: pointer;
}

.leaf-dot {
  fill: #2563eb;
  transition: fill 0.12s ease;
}

.leaf-label {
  font-size: 11px;
  fill: #1e293b;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.tree-leaf-node:hover .leaf-label,
.tree-leaf-node.active .leaf-label {
  fill: #1d4ed8;
  font-weight: 700;
}

.tree-leaf-node:hover .leaf-dot,
.tree-leaf-node.active .leaf-dot {
  fill: #dc2626;
}

.tree-loading-tip {
  font-size: 0.75rem;
  color: #2563eb;
}

@media (max-width: 900px) {
  .dual-tree-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
