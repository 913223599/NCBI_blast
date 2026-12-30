<script setup lang="ts">
/**
 * ContigSelector - 多序列 FASTA 交互式 Contig 选择与筛选通用生物组件
 */
import { computed, ref, watch } from 'vue'
import { BioAlertBanner, BioEmptyState } from '../ui'

export interface BioContigMetaItem {
  id: string
  description?: string
  length_bp: number
  gc_content: number
  selected?: boolean
}

const props = defineProps<{
  contigs: BioContigMetaItem[]
  totalLength: number
  overallGc: number
}>()

const emit = defineEmits<{
  (e: 'update:selection', selectedIds: string[]): void
}>()

const selectedIds = ref<Set<string>>(new Set())
const searchQuery = ref<string>('')
const lastSelectedIndex = ref<number | null>(null)

function emitSelected(): void {
  emit('update:selection', Array.from(selectedIds.value))
}

watch(
  () => props.contigs,
  (newContigs) => {
    if (newContigs && newContigs.length > 0) {
      selectedIds.value = new Set(newContigs.map((c) => c.id))
    } else {
      selectedIds.value.clear()
    }
    emitSelected()
  },
  { immediate: true }
)

const filteredContigs = computed(() => {
  const q = searchQuery.value.toLowerCase().trim()
  if (!q) return props.contigs
  return props.contigs.filter(
    (c) =>
      c.id.toLowerCase().includes(q) ||
      Boolean(c.description && c.description.toLowerCase().includes(q))
  )
})

const maxContigLen = computed(() => {
  if (props.contigs.length === 0) return 1
  return Math.max(1, ...props.contigs.map((c) => c.length_bp))
})

const selectedStats = computed(() => {
  const count = selectedIds.value.size
  let len = 0
  for (const c of props.contigs) {
    if (selectedIds.value.has(c.id)) {
      len += c.length_bp
    }
  }
  const pct = props.totalLength > 0 ? (len / props.totalLength) * 100.0 : 0.0
  return {
    count,
    length: len,
    lengthPct: pct.toFixed(1),
  }
})

function toggleSelect(id: string, event?: MouseEvent | Event, index?: number): void {
  if (
    event &&
    (event as MouseEvent).shiftKey &&
    lastSelectedIndex.value !== null &&
    index !== undefined
  ) {
    const start = Math.min(lastSelectedIndex.value, index)
    const end = Math.max(lastSelectedIndex.value, index)
    const shouldSelect = !selectedIds.value.has(id)
    for (let i = start; i <= end; i++) {
      const targetItem = filteredContigs.value[i]
      if (!targetItem) continue
      if (shouldSelect) selectedIds.value.add(targetItem.id)
      else selectedIds.value.delete(targetItem.id)
    }
  } else if (selectedIds.value.has(id)) {
    selectedIds.value.delete(id)
  } else {
    selectedIds.value.add(id)
  }
  if (index !== undefined) {
    lastSelectedIndex.value = index
  }
  emitSelected()
}

function selectAll(): void {
  selectedIds.value = new Set(props.contigs.map((c) => c.id))
  emitSelected()
}

function deselectAll(): void {
  selectedIds.value.clear()
  emitSelected()
}

function invertSelection(): void {
  const newSet = new Set<string>()
  for (const c of props.contigs) {
    if (!selectedIds.value.has(c.id)) newSet.add(c.id)
  }
  selectedIds.value = newSet
  emitSelected()
}

function filterByMinLength(minBp: number): void {
  selectedIds.value = new Set(props.contigs.filter((c) => c.length_bp >= minBp).map((c) => c.id))
  emitSelected()
}

function filterTopN(n: number): void {
  selectedIds.value = new Set(props.contigs.slice(0, n).map((c) => c.id))
  emitSelected()
}

function formatNumber(num: number): string {
  return (num || 0).toLocaleString()
}
</script>

<template>
  <div class="contig-selector-card">
    <div class="selector-header">
      <div class="header-title-box">
        <div class="title-with-badge">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2">
            <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
          </svg>
          <span class="header-title">序列筛选与分析范围 (Contigs Selection)</span>
          <span class="contig-total-badge">共 {{ contigs.length }} 条序列</span>
        </div>
        <div class="header-desc">
          检测到文件包含多条 Contig，您可按需勾选主要序列片段以避免垃圾碎片干扰或加速分析。
        </div>
      </div>

      <div class="stats-pill" :class="{ warning: selectedStats.count === 0 }">
        <div class="stat-col">
          <span class="stat-label">已选中</span>
          <span class="stat-val highlight">
            {{ selectedStats.count }} <span class="sub-unit">/ {{ contigs.length }} 条</span>
          </span>
        </div>
        <div class="stat-divider"></div>
        <div class="stat-col">
          <span class="stat-label">分析长度</span>
          <span class="stat-val">{{ formatNumber(selectedStats.length) }} bp</span>
        </div>
        <div class="stat-divider"></div>
        <div class="stat-col">
          <span class="stat-label">总长占比</span>
          <span class="stat-val">{{ selectedStats.lengthPct }}%</span>
        </div>
      </div>
    </div>

    <div class="selector-toolbar">
      <div class="quick-btns">
        <button type="button" class="btn-tool" @click="selectAll">全选</button>
        <button type="button" class="btn-tool" @click="deselectAll">全不选</button>
        <button type="button" class="btn-tool" @click="invertSelection">反选</button>
        <span class="toolbar-sep">|</span>
        <button type="button" class="btn-preset" @click="filterByMinLength(500)">>= 500 bp</button>
        <button type="button" class="btn-preset" @click="filterByMinLength(1000)">>= 1,000 bp</button>
        <button v-if="contigs.length > 10" type="button" class="btn-preset" @click="filterTopN(10)">
          Top 10 最长
        </button>
        <button v-if="contigs.length > 20" type="button" class="btn-preset" @click="filterTopN(20)">
          Top 20 最长
        </button>
      </div>

      <div class="search-box">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="2">
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <input
          v-model="searchQuery"
          type="text"
          placeholder="搜索 Contig ID / 描述..."
          class="search-input"
        />
        <button v-if="searchQuery" type="button" class="clear-search" @click="searchQuery = ''">&times;</button>
      </div>
    </div>

    <div class="contig-table-container">
      <table class="contig-table">
        <thead>
          <tr>
            <th width="44" class="col-chk">
              <input
                type="checkbox"
                :checked="selectedStats.count === contigs.length && contigs.length > 0"
                :indeterminate="selectedStats.count > 0 && selectedStats.count < contigs.length"
                @change="selectedStats.count === contigs.length ? deselectAll() : selectAll()"
              />
            </th>
            <th width="50">#</th>
            <th width="280">Contig ID</th>
            <th width="140">长度 (bp)</th>
            <th>长度占比</th>
            <th width="90">GC 含量</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(item, idx) in filteredContigs"
            :key="item.id"
            class="contig-row"
            :class="{ 'is-selected': selectedIds.has(item.id) }"
            @click="toggleSelect(item.id, $event, idx)"
          >
            <td class="col-chk" @click.stop>
              <input
                type="checkbox"
                :checked="selectedIds.has(item.id)"
                @change="toggleSelect(item.id, $event, idx)"
              />
            </td>
            <td class="col-idx">{{ idx + 1 }}</td>
            <td class="col-id" :title="item.id">
              <span class="contig-id-text">{{ item.id }}</span>
              <span v-if="item.description" class="contig-desc-text">{{ item.description }}</span>
            </td>
            <td class="col-len">{{ formatNumber(item.length_bp) }}</td>
            <td class="col-bar">
              <div class="len-bar-track">
                <div
                  class="len-bar-fill"
                  :style="{ width: `${Math.max(2, Math.round((item.length_bp / maxContigLen) * 100))}%` }"
                ></div>
              </div>
            </td>
            <td class="col-gc">
              <span class="gc-tag">{{ item.gc_content }}%</span>
            </td>
          </tr>
          <tr v-if="filteredContigs.length === 0">
            <td colspan="6">
              <BioEmptyState title="未找到匹配的 Contig 条目" :compact="true" icon="search" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <BioAlertBanner
      v-if="selectedStats.count === 0"
      tone="warning"
      message="请至少选择 1 条 Contig 序列以启动分析。"
    />
  </div>
</template>

<style scoped>
.contig-selector-card {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 10px;
  padding: 16px;
  margin-bottom: 16px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04);
}
.selector-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 14px;
}
.header-title-box { flex: 1; }
.title-with-badge { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.header-title { font-size: 14px; font-weight: 700; color: var(--text-primary); }
.contig-total-badge {
  background: var(--accent-blue-soft);
  color: var(--accent-blue);
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 12px;
  border: 1px solid var(--accent-blue-border);
}
.header-desc { font-size: 12px; color: var(--text-muted); line-height: 1.4; }
.stats-pill {
  display: flex;
  align-items: center;
  background: var(--bg-surface);
  border: 1px solid var(--border-strong);
  border-radius: 8px;
  padding: 6px 14px;
  gap: 12px;
}
.stats-pill.warning { border-color: var(--bio-red-300); background: var(--tone-error-bg); }
.stat-col { display: flex; flex-direction: column; align-items: flex-end; }
.stat-label { font-size: 10px; color: var(--text-muted); font-weight: 600; text-transform: uppercase; }
.stat-val { font-size: 13px; font-weight: 700; color: var(--text-primary); }
.stat-val.highlight { color: var(--accent-blue); }
.sub-unit { font-size: 11px; font-weight: 500; color: var(--text-subtle); }
.stat-divider { width: 1px; height: 24px; background: var(--border-color); }
.selector-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.quick-btns { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.btn-tool {
  background: var(--bg-subtle);
  border: 1px solid var(--border-strong);
  color: var(--bio-slate-700);
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 5px;
  cursor: pointer;
}
.btn-tool:hover { background: var(--border-color); color: var(--text-strong); }
.toolbar-sep { color: var(--border-strong); font-size: 12px; margin: 0 2px; }
.btn-preset {
  background: var(--bio-green-50);
  border: 1px solid var(--bio-green-200);
  color: var(--bio-green-800);
  font-size: 11px;
  font-weight: 600;
  padding: 4px 8px;
  border-radius: 5px;
  cursor: pointer;
}
.btn-preset:hover { background: var(--bio-green-100); border-color: var(--bio-green-300); }
.search-box {
  display: flex;
  align-items: center;
  background: var(--bg-surface);
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  padding: 4px 8px;
  gap: 6px;
  width: 220px;
}
.search-input { border: none; background: transparent; font-size: 12px; color: var(--text-primary); outline: none; width: 100%; }
.clear-search { border: none; background: transparent; color: var(--text-subtle); font-size: 14px; cursor: pointer; }
.contig-table-container { max-height: 280px; overflow-y: auto; border: 1px solid var(--border-color); border-radius: 6px; }
.contig-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.contig-table thead { position: sticky; top: 0; background: var(--bg-surface); z-index: var(--z-base); }
.contig-table th { padding: 8px 10px; text-align: left; font-weight: 600; color: var(--text-secondary); border-bottom: 1px solid var(--border-color); }
.contig-table td { padding: 6px 10px; border-bottom: 1px solid var(--border-light); color: var(--bio-slate-700); }
.contig-row { cursor: pointer; transition: background 0.1s; }
.contig-row:hover { background: var(--bg-surface); }
.contig-row.is-selected { background: var(--accent-blue-soft); }
.contig-row.is-selected:hover { background: var(--status-running-bg); }
.col-chk { text-align: center; }
.col-idx { color: var(--text-subtle); font-size: 11px; }
.col-id { max-width: 280px; }
.contig-id-text { font-weight: 700; color: var(--text-strong); display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.contig-desc-text { font-size: 10px; color: var(--text-muted); display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.col-len { font-weight: 600; color: var(--text-primary); font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
.col-bar { vertical-align: middle; }
.len-bar-track { height: 6px; background: var(--border-color); border-radius: 3px; overflow: hidden; width: 100%; }
.len-bar-fill { height: 100%; background: linear-gradient(90deg, var(--bio-blue-500), var(--bio-blue-400)); border-radius: 3px; }
.gc-tag { background: var(--bg-subtle); color: var(--text-secondary); font-size: 11px; font-weight: 600; padding: 2px 6px; border-radius: 4px; }
.empty-hint { text-align: center; padding: 20px; color: var(--text-subtle); }
.warning-alert {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding: 8px 12px;
  background: var(--tone-error-bg);
  border: 1px solid var(--tone-error-border);
  border-radius: 6px;
  color: var(--bio-red-600);
  font-size: 12px;
  font-weight: 600;
}
</style>
