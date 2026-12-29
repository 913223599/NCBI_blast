<script setup lang="ts">
/**
 * EntityResolveModal - 自动实体匹配与逻辑建档确认弹窗
 * 基于原生 <dialog> 呈现，无冗余 ARIA 属性；支持勾选未建档噬菌体/宿主一键逻辑入库。
 */
import { computed, ref, watch } from 'vue'
import type {
  AutoCreateEntityInput,
  ResolveEntitiesResponse,
  UnresolvedEntity,
} from '../../../../../bridge/domains/biobankMatching'
import { BioDialog, BioEmptyState } from '../../../../../components/ui'

interface Props {
  open: boolean
  resolveResult: ResolveEntitiesResponse | null
  resolving?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  resolving: false,
})

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'auto-create', entities: AutoCreateEntityInput[]): void
}>()

interface NormalizedUnresolvedRow {
  key: string
  role: 'phage' | 'host'
  rawName: string
  species: string
  assayCount: number
}

const selectedKeys = ref<string[]>([])

function normalizeUnresolvedItem(
  item: UnresolvedEntity | Record<string, unknown>,
  fallbackRole: 'phage' | 'host'
): NormalizedUnresolvedRow {
  const rec = item as Record<string, unknown>
  const rawName = String(
    rec.raw_name || rec.phage_name || rec.host_name || rec.phage_key || ''
  ).trim()
  const species = String(rec.suggested_species || rec.host_species || '').trim()
  const assayIds = Array.isArray(rec.assay_ids) ? rec.assay_ids : []
  const countVal = typeof rec.assay_count === 'number' ? rec.assay_count : assayIds.length
  const role: 'phage' | 'host' =
    rec.role === 'phage' || rec.role === 'host' ? rec.role : fallbackRole
  return {
    key: `${role}::${rawName}`,
    role,
    rawName,
    species,
    assayCount: countVal,
  }
}

const unresolvedPhages = computed<NormalizedUnresolvedRow[]>(() => {
  const list = props.resolveResult?.unresolved_phages ?? []
  return list
    .map((item) => normalizeUnresolvedItem(item, 'phage'))
    .filter((row) => row.rawName !== '')
})

const unresolvedHosts = computed<NormalizedUnresolvedRow[]>(() => {
  const list = props.resolveResult?.unresolved_hosts ?? []
  return list
    .map((item) => normalizeUnresolvedItem(item, 'host'))
    .filter((row) => row.rawName !== '')
})

const allRows = computed<NormalizedUnresolvedRow[]>(() => [
  ...unresolvedPhages.value,
  ...unresolvedHosts.value,
])

watch(
  () => [props.open, props.resolveResult] as const,
  ([isOpen]) => {
    if (isOpen) {
      selectedKeys.value = allRows.value.map((r) => r.key)
    }
  },
  { immediate: true }
)

function handleDialogClose(): void {
  if (props.open) {
    emit('close')
  }
}

function toggleKey(key: string): void {
  if (selectedKeys.value.includes(key)) {
    selectedKeys.value = selectedKeys.value.filter((k) => k !== key)
  } else {
    selectedKeys.value = [...selectedKeys.value, key]
  }
}

function submitSelected(): void {
  const chosen = allRows.value.filter((row) => selectedKeys.value.includes(row.key))
  const payload: Array<AutoCreateEntityInput & { name: string }> = chosen.map((row) => ({
    role: row.role,
    raw_name: row.rawName,
    name: row.rawName,
    species: row.species || undefined,
    sample_type: row.role === 'phage' ? 'phage' : 'bacteria',
    source: 'biobank_matching',
  }))
  emit('auto-create', payload)
}
</script>

<template>
  <BioDialog
    :open="open"
    title="实体自动匹配与补录档案"
    subtitle="已按样本编码、Accession 与名称自动匹配，请确认需要补录档案的实体。"
    size="md"
    dialog-test-id="entity-resolve-modal"
    close-test-id="close-resolve-modal-btn"
    @close="handleDialogClose"
  >
    <div class="resolve-body">
      <div class="wb-surface-muted summary-banner">
        <span>自动匹配并回填关联：</span>
        <strong>{{ resolveResult?.auto_linked_count ?? 0 }}</strong>
        <span>条测定记录</span>
      </div>

      <BioEmptyState
        v-if="allRows.length === 0"
        title="无待补录实体"
        description="所有噬菌体与宿主菌均已关联至菌毒种档案库。"
        compact
        icon="inbox"
      />

        <template v-else>
          <div v-if="unresolvedPhages.length > 0" class="entity-section">
            <h4 class="section-title">待补录噬菌体 ({{ unresolvedPhages.length }})</h4>
            <ul class="entity-list">
              <li v-for="row in unresolvedPhages" :key="row.key" class="entity-item">
                <label class="entity-check-label">
                  <input
                    type="checkbox"
                    :checked="selectedKeys.includes(row.key)"
                    @change="toggleKey(row.key)"
                  />
                  <span class="entity-name">{{ row.rawName }}</span>
                  <span v-if="row.species" class="wb-chip info">{{ row.species }}</span>
                  <span class="wb-chip">涉及 {{ row.assayCount }} 条测定</span>
                </label>
              </li>
            </ul>
          </div>

          <div v-if="unresolvedHosts.length > 0" class="entity-section">
            <h4 class="section-title">待补录宿主菌 ({{ unresolvedHosts.length }})</h4>
            <ul class="entity-list">
              <li v-for="row in unresolvedHosts" :key="row.key" class="entity-item">
                <label class="entity-check-label">
                  <input
                    type="checkbox"
                    :checked="selectedKeys.includes(row.key)"
                    @change="toggleKey(row.key)"
                  />
                  <span class="entity-name">{{ row.rawName }}</span>
                  <span v-if="row.species" class="wb-chip info">{{ row.species }}</span>
                  <span class="wb-chip">涉及 {{ row.assayCount }} 条测定</span>
                </label>
              </li>
            </ul>
          </div>
        </template>
    </div>

    <template #footer>
      <button type="button" class="wb-btn-outline" @click="emit('close')">取消</button>
      <button
        v-if="allRows.length > 0"
        type="button"
        class="wb-btn-primary"
        data-testid="auto-create-entities-btn"
        :disabled="resolving || selectedKeys.length === 0"
        @click="submitSelected"
      >
        {{ resolving ? '补录中...' : `补录并关联 (${selectedKeys.length})` }}
      </button>
    </template>
  </BioDialog>
</template>

<style scoped>
.resolve-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.summary-banner {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.85rem;
  color: #1e293b;
}

.empty-resolve {
  font-size: 0.85rem;
  color: #475569;
  text-align: center;
}

.entity-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.section-title {
  margin: 0;
  font-size: 0.84rem;
  color: #334155;
}

.entity-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.entity-item {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 8px 10px;
}

.entity-check-label {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 0.84rem;
  cursor: pointer;
}

.entity-name {
  font-weight: 600;
  color: #0f172a;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 14px 24px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
}
</style>
