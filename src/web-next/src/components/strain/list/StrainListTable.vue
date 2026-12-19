<template>
  <div class="table-scroll-container">
    <table class="strain-table">
      <thead>
        <tr>
          <th class="col-checkbox">
            <input
              type="checkbox"
              data-testid="strain-table-select-all"
              aria-label="全选当前列表"
              :checked="Boolean(props.isAllSelected)"
              :indeterminate="Boolean(props.isIndeterminate)"
              @change="handleHeaderSelectAll"
            />
          </th>
          <th v-if="visibility.sampleCode !== false" class="col-sample-code sortable" @click="emit('sort', 'sampleCode')">
            {{ isPhageMode ? '噬菌体编号' : '菌株编号' }} <span class="sort-icon">{{ getSortIcon('sampleCode') }}</span>
          </th>
          <th v-if="visibility.species" class="col-species sortable" @click="emit('sort', 'species')">
            {{ isPhageMode ? '物种 / 宿主物种' : '物种' }} <span class="sort-icon">{{ getSortIcon('species') }}</span>
          </th>
          <th
            v-if="visibility.strain"
            class="col-strain sortable"
            :title="isPhageMode ? '噬菌体原始编号' : '该菌株的原始编号，如分离实验临时编号、原保菌管号或标准株号'"
            @click="emit('sort', 'strain')"
          >
            {{ isPhageMode ? '噬菌体原编号' : '菌株(原编号)' }} <span class="sort-icon">{{ getSortIcon('strain') }}</span>
          </th>
          <th v-if="visibility.sampleType" class="col-sample-type sortable" @click="emit('sort', 'sampleType')">
            类型 <span class="sort-icon">{{ getSortIcon('sampleType') }}</span>
          </th>
          <th v-if="visibility.country" class="col-country">地区</th>
          <th v-if="visibility.source" class="col-source">{{ isPhageMode ? '毒株来源' : '来源' }}</th>
          <th v-if="visibility.host" class="col-host">{{ isPhageMode ? '最适宿主菌' : '宿主' }}</th>
          <th v-if="visibility.initialHostCode" class="col-host">初始宿主菌</th>
          <th v-if="visibility.maxTiter" class="col-titer">最高效价</th>
          <th v-if="visibility.storageTiter" class="col-titer">入库效价</th>
          <th v-if="visibility.lifestyle" class="col-lifestyle">生活史</th>
          <th v-if="visibility.phageFeatures" class="col-features">解聚环 / 基础方</th>
          <th v-if="visibility.collectionDate" class="col-date sortable" @click="emit('sort', 'collectionDate')">
            入库时间 <span class="sort-icon">{{ getSortIcon('collectionDate') }}</span>
          </th>
          <th v-if="visibility.location" class="col-location">保存位置</th>
          <th v-if="visibility.lysisLink" class="col-lysis">裂解关联</th>
          <th v-if="visibility.accession" class="col-accession sortable" @click="emit('sort', 'accession')">
            NCBI 登录号 <span class="sort-icon">{{ getSortIcon('accession') }}</span>
          </th>
          <th v-if="visibility.name" class="col-name sortable" @click="emit('sort', 'name')">
            名称 <span class="sort-icon">{{ getSortIcon('name') }}</span>
          </th>
          <th v-if="visibility.sequenceType" class="col-type sortable" @click="emit('sort', 'sequenceType')">
            序列类型 <span class="sort-icon">{{ getSortIcon('sequenceType') }}</span>
          </th>
          <th v-if="visibility.addedAt" class="col-date sortable" @click="emit('sort', 'addedAt')">
            录入时间 <span class="sort-icon">{{ getSortIcon('addedAt') }}</span>
          </th>
          <th class="col-actions">操作</th>
        </tr>
      </thead>
      <tbody>
        <!-- 主行 -->
        <template v-for="group in records" :key="group.representative.id">
          <tr
            class="table-row"
            :class="{
              selected: props.selectedIds.has(group.representative.id),
              active: props.activeId === group.representative.id,
              'has-duplicates': getDuplicates(group).length > 0
            }"
            @click="handleRowElementClick($event, group.representative)"
            @dblclick="emit('viewDetail', group.representative)"
          >
            <td class="col-checkbox" @click.stop="handleCheckboxCellClick($event, group.representative)">
              <input
                type="checkbox"
                :data-testid="`strain-row-check-${group.representative.id}`"
                :checked="props.selectedIds.has(group.representative.id)"
                @click.stop="handleCheckboxClick($event, group.representative)"
              />
            </td>
            
            <td v-if="visibility.sampleCode !== false" class="col-sample-code">
              <span
                class="accession-tag"
                :class="{ expandable: getDuplicates(group).length > 0, expanded: isExpanded(getGroupKey(group.representative)) }"
                @click.stop="getDuplicates(group).length > 0 ? toggleExpand(getGroupKey(group.representative)) : emit('viewDetail', group.representative)"
                :title="getDuplicates(group).length > 0 ? (isExpanded(getGroupKey(group.representative)) ? '点击收起备份' : '点击展开备份') : ''"
              >
                {{ group.representative.sampleCode || group.representative.name || '-' }}
                <span v-if="getDuplicates(group).length > 0" class="duplicate-count">
                  ({{ getDuplicates(group).length + 1 }})
                </span>
              </span>
              <span
                v-if="isMissingFromRemote(group.representative)"
                class="missing-remote-badge"
                title="远端共享表格中已删除该行，因本地保留关联序列或配型记录而保留"
              >
                远端已删
              </span>
            </td>
            <td v-if="visibility.species" class="col-species">
              <span v-if="group.representative.species" class="species-badge">{{ group.representative.species }}</span>
              <span v-else>-</span>
            </td>
            <td v-if="visibility.strain" class="col-strain" :title="getDisplayOriginalCode(group.representative)">{{ getDisplayOriginalCode(group.representative) || '-' }}</td>
            <td v-if="visibility.sampleType" class="col-sample-type">
              <span v-if="group.representative.sampleType" class="sample-type-badge" :class="getSampleTypeClass(group.representative.sampleType)">
                {{ getSampleTypeLabel(group.representative.sampleType) }}
              </span>
              <span v-else>-</span>
            </td>
            <td v-if="visibility.country" class="col-country">{{ group.representative.country || '-' }}</td>
            <td v-if="visibility.source" class="col-source" :title="group.representative.source">{{ group.representative.source || '-' }}</td>
            <td v-if="visibility.host" class="col-host">{{ getDisplayHost(group.representative) || '-' }}</td>
            <td v-if="visibility.initialHostCode" class="col-host">{{ getPhageInitialHost(group.representative) || '-' }}</td>
            <td v-if="visibility.maxTiter" class="col-titer">{{ getPhageMaxTiter(group.representative) || '-' }}</td>
            <td v-if="visibility.storageTiter" class="col-titer">{{ getPhageStorageTiter(group.representative) || '-' }}</td>
            <td v-if="visibility.lifestyle" class="col-lifestyle">{{ getPhageLifestyle(group.representative) || '-' }}</td>
            <td v-if="visibility.phageFeatures" class="col-features">
              <template v-if="getPhageFeatureTags(group.representative).length > 0">
                <span
                  v-for="tag in getPhageFeatureTags(group.representative)"
                  :key="tag"
                  class="phage-feature-pill"
                >
                  {{ tag }}
                </span>
              </template>
              <span v-else>-</span>
            </td>
            <td v-if="visibility.collectionDate" class="col-date">{{ group.representative.collectionDate || '-' }}</td>
            <td v-if="visibility.location" class="col-location" :title="getLocationString(group.representative)">
              <button
                v-if="group.representative.freezerId && group.representative.boxId"
                type="button"
                class="loc-link-btn"
                @click.stop="emit('locateSample', group.representative)"
              >
                {{ getShortLocation(group.representative) }}
              </button>
              <span v-else :class="{ 'cell-empty': getShortLocation(group.representative) === '-' }">
                {{ getShortLocation(group.representative) }}
              </span>
            </td>
            <td v-if="visibility.lysisLink" class="col-lysis">
              <button
                v-if="getLysisCell(group.representative)"
                type="button"
                class="lysis-link-pill"
                :class="[getLysisCell(group.representative)!.direction, { empty: getLysisCell(group.representative)!.count === 0 }]"
                :data-testid="`lysis-link-btn-${group.representative.id}`"
                :title="getLysisCell(group.representative)!.title"
                @click.stop="emit('openLysisLink', group.representative)"
              >
                {{ getLysisCell(group.representative)!.text }}
              </button>
              <span v-else>-</span>
            </td>
            <td v-if="visibility.accession" class="col-accession">{{ group.representative.accession || '-' }}</td>
            <td v-if="visibility.name" class="col-name" :title="group.representative.name">{{ group.representative.name || '-' }}</td>
            <td v-if="visibility.sequenceType" class="col-type">
              <span v-if="group.representative.sequenceType" class="type-badge" :class="group.representative.sequenceType.toLowerCase()">
                {{ group.representative.sequenceType }}
              </span>
              <span v-else>-</span>
            </td>
            <td v-if="visibility.addedAt" class="col-date">{{ group.representative.addedAt ? new Date(group.representative.addedAt).toLocaleDateString() : '-' }}</td>
            <td class="col-actions">
              <div class="action-btns">
                <button
                  v-if="group.representative.freezerId && group.representative.boxId"
                  type="button"
                  class="action-btn-mini locate"
                  :data-testid="`locate-sample-btn-${group.representative.id}`"
                  title="在 3D 冰箱中定位"
                  @click.stop="emit('locateSample', group.representative)"
                >
                  3D 定位
                </button>
                <button
                  type="button"
                  class="action-btn-mini print"
                  :data-testid="`print-sample-btn-${group.representative.id}`"
                  title="打印标签"
                  @click.stop="emit('printRow', group.representative)"
                >
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <polyline points="6 9 6 2 18 2 18 9" />
                    <path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2" />
                    <rect x="6" y="14" width="12" height="8" />
                  </svg>
                </button>
                <button type="button" class="action-btn-mini edit" @click.stop="emit('viewDetail', group.representative)" title="编辑详情">
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z" />
                  </svg>
                </button>
                <button type="button" class="action-btn-mini delete" @click.stop="emit('deleteRow', group.representative.id)" title="移除样本">
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <polyline points="3 6 5 6 21 6" />
                    <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
                  </svg>
                </button>
              </div>
            </td>
          </tr>
          
          <!-- 备份行（仅在展开时显示） -->
          <template v-if="isExpanded(getGroupKey(group.representative)) && getDuplicates(group).length > 0">
            <tr
              v-for="duplicate in getDuplicates(group)"
              :key="duplicate.id"
              class="table-row duplicate-row"
              :class="{
                selected: props.selectedIds.has(duplicate.id),
                active: props.activeId === duplicate.id
              }"
              @click="handleRowElementClick($event, duplicate)"
              @dblclick="emit('viewDetail', duplicate)"
            >
              <td class="col-checkbox" @click.stop="handleCheckboxCellClick($event, duplicate)">
                <input
                  type="checkbox"
                  :data-testid="`strain-row-check-${duplicate.id}`"
                  :checked="props.selectedIds.has(duplicate.id)"
                  @click.stop="handleCheckboxClick($event, duplicate)"
                />
              </td>
              <td v-if="visibility.sampleCode !== false" class="col-sample-code">
                <span class="accession-tag" @click.stop="emit('viewDetail', duplicate)">
                  {{ duplicate.sampleCode || duplicate.name || '-' }}
                </span>
                <span
                  v-if="isMissingFromRemote(duplicate)"
                  class="missing-remote-badge"
                  title="远端共享表格中已删除该行，因本地保留关联序列或配型记录而保留"
                >
                  远端已删
                </span>
              </td>
              <td v-if="visibility.species" class="col-species">
                <span v-if="duplicate.species" class="species-badge">{{ duplicate.species }}</span>
                <span v-else>-</span>
              </td>
              <td v-if="visibility.strain" class="col-strain" :title="getDisplayOriginalCode(duplicate)">{{ getDisplayOriginalCode(duplicate) || '-' }}</td>
              <td v-if="visibility.sampleType" class="col-sample-type">
                <span v-if="duplicate.sampleType" class="sample-type-badge" :class="getSampleTypeClass(duplicate.sampleType)">
                  {{ getSampleTypeLabel(duplicate.sampleType) }}
                </span>
                <span v-else>-</span>
              </td>
              <td v-if="visibility.country" class="col-country">{{ duplicate.country || '-' }}</td>
              <td v-if="visibility.source" class="col-source" :title="duplicate.source">{{ duplicate.source || '-' }}</td>
              <td v-if="visibility.host" class="col-host">{{ getDisplayHost(duplicate) || '-' }}</td>
              <td v-if="visibility.initialHostCode" class="col-host">{{ getPhageInitialHost(duplicate) || '-' }}</td>
              <td v-if="visibility.maxTiter" class="col-titer">{{ getPhageMaxTiter(duplicate) || '-' }}</td>
              <td v-if="visibility.storageTiter" class="col-titer">{{ getPhageStorageTiter(duplicate) || '-' }}</td>
              <td v-if="visibility.lifestyle" class="col-lifestyle">{{ getPhageLifestyle(duplicate) || '-' }}</td>
              <td v-if="visibility.phageFeatures" class="col-features">
                <template v-if="getPhageFeatureTags(duplicate).length > 0">
                  <span
                    v-for="tag in getPhageFeatureTags(duplicate)"
                    :key="tag"
                    class="phage-feature-pill"
                  >
                    {{ tag }}
                  </span>
                </template>
                <span v-else>-</span>
              </td>
              <td v-if="visibility.collectionDate" class="col-date">{{ duplicate.collectionDate || '-' }}</td>
              <td v-if="visibility.location" class="col-location" :title="getLocationString(duplicate)">
                <button
                  v-if="duplicate.freezerId && duplicate.boxId"
                  type="button"
                  class="loc-link-btn"
                  @click.stop="emit('locateSample', duplicate)"
                >
                  {{ getShortLocation(duplicate) }}
                </button>
                <span v-else :class="{ 'cell-empty': getShortLocation(duplicate) === '-' }">
                  {{ getShortLocation(duplicate) }}
                </span>
              </td>
              <td v-if="visibility.lysisLink" class="col-lysis">
                <button
                  v-if="getLysisCell(duplicate)"
                  type="button"
                  class="lysis-link-pill"
                  :class="[getLysisCell(duplicate)!.direction, { empty: getLysisCell(duplicate)!.count === 0 }]"
                  :data-testid="`lysis-link-btn-${duplicate.id}`"
                  :title="getLysisCell(duplicate)!.title"
                  @click.stop="emit('openLysisLink', duplicate)"
                >
                  {{ getLysisCell(duplicate)!.text }}
                </button>
                <span v-else>-</span>
              </td>
              <td v-if="visibility.accession" class="col-accession">{{ duplicate.accession || '-' }}</td>
              <td v-if="visibility.name" class="col-name" :title="duplicate.name">{{ duplicate.name || '-' }}</td>
              <td v-if="visibility.sequenceType" class="col-type">
                <span v-if="duplicate.sequenceType" class="type-badge" :class="duplicate.sequenceType.toLowerCase()">
                  {{ duplicate.sequenceType }}
                </span>
                <span v-else>-</span>
              </td>
              <td v-if="visibility.addedAt" class="col-date">{{ duplicate.addedAt ? new Date(duplicate.addedAt).toLocaleDateString() : '-' }}</td>
              <td class="col-actions">
                <div class="action-btns">
                  <button
                    v-if="duplicate.freezerId && duplicate.boxId"
                    type="button"
                    class="action-btn-mini locate"
                    :data-testid="`locate-sample-btn-${duplicate.id}`"
                    title="在 3D 冰箱中定位"
                    @click.stop="emit('locateSample', duplicate)"
                  >
                    3D 定位
                  </button>
                  <button
                    type="button"
                    class="action-btn-mini print"
                    :data-testid="`print-sample-btn-${duplicate.id}`"
                    title="打印标签"
                    @click.stop="emit('printRow', duplicate)"
                  >
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                      <polyline points="6 9 6 2 18 2 18 9" />
                      <path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2" />
                      <rect x="6" y="14" width="12" height="8" />
                    </svg>
                  </button>
                  <button type="button" class="action-btn-mini edit" @click.stop="emit('viewDetail', duplicate)" title="编辑详情">
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                      <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z" />
                    </svg>
                  </button>
                  <button type="button" class="action-btn-mini delete" @click.stop="emit('deleteRow', duplicate.id)" title="移除样本">
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                      <polyline points="3 6 5 6 21 6" />
                      <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
                    </svg>
                  </button>
                </div>
              </td>
            </tr>
          </template>
        </template>
      </tbody>
    </table>
    
    <div v-if="records.length === 0" class="empty-placeholder">
      <div class="empty-icon">
        <svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" opacity="0.4">
          <path d="M22 12h-6l-2 3h-4l-2-3H2" />
          <path d="M5.45 5.11L2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" />
        </svg>
      </div>
      <p>未找到符合条件的样本记录</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { createLogger } from '../../../utils/logger'
const _log = createLogger('StrainListTable')
import { ref, computed } from 'vue'
import { useStrainStore } from '../../../stores/strain'
import type { LysisLinkSummary, StrainRecord } from '../../../stores/strain'
import { getSampleTypeLabel as resolveSampleTypeLabel, isPhageType, normalizeSampleType } from '../../../stores/strain/sampleTypeUtils'
import {
  formatShortLocation,
  getPhageFeatureTags,
  getPhageInitialHost,
  getPhageLifestyle,
  getPhageMaxTiter,
  getPhageOptimalHost,
  getPhageOriginalCode,
  getPhageStorageTiter,
  type LedgerMode,
} from './ledgerColumns'

const strainStore = useStrainStore()

// 展开状态的记录（存储已展开的 accession）
const expandedAccessions = ref<Set<string>>(new Set())
// 独立于详情激活态(activeId)的连续多选锚点，避免勾选打开详情冲突
const selectionAnchorId = ref<string | null>(null)

const props = defineProps<{
  records: Array<{ representative: StrainRecord; duplicates: StrainRecord[] }>
  selectedIds: Set<string>
  visibility: Record<string, boolean>
  ledgerMode?: LedgerMode
  activeId?: string
  sortKey?: string
  sortOrder?: 'asc' | 'desc' | null
  isAllSelected?: boolean
  isIndeterminate?: boolean
  lysisSummary?: LysisLinkSummary
}>()

const isPhageMode = computed(() => props.ledgerMode === 'phage')

const emit = defineEmits([
  'rowClick',
  'toggleSelect',
  'toggleSelectAll',
  'viewDetail',
  'printRow',
  'deleteRow',
  'sort',
  'shiftSelect',
  'locateSample',
  'openLysisLink',
])

const EMPTY_LYSIS_SUMMARY: LysisLinkSummary = { as_phage: {}, as_host: {}, total_links: 0 }
const lysisSummary = computed<LysisLinkSummary>(() => props.lysisSummary || EMPTY_LYSIS_SUMMARY)

function getLysisCell(record: StrainRecord): { direction: 'phage' | 'host'; count: number; text: string; title: string } | null {
  if (isPhageType(record.sampleType)) {
    const count = lysisSummary.value.as_phage?.[record.id] ?? 0
    return { direction: 'phage', count, text: `裂解 ${count}`, title: `该噬菌体裂解 ${count} 株菌株（不含 0 分无裂解记录），点击登记/编辑关联` }
  }
  if (normalizeSampleType(record.sampleType) === 'Bacteria') {
    const count = lysisSummary.value.as_host?.[record.id] ?? 0
    return { direction: 'host', count, text: `被裂解 ${count}`, title: `该菌株被 ${count} 株噬菌体裂解（不含 0 分无裂解记录），点击登记/编辑关联` }
  }
  return null
}

// 辅助函数：安全获取 duplicates 数组（防止运行时 undefined 错误）
function getDuplicates(group: { representative: StrainRecord; duplicates: StrainRecord[] }): StrainRecord[] {
  return group.duplicates || []
}

// 计算当前列表中所有可被连续框选的记录 ID（仅纳入可见行，保证与视图顺序一致）
const visibleFlatIds = computed<string[]>(() => {
  const result: string[] = []
  props.records.forEach(group => {
    result.push(group.representative.id)
    if (isExpanded(getGroupKey(group.representative))) {
      getDuplicates(group).forEach(dup => result.push(dup.id))
    }
  })
  return result
})

function getDisplayOriginalCode(record: StrainRecord): string {
  if (isPhageMode.value || isPhageType(record.sampleType)) {
    return getPhageOriginalCode(record)
  }
  return record.strain || ''
}

function getDisplayHost(record: StrainRecord): string {
  if (isPhageMode.value || isPhageType(record.sampleType)) {
    return getPhageOptimalHost(record)
  }
  return record.host || ''
}

function getSampleTypeLabel(sampleType?: string): string {
  if (!sampleType) return '-'
  return resolveSampleTypeLabel(sampleType)
}

function getSampleTypeClass(sampleType?: string): string {
  if (!sampleType) return 'other'
  const lower = normalizeSampleType(sampleType).toLowerCase()
  if (lower === 'bacteria' || lower === 'phage' || lower === 'virus' || lower === 'fungi' || lower === 'plasmid' || lower === 'sample') {
    return lower
  }
  return 'other'
}

function isMissingFromRemote(record: StrainRecord): boolean {
  const remoteSync = record.metadata?.remoteSync
  return Boolean(
    remoteSync &&
      typeof remoteSync === 'object' &&
      (remoteSync as Record<string, unknown>).missingFromRemote === true
  )
}

function getGroupKey(record: StrainRecord): string {
  return record.sampleCode || record.accession || `no-code-${record.id}`
}

// 切换展开/收起状态
function toggleExpand(groupKey: string) {
  if (expandedAccessions.value.has(groupKey)) {
    expandedAccessions.value.delete(groupKey)
  } else {
    expandedAccessions.value.add(groupKey)
  }
}

// 检查是否展开
function isExpanded(groupKey: string): boolean {
  return expandedAccessions.value.has(groupKey)
}

function handleHeaderSelectAll(event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  emit('toggleSelectAll', checked)
}

function applySelectionClick(shiftKey: boolean, record: StrainRecord) {
  if (shiftKey && selectionAnchorId.value && selectionAnchorId.value !== record.id) {
    _log.debug('[applySelectionClick] shiftSelect from', selectionAnchorId.value, 'to', record.id)
    emit('shiftSelect', selectionAnchorId.value, record.id, visibleFlatIds.value)
    selectionAnchorId.value = record.id
    return
  }
  selectionAnchorId.value = record.id
  emit('toggleSelect', record.id)
}

// 处理复选框点击：严禁触发 rowClick 打开详情窗口
function handleCheckboxClick(event: MouseEvent, record: StrainRecord) {
  applySelectionClick(event.shiftKey, record)
}

// 点击复选框所在单元格空白处同样仅执行勾选/连选，避免冒泡到 tr 打开详情
function handleCheckboxCellClick(event: MouseEvent, record: StrainRecord) {
  applySelectionClick(event.shiftKey, record)
}

// 行点击分发：Shift/Ctrl 修饰键走快捷多选且不打开详情，仅普通单击触发 rowClick
function handleRowElementClick(event: MouseEvent, record: StrainRecord) {
  if (event.shiftKey) {
    window.getSelection()?.removeAllRanges()
    applySelectionClick(true, record)
    return
  }
  if (event.ctrlKey || event.metaKey) {
    applySelectionClick(false, record)
    return
  }
  emit('rowClick', record)
}

function getSortIcon(key: string) {
  if (props.sortKey !== key) return ''
  if (props.sortOrder === 'asc') return '▲'
  if (props.sortOrder === 'desc') return '▼'
  return ''
}

function getLocationString(record: StrainRecord) {
  if (record.freezerId && record.boxId) {
    const map = strainStore.locationMap
    const path = map[`${record.freezerId}|${record.boxId}`] || map[record.boxId] || '未知位置'
    return record.position ? `${path} - ${record.position}` : path
  }
  if (record.position) return record.position
  return '-'
}

function getShortLocation(record: StrainRecord): string {
  return formatShortLocation(record)
}
</script>

<style scoped>
.table-scroll-container {
  flex: 1;
  overflow: auto;
  position: relative;
  background: white;
}

.strain-table {
  width: 100%;
  min-width: 980px;
  border-collapse: collapse;
  font-size: 0.79rem;
  table-layout: fixed;
}

.strain-table thead {
  background: #f8fafc;
  position: sticky;
  top: 0;
  z-index: 25;
}

.strain-table th {
  padding: 8px 9px;
  text-align: left;
  font-weight: 700;
  color: #475569;
  border-bottom: 2px solid #e2e8f0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.strain-table th.sortable {
  cursor: pointer;
  user-select: none;
}

.strain-table th.sortable:hover {
  background: #f1f5f9;
  color: #2563eb;
}

.sort-icon {
  font-size: 0.7rem;
  margin-left: 4px;
  opacity: 0.7;
}

.table-row {
  border-bottom: 1px solid #f1f5f9;
  cursor: pointer;
  transition: background 0.1s;
}

.table-row:hover {
  background: #f8fafc;
}

.table-row.selected {
  background: #eff6ff !important;
}

.table-row.active {
  background: #dbeafe !important;
}

.strain-table td {
  padding: 6px 9px;
  color: #1e293b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: inherit;
}

/* 冻结首列（勾选 + 编号）与尾列（操作），确保宽表横滚时核心定位与操作不丢失 */
.strain-table th.col-checkbox,
.strain-table td.col-checkbox {
  position: sticky;
  left: 0;
  z-index: 12;
  background: #ffffff;
}
.strain-table thead th.col-checkbox {
  z-index: 30;
  background: #f8fafc;
}
.strain-table th.col-sample-code,
.strain-table td.col-sample-code {
  position: sticky;
  left: 38px;
  z-index: 12;
  background: #ffffff;
  box-shadow: 2px 0 6px -4px rgba(15, 23, 42, 0.14);
}
.strain-table thead th.col-sample-code {
  z-index: 30;
  background: #f8fafc;
}
.strain-table th.col-actions,
.strain-table td.col-actions {
  position: sticky;
  right: 0;
  z-index: 12;
  background: #ffffff;
  box-shadow: -2px 0 6px -4px rgba(15, 23, 42, 0.14);
}
.strain-table thead th.col-actions {
  z-index: 30;
  background: #f8fafc;
}
.table-row.selected td.col-checkbox,
.table-row.selected td.col-sample-code,
.table-row.selected td.col-actions {
  background: #eff6ff;
}
.table-row.active td.col-checkbox,
.table-row.active td.col-sample-code,
.table-row.active td.col-actions {
  background: #dbeafe;
}
.table-row:hover td.col-checkbox,
.table-row:hover td.col-sample-code,
.table-row:hover td.col-actions {
  background: #f8fafc;
}

.loc-link-btn {
  border: none;
  background: transparent;
  padding: 0;
  color: #0369a1;
  font-size: 0.78rem;
  font-weight: 600;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  cursor: pointer;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.loc-link-btn:hover {
  text-decoration: underline;
  color: #0284c7;
}
.cell-empty {
  color: #cbd5e1;
}

/* 列宽定义 */
.col-checkbox { width: 38px; text-align: center; }
.col-sample-code { width: 118px; }
.col-accession { width: 116px; }
.col-name { width: 140px; }
.col-species { width: 132px; }
.col-strain { width: 104px; }
.col-sample-type { width: 78px; }
.col-type { width: 78px; }
.col-source { width: 110px; }
.col-host { width: 96px; }
.col-country { width: 96px; }
.col-date { width: 96px; }
.col-location { width: 136px; }
.col-lysis { width: 96px; text-align: center; }
.col-titer { width: 92px; }
.col-lifestyle { width: 76px; }
.col-features { width: 120px; }
.col-actions { width: 128px; text-align: center; }

.species-badge {
  display: inline-block;
  padding: 1px 6px;
  background: #f1f5f9;
  border-radius: 4px;
  font-size: 0.75rem;
  font-weight: 600;
  color: #64748b;
}

.sample-type-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.72rem;
  font-weight: 700;
}

.sample-type-badge.bacteria { background: #dcfce7; color: #166534; }
.sample-type-badge.phage { background: #ede9fe; color: #5b21b6; }
.sample-type-badge.virus { background: #fee2e2; color: #991b1b; }
.sample-type-badge.fungi { background: #fef3c7; color: #92400e; }
.sample-type-badge.plasmid { background: #e0f2fe; color: #075985; }
.sample-type-badge.sample { background: #f1f5f9; color: #334155; }
.sample-type-badge.other { background: #f1f5f9; color: #475569; }

.type-badge {
  display: inline-block;
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.65rem;
  font-weight: 800;
  text-transform: uppercase;
}

.type-badge.dna { background: #dbeafe; color: #1e40af; }
.type-badge.rna { background: #fce7f3; color: #9d174d; }
.type-badge.protein { background: #d1fae5; color: #065f46; }

.action-btns {
  display: flex;
  justify-content: center;
  gap: 6px;
}

.action-btn-mini {
  background: none;
  border: none;
  cursor: pointer;
  font-size: 0.9rem;
  padding: 4px;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.action-btn-mini:hover {
  background: #f1f5f9;
}

.action-btn-mini.delete:hover {
  background: #fef2f2;
}

.action-btn-mini.locate {
  font-size: 0.72rem;
  font-weight: 600;
  color: #1d4ed8;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  padding: 2px 6px;
  white-space: nowrap;
}

.action-btn-mini.locate:hover {
  background: #dbeafe;
  border-color: #2563eb;
}

.action-btn-mini.print:hover {
  background: #ecfdf5;
  color: #059669;
}

.phage-feature-pill {
  display: inline-block;
  margin-right: 4px;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 0.7rem;
  font-weight: 600;
  background: #f3e8ff;
  color: #6d28d9;
  border: 1px solid #e9d5ff;
  white-space: nowrap;
}

.lysis-link-pill {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.7rem;
  font-weight: 700;
  white-space: nowrap;
  cursor: pointer;
  border: 1px solid transparent;
  transition: all 0.15s ease;
}

.lysis-link-pill.phage {
  background: #ede9fe;
  color: #5b21b6;
  border-color: #ddd6fe;
}

.lysis-link-pill.phage:hover {
  background: #ddd6fe;
  border-color: #c4b5fd;
}

.lysis-link-pill.host {
  background: #dcfce7;
  color: #166534;
  border-color: #bbf7d0;
}

.lysis-link-pill.host:hover {
  background: #bbf7d0;
  border-color: #86efac;
}

.lysis-link-pill.empty {
  background: #f8fafc;
  color: #94a3b8;
  border-color: #e2e8f0;
}

.lysis-link-pill.empty:hover {
  background: #f1f5f9;
  color: #64748b;
  border-color: #cbd5e1;
}

.empty-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 100px 20px;
  text-align: center;
  color: #94a3b8;
}

.empty-icon {
  font-size: 3rem;
  margin-bottom: 12px;
  opacity: 0.5;
}

/* 登录号标签样式增强 */
.accession-tag {
  display: inline-block;
  padding: 2px 8px;
  background: #eff6ff;
  color: #2563eb;
  border-radius: 4px;
  font-weight: 700;
  font-family: monospace;
  cursor: pointer;
  border: 1px solid #dbeafe;
  transition: all 0.2s;
}

.accession-tag:hover {
  background: #2563eb;
  color: white;
}

/* 可展开的登录号样式 */
.accession-tag.expandable {
  cursor: pointer;
  position: relative;
  padding-right: 20px;
}

.accession-tag.expandable::after {
  content: '▶';
  position: absolute;
  right: 6px;
  top: 50%;
  transform: translateY(-50%);
  font-size: 0.6em;
  color: inherit;
  opacity: 0.7;
  transition: transform 0.2s;
}

.accession-tag.expandable.expanded::after {
  content: '▼';
}

.accession-tag.expandable:hover::after {
  opacity: 1;
}

/* 备份行样式 */
.duplicate-row {
  background: #fafafa;
  border-left: 3px solid #cbd5e1;
}

.duplicate-row:hover {
  background: #f1f5f9;
}

.duplicate-row.selected {
  background: #eff6ff !important;
}

.duplicate-row.active {
  background: #dbeafe !important;
}

/* 重复数量标记 */
.duplicate-count {
  font-size: 0.7em;
  color: #64748b;
  margin-left: 4px;
}

.missing-remote-badge {
  display: inline-block;
  margin-left: 4px;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 0.68rem;
  font-weight: 600;
  color: #c2410c;
  background: #ffedd5;
  border: 1px solid #fdba74;
  vertical-align: middle;
}
</style>
