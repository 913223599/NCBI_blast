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
          <button type="button" class="lysis-close" data-testid="lysis-link-close-btn" :disabled="saving" @click="close">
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
                  <span
                    class="linked-chip"
                    :class="{ 'non-lytic': !isRowLytic(row) }"
                  >
                    {{ isRowLytic(row) ? '已关联' : '无裂解（不计入裂解数）' }}
                  </span>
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
            <div class="search-filter-row">
              <input
                v-model="search"
                type="search"
                class="lysis-search"
                data-testid="lysis-link-search"
                :placeholder="`按${targetTypeLabel}编号 / 名称 / 物种 / 原编号检索`"
              />
              <label class="species-filter-wrap">
                <span class="species-filter-label">种属筛选</span>
                <select
                  v-model="speciesFilter"
                  class="species-filter-select"
                  data-testid="lysis-link-species-filter"
                  @change="onSpeciesFilterChange"
                >
                  <option value="">全部种属 ({{ targetPool.length }})</option>
                  <option v-for="opt in speciesResolution.options" :key="opt.key" :value="opt.key">
                    {{ opt.label }}{{ opt.isMatched ? '（对应）' : '' }} ({{ opt.count }})
                  </option>
                </select>
              </label>
            </div>
            <div v-if="speciesFilter" class="species-active-strip" data-testid="lysis-link-species-strip">
              <span class="species-filter-chip" :class="{ matched: isCurrentSpeciesMatched }">
                {{ isCurrentSpeciesMatched ? '已默认对应同种属' : '已按种属筛选' }}：{{ currentSpeciesLabel }}
              </span>
              <button
                type="button"
                class="species-reset-btn"
                data-testid="lysis-link-show-all-species"
                @click="showAllSpecies"
              >
                查看全部种属
              </button>
            </div>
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
              <div class="palette-section">
                <span class="palette-title">裂解程度画板（点击色块即可切换画笔）</span>
                <div class="grade-palette" role="group" aria-label="画笔裂解程度色板" data-testid="lysis-link-brush-palette">
                  <button
                    v-for="opt in SPOT_GRADE_OPTIONS"
                    :key="opt.value"
                    type="button"
                    class="grade-swatch"
                    :class="[`swatch-${opt.score}`, { active: !brushErasing && brushGrade === opt.value }]"
                    :data-testid="`lysis-link-brush-swatch-${opt.value}`"
                    :data-grade="opt.value"
                    :title="opt.label"
                    :aria-pressed="!brushErasing && brushGrade === opt.value"
                    @click="selectBrushGrade(opt.value)"
                  >
                    <span class="swatch-dot" />
                    <span class="swatch-symbol">{{ opt.value }}</span>
                    <span class="swatch-text">{{ swatchShortText(opt.value) }}</span>
                  </button>
                  <span class="palette-divider" aria-hidden="true" />
                  <button
                    type="button"
                    class="grade-swatch swatch-eraser"
                    :class="{ active: brushErasing }"
                    data-testid="lysis-link-brush-erase"
                    :aria-pressed="brushErasing"
                    @click="brushErasing = !brushErasing"
                  >
                    <span class="swatch-symbol">橡皮擦</span>
                    <span class="swatch-text">清除</span>
                  </button>
                </div>
              </div>
              <span class="brush-hint">单击或拖拽框选候选即可批量标记当前程度，重复标记以最新覆盖；选中橡皮擦后单击/拖拽可清除</span>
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
              <div class="palette-section">
                <span class="palette-title">默认裂解程度（选择模式通用）</span>
                <div class="grade-palette compact" role="group" aria-label="默认裂解程度色板" data-testid="lysis-link-default-palette">
                  <button
                    v-for="opt in SPOT_GRADE_OPTIONS"
                    :key="opt.value"
                    type="button"
                    class="grade-swatch"
                    :class="[`swatch-${opt.score}`, { active: defaultGrade === opt.value }]"
                    :data-testid="`lysis-link-default-swatch-${opt.value}`"
                    :data-grade="opt.value"
                    :title="opt.label"
                    :aria-pressed="defaultGrade === opt.value"
                    @click="defaultGrade = opt.value"
                  >
                    <span class="swatch-dot" />
                    <span class="swatch-symbol">{{ opt.value }}</span>
                    <span class="swatch-text">{{ swatchShortText(opt.value) }}</span>
                  </button>
                </div>
              </div>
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
          <button type="button" class="btn-footer" :disabled="saving" @click="close">取消</button>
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
import {
  buildTargetSpeciesOptions,
  recordMatchesSpeciesKey,
} from '../../utils/biobankSpeciesMatcher'
import { useAppStore } from '../../stores/app'
import { useConfirmDialog } from '../../composables/useConfirmDialog'
import { createLogger } from '../../utils/logger'
import OperationOverlay from '../common/OperationOverlay.vue'
import { useLysisCandidateMarquee } from './composables/useLysisCandidateMarquee'

const logger = createLogger('LysisLinkDialog')

const strain = useStrainStore()
const appStore = useAppStore()
const confirmDialog = useConfirmDialog()

const search = ref('')
const speciesFilter = ref('')
const speciesFilterTouched = ref(false)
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

const speciesResolution = computed(() =>
  buildTargetSpeciesOptions(
    targetPool.value,
    anchorRecord.value,
    context.value?.recordName || context.value?.recordId
  )
)

const currentSpeciesLabel = computed(() => {
  if (!speciesFilter.value) return '全部种属'
  return (
    speciesResolution.value.options.find((opt) => opt.key === speciesFilter.value)?.label ||
    speciesFilter.value
  )
})

const isCurrentSpeciesMatched = computed(() => {
  if (!speciesFilter.value) return false
  return speciesFilter.value === speciesResolution.value.defaultKey
})

const SWATCH_SHORT_LABELS: Record<SpotGrade, string> = {
  CL: '5分·全裂解',
  '+++': '4分·强裂解',
  '++': '3分·中等',
  '+': '2分·弱裂解',
  '±': '1分·临界',
  '-': '0分·无裂解',
}

function swatchShortText(grade: SpotGrade): string {
  return SWATCH_SHORT_LABELS[grade] || grade
}

function selectBrushGrade(grade: SpotGrade): void {
  brushGrade.value = grade
  brushErasing.value = false
}

function onSpeciesFilterChange(): void {
  speciesFilterTouched.value = true
}

function showAllSpecies(): void {
  speciesFilterTouched.value = true
  speciesFilter.value = ''
}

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
    if (
      speciesFilter.value &&
      !recordMatchesSpeciesKey(record, speciesFilter.value, speciesResolution.value.prefixLabelMap)
    ) {
      return false
    }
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
const candidateGridRef = ref<HTMLElement | null>(null)
const { dragActive, marquee, onCandidatePointerDown, stopCandidateDrag, erasePendingById } =
  useLysisCandidateMarquee({
    candidateGridRef,
    candidateMode,
    brushErasing,
    brushGrade,
    selectedIds,
    brushMarks,
    targetById,
    isLinked,
  })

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

function isRowLytic(row: ExistingRow): boolean {
  const score = spotGradeToScore(row.grade)
  if (score !== null && score > 0) return true
  const eopNum = parseEop(row.eop)
  return eopNum !== null && eopNum > 0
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
  if (saving.value) return
  strain.closeLysisLinkDialog()
}

function handleDialogKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && strain.lysisLinkOpen && !saving.value) {
    event.preventDefault()
    close()
  }
}

watch(
  () => [strain.lysisLinkOpen, context.value?.recordId] as const,
  ([open]) => {
    if (!open) {
      window.removeEventListener('keydown', handleDialogKeydown)
      search.value = ''
      speciesFilter.value = ''
      speciesFilterTouched.value = false
      selectedIds.value = new Set()
      brushMarks.value = new Map()
      saveError.value = ''
      stopCandidateDrag()
      return
    }
    window.addEventListener('keydown', handleDialogKeydown)
    search.value = ''
    speciesFilterTouched.value = false
    speciesFilter.value = speciesResolution.value.defaultKey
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

watch(
  () => speciesResolution.value.defaultKey,
  (nextDefault) => {
    if (strain.lysisLinkOpen && !speciesFilterTouched.value) {
      speciesFilter.value = nextDefault
    }
  }
)

onUnmounted(() => {
  window.removeEventListener('keydown', handleDialogKeydown)
  stopCandidateDrag()
})
</script>

<style scoped src="./LysisLinkDialog.css"></style>
