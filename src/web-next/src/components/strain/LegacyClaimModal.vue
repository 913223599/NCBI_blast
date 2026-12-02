<script setup lang="ts">
/**
 * LegacyClaimModal - 属码架存量菌株一键认领至物理冰箱弹窗
 * 严格遵循原生 <dialog closedby="any"> 与 KeepAlive 安全挂载规范。
 */
import { computed, nextTick, onActivated, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../bridge'
import type {
  ClaimLegacyCommitResponse,
  ClaimLegacyPreviewResponse,
  GenusRuleItem,
  PreservationTourStop,
  PreservationTourStopItem,
} from '../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../stores/app'
import { useStrainStore } from '../../stores/strain'
import { parseTubeSlotLabels } from '../../stores/strain/freezerNaming'
import { safeCloseDialog, safeShowModal } from '../../utils/dialogHelper'
import { shouldSubmitOnEnter } from '../../utils/ime'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  (e: 'close'): void
}>()

const strain = useStrainStore()
const appStore = useAppStore()

const dialogRef = ref<HTMLDialogElement | null>(null)
const selectedFreezerId = ref('')
const selectedShelfId = ref('')
const selectedCabinetId = ref('')
const genusCode = ref('')
const renameCabinet = ref(true)

const genusRules = ref<GenusRuleItem[]>([])
const loadingPreview = ref(false)
const committing = ref(false)
const previewResult = ref<ClaimLegacyPreviewResponse | null>(null)
const commitResult = ref<ClaimLegacyCommitResponse | null>(null)
const builtTourStops = ref<PreservationTourStop[]>([])

const selectedFreezer = computed(
  () => strain.freezers.find((f) => f.id === selectedFreezerId.value) ?? null
)

const availableShelves = computed(() => selectedFreezer.value?.shelves ?? [])

const selectedShelf = computed(
  () => availableShelves.value.find((s) => s.id === selectedShelfId.value) ?? null
)

const availableCabinets = computed(() => selectedShelf.value?.cabinets ?? [])

const selectedCabinet = computed(
  () => availableCabinets.value.find((c) => c.id === selectedCabinetId.value) ?? null
)

const unboundGenusStats = computed<Array<{ code: string; count: number }>>(() => {
  const counts = new Map<string, number>()
  for (const record of strain.records) {
    if (record.freezerId && record.boxId) continue
    const metaCode =
      typeof record.metadata?.genusCode === 'string' ? record.metadata.genusCode.trim().toUpperCase() : ''
    let code = metaCode
    if (!code && record.sampleCode) {
      const m = record.sampleCode.trim().toUpperCase().match(/^([A-Z]{2,4})\d+/)
      if (m?.[1]) code = m[1]
    }
    if (!code) continue
    counts.set(code, (counts.get(code) ?? 0) + 1)
  }
  return Array.from(counts.entries())
    .map(([code, count]) => ({ code, count }))
    .sort((a, b) => b.count - a.count)
})

const genusSuggestions = computed<Array<{ code: string; label: string }>>(() => {
  const seen = new Set<string>()
  const list: Array<{ code: string; label: string }> = []
  for (const item of unboundGenusStats.value) {
    seen.add(item.code)
    const rule = genusRules.value.find((r) => r.genus_code === item.code)
    const cnSuffix = rule?.genus_cn ? ` · ${rule.genus_cn}` : ''
    list.push({
      code: item.code,
      label: `${item.code}${cnSuffix}（未绑定 ${item.count} 株）`,
    })
  }
  for (const rule of genusRules.value) {
    if (seen.has(rule.genus_code)) continue
    seen.add(rule.genus_code)
    list.push({
      code: rule.genus_code,
      label: `${rule.genus_code} · ${rule.genus_cn}`,
    })
  }
  return list
})

const hasBlockingConflict = computed(() =>
  Boolean(previewResult.value?.box_mappings?.some((m) => Boolean(m.conflict)))
)

function extractGenusPrefixFromCabinetName(name: string): string {
  const trimmed = String(name || '').trim().toUpperCase()
  if (!trimmed) return ''
  // 排除默认机械编号（如 A1-L1-R1、F1-L2-R3）
  if (/^[A-Z]+\d+-L\d+-R\d+$/.test(trimmed)) return ''
  const exact = trimmed.match(/^([A-Z]{2,4})$/)
  if (exact?.[1]) return exact[1]
  const prefixed = trimmed.match(/^([A-Z]{2,4})[-_\s]/)
  if (prefixed?.[1]) return prefixed[1]
  return ''
}

function initDefaultSelections(): void {
  const defaultFreezer =
    strain.freezers.find((f) => f.id === strain.activeFreezerId) ?? strain.freezers[0] ?? null
  selectedFreezerId.value = defaultFreezer?.id ?? ''
  const firstShelf = defaultFreezer?.shelves[0] ?? null
  selectedShelfId.value = firstShelf?.id ?? ''
  const firstCab = firstShelf?.cabinets[0] ?? null
  selectedCabinetId.value = firstCab?.id ?? ''
  const extracted = firstCab ? extractGenusPrefixFromCabinetName(firstCab.name) : ''
  if (extracted) {
    genusCode.value = extracted
  } else if (!genusCode.value && unboundGenusStats.value[0]?.code) {
    genusCode.value = unboundGenusStats.value[0].code
  }
}

async function loadGenusRules(): Promise<void> {
  try {
    const res = await getBridge().listGenusRules()
    if (Array.isArray(res?.rules)) {
      genusRules.value = res.rules
    }
  } catch {
    genusRules.value = []
  }
}

function handleFreezerChange(freezerId: string): void {
  selectedFreezerId.value = freezerId
  const freezer = strain.freezers.find((f) => f.id === freezerId) ?? null
  const shelf = freezer?.shelves[0] ?? null
  selectedShelfId.value = shelf?.id ?? ''
  const cab = shelf?.cabinets[0] ?? null
  selectedCabinetId.value = cab?.id ?? ''
  previewResult.value = null
  commitResult.value = null
  if (cab) {
    const extracted = extractGenusPrefixFromCabinetName(cab.name)
    if (extracted) genusCode.value = extracted
  }
}

function handleShelfChange(shelfId: string): void {
  selectedShelfId.value = shelfId
  const shelf = availableShelves.value.find((s) => s.id === shelfId) ?? null
  const cab = shelf?.cabinets[0] ?? null
  selectedCabinetId.value = cab?.id ?? ''
  previewResult.value = null
  commitResult.value = null
  if (cab) {
    const extracted = extractGenusPrefixFromCabinetName(cab.name)
    if (extracted) genusCode.value = extracted
  }
}

function handleCabinetChange(cabinetId: string): void {
  selectedCabinetId.value = cabinetId
  previewResult.value = null
  commitResult.value = null
  const cab = availableCabinets.value.find((c) => c.id === cabinetId) ?? null
  if (cab) {
    const extracted = extractGenusPrefixFromCabinetName(cab.name)
    if (extracted) {
      genusCode.value = extracted
    }
  }
}

async function runPreview(): Promise<void> {
  const cleanCode = genusCode.value.trim().toUpperCase()
  if (!selectedFreezerId.value || !selectedShelfId.value || !selectedCabinetId.value) {
    appStore.showNotification('请先选择目标冰箱、层与冻存架', 'warning')
    return
  }
  if (!cleanCode) {
    appStore.showNotification('请填写或选择目标属码', 'warning')
    return
  }
  genusCode.value = cleanCode
  loadingPreview.value = true
  commitResult.value = null
  try {
    const res = await getBridge().previewClaimLegacyToFreezer({
      freezer_id: selectedFreezerId.value,
      shelf_id: selectedShelfId.value,
      cabinet_id: selectedCabinetId.value,
      genus_code: cleanCode,
      rename_cabinet: renameCabinet.value,
    })
    if (res?.error) {
      appStore.showNotification(`认领预检失败: ${res.error}`, 'error')
      return
    }
    previewResult.value = res
  } catch (err) {
    appStore.showNotification(`认领预检异常: ${String(err)}`, 'error')
  } finally {
    loadingPreview.value = false
  }
}

function buildTourStopsFromCommit(res: ClaimLegacyCommitResponse): PreservationTourStop[] {
  const fId = res.freezer_id || selectedFreezerId.value
  const sId = res.shelf_id || selectedShelfId.value
  const cId = res.cabinet_id || selectedCabinetId.value
  const freezerName = selectedFreezer.value?.name || fId
  const cabName =
    (renameCabinet.value ? genusCode.value.trim().toUpperCase() : '') ||
    selectedCabinet.value?.name ||
    cId
  const mappings = res.box_mappings ?? previewResult.value?.box_mappings ?? []
  const stops: PreservationTourStop[] = []

  for (const mapping of mappings) {
    const boxRecords = strain.records.filter(
      (r) =>
        r.freezerId === fId &&
        (r.boxId === mapping.physical_box_id ||
          String(r.metadata?.boxCode || '').toUpperCase() === mapping.target_box_name.toUpperCase())
    )
    const items: PreservationTourStopItem[] = boxRecords.map((r) => ({
      record_id: r.id,
      sample_code: r.sampleCode || r.name || r.id,
      species: r.species || '',
      position: r.position || '',
      tube_slots: parseTubeSlotLabels(r.position, r.metadata),
    }))
    const slots = Array.from(new Set(items.flatMap((it) => it.tube_slots)))
    if (items.length === 0 && (mapping.sample_count ?? 0) === 0 && !mapping.will_rename) {
      continue
    }
    stops.push({
      freezer_id: fId,
      freezer_name: freezerName,
      shelf_id: sId,
      cabinet_id: cId,
      cabinet_name: cabName,
      drawer_id: mapping.drawer_id,
      drawer_name: mapping.drawer_name,
      box_id: mapping.physical_box_id,
      box_name: mapping.target_box_name || mapping.old_box_name,
      slots,
      items,
    })
  }
  return stops
}

async function handleCommitClaim(): Promise<void> {
  if (!previewResult.value) {
    await runPreview()
    return
  }
  if (hasBlockingConflict.value) {
    appStore.showNotification('目标盒存在孔位冲突，无法确认绑定', 'warning')
    return
  }
  const cleanCode = genusCode.value.trim().toUpperCase()
  committing.value = true
  try {
    const res = await getBridge().commitClaimLegacyToFreezer({
      freezer_id: selectedFreezerId.value,
      shelf_id: selectedShelfId.value,
      cabinet_id: selectedCabinetId.value,
      genus_code: cleanCode,
      rename_cabinet: renameCabinet.value,
    })
    if (res?.error) {
      appStore.showNotification(`绑定至冰箱失败: ${res.error}`, 'error')
      return
    }
    await strain.initFromDatabase(true)
    strain.refreshFreezerOccupancy(false)
    commitResult.value = res
    builtTourStops.value = buildTourStopsFromCommit(res)
    appStore.showNotification(
      res.message || `存量菌株认领完成：已绑定 ${res.updated_records ?? 0} 条记录`,
      'success'
    )
  } catch (err) {
    appStore.showNotification(`绑定至冰箱异常: ${String(err)}`, 'error')
  } finally {
    committing.value = false
  }
}

function handleStartTour(): void {
  if (builtTourStops.value.length === 0) return
  strain.requestLocateIn3D({
    mode: 'batch_tour',
    stops: builtTourStops.value,
    title: `${genusCode.value.trim().toUpperCase() || '存量'} 菌株认领 3D 巡览`,
  })
  emit('close')
}

function handleGenusEnter(ev: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(ev)) return
  ev.preventDefault()
  void runPreview()
}

function handleDialogClose(): void {
  emit('close')
}

function handleBackdropClick(ev: MouseEvent): void {
  if (!('closedBy' in HTMLDialogElement.prototype) && ev.target === dialogRef.value) {
    emit('close')
  }
}

function syncDialogVisibility(isOpen: boolean): void {
  if (isOpen) {
    safeShowModal(dialogRef.value)
  } else {
    safeCloseDialog(dialogRef.value, 'cancel')
  }
}

watch(
  () => props.open,
  async (val) => {
    if (val) {
      previewResult.value = null
      commitResult.value = null
      builtTourStops.value = []
      initDefaultSelections()
      void loadGenusRules()
    }
    await nextTick()
    syncDialogVisibility(val)
  },
  { immediate: true }
)

onMounted(() => {
  void nextTick(() => {
    if (props.open && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

onActivated(() => {
  void nextTick(() => {
    if (props.open && !dialogRef.value?.open) {
      safeShowModal(dialogRef.value)
    }
  })
})
</script>

<template>
  <dialog
    ref="dialogRef"
    class="legacy-claim-dialog"
    closedby="any"
    aria-labelledby="legacy-claim-title"
    @close="handleDialogClose"
    @click="handleBackdropClick"
  >
    <div v-if="open" class="claim-shell">
      <header class="wb-dialog-header">
        <div>
          <h3 id="legacy-claim-title" class="claim-title">认领存量菌株至物理冰箱</h3>
          <p class="claim-sub">
            将尚未绑定物理冰箱位置的在线/存量菌株按属码和逻辑盒号（如 HJBV-AA）批量绑定到指定冻存架。
          </p>
        </div>
        <button type="button" class="wb-btn-outline" @click="emit('close')">关闭</button>
      </header>

      <div class="wb-dialog-body claim-body">
        <div v-if="strain.freezers.length === 0" class="empty-tip">
          当前尚未配置物理冰箱，请先点击「添加冰箱」创建冰箱后再认领存量菌株。
        </div>

        <template v-else>
          <div class="claim-form-grid">
            <div class="form-field">
              <label for="claim-freezer-sel">目标冰箱</label>
              <select
                id="claim-freezer-sel"
                class="wb-select"
                :value="selectedFreezerId"
                data-testid="claim-freezer-select"
                @change="handleFreezerChange(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="f in strain.freezers" :key="f.id" :value="f.id">
                  {{ f.name }}
                </option>
              </select>
            </div>

            <div class="form-field">
              <label for="claim-shelf-sel">所在层</label>
              <select
                id="claim-shelf-sel"
                class="wb-select"
                :value="selectedShelfId"
                data-testid="claim-shelf-select"
                @change="handleShelfChange(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="s in availableShelves" :key="s.id" :value="s.id">
                  {{ s.name }}
                </option>
              </select>
            </div>

            <div class="form-field">
              <label for="claim-cabinet-sel">目标冻存架</label>
              <select
                id="claim-cabinet-sel"
                class="wb-select"
                :value="selectedCabinetId"
                data-testid="claim-cabinet-select"
                @change="handleCabinetChange(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="c in availableCabinets" :key="c.id" :value="c.id">
                  {{ c.name }}
                </option>
              </select>
            </div>

            <div class="form-field">
              <label for="claim-genus-input">目标属码</label>
              <div class="genus-input-group">
                <input
                  id="claim-genus-input"
                  v-model="genusCode"
                  type="text"
                  class="wb-input"
                  placeholder="输入属码（如 HJBV）"
                  maxlength="8"
                  data-testid="claim-genus-input"
                  @keydown.enter="handleGenusEnter"
                />
                <select
                  v-if="genusSuggestions.length > 0"
                  class="wb-select"
                  :value="genusCode"
                  aria-label="从存量属码快选"
                  data-testid="claim-genus-select"
                  @change="genusCode = ($event.target as HTMLSelectElement).value"
                >
                  <option value="">快选属码...</option>
                  <option v-for="item in genusSuggestions" :key="item.code" :value="item.code">
                    {{ item.label }}
                  </option>
                </select>
              </div>
            </div>
          </div>

          <div class="claim-options-row">
            <label class="inline-check">
              <input
                v-model="renameCabinet"
                type="checkbox"
                data-testid="claim-rename-cabinet-checkbox"
              />
              <span>将该冻存架重命名为属码（{{ genusCode.trim().toUpperCase() || '-' }}）</span>
            </label>

            <button
              type="button"
              class="wb-btn-outline"
              :disabled="loadingPreview || committing"
              data-testid="claim-preview-btn"
              @click="runPreview"
            >
              {{ loadingPreview ? '正在预览映射...' : '预览认领映射' }}
            </button>
          </div>

          <div v-if="unboundGenusStats.length > 0" class="unbound-stats-bar">
            <span class="stats-title">未绑定物理库位存量：</span>
            <button
              v-for="stat in unboundGenusStats.slice(0, 8)"
              :key="stat.code"
              type="button"
              class="stat-chip-btn"
              :class="{ active: genusCode.trim().toUpperCase() === stat.code }"
              @click="genusCode = stat.code"
            >
              {{ stat.code }} ({{ stat.count }})
            </button>
          </div>

          <!-- 预览结果区 -->
          <div v-if="previewResult" class="preview-panel" data-testid="claim-preview-panel">
            <div class="preview-summary">
              <div>
                <strong>预计认领株数：{{ previewResult.matched_records_count ?? previewResult.updated_records_count ?? 0 }} 株</strong>
                <span v-if="previewResult.target_cabinet_name" class="preview-cab-info">
                  · 目标冻存架：{{ previewResult.old_cabinet_name }} -> {{ previewResult.target_cabinet_name }}
                </span>
              </div>
              <span v-if="hasBlockingConflict" class="conflict-badge">存在孔位冲突</span>
            </div>

            <div v-if="previewResult.warnings && previewResult.warnings.length > 0" class="warn-box">
              <div v-for="(warn, wIdx) in previewResult.warnings" :key="wIdx">{{ warn }}</div>
            </div>

            <div class="mapping-table-wrap">
              <table class="mapping-table" data-testid="claim-mapping-table">
                <thead>
                  <tr>
                    <th>抽屉</th>
                    <th>原盒号</th>
                    <th>目标盒号</th>
                    <th>匹配逻辑盒</th>
                    <th>认领株数 / 孔位</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="row in previewResult.box_mappings"
                    :key="row.physical_box_id"
                    :class="{ 'conflict-row': row.conflict }"
                  >
                    <td>{{ row.drawer_name }}</td>
                    <td class="mono">{{ row.old_box_name }}</td>
                    <td class="mono-bold">{{ row.target_box_name }}</td>
                    <td class="mono">{{ row.logical_box_code || '-' }}</td>
                    <td>{{ row.sample_count ?? 0 }} 株 / {{ row.occupied_slots ?? 0 }} 孔</td>
                    <td>
                      <span v-if="row.conflict" class="status-tag err">
                        冲突 ({{ (row.conflict_slots || []).join(', ') }})
                      </span>
                      <span v-else-if="row.will_rename" class="status-tag ok">重命名并绑定</span>
                      <span v-else class="status-tag info">保留绑定</span>
                    </td>
                  </tr>
                  <tr v-if="!previewResult.box_mappings || previewResult.box_mappings.length === 0">
                    <td colspan="6" class="empty-cell">该冻存架内暂无可映射冻存盒</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <!-- 认领成功摘要与 3D 巡览入口 -->
          <div v-if="commitResult" class="commit-success-card" data-testid="claim-commit-success">
            <div class="success-head">
              <div>
                <strong>存量菌株绑定成功：已绑定 {{ commitResult.updated_records ?? 0 }} 条菌株记录</strong>
                <p class="success-sub">
                  已更新 {{ commitResult.renamed_boxes ?? 0 }} 个冻存盒并刷新本地冰箱拓扑占用。
                </p>
              </div>
              <button
                v-if="builtTourStops.length > 0"
                type="button"
                class="wb-btn-primary"
                data-testid="claim-launch-3d-tour-btn"
                @click="handleStartTour"
              >
                在 3D 冰箱中巡览
              </button>
            </div>
          </div>
        </template>
      </div>

      <footer class="wb-dialog-footer claim-footer">
        <button type="button" class="wb-btn-outline" @click="emit('close')">关闭</button>
        <button
          v-if="!commitResult && strain.freezers.length > 0"
          type="button"
          class="wb-btn-primary"
          :disabled="committing || loadingPreview || !previewResult || hasBlockingConflict"
          data-testid="claim-confirm-btn"
          @click="handleCommitClaim"
        >
          {{ committing ? '正在绑定至冰箱...' : '确认绑定至冰箱' }}
        </button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.legacy-claim-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  width: min(860px, 94vw);
  max-height: 88vh;
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 24px 48px rgba(15, 23, 42, 0.22);
}

.legacy-claim-dialog[open] {
  display: flex;
  flex-direction: column;
}

.legacy-claim-dialog:modal {
  overscroll-behavior: contain;
}

.legacy-claim-dialog::backdrop {
  background: rgba(15, 23, 42, 0.5);
  overflow: hidden;
  overscroll-behavior: contain;
}

.claim-shell {
  display: flex;
  flex-direction: column;
  max-height: 88vh;
}

.claim-title {
  margin: 0;
  font-size: 1.02rem;
  font-weight: 700;
}

.claim-sub {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.claim-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow-y: auto;
}

.empty-tip {
  padding: 24px;
  text-align: center;
  color: #64748b;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  font-size: 0.84rem;
}

.claim-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.form-field label {
  font-size: 0.78rem;
  font-weight: 600;
  color: #334155;
}

.genus-input-group {
  display: flex;
  gap: 6px;
}

.genus-input-group .wb-input {
  flex: 1;
  min-width: 90px;
}

.genus-input-group .wb-select {
  flex: 1.2;
  min-width: 120px;
}

.claim-options-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  background: #f8fafc;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
}

.inline-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.8rem;
  color: #334155;
  cursor: pointer;
}

.unbound-stats-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 0.76rem;
}

.stats-title {
  color: #64748b;
  font-weight: 600;
}

.stat-chip-btn {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.74rem;
  cursor: pointer;
}

.stat-chip-btn.active {
  background: #eff6ff;
  border-color: #2563eb;
  color: #1d4ed8;
  font-weight: 600;
}

.preview-panel {
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.preview-summary {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 0.82rem;
}

.preview-cab-info {
  font-size: 0.78rem;
  color: #475569;
}

.conflict-badge {
  background: #fee2e2;
  color: #b91c1c;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.74rem;
  font-weight: 600;
}

.warn-box {
  padding: 8px 10px;
  border-radius: 6px;
  background: #fef3c7;
  color: #92400e;
  font-size: 0.76rem;
}

.mapping-table-wrap {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  overflow: auto;
  max-height: 240px;
}

.mapping-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.76rem;
}

.mapping-table th,
.mapping-table td {
  padding: 7px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  white-space: nowrap;
}

.mapping-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
  position: sticky;
  top: 0;
}

.conflict-row {
  background: #fef2f2;
}

.mono,
.mono-bold {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.mono-bold {
  font-weight: 700;
}

.status-tag {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 0.72rem;
  font-weight: 600;
}

.status-tag.ok {
  background: #dcfce7;
  color: #166534;
}

.status-tag.info {
  background: #eff6ff;
  color: #1d4ed8;
}

.status-tag.err {
  background: #fee2e2;
  color: #b91c1c;
}

.empty-cell {
  text-align: center;
  color: #94a3b8;
  padding: 16px !important;
}

.commit-success-card {
  border: 1px solid #86efac;
  background: #f0fdf4;
  border-radius: 8px;
  padding: 10px 12px;
}

.success-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  font-size: 0.82rem;
  color: #166534;
}

.success-sub {
  margin: 4px 0 0;
  font-size: 0.76rem;
  color: #15803d;
}

.claim-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}
</style>
