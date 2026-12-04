<template>
  <!-- Teleport 到 body：确保登记弹窗始终位于样本详情弹窗（z-index 9999）及其他浮层之上 -->
  <Teleport to="body">
    <div
      v-if="strain.lysisLinkOpen && context"
      class="lysis-dialog-overlay"
      data-testid="lysis-link-dialog"
      @click.self="close"
    >
      <div class="lysis-dialog" role="dialog" aria-modal="true">
        <header class="lysis-dialog-header">
          <div class="header-main">
            <h3>登记噬菌体 ⇄ 菌株裂解关联</h3>
            <p class="lysis-anchor" data-testid="lysis-link-anchor">
              发起对象：<strong>{{ anchorLabel }}</strong>
              <span class="anchor-role" :class="anchorIsPhage ? 'phage' : 'bacteria'">
                {{ anchorIsPhage ? '噬菌体' : '菌株' }}
              </span>
            </p>
          </div>
          <button type="button" class="lysis-close" data-testid="lysis-link-close-btn" @click="close">
            关闭
          </button>
        </header>

        <div class="lysis-dialog-body">
          <section class="lysis-section">
            <div class="section-head">
              <h4>已关联{{ targetTypeLabel }}（{{ existingLinks.length }}）</h4>
              <span class="section-hint">已关联项在此回显，可直接编辑裂解等级 / EOP / 备注或解除；重复登记会被自动去重</span>
            </div>
            <div v-if="linksLoading" class="lysis-empty">正在加载已关联记录…</div>
            <div v-else-if="existingLinks.length === 0" class="lysis-empty">
              暂无裂解关联，请在下方检索并多选目标{{ targetTypeLabel }}
            </div>
            <template v-else>
              <div
                v-for="row in existingRows"
                :key="row.link.assay_id"
                class="lysis-existing-row"
                data-testid="lysis-link-existing-row"
              >
                <div class="partner-info">
                  <span class="partner-name">{{ row.link.partner_name }}</span>
                  <span v-if="row.link.partner_sample_code" class="partner-code">{{ row.link.partner_sample_code }}</span>
                  <span v-if="row.link.partner_species" class="partner-species">{{ row.link.partner_species }}</span>
                  <span class="linked-chip">已关联</span>
                  <span v-if="(row.link.assay_count || 1) > 1" class="linked-chip subtle">
                    {{ row.link.assay_count }} 条测定
                  </span>
                </div>
                <div class="link-metrics">
                  <label class="metric">
                    <span>裂解等级</span>
                    <select v-model="row.grade" data-testid="lysis-link-score-select">
                      <option v-for="option in SPOT_GRADE_OPTIONS" :key="option.value" :value="option.value">
                        {{ option.label }}
                      </option>
                    </select>
                  </label>
                  <span class="grade-score-chip" data-testid="lysis-link-existing-grade">
                    评分 {{ spotGradeToScore(row.grade) ?? 0 }}
                  </span>
                  <label class="metric">
                    <span>EOP</span>
                    <input
                      v-model="row.eop"
                      data-testid="lysis-link-eop-input"
                      class="metric-input"
                      placeholder="如 0.85"
                    />
                  </label>
                  <label class="metric notes">
                    <span>备注</span>
                    <input
                      v-model="row.notes"
                      data-testid="lysis-link-notes-input"
                      class="metric-input"
                      placeholder="可选"
                    />
                  </label>
                </div>
                <div class="row-actions">
                  <button
                    type="button"
                    class="btn-row primary"
                    data-testid="lysis-link-update-btn"
                    :disabled="!row.link.partner_id || saving"
                    @click="updateExisting(row)"
                  >
                    保存修改
                  </button>
                  <button
                    type="button"
                    class="btn-row danger"
                    data-testid="lysis-link-delete-btn"
                    :disabled="saving"
                    @click="removeLink(row.link)"
                  >
                    解除
                  </button>
                </div>
              </div>
            </template>
          </section>

          <section class="lysis-section">
            <div class="section-head">
              <h4>检索并多选目标{{ targetTypeLabel }}</h4>
              <span class="section-hint">
                候选来自{{ targetTypeLabel }}库；已关联对象默认隐藏并按配对去重，开启「显示已关联对象」可查看回显状态
              </span>
            </div>
            <input
              v-model="search"
              type="search"
              class="lysis-search"
              data-testid="lysis-link-search"
              :placeholder="`按${targetTypeLabel}编号 / 名称 / 物种 / 原编号检索`"
            />
            <div class="candidate-meta">
              <span class="candidate-meta-count" data-testid="lysis-link-candidate-count">
                当前候选 {{ candidates.length }} 项（共 {{ targetPool.length }} 个可关联{{ targetTypeLabel }}）
              </span>
              <span class="candidate-meta-hint">{{ candidateModeHint }}</span>
            </div>
            <div class="candidate-toolbar">
              <div class="candidate-modes" role="group" aria-label="候选交互模式">
                <button
                  type="button"
                  class="mode-btn"
                  :class="{ active: candidateMode === 'select' }"
                  data-testid="lysis-link-mode-select"
                  @click="setCandidateMode('select')"
                >
                  选择候选
                </button>
                <button
                  type="button"
                  class="mode-btn"
                  :class="{ active: candidateMode === 'brush' }"
                  data-testid="lysis-link-mode-brush"
                  @click="setCandidateMode('brush')"
                >
                  画笔标记
                </button>
              </div>
              <label class="toggle-linked">
                <input
                  v-model="showLinked"
                  type="checkbox"
                  data-testid="lysis-link-show-linked"
                />
                <span>显示已关联对象</span>
              </label>
            </div>
            <div v-if="candidateMode === 'brush'" class="brush-bar" data-testid="lysis-link-brush-bar">
              <label class="metric">
                <span>画笔裂解等级</span>
                <select v-model="brushGrade" data-testid="lysis-link-brush-grade">
                  <option v-for="option in SPOT_GRADE_OPTIONS" :key="option.value" :value="option.value">
                    {{ option.label }}
                  </option>
                </select>
              </label>
              <button
                type="button"
                class="eraser-btn"
                :class="{ active: brushErasing }"
                data-testid="lysis-link-brush-erase"
                @click="brushErasing = !brushErasing"
              >
                橡皮擦
              </button>
              <span class="brush-hint">单击或拖拽框选候选即可批量标记当前等级，重复标记以最新覆盖；橡皮擦单击/拖拽可清除</span>
            </div>
            <div
              ref="candidateGridRef"
              class="candidate-grid"
              :class="{ dragging: dragActive, brush: candidateMode === 'brush' }"
              data-testid="lysis-link-candidate-grid"
              @pointerdown="onCandidatePointerDown"
            >
              <div
                v-if="dragActive"
                class="candidate-marquee"
                :class="{ brush: candidateMode === 'brush', erasing: candidateMode === 'brush' && brushErasing }"
                data-testid="lysis-link-marquee"
                :style="{
                  left: `${marquee.left}px`,
                  top: `${marquee.top}px`,
                  width: `${marquee.width}px`,
                  height: `${marquee.height}px`,
                }"
              />
              <div v-if="candidates.length === 0" class="lysis-empty">
                未找到可登记的目标{{ targetTypeLabel }}
              </div>
              <label
                v-for="record in candidates"
                :key="record.id"
                class="candidate-card"
                :class="{
                  selected: isPending(record.id),
                  'brush-marked': Boolean(brushGradeOf(record.id)),
                  linked: Boolean(linkedLinkOf(record)),
                }"
                :title="candidateTitle(record)"
                :data-record-id="record.id"
                :data-linked="linkedLinkOf(record) ? '1' : '0'"
                data-testid="lysis-link-candidate"
              >
                <input
                  v-if="candidateMode === 'select'"
                  type="checkbox"
                  :data-testid="`lysis-link-candidate-check-${record.id}`"
                  :checked="isPending(record.id)"
                  :disabled="Boolean(linkedLinkOf(record))"
                  @change="toggleTarget(record.id)"
                />
                <span class="candidate-main">
                  <span class="candidate-name">{{ record.sampleCode || record.name }}</span>
                  <span class="candidate-sub">{{ candidateSubtitle(record) }}</span>
                </span>
                <span
                  v-if="linkedLinkOf(record)"
                  class="candidate-badge linked-badge"
                  data-testid="lysis-link-candidate-linked-badge"
                  :title="`已关联：${formatSpotGrade(linkedGradeOf(record))}`"
                >
                  已关联{{ linkedGradeOf(record) ? ` · ${linkedGradeOf(record)}` : '' }}
                </span>
                <span
                  v-else-if="brushGradeOf(record.id)"
                  class="candidate-badge grade-badge"
                  :class="`grade-${spotGradeToScore(brushGradeOf(record.id)) ?? 0}`"
                  :data-testid="`lysis-link-candidate-grade-${record.id}`"
                  :data-grade="brushGradeOf(record.id)"
                  :title="formatSpotGrade(brushGradeOf(record.id))"
                >
                  {{ brushGradeOf(record.id) }}
                </span>
              </label>
            </div>
            <div class="bulk-defaults">
              <label class="metric">
                <span>默认裂解等级</span>
                <select v-model="defaultGrade" data-testid="lysis-link-default-score">
                  <option v-for="option in SPOT_GRADE_OPTIONS" :key="option.value" :value="option.value">
                    {{ option.label }}
                  </option>
                </select>
              </label>
              <label class="metric">
                <span>默认 EOP</span>
                <input
                  v-model="defaultEop"
                  class="metric-input"
                  data-testid="lysis-link-default-eop"
                  placeholder="可选，如 0.85"
                />
              </label>
              <span class="selected-count" data-testid="lysis-link-selected-count">已选 {{ pendingCount }} 项</span>
            </div>
          </section>
        </div>

        <footer class="lysis-dialog-footer">
          <span v-if="saveError" class="save-error">{{ saveError }}</span>
          <button type="button" class="btn-footer" @click="close">取消</button>
          <button
            type="button"
            class="btn-footer primary"
            data-testid="lysis-link-save-btn"
            :disabled="pendingCount === 0 || saving"
            @click="saveSelected"
          >
            {{ saving ? '保存中…' : `登记 ${pendingCount} 条关联` }}
          </button>
        </footer>

        <OperationOverlay :visible="saving" title="正在保存裂解关联" detail="正在写入配型谱并同步双向关联…" />
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useStrainStore } from '../../stores/strain'
import type { LysisLinkItem, StrainRecord } from '../../stores/strain'
import { isBacteriaType, isPhageType } from '../../stores/strain/sampleTypeUtils'
import {
  SPOT_GRADE_OPTIONS,
  formatSpotGrade,
  normalizeSpotGrade,
  scoreToSpotGrade,
  spotGradeToScore,
  type SpotGrade,
} from '../../utils/lysisGrading'
import { useAppStore } from '../../stores/app'
import { useConfirmDialog } from '../../composables/useConfirmDialog'
import { createLogger } from '../../utils/logger'
import OperationOverlay from '../common/OperationOverlay.vue'

const logger = createLogger('LysisLinkDialog')

const strain = useStrainStore()
const appStore = useAppStore()
const confirmDialog = useConfirmDialog()

const search = ref('')
/** 选择模式：勾选集合；保存时统一使用「默认裂解等级」 */
const selectedIds = ref<Set<string>>(new Set())
/** 画笔模式：逐项裂解等级，与选择模式共同组成待登记对象 */
const brushMarks = ref<Map<string, SpotGrade>>(new Map())
const candidateMode = ref<'select' | 'brush'>('select')
/** 是否展示已关联对象（默认隐藏并去重，开启后仅回显、禁用重复登记） */
const showLinked = ref(false)
const defaultGrade = ref<SpotGrade>('++')
const brushGrade = ref<SpotGrade>('++')
const brushErasing = ref(false)
const defaultEop = ref('')
const links = ref<{ as_phage: LysisLinkItem[]; as_host: LysisLinkItem[] }>({ as_phage: [], as_host: [] })
const linksLoading = ref(false)
const saving = ref(false)
const saveError = ref('')

interface ExistingRow {
  link: LysisLinkItem
  grade: SpotGrade
  eop: string
  notes: string
}

const existingRows = ref<ExistingRow[]>([])

const context = computed(() => strain.lysisLinkContext)
const anchorRecord = computed<StrainRecord | null>(() => {
  const ctx = context.value
  if (!ctx) return null
  return strain.records.find((record) => record.id === ctx.recordId) || null
})
const anchorIsPhage = computed(() =>
  isPhageType(anchorRecord.value?.sampleType || context.value?.recordType || '')
)
const anchorType = computed<'phage' | 'strain'>(() => (anchorIsPhage.value ? 'phage' : 'strain'))
const targetTypeLabel = computed(() => (anchorIsPhage.value ? '菌株' : '噬菌体'))
const anchorLabel = computed(() => {
  const record = anchorRecord.value
  if (record) return record.sampleCode || record.name || record.id
  return context.value?.recordName || context.value?.recordId || '-'
})
const existingLinks = computed(() =>
  anchorIsPhage.value ? links.value.as_phage : links.value.as_host
)

function nameKey(raw: string | null | undefined): string {
  return String(raw || '').trim().toLowerCase()
}

const linkedKeys = computed(() => {
  const keys = new Set<string>()
  for (const link of existingLinks.value) {
    if (link.partner_id) keys.add(`id:${link.partner_id}`)
    if (link.partner_name) keys.add(`name:${nameKey(link.partner_name)}`)
    if (link.partner_sample_code) keys.add(`name:${nameKey(link.partner_sample_code)}`)
  }
  return keys
})

function isLinked(record: StrainRecord): boolean {
  if (linkedKeys.value.has(`id:${record.id}`)) return true
  const names = [record.name, record.sampleCode, record.strain].map(nameKey).filter(Boolean)
  return names.some((name) => linkedKeys.value.has(`name:${name}`))
}

const targetPool = computed(() =>
  strain.records.filter((record) =>
    anchorIsPhage.value ? isBacteriaType(record.sampleType) : isPhageType(record.sampleType)
  )
)

const targetById = computed(() => new Map(targetPool.value.map((record) => [record.id, record])))

/** 选择模式勾选 + 画笔标记共同构成待登记对象 */
const pendingIds = computed(() => new Set<string>([...selectedIds.value, ...brushMarks.value.keys()]))
const pendingCount = computed(() => pendingIds.value.size)

function isPending(recordId: string): boolean {
  return pendingIds.value.has(recordId)
}

function brushGradeOf(recordId: string): SpotGrade | null {
  return brushMarks.value.get(recordId) || null
}

/** 已关联对象回显的现有等级（用于开启开关后的状态标识） */
function linkedLinkOf(record: StrainRecord): LysisLinkItem | null {
  return (
    existingLinks.value.find((link) => {
      if (link.partner_id && link.partner_id === record.id) return true
      const names = [record.name, record.sampleCode, record.strain].map(nameKey).filter(Boolean)
      return names.some(
        (name) => name === nameKey(link.partner_name) || name === nameKey(link.partner_sample_code)
      )
    }) || null
  )
}

function linkedGradeOf(record: StrainRecord): SpotGrade | null {
  const link = linkedLinkOf(record)
  if (!link) return null
  return normalizeSpotGrade(link.spot_grade) || scoreToSpotGrade(link.lysis_score)
}

const candidateModeHint = computed(() =>
  candidateMode.value === 'brush'
    ? '画笔模式：选好等级后单击 / 拖拽即批量标记（与选择模式互斥，切换不丢失已选与已标记）'
    : '选择模式：勾选或拖拽框选候选，保存时统一使用默认裂解等级'
)

const candidates = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  return targetPool.value.filter((record) => {
    // 默认隐藏已关联对象并去重；开启开关后仅回显展示，不允许重复登记
    if (isLinked(record) && !showLinked.value) return false
    if (!keyword) return true
    const metadata = (record.metadata || {}) as Record<string, unknown>
    const haystack = [
      record.sampleCode,
      record.name,
      record.species,
      record.strain,
      record.accession,
      metadata.phageOriginalCode,
      metadata.originalCode,
      metadata.initialHostCode,
    ]
    return haystack.some((value) => String(value || '').toLowerCase().includes(keyword))
  })
})

function setCandidateMode(mode: 'select' | 'brush'): void {
  candidateMode.value = mode
  if (mode === 'brush') {
    brushGrade.value = defaultGrade.value
    brushErasing.value = false
  }
}

function candidateSubtitle(record: StrainRecord): string {
  return [record.name !== record.sampleCode ? record.name : '', record.species, record.strain]
    .map((part) => String(part || '').trim())
    .filter(Boolean)
    .join(' · ')
}

function candidateTitle(record: StrainRecord): string {
  const subtitle = candidateSubtitle(record)
  const name = record.sampleCode || record.name || record.id
  return subtitle ? `${name} · ${subtitle}` : name
}

/* ======== 候选网格拖拽框选 / 画笔框选 ======== */
const CANDIDATE_DRAG_THRESHOLD = 5
const CANDIDATE_AUTOSCROLL_EDGE = 24
const CANDIDATE_AUTOSCROLL_STEP = 12

const candidateGridRef = ref<HTMLElement | null>(null)
const dragActive = ref(false)
const marquee = ref({ left: 0, top: 0, width: 0, height: 0 })

interface CandidateDragState {
  pointerId: number | undefined
  /** 当前拖拽工具：选择模式勾选 / 画笔模式标记 */
  tool: 'select' | 'brush'
  erasing: boolean
  grade: SpotGrade
  /** 按下时命中的卡片（用于区分单击与拖拽） */
  paintCardId: string
  startClientX: number
  startClientY: number
  lastClientX: number
  lastClientY: number
  mode: 'select' | 'deselect'
  baseline: Set<string>
  baselineMarks: Map<string, SpotGrade>
  activated: boolean
}

let dragState: CandidateDragState | null = null
let autoscrollFrame: number | null = null

function isInteractiveCandidateTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null
  return Boolean(el?.closest('input, button, select, textarea, a'))
}

function onCandidatePointerDown(event: PointerEvent): void {
  if (event.button !== 0 || (event.pointerType && event.pointerType !== 'mouse')) return
  if (isInteractiveCandidateTarget(event.target)) return
  const grid = candidateGridRef.value
  if (!grid) return
  // 排除滚动条区域，避免拖动滚动条时误触发框选（无布局环境如测试中 clientWidth 为 0 时跳过）
  if (grid.clientWidth > 0 && grid.clientHeight > 0) {
    const gridRect = grid.getBoundingClientRect()
    const offsetX = event.clientX - gridRect.left - grid.clientLeft
    const offsetY = event.clientY - gridRect.top - grid.clientTop
    if (
      offsetX < 0 ||
      offsetY < 0 ||
      offsetX > grid.clientWidth ||
      offsetY > grid.clientHeight
    ) {
      return
    }
  }
  const card = (event.target as HTMLElement | null)?.closest<HTMLElement>('.candidate-card')
  const cardId = card?.dataset.recordId || ''
  dragState = {
    pointerId: event.pointerId,
    tool: candidateMode.value,
    erasing: brushErasing.value,
    grade: brushGrade.value,
    paintCardId: cardId,
    startClientX: event.clientX,
    startClientY: event.clientY,
    lastClientX: event.clientX,
    lastClientY: event.clientY,
    // 从已选卡片起拖为反选，其余情况为选中
    mode: cardId && selectedIds.value.has(cardId) ? 'deselect' : 'select',
    baseline: new Set(selectedIds.value),
    baselineMarks: new Map(brushMarks.value),
    activated: false,
  }
  window.addEventListener('pointermove', onCandidatePointerMove)
  window.addEventListener('pointerup', onCandidatePointerUp)
  window.addEventListener('pointercancel', onCandidatePointerUp)
}

function collectIntersectedCards(
  grid: HTMLElement,
  rect: { left: number; right: number; top: number; bottom: number }
): Array<{ id: string; linked: boolean }> {
  const hits: Array<{ id: string; linked: boolean }> = []
  const cards = grid.querySelectorAll<HTMLElement>('.candidate-card[data-record-id]')
  for (const card of cards) {
    const cardRect = card.getBoundingClientRect()
    const intersects =
      cardRect.left < rect.right &&
      cardRect.right > rect.left &&
      cardRect.top < rect.bottom &&
      cardRect.bottom > rect.top
    if (!intersects) continue
    const id = card.dataset.recordId || ''
    if (!id) continue
    hits.push({ id, linked: card.dataset.linked === '1' })
  }
  return hits
}

function updateMarqueeSelection(clientX: number, clientY: number): void {
  const state = dragState
  const grid = candidateGridRef.value
  if (!state || !grid || !state.activated) return
  const rect = grid.getBoundingClientRect()
  const clampedX = Math.min(Math.max(clientX, rect.left), rect.right)
  const clampedY = Math.min(Math.max(clientY, rect.top), rect.bottom)
  const viewportRect = {
    left: Math.min(state.startClientX, clampedX),
    right: Math.max(state.startClientX, clampedX),
    top: Math.min(state.startClientY, clampedY),
    bottom: Math.max(state.startClientY, clampedY),
  }
  marquee.value = {
    left: viewportRect.left - rect.left + grid.scrollLeft,
    top: viewportRect.top - rect.top + grid.scrollTop,
    width: viewportRect.right - viewportRect.left,
    height: viewportRect.bottom - viewportRect.top,
  }
  const hits = collectIntersectedCards(grid, viewportRect)
  if (state.tool === 'brush') {
    // 画笔框选：以起拖时的标记为基线，矩形内统一刷成当前等级或橡皮擦清除
    const nextMarks = new Map(state.baselineMarks)
    const nextSelected = new Set(state.baseline)
    for (const hit of hits) {
      if (hit.linked) continue
      if (state.erasing) {
        nextMarks.delete(hit.id)
        nextSelected.delete(hit.id)
      } else {
        nextMarks.set(hit.id, state.grade)
        nextSelected.delete(hit.id)
      }
    }
    brushMarks.value = nextMarks
    selectedIds.value = nextSelected
    return
  }
  const next = new Set(state.baseline)
  const nextMarks = new Map(brushMarks.value)
  for (const hit of hits) {
    if (hit.linked) continue
    if (state.mode === 'select') {
      if (!nextMarks.has(hit.id)) next.add(hit.id)
    } else {
      next.delete(hit.id)
      nextMarks.delete(hit.id)
    }
  }
  selectedIds.value = next
  brushMarks.value = nextMarks
}

function runAutoscrollTick(): void {
  autoscrollFrame = null
  const state = dragState
  const grid = candidateGridRef.value
  if (!state || !grid || !state.activated) return
  const rect = grid.getBoundingClientRect()
  let delta = 0
  if (state.lastClientY < rect.top + CANDIDATE_AUTOSCROLL_EDGE) delta = -CANDIDATE_AUTOSCROLL_STEP
  else if (state.lastClientY > rect.bottom - CANDIDATE_AUTOSCROLL_EDGE) delta = CANDIDATE_AUTOSCROLL_STEP
  if (!delta) return
  const maxScrollTop = Math.max(0, grid.scrollHeight - grid.clientHeight)
  const nextScrollTop = Math.min(Math.max(0, grid.scrollTop + delta), maxScrollTop)
  if (nextScrollTop !== grid.scrollTop) {
    grid.scrollTop = nextScrollTop
    updateMarqueeSelection(state.lastClientX, state.lastClientY)
  }
  scheduleAutoscroll()
}

function scheduleAutoscroll(): void {
  if (autoscrollFrame !== null || !dragState?.activated) return
  autoscrollFrame = window.requestAnimationFrame(runAutoscrollTick)
}

function onCandidatePointerMove(event: PointerEvent): void {
  const state = dragState
  if (!state) return
  if (!state.activated) {
    const dx = event.clientX - state.startClientX
    const dy = event.clientY - state.startClientY
    if (Math.hypot(dx, dy) < CANDIDATE_DRAG_THRESHOLD) return
    state.activated = true
    dragActive.value = true
  }
  event.preventDefault()
  state.lastClientX = event.clientX
  state.lastClientY = event.clientY
  updateMarqueeSelection(event.clientX, event.clientY)
  scheduleAutoscroll()
}

function stopCandidateDrag(): void {
  window.removeEventListener('pointermove', onCandidatePointerMove)
  window.removeEventListener('pointerup', onCandidatePointerUp)
  window.removeEventListener('pointercancel', onCandidatePointerUp)
  if (autoscrollFrame !== null) {
    window.cancelAnimationFrame(autoscrollFrame)
    autoscrollFrame = null
  }
  dragState = null
  dragActive.value = false
}

/** 画笔单击：把当前等级标记到单个候选；橡皮擦则清除该候选标记 */
function applyBrushById(recordId: string): void {
  const record = targetById.value.get(recordId)
  if (!record || isLinked(record)) return
  if (brushErasing.value) {
    erasePendingById(recordId)
    return
  }
  const nextMarks = new Map(brushMarks.value)
  nextMarks.set(recordId, brushGrade.value)
  brushMarks.value = nextMarks
  if (selectedIds.value.has(recordId)) {
    const nextSelected = new Set(selectedIds.value)
    nextSelected.delete(recordId)
    selectedIds.value = nextSelected
  }
}

function erasePendingById(recordId: string): void {
  if (brushMarks.value.has(recordId)) {
    const nextMarks = new Map(brushMarks.value)
    nextMarks.delete(recordId)
    brushMarks.value = nextMarks
  }
  if (selectedIds.value.has(recordId)) {
    const nextSelected = new Set(selectedIds.value)
    nextSelected.delete(recordId)
    selectedIds.value = nextSelected
  }
}

function onCandidatePointerUp(event: PointerEvent): void {
  const state = dragState
  if (!state) return
  if (state.pointerId !== undefined && event.pointerId !== undefined && event.pointerId !== state.pointerId) {
    return
  }
  const wasActive = state.activated
  const tool = state.tool
  const paintCardId = state.paintCardId
  stopCandidateDrag()
  if (!wasActive) {
    // 画笔模式：未达到拖拽阈值视为单击，直接标记/清除该候选
    if (tool === 'brush' && paintCardId) applyBrushById(paintCardId)
    return
  }
  // 拖拽结束后只抑制落在候选网格内的 click，避免触达卡片 label 造成二次切换；
  // 网格外的正常点击（如模式/橡皮擦按钮）不应被拦截
  const suppressClick = (clickEvent: Event): void => {
    const target = clickEvent.target as HTMLElement | null
    if (!target?.closest('.candidate-grid')) return
    clickEvent.stopPropagation()
    clickEvent.preventDefault()
  }
  window.addEventListener('click', suppressClick, { capture: true, once: true })
  window.setTimeout(() => {
    window.removeEventListener('click', suppressClick, { capture: true })
  }, 0)
}

/** 候选池全量保障：内存记录为空或少于后端总量时重新拉取，避免分页/节流导致候选不全 */
function ensureCandidatePool(): void {
  const total = Number(strain.serverTotalCount || 0)
  if (strain.records.length === 0 || total > strain.records.length) {
    void strain.initFromDatabase(true)
  }
}

function resetDraft(): void {
  existingRows.value = existingLinks.value.map((link) => ({
    link,
    // 与配型谱同一口径：优先用 spot_grade，缺失时由裂解评分回推
    grade: normalizeSpotGrade(link.spot_grade) || scoreToSpotGrade(link.lysis_score),
    eop: link.eop === null || link.eop === undefined ? '' : String(link.eop),
    notes: link.notes || '',
  }))
}

async function loadLinks(): Promise<void> {
  const recordId = context.value?.recordId
  if (!recordId) return
  linksLoading.value = true
  saveError.value = ''
  try {
    const bundle = await strain.loadLysisLinks(recordId)
    links.value = {
      as_phage: bundle?.as_phage || [],
      as_host: bundle?.as_host || [],
    }
    resetDraft()
  } catch (err) {
    logger.warn('加载裂解关联失败:', err)
    saveError.value = '加载已关联记录失败，请稍后重试'
  } finally {
    linksLoading.value = false
  }
}

function normalizePayloadError(result: unknown, fallback: string): string {
  if (result && typeof result === 'object' && 'detail' in result) {
    return String((result as { detail?: unknown }).detail || fallback)
  }
  return fallback
}

function parseEop(raw: string): number | null {
  const text = String(raw || '').trim()
  if (!text) return null
  const parsed = Number(text)
  return Number.isFinite(parsed) ? parsed : null
}

function toggleTarget(recordId: string): void {
  const record = targetById.value.get(recordId)
  // 已关联对象仅回显，禁止重复登记
  if (!record || isLinked(record)) return
  // 已由画笔标记的候选：再次勾选视为取消整个标记
  if (brushMarks.value.has(recordId)) {
    erasePendingById(recordId)
    return
  }
  const next = new Set(selectedIds.value)
  if (next.has(recordId)) {
    next.delete(recordId)
  } else {
    next.add(recordId)
  }
  selectedIds.value = next
}

async function refreshAfterChange(): Promise<void> {
  await loadLinks()
  await strain.loadLysisLinkSummary()
}

async function saveSelected(): Promise<void> {
  const ctx = context.value
  if (!ctx || pendingCount.value === 0 || saving.value) return
  saving.value = true
  saveError.value = ''
  try {
    const eop = parseEop(defaultEop.value)
    // 画笔优先于选择模式默认等级；每条目标同时写入 spot_grade 与 lysis_score
    const targets = [...pendingIds.value]
      .filter((recordId) => {
        const record = targetById.value.get(recordId)
        if (!record) return false
        return !isLinked(record)
      })
      .map((recordId) => {
        const grade = brushMarks.value.get(recordId) ?? defaultGrade.value
        return {
          record_id: recordId,
          lysis_score: spotGradeToScore(grade) ?? 0,
          spot_grade: grade,
          eop,
        }
      })
    if (targets.length === 0) return
    const result = await strain.saveLysisLinks({
      anchor_type: anchorType.value,
      anchor_record_id: ctx.recordId,
      targets,
    })
    if (!result) {
      saveError.value = '保存裂解关联失败，请检查输入或后端连接'
      return
    }
    const skipped = result.skipped_count || 0
    const level = skipped > 0 ? 'warning' : 'success'
    appStore.showNotification(
      `已登记 ${result.created_count || 0} 条、更新 ${result.updated_count || 0} 条裂解关联` +
        (skipped > 0 ? `，跳过 ${skipped} 条（重复或无效目标）` : ''),
      level
    )
    selectedIds.value = new Set()
    brushMarks.value = new Map()
    await refreshAfterChange()
  } catch (err) {
    logger.error('保存裂解关联异常:', err)
    saveError.value = normalizePayloadError(err, '保存裂解关联异常')
  } finally {
    saving.value = false
  }
}

async function updateExisting(row: ExistingRow): Promise<void> {
  const ctx = context.value
  const link = row.link
  if (!ctx || !link.partner_id || saving.value) return
  saving.value = true
  saveError.value = ''
  try {
    const result = await strain.saveLysisLinks({
      anchor_type: anchorType.value,
      anchor_record_id: ctx.recordId,
      targets: [
        {
          record_id: link.partner_id,
          assay_id: link.assay_id,
          lysis_score: spotGradeToScore(row.grade) ?? 0,
          spot_grade: row.grade,
          eop: parseEop(row.eop),
          notes: row.notes.trim() || null,
        },
      ],
    })
    if (!result) {
      saveError.value = '更新裂解关联失败，请稍后重试'
      return
    }
    appStore.showNotification('裂解关联已更新', 'success')
    await refreshAfterChange()
  } catch (err) {
    logger.error('更新裂解关联异常:', err)
    saveError.value = normalizePayloadError(err, '更新裂解关联异常')
  } finally {
    saving.value = false
  }
}

async function removeLink(link: LysisLinkItem): Promise<void> {
  if (saving.value) return
  const ok = await confirmDialog.confirm({
    title: '解除裂解关联',
    message: `确定解除「${anchorLabel.value}」与「${link.partner_name}」的裂解关联吗？解除后双方详情与列表将同步更新。`,
    confirmText: '确认解除',
    danger: true,
  })
  if (!ok) return
  saving.value = true
  saveError.value = ''
  try {
    const deleted = await strain.deleteLysisLink(link.assay_id)
    if (!deleted) {
      saveError.value = '解除裂解关联失败，请稍后重试'
      return
    }
    appStore.showNotification('裂解关联已解除', 'success')
    await refreshAfterChange()
  } catch (err) {
    logger.error('解除裂解关联异常:', err)
    saveError.value = normalizePayloadError(err, '解除裂解关联异常')
  } finally {
    saving.value = false
  }
}

function close(): void {
  strain.closeLysisLinkDialog()
}

watch(
  () => [strain.lysisLinkOpen, context.value?.recordId] as const,
  ([open]) => {
    if (!open) {
      search.value = ''
      selectedIds.value = new Set()
      brushMarks.value = new Map()
      saveError.value = ''
      stopCandidateDrag()
      return
    }
    search.value = ''
    selectedIds.value = new Set()
    brushMarks.value = new Map()
    showLinked.value = false
    candidateMode.value = 'select'
    brushErasing.value = false
    defaultGrade.value = '++'
    brushGrade.value = '++'
    defaultEop.value = ''
    ensureCandidatePool()
    void loadLinks()
  },
  { immediate: true }
)

onUnmounted(() => {
  stopCandidateDrag()
})
</script>

<style scoped>
.lysis-dialog-overlay {
  position: fixed;
  inset: 0;
  /* 高于样本详情弹窗（.wb-dialog-overlay 为 9999），保证叠层打开时登记弹窗始终可操作 */
  z-index: 10000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.5);
  backdrop-filter: blur(2px);
}

.lysis-dialog {
  width: min(1040px, 100%);
  max-height: 90vh;
  display: flex;
  flex-direction: column;
  background: #ffffff;
  border-radius: 16px;
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.3);
  overflow: hidden;
}

.lysis-dialog-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 18px 22px;
  border-bottom: 1px solid #e2e8f0;
  background: linear-gradient(180deg, #f8fafc, #ffffff);
}

.header-main h3 {
  margin: 0 0 6px;
  font-size: 1.05rem;
  font-weight: 800;
  color: #0f172a;
}

.lysis-anchor {
  margin: 0;
  font-size: 0.82rem;
  color: #475569;
}

.lysis-anchor strong {
  color: #0f172a;
}

.anchor-role {
  display: inline-block;
  margin-left: 8px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 0.72rem;
  font-weight: 700;
}

.anchor-role.phage {
  background: #ede9fe;
  color: #5b21b6;
}

.anchor-role.bacteria {
  background: #dcfce7;
  color: #166534;
}

.lysis-close {
  flex: 0 0 auto;
  padding: 6px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  color: #475569;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
}

.lysis-close:hover {
  border-color: #cbd5e1;
  color: #0f172a;
}

.lysis-dialog-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 18px 22px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.lysis-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}

.section-head h4 {
  margin: 0;
  font-size: 0.9rem;
  font-weight: 800;
  color: #1e293b;
}

.section-hint {
  font-size: 0.74rem;
  color: #64748b;
  line-height: 1.5;
}

.lysis-empty {
  padding: 18px;
  border: 1px dashed #cbd5e1;
  border-radius: 10px;
  background: #f8fafc;
  color: #94a3b8;
  font-size: 0.8rem;
  text-align: center;
}

.lysis-existing-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 10px 16px;
  padding: 12px 14px;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  background: #ffffff;
}

.partner-info {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.partner-name {
  font-size: 0.86rem;
  font-weight: 700;
  color: #0f172a;
}

.partner-code {
  padding: 1px 6px;
  border-radius: 4px;
  background: #eff6ff;
  color: #1d4ed8;
  font-family: monospace;
  font-size: 0.74rem;
}

.partner-species {
  font-size: 0.74rem;
  color: #64748b;
}

.linked-chip {
  padding: 1px 8px;
  border-radius: 999px;
  background: #dcfce7;
  color: #166534;
  font-size: 0.68rem;
  font-weight: 700;
}

.linked-chip.subtle {
  background: #f1f5f9;
  color: #475569;
}

.link-metrics {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  gap: 10px 16px;
}

.metric {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.72rem;
  font-weight: 600;
  color: #64748b;
}

.metric.notes {
  flex: 1;
  min-width: 180px;
}

.metric select,
.metric-input {
  height: 30px;
  padding: 0 8px;
  border: 1px solid #e2e8f0;
  border-radius: 7px;
  background: #ffffff;
  color: #0f172a;
  font-size: 0.78rem;
}

.metric select:focus,
.metric-input:focus,
.lysis-search:focus {
  outline: none;
  border-color: #60a5fa;
  box-shadow: 0 0 0 2px rgba(96, 165, 250, 0.18);
}

.row-actions {
  display: flex;
  align-items: flex-end;
  gap: 8px;
}

.btn-row {
  padding: 6px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  color: #475569;
  font-size: 0.76rem;
  font-weight: 700;
  cursor: pointer;
}

.btn-row.primary {
  border-color: #bfdbfe;
  background: #eff6ff;
  color: #1d4ed8;
}

.btn-row.danger {
  border-color: #fecaca;
  background: #fef2f2;
  color: #b91c1c;
}

.btn-row:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.lysis-search {
  width: 100%;
  height: 34px;
  padding: 0 12px;
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  font-size: 0.8rem;
  color: #0f172a;
}

.candidate-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 0.72rem;
  color: #64748b;
}

.candidate-meta-count {
  font-weight: 700;
  color: #334155;
}

.candidate-meta-hint {
  color: #94a3b8;
}

.grade-score-chip {
  align-self: flex-end;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
  font-size: 0.7rem;
  font-weight: 700;
}

.candidate-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.candidate-modes {
  display: inline-flex;
  padding: 2px;
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  background: #f8fafc;
}

.mode-btn {
  padding: 4px 12px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: #64748b;
  font-size: 0.76rem;
  font-weight: 700;
  cursor: pointer;
  transition: background-color 0.14s, color 0.14s;
}

.mode-btn.active {
  background: #ffffff;
  color: #1d4ed8;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.14);
}

.toggle-linked {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.74rem;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
}

.toggle-linked input[type='checkbox'] {
  width: 14px;
  height: 14px;
  margin: 0;
  accent-color: #16a34a;
  cursor: pointer;
}

.brush-bar {
  display: flex;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding: 8px 10px;
  border: 1px dashed #f59e0b;
  border-radius: 9px;
  background: #fffbeb;
}

.brush-hint {
  flex: 1;
  min-width: 200px;
  padding-bottom: 4px;
  font-size: 0.7rem;
  color: #b45309;
  line-height: 1.5;
}

.eraser-btn {
  padding: 5px 12px;
  border: 1px solid #fcd34d;
  border-radius: 7px;
  background: #ffffff;
  color: #b45309;
  font-size: 0.74rem;
  font-weight: 700;
  cursor: pointer;
}

.eraser-btn.active {
  border-color: #b45309;
  background: #f59e0b;
  color: #ffffff;
}

.candidate-grid {
  position: relative;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(148px, 1fr));
  gap: 6px;
  max-height: min(46vh, 420px);
  overflow-y: auto;
  padding: 2px;
  user-select: none;
}

.candidate-grid.brush {
  cursor: crosshair;
}

.candidate-grid.dragging {
  cursor: crosshair;
}

.candidate-grid.dragging .candidate-card {
  cursor: crosshair;
}

.candidate-marquee {
  position: absolute;
  z-index: 3;
  border: 1px solid rgba(37, 99, 235, 0.85);
  background: rgba(37, 99, 235, 0.12);
  border-radius: 4px;
  pointer-events: none;
}

.candidate-marquee.brush {
  border-color: rgba(217, 119, 6, 0.9);
  background: rgba(245, 158, 11, 0.14);
}

.candidate-marquee.brush.erasing {
  border-color: rgba(220, 38, 38, 0.85);
  background: rgba(248, 113, 113, 0.14);
}

.candidate-grid > .lysis-empty {
  grid-column: 1 / -1;
}

.candidate-card {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #ffffff;
  cursor: pointer;
  transition: border-color 0.14s, background-color 0.14s, box-shadow 0.14s;
}

.candidate-card:hover {
  border-color: #bfdbfe;
  background: #f8fafc;
}

.candidate-card.selected {
  border-color: #2563eb;
  background: #eff6ff;
  box-shadow: inset 0 0 0 1px #2563eb;
}

.candidate-card.brush-marked {
  border-color: #f59e0b;
  background: #fffbeb;
}

.candidate-card.linked {
  border-style: dashed;
  border-color: #86efac;
  background: #f0fdf4;
  cursor: not-allowed;
}

.candidate-card.linked:hover {
  border-color: #4ade80;
  background: #f0fdf4;
}

.candidate-card input[type='checkbox'] {
  flex: 0 0 auto;
  width: 15px;
  height: 15px;
  margin: 0;
  accent-color: #2563eb;
  cursor: pointer;
}

.candidate-card input[type='checkbox']:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.candidate-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.candidate-name {
  font-size: 0.75rem;
  font-weight: 700;
  color: #1e293b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.candidate-card.selected .candidate-name {
  color: #1d4ed8;
}

.candidate-sub {
  font-size: 0.68rem;
  color: #64748b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.candidate-badge {
  flex: 0 0 auto;
  max-width: 94px;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 0.66rem;
  font-weight: 700;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.grade-badge {
  background: #fef3c7;
  color: #92400e;
  border: 1px solid #fcd34d;
}

.grade-badge.grade-4 {
  background: #dcfce7;
  color: #166534;
  border-color: #86efac;
}

.grade-badge.grade-3 {
  background: #d1fae5;
  color: #065f46;
  border-color: #6ee7b7;
}

.grade-badge.grade-2 {
  background: #fef9c3;
  color: #854d0e;
  border-color: #fde047;
}

.grade-badge.grade-1 {
  background: #ffedd5;
  color: #9a3412;
  border-color: #fdba74;
}

.grade-badge.grade-0 {
  background: #f1f5f9;
  color: #64748b;
  border-color: #cbd5e1;
}

.linked-badge {
  background: #dcfce7;
  color: #166534;
  border: 1px solid #86efac;
}

.bulk-defaults {
  display: flex;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 12px 18px;
}

.selected-count {
  margin-left: auto;
  font-size: 0.78rem;
  font-weight: 700;
  color: #1d4ed8;
}

.lysis-dialog-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 14px 22px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
}

.save-error {
  margin-right: auto;
  font-size: 0.76rem;
  color: #b91c1c;
}

.btn-footer {
  padding: 8px 16px;
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  background: #ffffff;
  color: #475569;
  font-size: 0.82rem;
  font-weight: 700;
  cursor: pointer;
}

.btn-footer.primary {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.btn-footer:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
