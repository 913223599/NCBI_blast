<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { extensionZipUrl, gatewayExtensionZipUrl } from '../detectionReportApi'
import type {
  AiChannelKey,
  AiInboxItem,
  AiProbeState,
  AiProviderItem,
  AnimalKbState,
  DetectionReportSnapshot,
  GatewayCollabRun,
  GatewayProviderItem,
  GatewayWorkerState,
  ReportKnowledge,
} from '../detectionReportTypes'

const props = withDefaults(
  defineProps<{
    snapshot: DetectionReportSnapshot
    providers: AiProviderItem[]
    aiChannel: AiChannelKey
    busy: boolean
    inboxItems: AiInboxItem[]
    pairingCode: string
    probeState: AiProbeState | null
    promptText: string
    animalKb: AnimalKbState
    gatewayProviders?: GatewayProviderItem[]
    workerStates?: GatewayWorkerState[]
    collabRun?: GatewayCollabRun | null
    collabBusy?: boolean
  }>(),
  {
    gatewayProviders: () => [],
    workerStates: () => [],
    collabRun: null,
    collabBusy: false,
  }
)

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
  (e: 'refresh-gateway'): void
  (e: 'gateway-login', provider: string): void
  (e: 'gateway-toggle-worker', provider: string, running: boolean): void
  (e: 'start-collab', draftProvider: string, reviewProvider: string): void
  (e: 'resume-collab', acknowledgeUncertain: boolean): void
  (e: 'apply-collab'): void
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
const showGatewayPanel = ref(true)
const draftProvider = ref('http_default')
const reviewProvider = ref('web_deepseek')
const ackUncertain = ref(false)

const GATEWAY_PROVIDER_LABELS: Record<string, string> = {
  http_default: '系统默认 API',
  web_deepseek: 'DeepSeek 网页端',
  web_chatgpt: 'ChatGPT 网页端',
  web_gemini: 'Gemini 网页端',
  web_qwen: '千问网页端',
  web_kimi: 'Kimi 网页端',
  web_doubao: '豆包网页端',
  web_yuanbao: '腾讯元宝网页端',
}

function formatProviderLabel(id: string, kind: string): string {
  if (GATEWAY_PROVIDER_LABELS[id]) return GATEWAY_PROVIDER_LABELS[id]
  const suffix = kind === 'http' ? 'API 通道' : '执行通道'
  return `${id}（${suffix}）`
}

const selectableGatewayProviders = computed(() => {
  if (props.gatewayProviders.length > 0) {
    return props.gatewayProviders.filter((p) => p.id !== 'mock')
  }
  return [
    { id: 'http_default', kind: 'http' },
    { id: 'web_deepseek', kind: 'web' },
    { id: 'web_chatgpt', kind: 'web' },
    { id: 'web_gemini', kind: 'web' },
    { id: 'web_qwen', kind: 'web' },
    { id: 'web_kimi', kind: 'web' },
    { id: 'web_doubao', kind: 'web' },
    { id: 'web_yuanbao', kind: 'web' },
  ]
})

const needsAcknowledgeUncertain = computed(() => {
  const reqAck = props.collabRun?.run?.recovery?.requires_acknowledgement
  return Array.isArray(reqAck) && reqAck.length > 0
})

watch(
  () => props.collabRun?.run_id,
  () => {
    ackUncertain.value = false
  }
)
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
  <div v-if="snapshot.project" class="dr-root">
    <section class="dr-panel" aria-labelledby="dr-ai-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-ai-heading">AI 解读生成与三节九段审校</h4>
          <p class="dr-section-sub">选择单通道直出或多模型协同审校生成草稿，人工核对后锁定当前数据版本。</p>
        </div>
        <button type="button" class="dr-btn" @click="showKbDrawer = !showKbDrawer">
          {{ showKbDrawer ? '收起本地病原库' : `本地病原库 (${animalKb.records.length})` }}
        </button>
      </div>

      <div class="dr-segmented" role="tablist" aria-label="AI 解读生成方式">
        <button
          v-for="ch in channels"
          :key="ch.key"
          type="button"
          role="tab"
          :aria-selected="aiChannel === ch.key"
          class="dr-channel-tab"
          :class="{ active: aiChannel === ch.key }"
          :data-testid="`ai-channel-${ch.key}`"
          @click="emit('update:aiChannel', ch.key)"
        >
          {{ ch.label }}
        </button>
      </div>

      <div v-if="aiChannel === 'llm_api'" class="dr-banner info">
        <div class="dr-bar-between">
          <span>复用 Bio-Station 系统设置中的 LLM API Key（经安全校验）直接生成结构化草稿。</span>
          <button type="button" class="dr-btn primary" :disabled="busy" @click="emit('llm-generate')">
            一键生成三节九段草稿
          </button>
        </div>
      </div>

      <div v-else-if="aiChannel === 'electron_window'" class="dr-banner info">
        <div class="dr-bar-left" style="flex-wrap: wrap">
          <select v-model="selectedProviderId" class="dr-input" style="max-width: 220px" aria-label="选择 AI 平台">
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

      <div v-else class="dr-subpanel">
        <div class="dr-bar-between">
          <div class="dr-bar-left">
            <button type="button" class="dr-btn sm" @click="emit('refresh-prompt')">生成/刷新提示词</button>
            <button type="button" class="dr-btn sm" :disabled="!promptText" @click="copyPrompt">复制提示词</button>
          </div>
          <span style="font-size: 12px; color: #64748b">粘贴外部 AI 返回的 JSON 或中文分节文本</span>
        </div>
        <textarea v-model="rawPaste" class="dr-textarea" placeholder="在此粘贴外部 AI 返回的 JSON 或中文分节文本" />
        <div class="dr-bar-right" style="justify-content: flex-end">
          <button type="button" class="dr-btn primary" :disabled="busy || !rawPaste.trim()" @click="emit('parse-manual', rawPaste)">
            解析并填入草稿
          </button>
        </div>
      </div>

      <div v-if="inboxItems.length > 0" class="dr-subpanel">
        <h4>回包收件箱（{{ inboxItems.length }}）</h4>
        <div v-for="item in inboxItems.slice(0, 5)" :key="item.id" class="dr-ref-item">
          <span>{{ item.provider }} · {{ item.time }} · {{ item.state }}</span>
          <button
            type="button"
            class="dr-btn sm"
            :disabled="busy || item.superseded"
            @click="emit('use-reply', item.id, !item.task_id)"
          >
            填入待审校
          </button>
        </div>
      </div>
    </section>

    <section class="dr-panel" data-testid="gateway-collab-panel" aria-labelledby="dr-gateway-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-gateway-heading">统一 AI 网关与多模型协同审校</h4>
          <p class="dr-section-sub">先由起草通道生成初稿，再交审校通道交叉核验；支持中断后断点续跑。</p>
        </div>
        <div class="dr-bar-right">
          <a :href="gatewayExtensionZipUrl()" class="dr-btn sm" download="biostation-ai-gateway-extension.zip">
            下载新版网关扩展 ZIP
          </a>
          <button type="button" class="dr-btn sm" @click="emit('refresh-gateway')">刷新通道状态</button>
          <button type="button" class="dr-btn sm" @click="showGatewayPanel = !showGatewayPanel">
            {{ showGatewayPanel ? '收起' : '展开' }}
          </button>
        </div>
      </div>

      <template v-if="showGatewayPanel">
        <div class="dr-subpanel">
          <div class="dr-grid-2">
            <div class="dr-field">
              <label for="dr-collab-draft">起草通道</label>
              <select id="dr-collab-draft" v-model="draftProvider" class="dr-input">
                <option v-for="gp in selectableGatewayProviders" :key="`d-${gp.id}`" :value="gp.id">
                  {{ formatProviderLabel(gp.id, gp.kind) }}
                </option>
              </select>
            </div>
            <div class="dr-field">
              <label for="dr-collab-review">审校通道</label>
              <select id="dr-collab-review" v-model="reviewProvider" class="dr-input">
                <option v-for="gp in selectableGatewayProviders" :key="`r-${gp.id}`" :value="gp.id">
                  {{ formatProviderLabel(gp.id, gp.kind) }}
                </option>
              </select>
            </div>
          </div>

          <div class="dr-bar-right" style="justify-content: flex-end">
            <button
              type="button"
              class="dr-btn primary"
              data-testid="start-collab-btn"
              :disabled="busy || collabBusy"
              @click="emit('start-collab', draftProvider, reviewProvider)"
            >
              {{ collabBusy ? '协同审校执行中...' : '启动多模型协同撰写与审校' }}
            </button>
          </div>
        </div>

        <div v-if="collabRun" class="dr-detail-card" data-testid="collab-run-status">
          <div class="dr-bar-between">
            <span>协同任务：<code>{{ collabRun.run_id.slice(0, 8) }}</code> · 状态：<strong>{{ collabRun.status }}</strong></span>
            <button
              v-if="collabRun.status === 'succeeded' && collabRun.parsed"
              type="button"
              class="dr-btn sm primary"
              data-testid="apply-collab-btn"
              @click="emit('apply-collab')"
            >
              一键填入草稿
            </button>
          </div>
          <div v-for="st in collabRun.run.steps" :key="st.id" style="font-size: 12px">
            步骤 <strong>{{ st.id }}</strong> ({{ st.agent_id }})：{{ st.status }}
            <span v-if="st.error" style="color: #b91c1c"> · {{ st.error }}</span>
          </div>
          <div v-if="collabRun.status === 'failed'" class="dr-bar-left" style="margin-top: 4px; flex-wrap: wrap">
            <label v-if="needsAcknowledgeUncertain" class="dr-check-inline">
              <input v-model="ackUncertain" type="checkbox" data-testid="collab-ack-checkbox" />
              已确认外部网页未重复提交，允许从断点续跑
            </label>
            <button
              type="button"
              class="dr-btn sm"
              data-testid="resume-collab-btn"
              :disabled="collabBusy || (needsAcknowledgeUncertain && !ackUncertain)"
              @click="emit('resume-collab', needsAcknowledgeUncertain ? ackUncertain : true)"
            >
              从断点续跑
            </button>
          </div>
        </div>

        <div v-if="workerStates.length > 0">
          <div class="dr-bar-between" style="margin-bottom: 8px">
            <span style="font-size: 12.5px; font-weight: 600; color: #334155">桌面端隔离网页执行器（{{ workerStates.length }} 平台）</span>
            <span style="font-size: 11.5px; color: #64748b">各平台独立登录态，互不干扰</span>
          </div>
          <div class="dr-worker-grid">
            <div v-for="w in workerStates" :key="w.provider" class="dr-worker-card">
              <div class="dr-worker-info">
                <span class="dr-worker-title">
                  <span class="dr-status-dot" :class="w.needsAttention ? 'warn' : w.running ? 'running' : ''" />
                  {{ w.label }}
                </span>
                <span class="dr-worker-msg" :title="w.message">{{ w.message }}</span>
              </div>
              <div class="dr-bar-right" style="flex-wrap: nowrap; gap: 6px">
                <button type="button" class="dr-btn sm" @click="emit('gateway-login', w.provider)">登录</button>
                <button
                  type="button"
                  class="dr-btn sm"
                  :class="w.running ? 'danger-outline' : 'primary'"
                  @click="emit('gateway-toggle-worker', w.provider, w.running)"
                >
                  {{ w.running ? '停止' : '启动' }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </template>
    </section>

    <section class="dr-panel" aria-labelledby="dr-knowledge-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-knowledge-heading">三节九段正文审校与参考资料核对</h4>
          <p class="dr-section-sub">不适用主题可留空，每节至少保留一段；勾选确认出处与论述支持后方可锁定版本。</p>
        </div>
        <span class="dr-chip" :class="knowledgeDraft.approved && snapshot.stats?.knowledge_current ? 'ok' : 'warn'">
          {{ knowledgeDraft.approved && snapshot.stats?.knowledge_current ? '已审校并绑定当前数据' : '待审校' }}
        </span>
      </div>

      <div class="dr-bar-left">
        <span style="font-size: 12.5px; font-weight: 600; color: #475569">引用模式：</span>
        <div class="dr-segmented">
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
      </div>

      <div class="dr-field">
        <label for="dr-k-interp">4.1 候选菌解读（检出意义 / 菌群背景 / 样本关联）</label>
        <textarea id="dr-k-interp" v-model="knowledgeDraft.interpretation" class="dr-textarea" style="min-height: 112px" />
      </div>
      <div class="dr-field">
        <label for="dr-k-limit">4.2 方法学局限（鉴定分辨率 / 定量与比较边界 / 质控与资料完整性）</label>
        <textarea id="dr-k-limit" v-model="knowledgeDraft.limitations" class="dr-textarea" style="min-height: 112px" />
      </div>
      <div class="dr-field">
        <label for="dr-k-rec">4.3 后续核实建议（优先复核 / 补充证据 / 结果使用）</label>
        <textarea id="dr-k-rec" v-model="knowledgeDraft.recommendations" class="dr-textarea" style="min-height: 112px" />
      </div>

      <div
        v-if="knowledgeDraft.reference_mode !== 'none'"
        class="dr-subpanel"
        data-testid="ai-references-panel"
      >
        <h4>参考资料与双核对（1-4 条）</h4>
        <div v-if="knowledgeDraft.references.length === 0" class="dr-empty-hint">
          尚未添加参考资料，可在下方新增或切换为「不引用参考资料」。
        </div>
        <div
          v-for="(refItem, rIdx) in knowledgeDraft.references"
          :key="`${refItem.url}-${rIdx}`"
          class="dr-ref-item"
        >
          <div style="flex: 1; min-width: 220px">
            <strong>[{{ rIdx + 1 }}] {{ refItem.title }}</strong>
            <div style="color: #64748b; word-break: break-all; font-size: 11.5px">{{ refItem.url }}</div>
          </div>
          <div class="dr-bar-right" style="gap: 12px">
            <label class="dr-check-inline">
              <input
                type="checkbox"
                :data-testid="`ref-check-source-${rIdx}`"
                :checked="Boolean(knowledgeDraft.source_review?.items?.[rIdx]?.source)"
                @change="toggleSourceCheck(rIdx, 'source', ($event.target as HTMLInputElement).checked)"
              />
              出处已核对
            </label>
            <label class="dr-check-inline">
              <input
                type="checkbox"
                :data-testid="`ref-check-supports-${rIdx}`"
                :checked="Boolean(knowledgeDraft.source_review?.items?.[rIdx]?.supports)"
                @change="toggleSourceCheck(rIdx, 'supports', ($event.target as HTMLInputElement).checked)"
              />
              论述支持已核对
            </label>
            <button type="button" class="dr-btn sm danger-outline" @click="removeReference(rIdx)">移除</button>
          </div>
        </div>
        <div v-if="knowledgeDraft.references.length < 4" class="dr-grid-2">
          <input v-model="newRefTitle" type="text" class="dr-input" placeholder="参考资料正式题名" />
          <div class="dr-bar-left" style="flex-wrap: nowrap">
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
    </section>

    <section v-if="showKbDrawer" class="dr-panel" aria-labelledby="dr-kb-heading">
      <h4 id="dr-kb-heading">本地病原宿主关联维护</h4>
      <div class="dr-grid-3">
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
      <div v-if="animalKb.records.filter(r => r.active).length === 0" class="dr-empty-hint">
        暂无本地自定义病原宿主关联记录。
      </div>
      <div v-for="rec in animalKb.records.filter(r => r.active)" :key="rec.id" class="dr-ref-item">
        <span><strong>{{ rec.latin }}</strong> / {{ rec.host }}（{{ rec.category }}）</span>
        <button type="button" class="dr-btn sm danger-outline" :disabled="busy" @click="emit('archive-kb-record', rec.id)">停用</button>
      </div>
    </section>
  </div>
</template>
