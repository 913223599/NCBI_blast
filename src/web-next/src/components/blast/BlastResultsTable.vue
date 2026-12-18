<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useBlastStore, type BlastHit } from '../../stores/blast'
import { useAppStore } from '../../stores/app'
import { useStrainStore, type PreservationDraftItem } from '../../stores/strain'
import { useRouter } from 'vue-router'
import { getBridge } from '../../bridge'
import { useI18n } from '../../locales'
import {
  focusNextOriginalCodeInput,
  normalizeOriginalCodeValue,
  parseOriginalCodesFromClipboard,
} from '../../utils/originalCodePaste'
import { handleTableCellArrowNavigation } from '../../utils/tableKeyboardNav'
import TranslateSplicer from './TranslateSplicer.vue'

defineProps<{
  isTranslating: boolean
}>()

const emit = defineEmits<{
  (e: 'viewAllHits', csvFile: string, queryTitle: string): void
  (e: 'showAlignmentMap', hit: BlastHit): void
  (e: 'translateAll'): void
  (e: 'exportResults'): void
}>()

const blast = useBlastStore()
const appStore = useAppStore()
const strainStore = useStrainStore()
const router = useRouter()
const { t } = useI18n()

const selectedRowKeys = ref<Set<number>>(new Set())
const selectionAnchorIdx = ref<number | null>(null)
const blastTableBodyRef = ref<HTMLElement | null>(null)
let suppressNextChangeIdx: number | null = null

watch(
  () => [blast.activeTaskId, blast.results.length] as const,
  () => {
    selectedRowKeys.value = new Set()
    selectionAnchorIdx.value = null
    suppressNextChangeIdx = null
  }
)

const isAllSelected = computed(
  () => blast.results.length > 0 && selectedRowKeys.value.size === blast.results.length
)

function formatBlastPhageIctv(hit: BlastHit): string {
  const ictv = hit.phagescopeIctv
  if (!ictv) return ''
  const parts = [ictv.family, ictv.genus, ictv.species].filter((v): v is string => Boolean(v && v.trim()))
  return parts.length > 0 ? parts.join(' / ') : (ictv.taxonomy || '')
}

function toggleSelectAllHits(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  if (checked) {
    selectedRowKeys.value = new Set(blast.results.map((_, i) => i))
  } else {
    selectedRowKeys.value = new Set()
  }
  selectionAnchorIdx.value = null
}

function applyRowSelection(idx: number, useShift: boolean): void {
  const next = new Set(selectedRowKeys.value)
  if (useShift && selectionAnchorIdx.value !== null) {
    const start = Math.min(selectionAnchorIdx.value, idx)
    const end = Math.max(selectionAnchorIdx.value, idx)
    for (let i = start; i <= end; i += 1) {
      next.add(i)
    }
  } else if (next.has(idx)) {
    next.delete(idx)
  } else {
    next.add(idx)
  }
  selectedRowKeys.value = next
  selectionAnchorIdx.value = idx
}

function handleCheckInputClick(idx: number, event: MouseEvent): void {
  suppressNextChangeIdx = idx
  queueMicrotask(() => {
    if (suppressNextChangeIdx === idx) {
      suppressNextChangeIdx = null
    }
  })
  applyRowSelection(idx, event.shiftKey)
}

function handleCheckInputChange(idx: number, event: Event): void {
  if (suppressNextChangeIdx === idx) {
    suppressNextChangeIdx = null
    return
  }
  const checked = (event.target as HTMLInputElement).checked
  const next = new Set(selectedRowKeys.value)
  if (checked) {
    next.add(idx)
  } else {
    next.delete(idx)
  }
  selectedRowKeys.value = next
  selectionAnchorIdx.value = idx
}

function toggleSelectHit(idx: number, event?: MouseEvent): void {
  applyRowSelection(idx, Boolean(event?.shiftKey))
}

function selectHighIdentityHits(): void {
  const next = new Set<number>()
  blast.results.forEach((hit, idx) => {
    if (hit.status !== 'pending' && Number(hit.identity) >= 97) {
      next.add(idx)
    }
  })
  selectedRowKeys.value = next
  appStore.showNotification(`已选中匹配率 >= 97% 的结果 ${next.size} 条`, 'info')
}

function invertSelectHits(): void {
  const next = new Set<number>()
  blast.results.forEach((_hit, idx) => {
    if (!selectedRowKeys.value.has(idx)) {
      next.add(idx)
    }
  })
  selectedRowKeys.value = next
}

function clearSelectHits(): void {
  selectedRowKeys.value = new Set()
  selectionAnchorIdx.value = null
}

/**
 * 翻译切换逻辑
 */
const hasActiveTranslation = computed(() => {
  // 只有当有任意一项真正展示了译文时，才认为当前是“翻译状态”
  return blast.results.some(h => h.translatedName && h.showOriginal === false)
})

function toggleTranslateAll() {
  const isCurrentlyShowingTranslation = hasActiveTranslation.value

  if (isCurrentlyShowingTranslation) {
    // 切换回原文：让所有具有译文的项都强制显示原文
    blast.results.forEach(h => {
      if (h.translatedName) h.showOriginal = true
    })
  } else {
    // 准备显示译文
    const untranslatedItems = blast.results.filter(h => h.speciesName && h.speciesName !== 'Unknown' && !h.translatedName)

    // 如果存在尚未翻译的有效条目，触发批量翻译补充剩余部分
    if (untranslatedItems.length > 0) {
      emit('translateAll')
    }

    // 把已有译文的全部拉出来显示
    blast.results.forEach(h => {
      if (h.translatedName) h.showOriginal = false
    })
  }
}

function handleRowTranslate(h: BlastHit) {
  if (h.translatedName) {
    // 已经有翻译了，单纯在这两条之间切换
    h.showOriginal = h.showOriginal !== true
  } else if (h.speciesName && h.speciesName !== 'Unknown' && !h.isTranslating) {
    // 按需发起单条翻译
    h.isTranslating = true
    getBridge().translate_text?.(h.speciesName, 'species', (translated: string) => {
      h.isTranslating = false
      if (translated && translated !== h.speciesName) {
        // 调用 store 的统一更新接口，实现当前行及全局同名项联动
        blast.updateTranslation(h.speciesName, translated)
        h.showOriginal = false
      }
    })
  }
}

function extractTopItem(raw: unknown = ''): string {
  const str = String(raw || '')
  const firstPart = str.split(',')[0] || ''
  const secondPart = firstPart.split('(')[0] || ''
  const thirdPart = secondPart.split(';')[0] || ''
  return thirdPart.trim()
}

function hitToPreservationDraft(hit: BlastHit): PreservationDraftItem {
  const topTranslated = extractTopItem(hit.translatedName || '')
  const topOriginal = extractTopItem(hit.speciesName || '')
  const hasTranslation = Boolean(topTranslated && topTranslated !== topOriginal)
  const speciesCn = hasTranslation ? topTranslated : ''
  const speciesLatin = topOriginal || ''
  const displaySpecies = hasTranslation ? `${topTranslated} (${topOriginal})` : (topOriginal || hit.queryTitle)

  return {
    source_module: 'blast',
    original_code: normalizeOriginalCodeValue(hit.originalCode),
    species_cn: speciesCn,
    species_latin: speciesLatin,
    species: displaySpecies,
    accession: hit.accession && hit.accession !== '-' ? hit.accession : '',
    sequence: hit.rawSequence || '',
    identity: hit.identity,
    evalue: String(hit.evalue ?? ''),
  }
}

function sendHitsToPreservation(hits: BlastHit[]): void {
  if (hits.length === 0) return
  const drafts = hits.map(hitToPreservationDraft)
  strainStore.enqueuePreservationDrafts(drafts)
  strainStore.openPreservationWorkbench()
  void router.push('/strain/catalog')
  appStore.showNotification(`已将 ${drafts.length} 株菌株加入批量保藏队列`, 'success')
}

/**
 * 样本一键入库（并入统一保藏队列）
 */
function saveToStore(hit: BlastHit) {
  sendHitsToPreservation([hit])
}

function preserveSelectedHits(): void {
  const picked = blast.results.filter((_, idx) => selectedRowKeys.value.has(idx))
  if (picked.length === 0) {
    appStore.showNotification('请先勾选需要保藏的菌株', 'warning')
    return
  }
  sendHitsToPreservation(picked)
}

function handleBlastOriginalCodeInput(hit: BlastHit, event: Event): void {
  hit.originalCode = (event.target as HTMLInputElement).value
}

function handleBlastOriginalCodePaste(startIdx: number, event: ClipboardEvent): void {
  const rawText = event.clipboardData?.getData('text') || ''
  if (!/[\r\n]/.test(rawText)) return
  const values = parseOriginalCodesFromClipboard(rawText)
  if (values.length <= 1) return
  event.preventDefault()
  let applied = 0
  for (let i = 0; i < values.length; i += 1) {
    const targetHit = blast.results[startIdx + i]
    if (!targetHit) break
    targetHit.originalCode = values[i] ?? ''
    applied += 1
  }
  if (applied > 0) {
    appStore.showNotification(`已批量填入 ${applied} 条原始编号`, 'success')
  }
}

function handleBlastOriginalCodeEnter(idx: number, event: KeyboardEvent): void {
  if (event.isComposing) return
  event.preventDefault()
  focusNextOriginalCodeInput(blastTableBodyRef.value, 'blast-original-code-input-', idx + 1)
}

function handleBlastTableKeydown(event: KeyboardEvent): void {
  handleTableCellArrowNavigation(event, blastTableBodyRef.value)
}

function openNcbi(accession: string): void {
  if (!accession || accession === '-' || accession === 'N/A') {
    appStore.showNotification(t('blast.notify.no_accession'), 'warning')
    return
  }
  const url = `https://www.ncbi.nlm.nih.gov/nuccore/${accession}`
  try {
    getBridge().open_external_url(url)
  } catch {
    window.open(url, '_blank', 'noopener,noreferrer')
  }
}
</script>

<template>
  <div class="blast-results-container">
    <div class="results-header">
      <div class="title">{{ blast.resultTitle }}</div>
      <div class="actions">
        <button
          type="button"
          class="btn-quick-pick"
          data-testid="blast-quick-high-id-btn"
          :disabled="blast.results.length === 0"
          @click="selectHighIdentityHits"
        >
          选≥97%
        </button>
        <button
          type="button"
          class="btn-quick-pick"
          data-testid="blast-quick-invert-btn"
          :disabled="blast.results.length === 0"
          @click="invertSelectHits"
        >
          反选
        </button>
        <button
          v-if="selectedRowKeys.size > 0"
          type="button"
          class="btn-quick-pick"
          data-testid="blast-quick-clear-btn"
          @click="clearSelectHits"
        >
          清空
        </button>
        <button
          type="button"
          class="btn-batch-preserve"
          data-testid="blast-batch-preserve-btn"
          :disabled="selectedRowKeys.size === 0"
          @click="preserveSelectedHits"
        >
          批量保藏 ({{ selectedRowKeys.size }})
        </button>
        <button type="button" class="btn-ai" @click="toggleTranslateAll" :disabled="isTranslating">
          {{ hasActiveTranslation ? t('label_source_en') : t('blast.btn.trans') }}
        </button>
        <button type="button" class="btn-export" @click="emit('exportResults')">{{ t('blast.btn.export') }}</button>
      </div>
    </div>
    <div class="table-wrapper scroll-v">
      <table v-if="blast.results.length > 0">
        <thead>
          <tr>
            <th class="col-check">
              <input
                type="checkbox"
                aria-label="全选菌株"
                :checked="isAllSelected"
                @change="toggleSelectAllHits"
              />
            </th>
            <th class="col-original-code">原始编号</th>
            <th class="col-query">{{ t('blast.res.query') }}</th>
            <th class="col-detail">{{ t('blast.res.detail') }}</th>
            <th class="col-identity">{{ t('blast.res.id') }}</th>
            <th class="col-evalue">{{ t('blast.res.eval') }}</th>
            <th class="col-ncbi">NCBI</th>
            <th class="col-actions">{{ t('blast.res.actions') }}</th>
          </tr>
        </thead>
        <tbody ref="blastTableBodyRef" @keydown="handleBlastTableKeydown">
          <tr v-for="(h, idx) in blast.results" :key="h.queryTitle + idx" class="blast-row-neo"
            :class="{ 'translating-pulse': h.isTranslating }">
            <td class="col-check" @click.stop="toggleSelectHit(idx, $event)">
              <input
                type="checkbox"
                :checked="selectedRowKeys.has(idx)"
                :data-testid="`blast-row-check-${idx}`"
                @click.stop="handleCheckInputClick(idx, $event)"
                @change="handleCheckInputChange(idx, $event)"
              />
            </td>
            <td class="col-original-code">
              <input
                type="text"
                class="blast-original-code-input"
                :class="{ filled: Boolean((h.originalCode || '').trim()) }"
                :value="h.originalCode || ''"
                :data-testid="`blast-original-code-input-${idx}`"
                placeholder="输入或粘贴原编号"
                @click.stop
                @input="handleBlastOriginalCodeInput(h, $event)"
                @paste="handleBlastOriginalCodePaste(idx, $event)"
                @keydown.enter="handleBlastOriginalCodeEnter(idx, $event)"
              />
            </td>
            <td class="col-query mono">
              <div
                class="query-title-clamp"
                :title="h.queryTitle"
                :data-testid="`blast-query-title-${idx}`"
              >
                {{ h.queryTitle }}
              </div>
            </td>
            <td class="detail-cell-neo col-detail" role="button" tabindex="0" @click="handleRowTranslate(h)"
              @keydown.enter.prevent="handleRowTranslate(h)" @keydown.space.prevent="handleRowTranslate(h)">
              <div class="sp">
                <TranslateSplicer :original="h.speciesName" :translated="h.translatedName"
                  :showOriginal="h.showOriginal" />
              </div>
              <div class="st">{{ h.genusStrain }}</div>
              <div class="gs">{{ h.geneSource }}</div>
              <div
                v-if="h.phagescopeIctv || h.phagescopeHost || h.phagescopeVotu?.votu_id"
                class="ps-phage-meta"
                @click.stop
              >
                <span class="ps-meta-tag">PhageScope</span>
                <span v-if="formatBlastPhageIctv(h)" class="ps-meta-item">{{ formatBlastPhageIctv(h) }}</span>
                <span v-if="h.phagescopeHost" class="ps-meta-item">宿主: {{ h.phagescopeHost }}</span>
                <span v-if="h.phagescopeVotu?.votu_id" class="ps-meta-item mono">
                  {{ h.phagescopeVotu.votu_id }}<template v-if="h.phagescopeVotu.votu_size"> ({{ h.phagescopeVotu.votu_size }}株)</template>
                </span>
              </div>
              <button v-if="h.csvFile" type="button" class="view-all-link"
                @click.stop="emit('viewAllHits', h.csvFile, h.queryTitle)">
                {{ t('blast.res.view_all') }} ({{ h.csvFile ? '更多' : '0' }}) →
              </button>
            </td>
            <td class="col-identity">
              <div v-if="h.status === 'pending'" class="pending-spinner">
                <span class="spinner-text">计算中</span>
              </div>
              <div v-else class="id-val" :class="h.identity >= 97 ? 'high-id' : 'low-id'">
                {{ h.identity.toFixed(1) }}%
              </div>
            </td>
            <td class="col-evalue mono">{{ h.evalue }}</td>
            <td class="col-ncbi">
              <button type="button" v-if="h.accession && h.accession !== '-' && h.accession !== 'N/A'" class="link-btn"
                @click="openNcbi(h.accession)" title="NCBI">查看</button>
              <span v-else class="no-link">-</span>
            </td>
            <td class="col-actions">
              <div class="row-actions-group">
                <button type="button" class="btn-action-vis" @click="emit('showAlignmentMap', h)">{{ t('blast.btn.vis')
                }}</button>
                <button type="button" class="btn-action-save" @click="saveToStore(h)">{{ t('blast.btn.save') }}</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="empty-hint">
        <p>{{ t('blast.hist.empty') }}</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.blast-results-container {
  display: flex;
  flex-direction: column;
  height: 100%;
  flex: 1;
  overflow: hidden;
}

.results-header {
  height: 60px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  background: white;
  border-bottom: 1px solid #e2e8f0;
}

.results-header .title {
  font-weight: 700;
  color: #1e293b;
}

.results-header .actions {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.btn-quick-pick {
  padding: 6px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
}

.btn-quick-pick:hover:not(:disabled) {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.btn-quick-pick:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.col-original-code {
  width: 140px;
  min-width: 120px;
}

.blast-original-code-input {
  width: 100%;
  box-sizing: border-box;
  padding: 4px 7px;
  border: 1px solid #cbd5e1;
  border-radius: 5px;
  font-family: Consolas, monospace;
  font-size: 12px;
  color: #0f172a;
  background: #ffffff;
}

.blast-original-code-input:focus {
  outline: none;
  border-color: #2563eb;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.14);
}

.blast-original-code-input.filled {
  background: #f0f9ff;
  border-color: #93c5fd;
}

.table-wrapper {
  flex: 1;
  overflow: auto;
  padding: 20px;
}

table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
}

th {
  text-align: left;
  padding: 12px 16px;
  background: #f8fafc;
  color: #64748b;
  font-size: 0.75rem;
  font-weight: 600;
  text-transform: uppercase;
  border-bottom: 1px solid #e2e8f0;
}

td {
  padding: 16px;
  border-bottom: 1px solid #f1f5f9;
  vertical-align: top;
}

.blast-row-neo:hover {
  background: #f8fafc;
}

/* 仅对首折之外的长结果列表行启用延迟渲染，避免影响首屏内容绘制 */
.blast-row-neo:nth-child(n + 16) {
  content-visibility: auto;
  contain-intrinsic-size: auto none auto 92px;
}

.mono {
  font-family: 'JetBrains Mono', 'Fira Code', monospace;
  font-size: 0.8rem;
  color: #475569;
}

.col-query {
  width: 220px;
  min-width: 150px;
  max-width: 240px;
}

.query-title-clamp {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
  text-overflow: ellipsis;
  overflow-wrap: anywhere;
  word-break: break-all;
  white-space: normal;
  line-height: 1.45;
  max-height: calc(1.45em * 2);
  max-width: 220px;
}

.col-detail {
  min-width: 200px;
  overflow-wrap: anywhere;
}

.col-identity,
.col-evalue,
.col-ncbi,
.col-actions {
  white-space: nowrap;
}

.row-actions-group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.detail-cell-neo .sp {
  font-weight: 700;
  color: #111827;
  margin-bottom: 4px;
}

.detail-cell-neo .st {
  font-size: 0.8rem;
  color: #2563eb;
  margin-bottom: 2px;
}

.detail-cell-neo .gs {
  font-size: 0.75rem;
  color: #64748b;
}

.ps-phage-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  margin-top: 5px;
  font-size: 0.72rem;
  color: #334155;
}

.ps-meta-tag {
  display: inline-block;
  padding: 1px 5px;
  border-radius: 4px;
  font-weight: 700;
  background: #eff6ff;
  color: #1d4ed8;
  border: 1px solid #bfdbfe;
}

.ps-meta-item {
  display: inline-block;
  padding: 1px 5px;
  border-radius: 4px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.view-all-link {
  margin-top: 8px;
  padding: 0;
  border: none;
  background: transparent;
  font-size: 0.75rem;
  color: #2563eb;
  cursor: pointer;
  font-weight: 600;
  display: inline-block;
  text-align: left;
}

.view-all-link:hover {
  text-decoration: underline;
}

.id-val {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 700;
  font-size: 0.95rem;
}

.high-id {
  color: #059669;
}

.low-id {
  color: #ea580c;
}

.link-btn {
  background: #f1f5f9;
  border: none;
  padding: 6px 10px;
  border-radius: 6px;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.2s;
}

.link-btn:hover {
  background: #e2e8f0;
}

.btn-action-vis,
.btn-action-save {
  border: none;
  border-radius: 6px;
  padding: 6px 12px;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: transform 0.1s;
}

.btn-action-vis {
  background: #eff6ff;
  color: #2563eb;
}

.btn-action-save {
  background: #ecfdf5;
  color: #059669;
}

.btn-action-vis:active,
.btn-action-save:active {
  transform: scale(0.95);
}

.empty-hint {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 300px;
  color: #94a3b8;
}

.empty-hint .icon {
  font-size: 3rem;
  margin-bottom: 16px;
  opacity: 0.3;
}

.btn-ai,
.btn-export,
.btn-batch-preserve {
  padding: 8px 16px;
  border-radius: 8px;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid #e2e8f0;
  transition: all 0.2s;
}

.btn-batch-preserve {
  background: #10b981;
  color: white;
  border: none;
}

.btn-batch-preserve:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.col-check {
  width: 36px;
  text-align: center;
}

.btn-ai {
  background: linear-gradient(135deg, #2563eb, #7c3aed);
  color: white;
  border: none;
}

.btn-ai:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.btn-export {
  background: white;
  color: #475569;
}

.btn-export:hover {
  background: #f8fafc;
  border-color: #cbd5e1;
}

@keyframes spin {
  from {
    transform: rotate(0deg);
  }

  to {
    transform: rotate(360deg);
  }
}

.spinner-icon {
  display: inline-block;
  animation: spin 2s linear infinite;
}

.pending-spinner {
  font-size: 1.1rem;
  color: #94a3b8;
  text-align: center;
}

@keyframes pulse-opacity {
  0% {
    opacity: 1;
  }

  50% {
    opacity: 0.5;
  }

  100% {
    opacity: 1;
  }
}

.translating-pulse {
  animation: pulse-opacity 1.5s infinite;
  pointer-events: none;
}
</style>
