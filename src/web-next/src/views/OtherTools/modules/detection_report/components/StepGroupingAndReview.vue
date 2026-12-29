<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import CopyAboveButton from '../../../../../components/common/CopyAboveButton.vue'
import { safeCloseDialog, safeShowModal } from '../../../../../utils/dialogHelper'
import {
  applyCopyAbove,
  planCopyAbove,
  undoCopyAbove,
  type CopyAboveChange,
} from '../../../../../utils/copyAbove'
import { handleTableCellArrowNavigation } from '../../../../../utils/tableKeyboardNav'
import type {
  DetectionReportSnapshot,
  PathogenAdvice,
  ReportGroup,
  ReportProject,
  ReportRow,
} from '../detectionReportTypes'
import type { KbPrefillData } from './PathogenLibraryPanel.vue'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  tags: string[]
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'save', project: ReportProject): void
  (e: 'apply-groups', assignments: Record<string, string>, scopes: Record<string, string>): void
  (e: 'add-no-growth-groups', groupIds: string[], category: string): void
  (e: 'remove-manual-group', groupId: string): void
  (e: 'open-library', prefill?: KbPrefillData): void
}>()

const CONTROL_HINT_RE = /质控|空白|对照|阴性|阳性|blank|control|negative|positive|(?<![A-Za-z0-9])(?:qc|nc|pc|ck)(?![A-Za-z0-9])/i

function inferControlCategory(text: string): string {
  if (/阳性|positive|(?<![A-Za-z0-9])pc(?![A-Za-z0-9])/i.test(text)) return '阳性对照'
  if (/阴性|空白|blank|negative|(?<![A-Za-z0-9])(?:nc|ck)(?![A-Za-z0-9])/i.test(text)) return '阴性对照'
  return '质控对照'
}

interface UndoEntry {
  target: 'group' | 'row'
  key: string
  changes: Array<CopyAboveChange<ReportGroup>> | Array<CopyAboveChange<ReportRow>>
  label: string
}

const lastUndo = ref<UndoEntry | null>(null)
const quickNotice = ref('')

const reviewBodyRef = ref<HTMLElement | null>(null)
const adviceDialogRef = ref<HTMLDialogElement | null>(null)
const selectedRowIds = ref<string[]>([])
const mergeTargetName = ref('')
const mergeScope = ref('')
const noGrowthInput = ref('')
const noGrowthCategory = ref('')
const activeLatinDetail = ref<string | null>(null)
const confirmStart = ref(1)
const confirmEnd = ref(Math.min(6, Math.max(1, Object.keys(props.snapshot.project?.groups || {}).length)))
let groupConfirmAnchor: number | null = null
let rowSelectAnchor: number | null = null
let rowReviewAnchor: number | null = null
const qcReviewDraft = ref(props.snapshot.project?.qc_review || '')
const qcAckDraft = ref(Boolean(props.snapshot.project?.qc_ack))
const taxonNamesDraft = ref<Record<string, string>>({ ...(props.snapshot.project?.taxon_names || {}) })

watch(
  () => [props.snapshot.project?.project_id, props.snapshot.project?.modified] as const,
  () => {
    qcReviewDraft.value = props.snapshot.project?.qc_review || ''
    qcAckDraft.value = Boolean(props.snapshot.project?.qc_ack)
    taxonNamesDraft.value = { ...(props.snapshot.project?.taxon_names || {}) }
    const totalGroups = Object.keys(props.snapshot.project?.groups || {}).length
    confirmStart.value = 1
    confirmEnd.value = Math.min(6, Math.max(1, totalGroups))
    groupConfirmAnchor = null
    rowSelectAnchor = null
    rowReviewAnchor = null
  }
)

const groupsList = computed(() => Object.values(props.snapshot.project?.groups || {}))
const rowsList = computed(() => props.snapshot.project?.rows || [])
const rowGroupsSet = computed(() => new Set(rowsList.value.map((r) => r.group)))
const noGrowthGroups = computed(() =>
  groupsList.value.filter((g) => g.culture_result === 'no_growth' && !rowGroupsSet.value.has(g.id))
)

function isRemovableManualGroup(g: ReportGroup): boolean {
  return !rowGroupsSet.value.has(g.id) && (Boolean(g.manual_group) || g.culture_result === 'no_growth')
}

function submitAddNoGrowthGroups(): void {
  const ids = Array.from(
    new Set(
      noGrowthInput.value
        .split(/[,，、;\s]+/)
        .map((s) => s.trim())
        .filter(Boolean)
    )
  )
  if (ids.length === 0) return
  emit('add-no-growth-groups', ids, noGrowthCategory.value.trim())
  noGrowthInput.value = ''
}

function onNoGrowthKeydown(ev: KeyboardEvent): void {
  if (ev.isComposing) return
  if (ev.key === 'Enter') {
    ev.preventDefault()
    submitAddNoGrowthGroups()
  }
}
const speciesMap = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {}
  for (const item of props.snapshot.stats?.name_catalog || []) {
    map[item.latin] = item.display
  }
  return map
})

const selectedAdvice = computed(() => {
  if (!activeLatinDetail.value || !props.snapshot.stats) return null
  const row = rowsList.value.find((r) => r.id === activeLatinDetail.value)
  if (!row) return null
  return { row, advice: props.snapshot.stats.pathogen.rows[row.id] || null }
})

function openAdviceDetail(rowId: string): void {
  activeLatinDetail.value = rowId
  void nextTick(() => {
    if (adviceDialogRef.value) safeShowModal(adviceDialogRef.value)
  })
}

function closeAdviceDetail(): void {
  if (adviceDialogRef.value) safeCloseDialog(adviceDialogRef.value)
  activeLatinDetail.value = null
}

function adoptFromDialog(row: ReportRow): void {
  if (adoptRowAdvice(row)) {
    quickNotice.value = '已采用本条病原库建议，请复核后保存'
    closeAdviceDetail()
  }
}

const confirmedGroupCount = computed(() => groupsList.value.filter((g) => g.confirmed).length)
const allRowsSelected = computed(
  () => rowsList.value.length > 0 && selectedRowIds.value.length === rowsList.value.length
)
const someRowsSelected = computed(
  () => selectedRowIds.value.length > 0 && selectedRowIds.value.length < rowsList.value.length
)

function applyGroupConfirmRange(): void {
  const list = groupsList.value
  if (list.length === 0) return
  const start = Math.floor(Number(confirmStart.value))
  const end = Math.floor(Number(confirmEnd.value))
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 1 || end < start || end > list.length) {
    quickNotice.value = `请输入有效的组序号范围（1 至 ${list.length}，结束不能小于起始）`
    return
  }
  for (let i = start - 1; i <= end - 1; i += 1) {
    const grp = list[i]
    if (grp) grp.confirmed = true
  }
  quickNotice.value = `已快速勾选第 ${start} 至 ${end} 组为已确认`
}

function setAllGroupsConfirmed(checked: boolean): void {
  for (const grp of groupsList.value) {
    grp.confirmed = checked
  }
  groupConfirmAnchor = null
  quickNotice.value = checked ? '已全选确认所有样本组' : '已清空样本组确认勾选'
}

function invertGroupsConfirmed(): void {
  for (const grp of groupsList.value) {
    grp.confirmed = !grp.confirmed
  }
  groupConfirmAnchor = null
  quickNotice.value = '已反选样本组确认状态'
}

function onGroupConfirmClick(idx: number, ev: MouseEvent): void {
  const target = ev.currentTarget as HTMLInputElement | null
  const list = groupsList.value
  const grp = list[idx]
  if (!target || !grp) return
  const checked = target.checked
  if (ev.shiftKey && groupConfirmAnchor !== null && groupConfirmAnchor < list.length) {
    const lo = Math.min(groupConfirmAnchor, idx)
    const hi = Math.max(groupConfirmAnchor, idx)
    for (let i = lo; i <= hi; i += 1) {
      const item = list[i]
      if (item) item.confirmed = checked
    }
  } else {
    grp.confirmed = checked
  }
  groupConfirmAnchor = idx
}

function toggleSelectAllRows(ev: Event): void {
  const checked = (ev.target as HTMLInputElement).checked
  selectedRowIds.value = checked ? rowsList.value.map((r) => r.id) : []
  rowSelectAnchor = null
}

function onRowSelectClick(idx: number, id: string, ev: MouseEvent): void {
  const target = ev.currentTarget as HTMLInputElement | null
  if (!target) return
  const checked = target.checked
  const list = rowsList.value
  const selected = new Set(selectedRowIds.value)
  if (ev.shiftKey && rowSelectAnchor !== null && rowSelectAnchor < list.length) {
    const lo = Math.min(rowSelectAnchor, idx)
    const hi = Math.max(rowSelectAnchor, idx)
    for (let i = lo; i <= hi; i += 1) {
      const item = list[i]
      if (!item) continue
      if (checked) selected.add(item.id)
      else selected.delete(item.id)
    }
  } else if (checked) {
    selected.add(id)
  } else {
    selected.delete(id)
  }
  selectedRowIds.value = Array.from(selected)
  rowSelectAnchor = idx
}

function onRowReviewClick(idx: number, ev: MouseEvent): void {
  const target = ev.currentTarget as HTMLInputElement | null
  const list = rowsList.value
  const row = list[idx]
  if (!target || !row) return
  const checked = target.checked
  if (ev.shiftKey && rowReviewAnchor !== null && rowReviewAnchor < list.length) {
    const lo = Math.min(rowReviewAnchor, idx)
    const hi = Math.max(rowReviewAnchor, idx)
    for (let i = lo; i <= hi; i += 1) {
      const item = list[i]
      if (item) item.reviewed = checked
    }
  } else {
    row.reviewed = checked
  }
  rowReviewAnchor = idx
}

function submitMerge(): void {
  if (!mergeTargetName.value.trim() || selectedRowIds.value.length === 0) return
  const assignments: Record<string, string> = {}
  for (const rid of selectedRowIds.value) assignments[rid] = mergeTargetName.value.trim()
  const scopes: Record<string, string> = mergeScope.value ? { [mergeTargetName.value.trim()]: mergeScope.value } : {}
  emit('apply-groups', assignments, scopes)
  selectedRowIds.value = []
  mergeTargetName.value = ''
  mergeScope.value = ''
}

function confirmAllGroups(): void {
  const p = props.snapshot.project
  if (!p) return
  for (const g of Object.values(p.groups)) {
    if (g.category && g.category !== '待分类') g.confirmed = true
  }
  emit('save', p)
}

function markAllReviewed(): void {
  const p = props.snapshot.project
  if (!p) return
  for (const r of p.rows) {
    if (p.groups[r.group]?.scope === 'include') r.reviewed = true
  }
  emit('save', p)
}

function onTagChange(row: ReportRow, tag: string): void {
  const p = props.snapshot.project
  if (!p) return
  row.tag = tag
  row.tag_source = '人工标注'
  delete row.tag_advice
  delete row.tag_memory
  // 项目内首次调整该菌种时自动同步同名且未复核记录
  const sameRows = p.rows.filter((x) => x.latin === row.latin && !x.reviewed)
  for (const s of sameRows) {
    s.tag = tag
    s.tag_source = '人工标注'
    delete s.tag_advice
    delete s.tag_memory
  }
}

function getAdvice(row: ReportRow): PathogenAdvice | null {
  return props.snapshot.stats?.pathogen.rows[row.id] ?? null
}

function onGroupMetaInput(group: ReportGroup): void {
  const combined = `${group.id} ${group.name} ${group.category}`
  if (CONTROL_HINT_RE.test(combined) && group.scope === 'include') {
    group.scope = 'control'
    group.phase = '不适用'
    group.phase_source = 'auto'
    if (!group.category || group.category === '待分类') {
      group.category = inferControlCategory(combined)
    }
    group.confirmed = false
    quickNotice.value = `已识别「${group.id}」为质控/对照，自动切换报告范围为单列质控`
  }
}

function isGroupEmptyValue(value: unknown, key: keyof ReportGroup): boolean {
  const text = String(value ?? '').trim()
  if (!text) return true
  if (key === 'category' && text === '待分类') return true
  if (key === 'phase' && text === '待确认') return true
  return false
}

function copyGroupAbove(targetIndex: number, key: 'category' | 'pond' | 'phase' | 'scope'): void {
  const list = groupsList.value
  const plan = planCopyAbove(list, targetIndex, key, {
    isEmpty: (val) => isGroupEmptyValue(val, key),
    skipRow: (g) => key !== 'scope' && g.scope === 'control',
  })
  if (!plan) {
    quickNotice.value = '上方没有可沿用的样本分组值'
    return
  }
  const undo = applyCopyAbove(plan, key)
  for (const ch of undo) {
    ch.row.confirmed = false
    if (key === 'phase') ch.row.phase_source = '同上'
  }
  lastUndo.value = { target: 'group', key, changes: undo, label: `分组同上 (${undo.length} 行)` }
  quickNotice.value = `已沿用上方数值并更新 ${undo.length} 个样本组`
}

function isRowUnmatchedOrFailed(row: ReportRow): boolean {
  return row.flags.includes('测序失败') || row.flags.includes('未匹配')
}

function copyRowAbove(targetIndex: number, key: 'original_code' | 'tag' | 'note'): void {
  const list = rowsList.value
  const isOcode = key === 'original_code'
  const plan = planCopyAbove(list, targetIndex, key, {
    isEmpty: (val) => !String(val ?? '').trim() || (key === 'tag' && val === '待判断'),
    skipRow: isOcode ? undefined : (r) => isRowUnmatchedOrFailed(r),
  })
  if (!plan) {
    quickNotice.value = isOcode ? '上方没有可沿用的原始编号' : '上方没有可沿用的有效标注或备注'
    return
  }
  const undo = applyCopyAbove(plan, key)
  if (!isOcode) {
    for (const ch of undo) {
      ch.row.reviewed = false
      if (key === 'tag') {
        ch.row.tag_source = '人工标注'
        delete ch.row.tag_advice
        delete ch.row.tag_memory
      }
    }
  }
  const labelMap = { original_code: '原始编号', tag: '标注', note: '备注' }
  lastUndo.value = { target: 'row', key, changes: undo, label: `复核同上 (${undo.length} 行)` }
  quickNotice.value = `已沿用上方${labelMap[key]}至 ${undo.length} 条记录`
}

function handleUndoCopy(): void {
  const entry = lastUndo.value
  if (!entry) return
  if (entry.target === 'group') {
    undoCopyAbove(entry.changes as Array<CopyAboveChange<ReportGroup>>, entry.key as keyof ReportGroup)
  } else {
    undoCopyAbove(entry.changes as Array<CopyAboveChange<ReportRow>>, entry.key as keyof ReportRow)
  }
  quickNotice.value = `已撤销：${entry.label}`
  lastUndo.value = null
}

function adoptRowAdvice(row: ReportRow): boolean {
  const adv = getAdvice(row)
  if (!adv || !props.snapshot.stats) return false
  if (adv.memory) {
    row.tag = adv.memory.tag
    row.tag_source = '历史记忆'
    row.tag_memory = { ...adv.memory }
    delete row.tag_advice
  } else {
    row.tag = adv.suggested_tag
    row.tag_source = '资料建议'
    row.tag_advice = {
      version: adv.library_version || props.snapshot.stats.pathogen.version,
      association: adv.association,
      summary: adv.summary,
      level: adv.level,
      sources: adv.sources.map((s) => ({
        id: s.id,
        title: s.title,
        url: s.url,
        year: s.year,
        doi: s.doi,
        study_type: s.study_type,
      })),
      host_context: adv.host_context,
      limits: adv.limits,
      category: props.snapshot.stats.pathogen.category.label,
      context_meta: { ...(props.snapshot.stats.pathogen.context_meta || {}) },
    }
    delete row.tag_memory
  }
  row.reviewed = false
  return true
}

function adoptAllAutoAdvice(): void {
  const p = props.snapshot.project
  if (!p) return
  let count = 0
  for (const row of p.rows) {
    if (row.reviewed) continue
    if (row.tag_source === '人工标注' || row.tag_source === '标注表') continue
    if (isRowUnmatchedOrFailed(row)) continue
    if (adoptRowAdvice(row)) count += 1
  }
  quickNotice.value = count > 0
    ? `已按病原资料库建议填充 ${count} 条未手动标注的记录（已手动标注和已复核的记录已保留），请核对后点击保存`
    : '没有需要自动填充的记录（已手动标注和已复核的记录不会被覆盖）'
}

function openLibraryForRow(row: ReportRow): void {
  const adv = getAdvice(row)
  const host = props.snapshot.stats?.pathogen.category.host || props.snapshot.project?.meta.species || ''
  emit('open-library', {
    latin: row.latin,
    host,
    chineseName: speciesMap.value[row.latin] || row.species || '',
    category: props.snapshot.project?.meta.animal_category || props.snapshot.stats?.pathogen.category.value || '特种养殖',
    kind: adv?.kind,
    impact: adv?.impact,
  })
}

function saveChanges(): void {
  const p = props.snapshot.project
  if (!p) return
  emit('save', {
    ...p,
    qc_review: qcReviewDraft.value,
    qc_ack: qcAckDraft.value,
    taxon_names: { ...taxonNamesDraft.value },
  })
}

function handleKeydown(ev: KeyboardEvent): void {
  handleTableCellArrowNavigation(ev, reviewBodyRef.value)
}

const pendingTaxonNames = computed(() =>
  (props.snapshot.stats?.name_catalog || []).filter((x) => x.pending)
)
</script>

<template>
  <div v-if="snapshot.project && snapshot.stats" class="dr-root">
    <div class="dr-kpi-strip" aria-label="项目复核概览">
      <div class="dr-kpi-card">
        <span class="dr-kpi-label">总记录数</span>
        <span class="dr-kpi-value">{{ snapshot.stats.total }}</span>
      </div>
      <div class="dr-kpi-card">
        <span class="dr-kpi-label">纳入样本记录</span>
        <span class="dr-kpi-value">{{ snapshot.stats.included }}</span>
      </div>
      <div class="dr-kpi-card" :class="snapshot.stats.reviewed >= snapshot.stats.included && snapshot.stats.included > 0 ? 'ok' : ''">
        <span class="dr-kpi-label">已复核记录</span>
        <span class="dr-kpi-value">{{ snapshot.stats.reviewed }} / {{ snapshot.stats.included }}</span>
      </div>
      <div class="dr-kpi-card" :class="snapshot.stats.review_flags > 0 ? 'warn' : 'ok'">
        <span class="dr-kpi-label">质量提示项</span>
        <span class="dr-kpi-value">{{ snapshot.stats.review_flags }}</span>
      </div>
    </div>

    <div class="dr-kb-bar" data-testid="pathogen-sync-bar">
      <span>
        病原库协同：当前宿主 <strong>{{ snapshot.stats.pathogen.category.host || snapshot.project.meta.species || '未填写' }}</strong>
        · 养殖类别 <strong>{{ snapshot.stats.pathogen.category.label }}</strong>
        · 库版本 <code>{{ snapshot.stats.pathogen.version }}</code>
        <template v-if="snapshot.stats.pathogen.entry_count">（{{ snapshot.stats.pathogen.entry_count }} 菌种）</template>
      </span>
      <div class="dr-bar-right">
        <button
          type="button"
          class="dr-btn sm"
          :disabled="busy"
          title="仅为尚未手动修改且未复核的菌种填充病原库建议标签，不会覆盖已选标注"
          data-testid="auto-fill-pathogen-btn"
          @click="adoptAllAutoAdvice"
        >
          按病原库自动填充
        </button>
        <button type="button" class="dr-btn sm" @click="emit('open-library')">
          打开病原资料库
        </button>
      </div>
    </div>

    <div v-if="quickNotice" class="dr-banner info" style="display: flex; justify-content: space-between; align-items: center; gap: 10px">
      <span>{{ quickNotice }}</span>
      <div class="dr-bar-right">
        <button v-if="lastUndo" type="button" class="dr-btn sm" @click="handleUndoCopy">撤销</button>
        <button type="button" class="dr-btn sm" @click="quickNotice = ''">关闭</button>
      </div>
    </div>

    <section class="dr-panel" aria-labelledby="dr-group-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-group-heading">1. 样本分组与报告范围</h4>
          <p class="dr-section-sub">质控/空白/对照名称会自动识别为单列质控；点击单元格旁「同上」可快速沿用上方内容。</p>
        </div>
        <div class="dr-bar-right">
          <button type="button" class="dr-btn" :disabled="busy" @click="confirmAllGroups">确认已分类分组</button>
          <button type="button" class="dr-btn primary" :disabled="busy" @click="saveChanges">保存分组与复核</button>
        </div>
      </div>

      <div class="dr-quick-confirm-bar" data-testid="group-quick-confirm-bar">
        <span class="dr-quick-confirm-title">分组快速确认 · 支持 Shift 连续勾选</span>
        <div class="dr-quick-confirm-controls">
          <label class="dr-range-label">
            第
            <input
              v-model.number="confirmStart"
              type="number"
              class="dr-input compact dr-range-input"
              :min="1"
              :max="Math.max(1, groupsList.length)"
              aria-label="起始组序号"
              data-testid="group-confirm-start"
            />
            至
            <input
              v-model.number="confirmEnd"
              type="number"
              class="dr-input compact dr-range-input"
              :min="1"
              :max="Math.max(1, groupsList.length)"
              aria-label="结束组序号"
              data-testid="group-confirm-end"
            />
            组
          </label>
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy || groupsList.length === 0"
            data-testid="group-confirm-range-btn"
            @click="applyGroupConfirmRange"
          >
            确认此范围
          </button>
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy || groupsList.length === 0"
            data-testid="group-confirm-all-btn"
            @click="setAllGroupsConfirmed(true)"
          >
            全选确认
          </button>
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy || groupsList.length === 0"
            data-testid="group-confirm-invert-btn"
            @click="invertGroupsConfirmed"
          >
            反选
          </button>
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy || groupsList.length === 0"
            data-testid="group-confirm-clear-btn"
            @click="setAllGroupsConfirmed(false)"
          >
            清空
          </button>
          <span class="dr-chip info" data-testid="group-confirmed-count">
            已确认 {{ confirmedGroupCount }} / {{ groupsList.length }}
          </span>
        </div>
      </div>

      <div class="dr-no-growth-bar">
        <span class="dr-no-growth-label">补录未见菌落生长样本（无 16S 结果）</span>
        <input
          v-model="noGrowthInput"
          type="text"
          class="dr-input compact dr-no-growth-input"
          placeholder="输入样本号，如 2202, 2203"
          aria-label="补录无菌落样本编号"
          data-testid="group-add-no-growth-input"
          @keydown="onNoGrowthKeydown"
        />
        <input
          v-model="noGrowthCategory"
          type="text"
          class="dr-input compact"
          style="width: 136px"
          placeholder="材料类型（可选）"
          aria-label="无菌落样本材料类型"
          @keydown="onNoGrowthKeydown"
        />
        <button
          type="button"
          class="dr-btn sm"
          :disabled="busy || !noGrowthInput.trim()"
          data-testid="group-add-no-growth-btn"
          @click="submitAddNoGrowthGroups"
        >
          添加无菌落样本
        </button>
      </div>

      <div tabindex="0" role="region" aria-label="样本分组与报告范围表" class="dr-table-wrap">
        <table class="dr-table">
          <thead>
            <tr>
              <th style="min-width: 112px">样本组</th>
              <th style="min-width: 120px">展示名称</th>
              <th style="min-width: 158px">材料类型</th>
              <th style="min-width: 138px">采样点</th>
              <th style="min-width: 148px">处理状态</th>
              <th style="min-width: 152px">报告范围</th>
              <th class="cell-center" style="width: 72px">已确认</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(g, gIdx) in groupsList" :key="g.id">
              <td>
                <div style="display: flex; align-items: center; gap: 4px; flex-wrap: wrap">
                  <strong>{{ g.id }}</strong>
                  <span v-if="g.scope === 'control'" class="dr-chip info">质控</span>
                  <span v-else-if="g.scope === 'exclude'" class="dr-chip muted">已排除</span>
                  <span v-if="g.culture_result === 'no_growth'" class="dr-chip warn">无菌落</span>
                  <button
                    v-if="isRemovableManualGroup(g)"
                    type="button"
                    class="dr-btn xs danger-outline"
                    :disabled="busy"
                    title="删除手工补录的无菌落样本组"
                    :data-testid="`remove-manual-group-${g.id}`"
                    @click="emit('remove-manual-group', g.id)"
                  >
                    删除
                  </button>
                </div>
              </td>
              <td><input v-model="g.name" type="text" class="dr-input compact" @change="onGroupMetaInput(g)" /></td>
              <td>
                <div class="dr-inline-copy">
                  <input v-model="g.category" type="text" class="dr-input compact" @change="onGroupMetaInput(g)" />
                  <CopyAboveButton v-if="gIdx > 0" :disabled="g.scope === 'control'" @click="copyGroupAbove(gIdx, 'category')" />
                </div>
              </td>
              <td>
                <div class="dr-inline-copy">
                  <input v-model="g.pond" type="text" class="dr-input compact" />
                  <CopyAboveButton v-if="gIdx > 0" :disabled="g.scope === 'control'" @click="copyGroupAbove(gIdx, 'pond')" />
                </div>
              </td>
              <td>
                <div class="dr-inline-copy">
                  <select v-model="g.phase" class="dr-input compact">
                    <option value="待确认">待确认</option>
                    <option value="处理前">处理前</option>
                    <option value="处理后">处理后</option>
                    <option value="不适用">不适用</option>
                  </select>
                  <CopyAboveButton v-if="gIdx > 0" :disabled="g.scope === 'control'" @click="copyGroupAbove(gIdx, 'phase')" />
                </div>
              </td>
              <td>
                <div class="dr-inline-copy">
                  <select v-model="g.scope" class="dr-input compact">
                    <option value="include">纳入样本</option>
                    <option value="control">单列质控</option>
                    <option value="exclude">排除</option>
                  </select>
                  <CopyAboveButton v-if="gIdx > 0" @click="copyGroupAbove(gIdx, 'scope')" />
                </div>
              </td>
              <td class="cell-center">
                <input
                  type="checkbox"
                  :checked="g.confirmed"
                  :aria-label="`确认样本分组 ${g.id}`"
                  :data-testid="`group-confirm-cb-${gIdx}`"
                  @click="onGroupConfirmClick(gIdx, $event)"
                />
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="noGrowthGroups.length > 0" class="dr-subpanel" style="gap: 8px">
        <div style="font-size: 12.5px; font-weight: 600; color: #334155">
          无菌落样本培养说明（将写入报告 3.1 结果汇总，改后点击「保存分组与复核」）
        </div>
        <div class="dr-grid-2">
          <div v-for="ng in noGrowthGroups" :key="`ng-note-${ng.id}`" class="dr-field">
            <label :for="`dr-ng-note-${ng.id}`">样本 {{ ng.id }}</label>
            <input
              :id="`dr-ng-note-${ng.id}`"
              v-model="ng.note"
              type="text"
              class="dr-input compact"
              placeholder="平板分离培养未见菌落生长，未进行 16S 测序"
            />
          </div>
        </div>
      </div>

      <div v-if="snapshot.stats.control_hits > 0" class="dr-banner warn">
        <div style="font-weight: 600; margin-bottom: 8px">空白对照存在匹配记录，签发确认稿前须填写复核意见并勾选确认：</div>
        <div class="dr-bar-left" style="flex-wrap: wrap">
          <input v-model="qcReviewDraft" type="text" class="dr-input" style="flex: 1; min-width: 240px" placeholder="填写质控复核意见" />
          <label class="dr-check-inline">
            <input v-model="qcAckDraft" type="checkbox" />
            已复核确认
          </label>
        </div>
      </div>

      <div v-if="pendingTaxonNames.length > 0" class="dr-banner warn">
        <div style="font-weight: 600; margin-bottom: 8px">待补充中文名菌种（{{ pendingTaxonNames.length }} 种）：</div>
        <div class="dr-grid-2">
          <div v-for="t in pendingTaxonNames" :key="t.latin" class="dr-field">
            <label :for="`dr-taxon-${t.latin}`" style="font-style: italic">{{ t.latin }}</label>
            <input
              :id="`dr-taxon-${t.latin}`"
              v-model="taxonNamesDraft[t.latin]"
              type="text"
              class="dr-input compact"
              placeholder="填写中文菌名"
            />
          </div>
        </div>
      </div>
    </section>

    <section class="dr-panel" aria-labelledby="dr-review-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-review-heading">2. 记录标注与病原关联复核</h4>
          <p class="dr-section-sub">已复核 {{ snapshot.stats.reviewed }} / {{ snapshot.stats.included }} 条；可勾选多行进行合并或重命名。</p>
        </div>
        <div class="dr-bar-right">
          <input
            v-model="mergeTargetName"
            type="text"
            class="dr-input compact"
            style="width: 140px"
            placeholder="新组号/合并名"
          />
          <select v-model="mergeScope" class="dr-input compact" style="width: 132px">
            <option value="">自动判断范围</option>
            <option value="include">纳入样本</option>
            <option value="control">单列质控</option>
            <option value="exclude">排除</option>
          </select>
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy || selectedRowIds.length === 0 || !mergeTargetName.trim()"
            @click="submitMerge"
          >
            合并/重命名 ({{ selectedRowIds.length }})
          </button>
          <button type="button" class="dr-btn sm" :disabled="busy" @click="markAllReviewed">全部标记已复核</button>
        </div>
      </div>

      <div tabindex="0" role="region" aria-label="记录标注与病原关联复核表" class="dr-table-wrap">
        <table class="dr-table">
          <thead>
            <tr>
              <th class="cell-center" style="width: 44px">
                <input
                  type="checkbox"
                  :checked="allRowsSelected"
                  :indeterminate="someRowsSelected"
                  aria-label="全选记录"
                  data-testid="review-select-all"
                  @change="toggleSelectAllRows"
                />
              </th>
              <th style="min-width: 96px">样本组 / 序列号</th>
              <th style="min-width: 148px">原始编号</th>
              <th style="min-width: 170px">中文名 / 拉丁名</th>
              <th style="width: 76px">相似度</th>
              <th style="min-width: 112px">质量提示</th>
              <th style="min-width: 150px">病原库建议</th>
              <th style="min-width: 164px">关注标注</th>
              <th style="min-width: 186px">备注</th>
              <th class="cell-center" style="width: 52px">复核</th>
              <th class="cell-center" style="width: 68px">资料</th>
            </tr>
          </thead>
          <tbody ref="reviewBodyRef" @keydown="handleKeydown">
            <tr v-for="(row, rIdx) in rowsList" :key="row.id">
              <td class="cell-center">
                <input
                  type="checkbox"
                  :checked="selectedRowIds.includes(row.id)"
                  :aria-label="`勾选 ${row.id} 用于分组`"
                  @click="onRowSelectClick(rIdx, row.id, $event)"
                />
              </td>
              <td>
                <div><strong>{{ row.group }}</strong></div>
                <div style="font-size: 11px; color: #64748b">{{ row.query || row.id }}</div>
              </td>
              <td>
                <div class="dr-inline-copy">
                  <input
                    v-model="row.original_code"
                    type="text"
                    class="dr-input compact"
                    placeholder="输入原始编号"
                    :data-testid="`row-original-code-${rIdx}`"
                  />
                  <CopyAboveButton v-if="rIdx > 0" title="沿用上一条原始编号" @click="copyRowAbove(rIdx, 'original_code')" />
                </div>
              </td>
              <td>
                <div style="font-weight: 500; color: #0f172a">{{ speciesMap[row.latin] || row.species || '未匹配' }}</div>
                <div style="font-size: 11.5px; color: #64748b; font-style: italic">{{ row.latin }}</div>
              </td>
              <td style="font-variant-numeric: tabular-nums">{{ row.identity === null ? '-' : `${row.identity.toFixed(2)}%` }}</td>
              <td>
                <div style="display: flex; flex-wrap: wrap; gap: 4px">
                  <span v-for="f in row.flags" :key="f" class="dr-chip warn">{{ f }}</span>
                  <span v-if="row.flags.length === 0" class="dr-chip ok">正常</span>
                </div>
              </td>
              <td>
                <div v-if="getAdvice(row)" class="dr-advice-cell">
                  <span>{{ getAdvice(row)?.association }}</span>
                  <div style="display: flex; flex-wrap: wrap; gap: 4px">
                    <span class="dr-chip info">{{ getAdvice(row)?.suggested_tag }}</span>
                    <span v-if="getAdvice(row)?.memory" class="dr-chip ok">历史记忆</span>
                    <span v-if="getAdvice(row)?.local_record" class="dr-chip ok">本地资料</span>
                    <span v-if="getAdvice(row)?.adopted_current === false" class="dr-chip warn">待更新</span>
                  </div>
                </div>
                <span v-else style="color: #94a3b8">-</span>
              </td>
              <td>
                <div class="dr-inline-copy">
                  <select
                    class="dr-input compact"
                    :value="row.tag"
                    @change="onTagChange(row, ($event.target as HTMLSelectElement).value)"
                  >
                    <option v-for="tag in tags" :key="tag" :value="tag">{{ tag }}</option>
                  </select>
                  <CopyAboveButton v-if="rIdx > 0" :disabled="isRowUnmatchedOrFailed(row)" @click="copyRowAbove(rIdx, 'tag')" />
                </div>
              </td>
              <td>
                <div class="dr-inline-copy">
                  <input v-model="row.note" type="text" class="dr-input compact" placeholder="备注" />
                  <CopyAboveButton v-if="rIdx > 0" :disabled="isRowUnmatchedOrFailed(row)" @click="copyRowAbove(rIdx, 'note')" />
                </div>
              </td>
              <td class="cell-center">
                <input
                  type="checkbox"
                  :checked="row.reviewed"
                  :aria-label="`已复核 ${row.id}`"
                  @click="onRowReviewClick(rIdx, $event)"
                />
              </td>
              <td class="cell-center">
                <button
                  type="button"
                  class="dr-btn sm"
                  data-testid="open-advice-btn"
                  @click="openAdviceDetail(row.id)"
                >
                  查看
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

    </section>

    <dialog
      ref="adviceDialogRef"
      class="dr-dialog dr-advice-dialog"
      closedby="any"
      aria-labelledby="dr-advice-title"
      data-testid="advice-detail-dialog"
      @close="activeLatinDetail = null"
    >
      <div class="dr-dialog-header dr-bar-between">
        <div v-if="selectedAdvice">
          <h4 id="dr-advice-title">
            {{ speciesMap[selectedAdvice.row.latin] || selectedAdvice.row.species || '未匹配' }}
            <span style="font-style: italic; font-weight: 500; color: #475569; margin-left: 6px">{{ selectedAdvice.row.latin }}</span>
          </h4>
          <p class="dr-section-sub" style="margin: 2px 0 0">
            样本组：{{ selectedAdvice.row.group }} · 编号：{{ selectedAdvice.row.id }}
          </p>
        </div>
        <h4 v-else id="dr-advice-title">病原库关联依据</h4>
      </div>

      <div v-if="selectedAdvice" class="dr-dialog-body dr-advice-detail-list">
        <template v-if="selectedAdvice.advice">
          <p class="dr-advice-line"><strong>关联结论：</strong>{{ selectedAdvice.advice.association }}（{{ selectedAdvice.advice.host_context }}）</p>
          <p class="dr-advice-line"><strong>建议标签：</strong>{{ selectedAdvice.advice.suggested_tag }} · <strong>关注优先级：</strong>{{ selectedAdvice.advice.priority }}</p>
          <p class="dr-advice-line"><strong>摘要：</strong>{{ selectedAdvice.advice.summary }}</p>
          <p v-if="selectedAdvice.advice.impact" class="dr-advice-line"><strong>可能影响：</strong>{{ selectedAdvice.advice.impact }}</p>
          <div v-if="selectedAdvice.advice.evidence_notes && selectedAdvice.advice.evidence_notes.length > 0" class="dr-advice-line">
            <strong>证据提示：</strong>{{ selectedAdvice.advice.evidence_notes.join('；') }}
          </div>
          <p v-if="selectedAdvice.advice.limits" class="dr-advice-line"><strong>限制：</strong>{{ selectedAdvice.advice.limits }}</p>
          <div v-if="selectedAdvice.advice.sources.length > 0" class="dr-advice-line">
            <strong>参考来源：</strong>
            <div class="dr-advice-sources">
              <span v-for="src in selectedAdvice.advice.sources" :key="src.id">
                <a v-if="src.url" :href="src.url" target="_blank" rel="noopener noreferrer">{{ src.title }}</a>
                <span v-else>{{ src.title }}</span>
              </span>
            </div>
          </div>
        </template>
        <p v-else class="dr-advice-line" style="color: #64748b">当前记录暂无病原库关联依据。</p>
      </div>

      <div v-if="selectedAdvice" class="dr-dialog-footer">
        <button
          v-if="selectedAdvice.advice"
          type="button"
          class="dr-btn primary"
          data-testid="adopt-single-advice-btn"
          @click="adoptFromDialog(selectedAdvice.row)"
        >
          采用本条建议
        </button>
        <button
          type="button"
          class="dr-btn"
          @click="(() => { const row = selectedAdvice!.row; closeAdviceDetail(); openLibraryForRow(row) })()"
        >
          维护该菌宿主资料
        </button>
        <button type="button" class="dr-btn" @click="closeAdviceDetail">关闭</button>
      </div>
    </dialog>
  </div>
</template>
