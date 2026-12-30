<script setup lang="ts">
/**
 * CitationsDialog - 学术引用与 BibTeX 一键导出原生弹窗
 * 遵循 Modern Web Guidance `dialog` 规范：
 * - 原生 <dialog> + showModal() + closedby="any" + pointerdown/pointerup 回退
 * - 关闭时立即重置 dialog.returnValue = ''
 */
import { computed, onMounted, ref, watch } from 'vue'
import { apiGet } from '../../bridge/electron-bridge'
import { BioDialog, BioEmptyState } from '../ui'
import { notifyUser } from '../../utils/notify'
import { useI18n } from '../../locales'
import { createLogger } from '../../utils/logger'
const logger = createLogger('CitationsDialog')

export interface CitationItem {
  id: string
  name: string
  module: string
  authors: string
  year: number
  title: string
  journal: string
  doi: string
}

const props = withDefaults(
  defineProps<{
    open: boolean
    defaultModule?: string
  }>(),
  {
    defaultModule: 'all',
  }
)

const emit = defineEmits<{
  (e: 'update:open', val: boolean): void
}>()

const { t } = useI18n()
const isLoading = ref(false)
const citations = ref<CitationItem[]>([])
const selectedModule = ref<string>(props.defaultModule)

const moduleOptions = computed(() => [
  { id: 'all', label: t('citations.mod_all') },
  { id: 'figure_studio', label: t('citations.mod_figure_studio') },
  { id: 'phylo', label: t('citations.mod_phylo') },
  { id: 'annotation', label: t('citations.mod_annotation') },
  { id: 'analysis', label: t('citations.mod_analysis') },
  { id: 'assembly', label: t('citations.mod_assembly') },
  { id: 'blast', label: t('citations.mod_blast') },
  { id: 'viewer', label: t('citations.mod_viewer') },
])

const filteredCitations = computed(() => {
  if (selectedModule.value === 'all') return citations.value
  return citations.value.filter((item) => item.module === selectedModule.value)
})

function formatPlainReference(item: CitationItem): string {
  return `${item.authors} (${item.year}). ${item.title}. ${item.journal}. https://doi.org/${item.doi}`
}

function formatBibtexEntry(item: CitationItem): string {
  const key = `${item.id}_${item.year}`.replace(/[^a-zA-Z0-9_]/g, '_')
  return [
    `@article{${key},`,
    `  author  = {${item.authors}},`,
    `  title   = {${item.title}},`,
    `  journal = {${item.journal}},`,
    `  year    = {${item.year}},`,
    `  doi     = {${item.doi}}`,
    `}`,
  ].join('\n')
}

async function loadCitations(): Promise<void> {
  if (citations.value.length > 0 || isLoading.value) return
  isLoading.value = true
  try {
    const res = await apiGet('/api/core/citations')
    if (res && Array.isArray(res.tools)) {
      citations.value = res.tools
    }
  } catch (err) {
    logger.warn('[CitationsDialog] 加载文献库失败:', err)
    notifyUser(t('citations.load_failed'), 'warning')
  } finally {
    isLoading.value = false
  }
}

async function copyText(text: string, successMsg: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    notifyUser(successMsg, 'success')
  } catch {
    notifyUser(t('citations.clipboard_failed'), 'warning')
  }
}

function copyAllPlain(): void {
  const list = filteredCitations.value
  if (!list.length) return
  const text = list.map((item, idx) => `[${idx + 1}] ${formatPlainReference(item)}`).join('\n')
  void copyText(text, t('citations.copied_plain_all', { count: list.length }))
}

function copyAllBibtex(): void {
  const list = filteredCitations.value
  if (!list.length) return
  const text = list.map((item) => formatBibtexEntry(item)).join('\n\n')
  void copyText(text, t('citations.copied_bibtex_all', { count: list.length }))
}

watch(
  () => props.open,
  (val) => {
    if (val) {
      selectedModule.value = props.defaultModule || 'all'
      void loadCitations()
    }
  },
  { immediate: true }
)

onMounted(() => {
  if (props.open) {
    void loadCitations()
  }
})
</script>

<template>
  <BioDialog
    :open="open"
    :title="t('citations.title')"
    :subtitle="t('citations.subtitle')"
    size="lg"
    :body-padding="false"
    @update:open="emit('update:open', $event)"
  >
    <div class="citations-toolbar">
      <div class="module-tabs" role="tablist" :aria-label="t('citations.filter_aria')">
        <button
          v-for="mod in moduleOptions"
          :key="mod.id"
          type="button"
          class="mod-tab"
          :class="{ active: selectedModule === mod.id }"
          @click="selectedModule = mod.id"
        >
          {{ mod.label }}
        </button>
      </div>
      <div class="export-btns">
        <button type="button" class="btn-outline" :disabled="filteredCitations.length === 0" @click="copyAllPlain">
          {{ t('citations.copy_plain_all', { count: filteredCitations.length }) }}
        </button>
        <button type="button" class="btn-primary" :disabled="filteredCitations.length === 0" @click="copyAllBibtex">
          {{ t('citations.copy_bibtex_all') }}
        </button>
      </div>
    </div>

    <div class="citations-body">
      <div v-if="isLoading" class="state-hint">{{ t('citations.loading') }}</div>
      <BioEmptyState v-else-if="filteredCitations.length === 0" :title="t('citations.empty')" compact icon="search" />
      <ul v-else class="citation-list">
        <li v-for="item in filteredCitations" :key="item.id" class="citation-card">
          <div class="cit-top">
            <div class="cit-name-row">
              <strong class="cit-name">{{ item.name }}</strong>
              <span class="cit-badge">{{ item.module }}</span>
              <span class="cit-year">{{ item.year }}</span>
            </div>
            <div class="cit-item-actions">
              <button
                type="button"
                class="mini-btn"
                @click="copyText(formatPlainReference(item), t('citations.copied_item_plain', { name: item.name }))"
              >
                {{ t('citations.btn_cite') }}
              </button>
              <button
                type="button"
                class="mini-btn"
                @click="copyText(formatBibtexEntry(item), t('citations.copied_item_bibtex', { name: item.name }))"
              >
                {{ t('citations.btn_bibtex') }}
              </button>
            </div>
          </div>
          <p class="cit-ref selectable">{{ formatPlainReference(item) }}</p>
          <div class="cit-doi">
            <span>DOI:</span>
            <a :href="`https://doi.org/${item.doi}`" target="_blank" rel="noopener noreferrer">{{ item.doi }}</a>
          </div>
        </li>
      </ul>
    </div>
  </BioDialog>
</template>

<style scoped>
.citations-toolbar {
  padding: 12px 22px;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-color);
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.module-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.mod-tab {
  padding: 5px 10px;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 600;
  background: var(--bg-card);
  color: var(--text-secondary);
  border: 1px solid var(--border-color);
}

.mod-tab.active {
  background: var(--bio-teal-700);
  color: var(--bio-white);
  border-color: var(--bio-teal-700);
}

.export-btns {
  display: flex;
  gap: 8px;
}

.btn-outline,
.btn-primary {
  padding: 6px 12px;
  border-radius: var(--radius-sm);
  font-size: 0.8rem;
  font-weight: 600;
}

.btn-outline {
  background: var(--bg-card);
  color: var(--text-primary);
  border: 1px solid var(--border-color);
}

.btn-outline:hover:not(:disabled) {
  background: var(--bg-subtle);
}

.btn-primary {
  background: var(--bio-teal-700);
  color: var(--bio-white);
}

.btn-primary:hover:not(:disabled) {
  background: var(--bio-teal-800);
}

.btn-outline:disabled,
.btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.citations-body {
  padding: 16px 22px;
  overflow-y: auto;
  flex: 1;
}

.state-hint {
  text-align: center;
  color: var(--text-muted);
  padding: 36px 0;
  font-size: 0.875rem;
}

.citation-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.citation-card {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  background: var(--bg-card);
}

.cit-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}

.cit-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.cit-name {
  font-size: 0.9rem;
  color: var(--text-primary);
}

.cit-badge {
  font-size: 0.7rem;
  font-weight: 600;
  color: var(--bio-teal-700);
  background: var(--bio-teal-100);
  padding: 1px 7px;
  border-radius: 999px;
}

.cit-year {
  font-size: 0.75rem;
  color: var(--text-muted);
}

.cit-item-actions {
  display: flex;
  gap: 6px;
}

.mini-btn {
  padding: 3px 8px;
  font-size: 0.74rem;
  font-weight: 600;
  border-radius: 5px;
  background: var(--bg-subtle);
  color: var(--text-secondary);
  border: 1px solid var(--border-color);
}

.mini-btn:hover {
  background: var(--border-color);
  color: var(--text-primary);
}

.cit-ref {
  font-size: 0.82rem;
  color: var(--text-secondary);
  line-height: 1.5;
  margin-bottom: 4px;
}

.cit-doi {
  font-size: 0.76rem;
  color: var(--text-muted);
  display: flex;
  gap: 6px;
  align-items: center;
}
</style>
