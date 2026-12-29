<script setup lang="ts">
/**
 * PathogenLibraryPanel - 病原与宿主资料库完整面板
 * 完整迁移原检测报告工具三标签体系：
 *   1. 内置病原文献库（138 菌种 / 79 文献）
 *   2. 本地病原与宿主关联（新增/编辑/停用/导出备份）
 *   3. 宿主标注记忆（默认标注维护/启停/整理历史项目标注）
 */
import { computed, ref, watch } from 'vue'
import { safeCloseDialog, safeShowModal } from '../../../../../utils/dialogHelper'
import { animalKbExportUrl } from '../detectionReportApi'
import type {
  AnimalKbMemory,
  AnimalKbRecord,
  AnimalKbState,
  LiteratureState,
} from '../detectionReportTypes'

export interface KbPrefillData {
  latin: string
  host: string
  chineseName?: string
  category?: string
  kind?: string
  impact?: string
}

const props = withDefaults(
  defineProps<{
    literature: LiteratureState | null
    animalKb: AnimalKbState
    busy: boolean
    prefill?: KbPrefillData | null
    hasProject?: boolean
  }>(),
  {
    prefill: null,
    hasProject: false,
  }
)

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'back'): void
  (e: 'save-record', record: Record<string, unknown>): void
  (e: 'archive-record', recordId: string): void
  (e: 'update-memory', memoryId: string, tag: string, active: boolean): void
  (e: 'seed-memories'): void
}>()

type LibraryTab = 'literature' | 'local' | 'memory'
const activeTab = ref<LibraryTab>('literature')
const litQuery = ref('')
const litCategory = ref('all')
const litStudyType = ref('all')
const localQuery = ref('')
const showInactive = ref(false)

const editDialogRef = ref<HTMLDialogElement | null>(null)
const editingId = ref('')
const form = ref({
  latin: '',
  chinese_name: '',
  host: '',
  category: '特种养殖',
  kind: 'opportunist',
  evidence_type: '经验记录',
  impact: '',
  symptoms: '',
  source_title: '',
  source_url: '',
  note: '',
  active: true,
})

const LOCAL_KINDS: Array<{ key: string; label: string }> = [
  { key: 'pathogen', label: '致病关联' },
  { key: 'opportunist', label: '条件致病关联' },
  { key: 'strain_dependent', label: '菌株或分型相关' },
  { key: 'environment', label: '环境相关' },
  { key: 'colonization', label: '携带或定植' },
  { key: 'unknown', label: '关联待核实' },
]

const KIND_LABELS: Record<string, string> = Object.fromEntries(LOCAL_KINDS.map((k) => [k.key, k.label]))

const memoryDrafts = ref<Record<string, { tag: string; active: boolean }>>({})

watch(
  () => props.animalKb.memories,
  (list) => {
    const next: Record<string, { tag: string; active: boolean }> = {}
    for (const m of list) {
      next[m.id] = { tag: m.tag, active: m.active }
    }
    memoryDrafts.value = next
  },
  { immediate: true }
)

watch(
  () => props.prefill,
  (pf) => {
    if (!pf) return
    activeTab.value = 'local'
    const existing = props.animalKb.records.find(
      (r) =>
        r.latin.trim().toLowerCase() === pf.latin.trim().toLowerCase() &&
        r.host.trim().toLowerCase() === pf.host.trim().toLowerCase()
    )
    if (existing) {
      openEdit(existing)
    } else {
      openNew(pf)
    }
  },
  { immediate: true }
)

const filteredSources = computed(() => {
  const list = props.literature?.sources || []
  const q = litQuery.value.trim().toLowerCase()
  return list.filter((s) => {
    if (litCategory.value !== 'all' && !(s.categories || []).includes(litCategory.value)) return false
    if (litStudyType.value !== 'all' && s.study_group !== litStudyType.value) return false
    if (!q) return true
    const hay = [s.id, s.title, s.doi, s.pmid, s.pmcid, s.authors, s.journal, ...(s.hosts || []), ...(s.taxa || [])]
      .filter(Boolean)
      .join(' ')
      .toLowerCase()
    return hay.includes(q)
  })
})

const filteredLocalRecords = computed(() => {
  const q = localQuery.value.trim().toLowerCase()
  return props.animalKb.records.filter((r) => {
    if (!showInactive.value && !r.active) return false
    if (!q) return true
    const hay = [r.latin, r.chinese_name, r.host, r.category, r.impact, r.note, r.source_title]
      .filter(Boolean)
      .join(' ')
      .toLowerCase()
    return hay.includes(q)
  })
})

function openNew(pf?: KbPrefillData): void {
  editingId.value = ''
  form.value = {
    latin: pf?.latin || '',
    chinese_name: pf?.chineseName || '',
    host: pf?.host || '',
    category: pf?.category && props.animalKb.categories.includes(pf.category) ? pf.category : (props.animalKb.categories[0] || '特种养殖'),
    kind: pf?.kind && KIND_LABELS[pf.kind] ? pf.kind : 'opportunist',
    evidence_type: '经验记录',
    impact: pf?.impact || '',
    symptoms: '',
    source_title: '',
    source_url: '',
    note: '',
    active: true,
  }
  if (editDialogRef.value) safeShowModal(editDialogRef.value)
}

function openEdit(rec: AnimalKbRecord): void {
  editingId.value = rec.id
  form.value = {
    latin: rec.latin,
    chinese_name: rec.chinese_name || '',
    host: rec.host,
    category: rec.category,
    kind: rec.kind,
    evidence_type: rec.evidence_type || '经验记录',
    impact: rec.impact || '',
    symptoms: '',
    source_title: rec.source_title || '',
    source_url: rec.source_url || '',
    note: rec.note || '',
    active: rec.active,
  }
  if (editDialogRef.value) safeShowModal(editDialogRef.value)
}

function submitRecord(): void {
  const payload: Record<string, unknown> = {
    ...form.value,
    id: editingId.value || undefined,
  }
  emit('save-record', payload)
  if (editDialogRef.value) safeCloseDialog(editDialogRef.value)
}

function saveMemoryRow(mem: AnimalKbMemory): void {
  const draft = memoryDrafts.value[mem.id]
  if (!draft) return
  emit('update-memory', mem.id, draft.tag, draft.active)
}

function setMemoryTag(memId: string, tag: string): void {
  const draft = memoryDrafts.value[memId]
  if (draft) draft.tag = tag
}

function setMemoryActive(memId: string, active: boolean): void {
  const draft = memoryDrafts.value[memId]
  if (draft) draft.active = active
}

function obsCount(mem: AnimalKbMemory): number {
  return Object.keys(mem.observations || {}).length
}

function isNonReusableTag(tag: string): boolean {
  return tag === '待判断' || tag === '未匹配' || tag === '测序失败' || tag === '非致病性已核实（本菌株）'
}
</script>

<template>
  <div class="dr-root" data-testid="pathogen-library-panel">
    <section class="dr-panel">
      <div class="dr-section-head">
        <div>
          <h4>病原与宿主资料库</h4>
          <p class="dr-section-sub">
            按病原学名与具体动物宿主协同管理内置文献库、本机人工关联及跨项目标注记忆。
          </p>
        </div>
        <div class="dr-bar-right">
          <a :href="animalKbExportUrl()" class="dr-btn sm" download="animal_pathogen_knowledge_backup.json">
            备份本地资料与记忆
          </a>
          <button type="button" class="dr-btn sm" :disabled="busy" @click="emit('refresh')">刷新资料库</button>
          <button v-if="hasProject" type="button" class="dr-btn sm primary" @click="emit('back')">返回复核</button>
        </div>
      </div>

      <div class="dr-segmented" role="tablist" aria-label="病原资料库分区">
        <button
          type="button"
          role="tab"
          class="dr-channel-tab"
          :class="{ active: activeTab === 'literature' }"
          :aria-selected="activeTab === 'literature'"
          data-testid="kb-tab-literature"
          @click="activeTab = 'literature'"
        >
          内置文献库 ({{ literature?.entry_count ?? 0 }} 菌种 / {{ literature?.sources.length ?? 0 }} 文献)
        </button>
        <button
          type="button"
          role="tab"
          class="dr-channel-tab"
          :class="{ active: activeTab === 'local' }"
          :aria-selected="activeTab === 'local'"
          data-testid="kb-tab-local"
          @click="activeTab = 'local'"
        >
          本地病原与宿主 ({{ animalKb.records.filter(r => r.active).length }})
        </button>
        <button
          type="button"
          role="tab"
          class="dr-channel-tab"
          :class="{ active: activeTab === 'memory' }"
          :aria-selected="activeTab === 'memory'"
          data-testid="kb-tab-memory"
          @click="activeTab = 'memory'"
        >
          宿主标注记忆 ({{ animalKb.memories.length }})
        </button>
      </div>

      <!-- 1. 内置病原文献库 -->
      <template v-if="activeTab === 'literature'">
        <div class="dr-grid-3">
          <input
            v-model="litQuery"
            type="search"
            class="dr-input"
            placeholder="搜索菌种、宿主、题名或 DOI"
            aria-label="搜索内置文献资料"
          />
          <select v-model="litCategory" class="dr-input" aria-label="筛选养殖类别">
            <option value="all">全部养殖类别</option>
            <option v-for="c in literature?.categories || []" :key="c" :value="c">{{ c }}</option>
          </select>
          <select v-model="litStudyType" class="dr-input" aria-label="筛选研究类型">
            <option value="all">全部研究类型</option>
            <option v-for="st in literature?.study_types || []" :key="st" :value="st">{{ st }}</option>
          </select>
        </div>
        <div v-if="literature" class="dr-meta-strip">
          <span>
            版本 <code>{{ literature.version }}</code> · 更新 {{ literature.updated }}
            · 共 <strong>{{ literature.entry_count }}</strong> 菌种 / <strong>{{ literature.context_count }}</strong> 条宿主关联
          </span>
          <span>当前筛选结果：<strong>{{ filteredSources.length }}</strong> 项来源</span>
        </div>
        <div v-if="filteredSources.length === 0" class="dr-empty-hint">
          没有匹配的文献资料，请调整搜索词或筛选条件。
        </div>
        <div v-else class="dr-lit-list">
          <article v-for="s in filteredSources" :key="s.id" class="dr-lit-card">
            <div class="dr-bar-between">
              <div class="dr-bar-left">
                <span class="dr-chip info">{{ s.year || '-' }}</span>
                <span class="dr-chip">{{ s.study_type || '文献资料' }}</span>
                <span class="dr-chip">{{ s.access_label || '公开资料' }}</span>
                <span v-if="s.local_doc_available" class="dr-chip ok">已存本地副本</span>
              </div>
              <code style="font-size: 11px; color: #64748b">{{ s.id }}</code>
            </div>
            <div class="dr-lit-title">
              <a :href="s.url" target="_blank" rel="noopener noreferrer">{{ s.title }}</a>
            </div>
            <div class="dr-lit-meta">
              {{ s.authors || '作者见原文' }}<template v-if="s.journal"> · {{ s.journal }}</template>
            </div>
            <div class="dr-lit-meta">
              宿主：{{ (s.hosts || []).join('、') || '见原文' }}
              · 菌种：{{ (s.taxa || []).slice(0, 5).join('、') }}<template v-if="(s.taxa || []).length > 5"> 等 {{ s.taxa?.length }} 种</template>
            </div>
            <details class="dr-collapsible">
              <summary><span>研究指标与适用范围</span><span class="dr-chip">展开</span></summary>
              <dl class="dr-metrics-grid">
                <div><dt>文献标识</dt><dd>{{ [s.doi ? `DOI ${s.doi}` : '', s.pmid ? `PMID ${s.pmid}` : '', s.pmcid || ''].filter(Boolean).join(' · ') || '未提取' }}</dd></div>
                <div><dt>鉴定方法</dt><dd>{{ s.metrics?.identification || '未提取' }}</dd></div>
                <div><dt>感染试验</dt><dd>{{ s.metrics?.challenge || '未提取' }}</dd></div>
                <div><dt>结果指标</dt><dd>{{ s.metrics?.outcome || '未提取' }}</dd></div>
                <div><dt>适用限制</dt><dd>{{ s.metrics?.limitations || '仅用于所述宿主与研究条件，不能直接判断本次菌株致病性。' }}</dd></div>
                <div><dt>核对位置</dt><dd>{{ s.metrics?.locator || s.locator || '原始来源' }}</dd></div>
              </dl>
            </details>
          </article>
        </div>
      </template>

      <!-- 2. 本地病原与宿主关联 -->
      <template v-else-if="activeTab === 'local'">
        <div class="dr-bar-between">
          <div class="dr-bar-left" style="flex: 1">
            <input
              v-model="localQuery"
              type="search"
              class="dr-input"
              style="max-width: 320px"
              placeholder="搜索病原学名、中文名、宿主或影响"
            />
            <label class="dr-check-inline">
              <input v-model="showInactive" type="checkbox" />
              显示已停用记录
            </label>
          </div>
          <button type="button" class="dr-btn primary" :disabled="busy" @click="openNew()">新增病原宿主关联</button>
        </div>

        <div tabindex="0" role="region" aria-label="本地病原宿主关联表" class="dr-table-wrap">
          <table class="dr-table">
            <thead>
              <tr>
                <th style="min-width: 190px">病原 / 宿主</th>
                <th style="min-width: 240px">关联与可能影响</th>
                <th style="min-width: 150px">依据与状态</th>
                <th class="cell-center" style="width: 132px">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="filteredLocalRecords.length === 0">
                <td colspan="4" class="cell-center" style="color: #64748b; padding: 18px">
                  尚无匹配的本地病原宿主关联资料，点击右上角「新增病原宿主关联」开始维护。
                </td>
              </tr>
              <tr v-for="rec in filteredLocalRecords" :key="rec.id">
                <td>
                  <div style="font-weight: 600">{{ rec.chinese_name || rec.latin }}</div>
                  <div style="font-size: 11.5px; color: #64748b; font-style: italic">{{ rec.latin }}</div>
                  <div style="font-size: 12px; margin-top: 2px"><strong>{{ rec.host }}</strong> · {{ rec.category }}</div>
                </td>
                <td>
                  <span class="dr-chip info">{{ KIND_LABELS[rec.kind] || rec.kind }}</span>
                  <div style="margin-top: 4px; font-size: 12px">{{ rec.impact || '尚未填写可能影响' }}</div>
                  <div v-if="rec.note" style="font-size: 11.5px; color: #64748b; margin-top: 2px">{{ rec.note }}</div>
                </td>
                <td>
                  <div>{{ rec.evidence_type || '经验记录' }} · <span :class="['dr-chip', rec.active ? 'ok' : 'warn']">{{ rec.active ? '已启用' : '已停用' }}</span></div>
                  <div style="font-size: 11.5px; color: #64748b; margin-top: 2px">{{ rec.source_title || '未填写来源依据' }}</div>
                </td>
                <td class="cell-center">
                  <div class="dr-bar-right" style="justify-content: center; gap: 6px">
                    <button type="button" class="dr-btn sm" :disabled="busy" @click="openEdit(rec)">编辑</button>
                    <button
                      v-if="rec.active"
                      type="button"
                      class="dr-btn sm danger-outline"
                      :disabled="busy"
                      @click="emit('archive-record', rec.id)"
                    >
                      停用
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>

      <!-- 3. 宿主标注记忆 -->
      <template v-else>
        <div class="dr-bar-between">
          <p class="dr-section-sub" style="margin: 0">
            按病原学名与具体动物宿主保存历史人工标注，供后续同宿主新项目自动参考（仍需人工复核）。
          </p>
          <button type="button" class="dr-btn" :disabled="busy" @click="emit('seed-memories')">
            整理已保存项目的人工标注
          </button>
        </div>

        <div tabindex="0" role="region" aria-label="宿主标注记忆表" class="dr-table-wrap">
          <table class="dr-table">
            <thead>
              <tr>
                <th style="min-width: 190px">病原 / 宿主</th>
                <th style="min-width: 240px">后续默认标注</th>
                <th style="min-width: 140px">历史记录</th>
                <th class="cell-center" style="width: 110px">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="animalKb.memories.length === 0">
                <td colspan="4" class="cell-center" style="color: #64748b; padding: 18px">
                  尚无宿主标注记忆。填写宿主并保存人工标注后会自动积累。
                </td>
              </tr>
              <tr v-for="mem in animalKb.memories" :key="mem.id">
                <td>
                  <div style="font-style: italic; font-weight: 600">{{ mem.latin }}</div>
                  <div style="font-size: 12px; color: #475569">{{ mem.host }}</div>
                </td>
                <td>
                  <div v-if="memoryDrafts[mem.id]" class="dr-bar-left" style="flex-wrap: nowrap">
                    <select
                      class="dr-input compact"
                      style="max-width: 150px"
                      :value="memoryDrafts[mem.id]?.tag"
                      @change="setMemoryTag(mem.id, ($event.target as HTMLSelectElement).value)"
                    >
                      <option v-for="tag in animalKb.tags" :key="tag" :value="tag">{{ tag }}</option>
                    </select>
                    <label class="dr-check-inline">
                      <input
                        type="checkbox"
                        :checked="memoryDrafts[mem.id]?.active"
                        @change="setMemoryActive(mem.id, ($event.target as HTMLInputElement).checked)"
                      />
                      启用
                    </label>
                  </div>
                </td>
                <td style="font-size: 12px">
                  <div>{{ obsCount(mem) }} 个项目</div>
                  <div style="font-size: 11.5px; color: #64748b">更新 {{ (mem.updated || '').slice(0, 10) }}</div>
                  <span v-if="isNonReusableTag(mem.tag)" class="dr-chip warn">不自动复用</span>
                </td>
                <td class="cell-center">
                  <button type="button" class="dr-btn sm primary" :disabled="busy" @click="saveMemoryRow(mem)">
                    保存
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </section>

    <!-- 新增/编辑本地病原宿主关联弹窗 -->
    <dialog ref="editDialogRef" class="dr-dialog" closedby="any" aria-labelledby="dr-kb-modal-title">
      <div class="dr-dialog-header">
        <h4 id="dr-kb-modal-title">{{ editingId ? '编辑病原宿主关联' : '新增病原宿主关联' }}</h4>
      </div>
      <div class="dr-dialog-body">
        <div class="dr-grid-2">
          <div class="dr-field">
            <label for="kb-latin">病原拉丁学名</label>
            <input id="kb-latin" v-model="form.latin" type="text" class="dr-input" :readonly="Boolean(editingId)" placeholder="如 Aeromonas veronii" />
          </div>
          <div class="dr-field">
            <label for="kb-zh">病原中文名</label>
            <input id="kb-zh" v-model="form.chinese_name" type="text" class="dr-input" placeholder="如 维氏气单胞菌" />
          </div>
          <div class="dr-field">
            <label for="kb-host">动物宿主</label>
            <input id="kb-host" v-model="form.host" type="text" class="dr-input" list="kb-host-list" :readonly="Boolean(editingId)" placeholder="如 牛蛙、鳜鱼" />
            <datalist id="kb-host-list">
              <option v-for="h in animalKb.hosts" :key="h" :value="h" />
            </datalist>
          </div>
          <div class="dr-field">
            <label for="kb-cat">养殖类别</label>
            <select id="kb-cat" v-model="form.category" class="dr-input">
              <option v-for="c in animalKb.categories" :key="c" :value="c">{{ c }}</option>
            </select>
          </div>
          <div class="dr-field">
            <label for="kb-kind">关联类型</label>
            <select id="kb-kind" v-model="form.kind" class="dr-input">
              <option v-for="k in LOCAL_KINDS" :key="k.key" :value="k.key">{{ k.label }}</option>
            </select>
          </div>
          <div class="dr-field">
            <label for="kb-evidence">依据类型</label>
            <select id="kb-evidence" v-model="form.evidence_type" class="dr-input">
              <option value="文献整理">文献整理</option>
              <option value="现场观察">现场观察</option>
              <option value="经验记录">经验记录</option>
            </select>
          </div>
        </div>
        <div class="dr-field" style="margin-top: 10px">
          <label for="kb-impact">可能影响（用于报告摘要）</label>
          <textarea id="kb-impact" v-model="form.impact" class="dr-textarea" style="min-height: 64px" />
        </div>
        <div class="dr-grid-2" style="margin-top: 10px">
          <div class="dr-field">
            <label for="kb-src-title">文献题名或观察依据</label>
            <input id="kb-src-title" v-model="form.source_title" type="text" class="dr-input" />
          </div>
          <div class="dr-field">
            <label for="kb-src-url">来源链接（选填 https://）</label>
            <input id="kb-src-url" v-model="form.source_url" type="text" class="dr-input" />
          </div>
        </div>
        <div class="dr-field" style="margin-top: 10px">
          <label for="kb-note">适用限制与备注</label>
          <textarea id="kb-note" v-model="form.note" class="dr-textarea" style="min-height: 60px" />
        </div>
        <label class="dr-check-inline" style="margin-top: 10px">
          <input v-model="form.active" type="checkbox" />
          启用该宿主关联（启用后立即参与本机报告匹配）
        </label>
      </div>
      <div class="dr-dialog-footer">
        <button type="button" class="dr-btn" @click="editDialogRef && safeCloseDialog(editDialogRef)">取消</button>
        <button type="button" class="dr-btn primary" :disabled="busy || !form.latin.trim() || !form.host.trim()" @click="submitRecord">
          保存关联
        </button>
      </div>
    </dialog>
  </div>
</template>
