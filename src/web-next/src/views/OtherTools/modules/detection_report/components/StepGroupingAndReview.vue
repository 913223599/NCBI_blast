<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { handleTableCellArrowNavigation } from '../../../../../utils/tableKeyboardNav'
import type { DetectionReportSnapshot, ReportProject, ReportRow } from '../detectionReportTypes'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  tags: string[]
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'save', project: ReportProject): void
  (e: 'apply-groups', assignments: Record<string, string>, scopes: Record<string, string>): void
}>()

const reviewBodyRef = ref<HTMLElement | null>(null)
const selectedRowIds = ref<string[]>([])
const mergeTargetName = ref('')
const mergeScope = ref('')
const activeLatinDetail = ref<string | null>(null)
const qcReviewDraft = ref(props.snapshot.project?.qc_review || '')
const qcAckDraft = ref(Boolean(props.snapshot.project?.qc_ack))
const taxonNamesDraft = ref<Record<string, string>>({ ...(props.snapshot.project?.taxon_names || {}) })

watch(
  () => [props.snapshot.project?.project_id, props.snapshot.project?.modified] as const,
  () => {
    qcReviewDraft.value = props.snapshot.project?.qc_review || ''
    qcAckDraft.value = Boolean(props.snapshot.project?.qc_ack)
    taxonNamesDraft.value = { ...(props.snapshot.project?.taxon_names || {}) }
  }
)

const groupsList = computed(() => Object.values(props.snapshot.project?.groups || {}))
const rowsList = computed(() => props.snapshot.project?.rows || [])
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

function toggleRowSelect(id: string): void {
  const idx = selectedRowIds.value.indexOf(id)
  if (idx >= 0) selectedRowIds.value.splice(idx, 1)
  else selectedRowIds.value.push(id)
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
  // 项目内首次调整该菌种时自动同步同名记录
  const sameRows = p.rows.filter((x) => x.latin === row.latin && !x.reviewed)
  for (const s of sameRows) {
    s.tag = tag
    s.tag_source = '人工标注'
  }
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

    <section class="dr-panel" aria-labelledby="dr-group-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-group-heading">1. 样本分组与报告范围</h4>
          <p class="dr-section-sub">确认各样本组的材料类型、处理状态与纳入范围，修改后点击保存。</p>
        </div>
        <div class="dr-bar-right">
          <button type="button" class="dr-btn" :disabled="busy" @click="confirmAllGroups">确认已分类分组</button>
          <button type="button" class="dr-btn primary" :disabled="busy" @click="saveChanges">保存分组与复核</button>
        </div>
      </div>

      <div tabindex="0" role="region" aria-label="样本分组与报告范围表" class="dr-table-wrap">
        <table class="dr-table">
          <thead>
            <tr>
              <th style="min-width: 72px">样本组</th>
              <th style="min-width: 120px">展示名称</th>
              <th style="min-width: 120px">材料类型</th>
              <th style="min-width: 100px">采样点</th>
              <th style="min-width: 112px">处理状态</th>
              <th style="min-width: 116px">报告范围</th>
              <th class="cell-center" style="width: 72px">已确认</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="g in groupsList" :key="g.id">
              <td><strong>{{ g.id }}</strong></td>
              <td><input v-model="g.name" type="text" class="dr-input compact" /></td>
              <td><input v-model="g.category" type="text" class="dr-input compact" /></td>
              <td><input v-model="g.pond" type="text" class="dr-input compact" /></td>
              <td>
                <select v-model="g.phase" class="dr-input compact">
                  <option value="待确认">待确认</option>
                  <option value="处理前">处理前</option>
                  <option value="处理后">处理后</option>
                  <option value="不适用">不适用</option>
                </select>
              </td>
              <td>
                <select v-model="g.scope" class="dr-input compact">
                  <option value="include">纳入样本</option>
                  <option value="control">单列质控</option>
                  <option value="exclude">排除</option>
                </select>
              </td>
              <td class="cell-center"><input v-model="g.confirmed" type="checkbox" aria-label="确认样本分组" /></td>
            </tr>
          </tbody>
        </table>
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
              <th class="cell-center" style="width: 44px">选</th>
              <th style="min-width: 96px">样本组 / 编号</th>
              <th style="min-width: 180px">中文名 / 拉丁名</th>
              <th style="width: 82px">相似度</th>
              <th style="min-width: 118px">质量提示</th>
              <th style="min-width: 124px">关注标注</th>
              <th style="min-width: 150px">备注</th>
              <th class="cell-center" style="width: 56px">复核</th>
              <th class="cell-center" style="width: 68px">资料</th>
            </tr>
          </thead>
          <tbody ref="reviewBodyRef" @keydown="handleKeydown">
            <tr v-for="row in rowsList" :key="row.id">
              <td class="cell-center">
                <input
                  type="checkbox"
                  :checked="selectedRowIds.includes(row.id)"
                  aria-label="勾选用于分组"
                  @change="toggleRowSelect(row.id)"
                />
              </td>
              <td>
                <div><strong>{{ row.group }}</strong></div>
                <div style="font-size: 11px; color: #64748b">{{ row.id }}</div>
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
                <select
                  class="dr-input compact"
                  :value="row.tag"
                  @change="onTagChange(row, ($event.target as HTMLSelectElement).value)"
                >
                  <option v-for="tag in tags" :key="tag" :value="tag">{{ tag }}</option>
                </select>
              </td>
              <td><input v-model="row.note" type="text" class="dr-input compact" placeholder="备注" /></td>
              <td class="cell-center"><input v-model="row.reviewed" type="checkbox" aria-label="已复核" /></td>
              <td class="cell-center">
                <button type="button" class="dr-btn sm" @click="activeLatinDetail = row.id">查看</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="selectedAdvice" class="dr-detail-card">
        <div class="dr-bar-between">
          <strong><span style="font-style: italic">{{ selectedAdvice.row.latin }}</span> 文献关联依据</strong>
          <button type="button" class="dr-btn sm" @click="activeLatinDetail = null">收起</button>
        </div>
        <template v-if="selectedAdvice.advice">
          <p style="margin: 0"><strong>关联结论：</strong>{{ selectedAdvice.advice.association }}（{{ selectedAdvice.advice.host_context }}）</p>
          <p style="margin: 0"><strong>建议关注：</strong>{{ selectedAdvice.advice.priority }}</p>
          <p style="margin: 0"><strong>摘要：</strong>{{ selectedAdvice.advice.summary }}</p>
          <p v-if="selectedAdvice.advice.impact" style="margin: 0"><strong>可能影响：</strong>{{ selectedAdvice.advice.impact }}</p>
          <p v-if="selectedAdvice.advice.limits" style="margin: 0"><strong>限制：</strong>{{ selectedAdvice.advice.limits }}</p>
        </template>
      </div>
    </section>
  </div>
</template>
