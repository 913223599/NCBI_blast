<script setup lang="ts">
import { ref, watch } from 'vue'
import { extensionZipUrl } from '../detectionReportApi'
import type {
  AiChannelKey,
  AiInboxItem,
  AiProbeState,
  AiProviderItem,
  AnimalKbState,
  DetectionReportSnapshot,
  ReportKnowledge,
} from '../detectionReportTypes'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  providers: AiProviderItem[]
  aiChannel: AiChannelKey
  busy: boolean
  inboxItems: AiInboxItem[]
  pairingCode: string
  probeState: AiProbeState | null
  promptText: string
  animalKb: AnimalKbState
}>()

const emit = defineEmits<{
  (e: 'update:aiChannel', channel: AiChannelKey): void
  (e: 'refresh-prompt'): void
  (e: 'llm-generate'): void
  (e: 'parse-manual', rawText: string): void
  (e: 'approve', knowledge: Record<string, unknown>, approve: boolean): void
  (e: 'pair-bridge'): void
  (e: 'electron-run', providerId: string): void
  (e: 'electron-probe', providerId: string): void
  (e: 'use-reply', itemId: string, allowUnlinked: boolean): void
  (e: 'save-kb-record', record: Record<string, unknown>): void
  (e: 'archive-kb-record', recordId: string): void
}>()

const channels: Array<{ key: AiChannelKey; label: string }> = [
  { key: 'llm_api', label: 'Bio-Station LLM API 直连' },
  { key: 'electron_window', label: 'Electron 内置 AI 窗口' },
  { key: 'browser_extension', label: '浏览器扩展回传' },
  { key: 'manual', label: '提示词与手动粘贴解析' },
]

const selectedProviderId = ref(props.providers[0]?.id || 'deepseek')
const rawPaste = ref('')
const showKbDrawer = ref(false)
const newKb = ref({
  latin: '',
  host: '',
  chinese_name: '',
  category: '特种养殖',
  kind: 'pathogen',
  evidence_type: '现场观察',
  impact: '',
  note: '',
})

async function copyPrompt(): Promise<void> {
  if (!props.promptText) emit('refresh-prompt')
  if (props.promptText && navigator.clipboard) {
    await navigator.clipboard.writeText(props.promptText).catch(() => { /* 忽略剪切板权限拒绝 */ })
  }
}

const newRefTitle = ref('')
const newRefUrl = ref('')

function cloneKnowledge(source: ReportKnowledge | undefined): ReportKnowledge {
  return {
    interpretation: source?.interpretation || '',
    limitations: source?.limitations || '',
    recommendations: source?.recommendations || '',
    references: (source?.references || []).map((r) => ({ ...r })),
    reference_mode: source?.reference_mode === 'none' ? 'none' : 'cited',
    approved: Boolean(source?.approved),
    basis: source?.basis || '',
    origin: source?.origin,
    source_mode: source?.source_mode,
    source_review: {
      basis: source?.source_review?.basis || '',
      items: (source?.source_review?.items || []).map((item) => ({ ...item })),
    },
  }
}

const knowledgeDraft = ref<ReportKnowledge>(cloneKnowledge(props.snapshot.project?.knowledge))

watch(
  () => [props.snapshot.project?.project_id, props.snapshot.project?.modified, props.snapshot.project?.knowledge?.interpretation] as const,
  () => {
    knowledgeDraft.value = cloneKnowledge(props.snapshot.project?.knowledge)
  }
)

function ensureReviewItems(): Array<{ source: boolean; supports: boolean }> {
  if (!knowledgeDraft.value.source_review) {
    knowledgeDraft.value.source_review = { basis: '', items: [] }
  }
  while (knowledgeDraft.value.source_review.items.length < knowledgeDraft.value.references.length) {
    knowledgeDraft.value.source_review.items.push({ source: false, supports: false })
  }
  if (knowledgeDraft.value.source_review.items.length > knowledgeDraft.value.references.length) {
    knowledgeDraft.value.source_review.items.length = knowledgeDraft.value.references.length
  }
  return knowledgeDraft.value.source_review.items
}

function addReference(): void {
  if (knowledgeDraft.value.references.length >= 4) return
  const title = newRefTitle.value.trim()
  const url = newRefUrl.value.trim()
  if (!title || !/^https?:\/\/\S+$/.test(url)) return
  knowledgeDraft.value.references.push({ title, url })
  ensureReviewItems()
  newRefTitle.value = ''
  newRefUrl.value = ''
}

function removeReference(idx: number): void {
  knowledgeDraft.value.references.splice(idx, 1)
  if (knowledgeDraft.value.source_review) {
    knowledgeDraft.value.source_review.items.splice(idx, 1)
  }
}

function toggleSourceCheck(idx: number, field: 'source' | 'supports', checked: boolean): void {
  const items = ensureReviewItems()
  if (items[idx]) {
    items[idx][field] = checked
  }
}

function toggleRefMode(mode: 'cited' | 'none'): void {
  knowledgeDraft.value.reference_mode = mode
  if (mode === 'none') {
    knowledgeDraft.value.references = []
    if (knowledgeDraft.value.source_review) knowledgeDraft.value.source_review.items = []
  } else {
    ensureReviewItems()
  }
}

function submitApprove(approve: boolean): void {
  emit('approve', { ...knowledgeDraft.value }, approve)
}

function submitKb(): void {
  emit('save-kb-record', { ...newKb.value })
  newKb.value = {
    latin: '',
    host: '',
    chinese_name: '',
    category: '特种养殖',
    kind: 'pathogen',
    evidence_type: '现场观察',
    impact: '',
    note: '',
  }
}
</script>

<template>
  <div v-if="snapshot.project" class="dr-panel">
    <div class="dr-bar-left" style="justify-content: space-between">
      <h4>AI 解读三通道与固定三节九段审校（QCHI-KNOWLEDGE-1.1）</h4>
      <button type="button" class="dr-btn" @click="showKbDrawer = !showKbDrawer">
        {{ showKbDrawer ? '收起本地病原库' : `本地病原库 (${animalKb.records.length})` }}
      </button>
    </div>

    <div class="dr-channel-tabs">
      <button
        v-for="ch in channels"
        :key="ch.key"
        type="button"
        class="dr-channel-tab"
        :class="{ active: aiChannel === ch.key }"
        :data-testid="`ai-channel-${ch.key}`"
        @click="emit('update:aiChannel', ch.key)"
      >
        {{ ch.label }}
      </button>
    </div>

    <div v-if="aiChannel === 'llm_api'" class="dr-banner info">
      <div class="dr-bar-left" style="justify-content: space-between">
        <span>复用 Bio-Station 系统设置中的 LLM API Key（经 URL 安全守卫校验）直接生成结构化草稿。</span>
        <button type="button" class="dr-btn primary" :disabled="busy" @click="emit('llm-generate')">
          一键生成三节九段草稿
        </button>
      </div>
    </div>

    <div v-else-if="aiChannel === 'electron_window'" class="dr-banner info">
      <div class="dr-bar-left" style="flex-wrap: wrap">
        <select v-model="selectedProviderId" class="dr-input">
          <option v-for="p in providers" :key="p.id" :value="p.id">{{ p.name }}</option>
        </select>
        <button type="button" class="dr-btn" :disabled="busy" @click="emit('electron-probe', selectedProviderId)">
          通信探针自检
        </button>
        <button type="button" class="dr-btn primary" :disabled="busy" @click="emit('electron-run', selectedProviderId)">
          在内置窗口生成并回传
        </button>
        <span v-if="probeState" style="font-size: 12px">{{ probeState.message }}</span>
      </div>
    </div>

    <div v-else-if="aiChannel === 'browser_extension'" class="dr-banner info">
      <div class="dr-bar-left" style="flex-wrap: wrap">
        <a :href="extensionZipUrl()" class="dr-btn" download="biostation-ai-extension.zip">下载扩展 ZIP</a>
        <button type="button" class="dr-btn" :disabled="busy" @click="emit('pair-bridge')">获取/刷新配对码</button>
        <span v-if="pairingCode" style="font-size: 12px">配对码：<code>{{ pairingCode }}</code></span>
      </div>
    </div>

    <div v-else class="dr-panel" style="padding: 12px; background: #f8fafc">
      <div class="dr-bar-left">
        <button type="button" class="dr-btn" @click="emit('refresh-prompt')">生成/刷新提示词</button>
        <button type="button" class="dr-btn" :disabled="!promptText" @click="copyPrompt">复制提示词</button>
      </div>
      <textarea v-model="rawPaste" class="dr-textarea" placeholder="在此粘贴外部 AI 返回的 JSON 或中文分节文本" />
      <div class="dr-bar-right" style="justify-content: flex-end">
        <button type="button" class="dr-btn primary" :disabled="busy || !rawPaste.trim()" @click="emit('parse-manual', rawPaste)">
          解析并填入草稿
        </button>
      </div>
    </div>

    <div v-if="inboxItems.length > 0" class="dr-panel" style="padding: 12px">
      <h4>回包收件箱（{{ inboxItems.length }}）</h4>
      <div v-for="item in inboxItems.slice(0, 5)" :key="item.id" class="dr-bar-left" style="justify-content: space-between">
        <span style="font-size: 12px">{{ item.provider }} · {{ item.time }} · {{ item.state }}</span>
        <button
          type="button"
          class="dr-btn"
          :disabled="busy || item.superseded"
          @click="emit('use-reply', item.id, !item.task_id)"
        >
          填入待审校
        </button>
      </div>
    </div>

    <div class="dr-bar-left" style="justify-content: space-between">
      <div class="dr-bar-left">
        <span style="font-size: 12px; font-weight: 600">引用模式：</span>
        <button
          type="button"
          class="dr-channel-tab"
          :class="{ active: knowledgeDraft.reference_mode !== 'none' }"
          @click="toggleRefMode('cited')"
        >
          引用参考资料（1-4 条）
        </button>
        <button
          type="button"
          class="dr-channel-tab"
          :class="{ active: knowledgeDraft.reference_mode === 'none' }"
          @click="toggleRefMode('none')"
        >
          不引用参考资料
        </button>
      </div>
      <span class="dr-chip" :class="knowledgeDraft.approved && snapshot.stats?.knowledge_current ? 'ok' : 'warn'">
        {{ knowledgeDraft.approved && snapshot.stats?.knowledge_current ? '已审校并绑定当前数据' : '待审校' }}
      </span>
    </div>

    <div class="dr-field">
      <label for="dr-k-interp">4.1 候选菌解读（检出意义 / 菌群背景 / 样本关联）</label>
      <textarea id="dr-k-interp" v-model="knowledgeDraft.interpretation" class="dr-textarea" style="min-height: 110px" />
    </div>
    <div class="dr-field">
      <label for="dr-k-limit">4.2 方法学局限（鉴定分辨率 / 定量与比较边界 / 质控与资料完整性）</label>
      <textarea id="dr-k-limit" v-model="knowledgeDraft.limitations" class="dr-textarea" style="min-height: 110px" />
    </div>
    <div class="dr-field">
      <label for="dr-k-rec">4.3 后续核实建议（优先复核 / 补充证据 / 结果使用）</label>
      <textarea id="dr-k-rec" v-model="knowledgeDraft.recommendations" class="dr-textarea" style="min-height: 110px" />
    </div>

    <div
      v-if="knowledgeDraft.reference_mode !== 'none'"
      class="dr-panel"
      style="padding: 12px; background: #f8fafc"
      data-testid="ai-references-panel"
    >
      <h4>参考资料与双核对（1-4 条）</h4>
      <div v-if="knowledgeDraft.references.length === 0" style="font-size: 12px; color: #64748b">
        尚未添加参考资料，可在此新增或切换为「不引用参考资料」。
      </div>
      <div
        v-for="(refItem, rIdx) in knowledgeDraft.references"
        :key="`${refItem.url}-${rIdx}`"
        class="dr-bar-left"
        style="justify-content: space-between; font-size: 12px; flex-wrap: wrap; border-bottom: 1px dashed #e2e8f0; padding-bottom: 6px"
      >
        <div style="flex: 1; min-width: 220px">
          <strong>[{{ rIdx + 1 }}] {{ refItem.title }}</strong>
          <div style="color: #64748b; word-break: break-all">{{ refItem.url }}</div>
        </div>
        <div class="dr-bar-right" style="gap: 10px">
          <label style="display: inline-flex; align-items: center; gap: 4px; font-size: 12px">
            <input
              type="checkbox"
              :data-testid="`ref-check-source-${rIdx}`"
              :checked="Boolean(knowledgeDraft.source_review?.items?.[rIdx]?.source)"
              @change="toggleSourceCheck(rIdx, 'source', ($event.target as HTMLInputElement).checked)"
            />
            出处已核对
          </label>
          <label style="display: inline-flex; align-items: center; gap: 4px; font-size: 12px">
            <input
              type="checkbox"
              :data-testid="`ref-check-supports-${rIdx}`"
              :checked="Boolean(knowledgeDraft.source_review?.items?.[rIdx]?.supports)"
              @change="toggleSourceCheck(rIdx, 'supports', ($event.target as HTMLInputElement).checked)"
            />
            论述支持已核对
          </label>
          <button type="button" class="dr-btn danger" @click="removeReference(rIdx)">移除</button>
        </div>
      </div>
      <div v-if="knowledgeDraft.references.length < 4" class="dr-grid-2">
        <input v-model="newRefTitle" type="text" class="dr-input" placeholder="参考资料正式题名" />
        <div class="dr-bar-left">
          <input v-model="newRefUrl" type="text" class="dr-input" style="flex: 1" placeholder="https:// 直达来源页面" />
          <button
            type="button"
            class="dr-btn"
            data-testid="add-reference-btn"
            :disabled="!newRefTitle.trim() || !/^https?:\/\/\S+$/.test(newRefUrl.trim())"
            @click="addReference"
          >
            添加来源
          </button>
        </div>
      </div>
    </div>

    <div class="dr-bar-right" style="justify-content: flex-end">
      <button type="button" class="dr-btn" :disabled="busy" @click="submitApprove(false)">保存草稿</button>
      <button type="button" class="dr-btn primary" :disabled="busy" @click="submitApprove(true)">通过审校并锁定版本</button>
    </div>

    <div v-if="showKbDrawer" class="dr-panel" style="background: #f8fafc">
      <h4>本地病原宿主关联维护</h4>
      <div class="dr-grid-2">
        <input v-model="newKb.latin" type="text" class="dr-input" placeholder="拉丁文学名（如 Aeromonas veronii）" />
        <input v-model="newKb.host" type="text" class="dr-input" placeholder="动物宿主（如 牛蛙）" />
        <input v-model="newKb.chinese_name" type="text" class="dr-input" placeholder="中文名" />
        <select v-model="newKb.category" class="dr-input">
          <option v-for="c in animalKb.categories" :key="c" :value="c">{{ c }}</option>
        </select>
        <input v-model="newKb.impact" type="text" class="dr-input" placeholder="可能影响" />
        <input v-model="newKb.note" type="text" class="dr-input" placeholder="适用限制与备注" />
      </div>
      <div class="dr-bar-right" style="justify-content: flex-end">
        <button type="button" class="dr-btn primary" :disabled="busy || !newKb.latin || !newKb.host" @click="submitKb">
          新增本地关联
        </button>
      </div>
      <div v-for="rec in animalKb.records.filter(r => r.active)" :key="rec.id" class="dr-bar-left" style="justify-content: space-between; font-size: 12px">
        <span><strong>{{ rec.latin }}</strong> / {{ rec.host }}（{{ rec.category }}）</span>
        <button type="button" class="dr-btn danger" :disabled="busy" @click="emit('archive-kb-record', rec.id)">停用</button>
      </div>
    </div>
  </div>
</template>
