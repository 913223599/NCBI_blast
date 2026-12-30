<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BioAlertBanner, BioEmptyState, BioTabs, type BioTabItem } from '../../../../../components/ui'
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
  LlmStatusInfo,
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
    llmStatus?: LlmStatusInfo | null
    gatewayProviders?: GatewayProviderItem[]
    workerStates?: GatewayWorkerState[]
    collabRun?: GatewayCollabRun | null
    collabBusy?: boolean
  }>(),
  {
    llmStatus: null,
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
  (e: 'electron-open-login', providerId: string): void
  (e: 'electron-run', providerId: string): void
  (e: 'electron-probe', providerId: string): void
  (e: 'use-reply', itemId: string, allowUnlinked: boolean): void
  (e: 'save-kb-record', record: Record<string, unknown>): void
  (e: 'archive-kb-record', recordId: string): void
  (e: 'open-library'): void
  (e: 'refresh-gateway'): void
  (e: 'gateway-login', provider: string): void
  (e: 'gateway-toggle-worker', provider: string, running: boolean): void
  (e: 'start-collab', draftProvider: string, reviewProvider: string): void
  (e: 'resume-collab', acknowledgeUncertain: boolean): void
  (e: 'cancel-collab'): void
  (e: 'apply-collab'): void
}>()

const channelTabs: BioTabItem[] = [
  { value: 'electron_window', label: 'Electron 内置 AI 窗口', testId: 'ai-channel-electron_window' },
  { value: 'browser_extension', label: '浏览器扩展回传', testId: 'ai-channel-browser_extension' },
  { value: 'llm_api', label: 'Bio-Station LLM API 直连', testId: 'ai-channel-llm_api' },
  { value: 'manual', label: '提示词与手动粘贴解析', testId: 'ai-channel-manual' },
]

const refModeTabs: BioTabItem[] = [
  { value: 'cited', label: '引用参考资料（1-4 条）' },
  { value: 'none', label: '不引用参考资料' },
]

function onSelectAiChannel(val: string): void {
  if (val === 'electron_window' || val === 'browser_extension' || val === 'llm_api' || val === 'manual') {
    emit('update:aiChannel', val)
  }
}

function onSelectRefMode(val: string): void {
  if (val === 'cited' || val === 'none') {
    toggleRefMode(val)
  }
}

const selectedProviderId = ref(props.providers[0]?.id || 'deepseek')
const rawPaste = ref('')
const showGatewayPanel = ref(true)
const draftProvider = ref('web_deepseek')
const reviewProvider = ref('web_qianwen')
const ackUncertain = ref(false)

const GATEWAY_PROVIDER_LABELS: Record<string, string> = {
  http_default: '系统默认 API',
  web_deepseek: 'DeepSeek 网页端',
  web_chatgpt: 'ChatGPT 网页端',
  web_gemini: 'Gemini 网页端',
  web_qianwen: '千问网页端',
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
    { id: 'web_qianwen', kind: 'web' },
    { id: 'web_kimi', kind: 'web' },
    { id: 'web_doubao', kind: 'web' },
    { id: 'web_yuanbao', kind: 'web' },
  ]
})

const needsAcknowledgeUncertain = computed(() => {
  const reqAck = props.collabRun?.run?.recovery?.requires_acknowledgement
  return Array.isArray(reqAck) && reqAck.length > 0
})

const stoppedRunningProviders = computed(() => {
  if (!props.collabRun || props.collabRun.status !== 'running' || props.workerStates.length === 0) {
    return [] as string[]
  }
  const stopped: string[] = []
  for (const st of props.collabRun.run.steps) {
    if (st.status !== 'running' || !st.provider || !st.provider.startsWith('web_')) continue
    const w = props.workerStates.find((item) => item.provider === st.provider)
    if (w && !w.running) {
      stopped.push(w.label || st.provider)
    }
  }
  return stopped
})

watch(
  () => props.collabRun?.run_id,
  () => {
    ackUncertain.value = false
  }
)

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
</script>

<template>
  <div v-if="snapshot.project" class="dr-root">
    <section class="dr-panel" aria-labelledby="dr-ai-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-ai-heading">AI 解读生成与三节九段审校</h4>
          <p class="dr-section-sub">选择单通道直出或多模型协同审校生成草稿，人工核对后锁定当前数据版本。</p>
        </div>
        <button type="button" class="dr-btn" @click="emit('open-library')">
          病原资料库 ({{ animalKb.records.filter(r => r.active).length }})
        </button>
      </div>

      <BioTabs
        :model-value="aiChannel"
        :items="channelTabs"
        variant="pill"
        aria-label="AI 解读生成方式"
        @update:model-value="onSelectAiChannel"
      />

      <BioAlertBanner
        v-if="aiChannel === 'llm_api'"
        :tone="llmStatus && !llmStatus.configured ? 'warning' : 'info'"
        compact
      >
        <div style="display: flex; flex-direction: column; gap: 3px">
          <span>复用 Bio-Station 系统设置中的 API Key（DashScope OpenAI 兼容协议）直接生成结构化草稿。</span>
          <span v-if="llmStatus" style="font-size: 12px" data-testid="llm-status-hint">
            <template v-if="llmStatus.configured">
              当前模型：<code>{{ llmStatus.model }}</code> · API Key 已就绪
            </template>
            <template v-else>
              当前模型：<code>{{ llmStatus.model }}</code> · 尚未检测到系统 API Key，请先前往「系统设置 → AI 翻译配置」填写 DashScope API Key
            </template>
          </span>
        </div>
        <template #actions>
          <button type="button" class="dr-btn primary" :disabled="busy" @click="emit('llm-generate')">
            一键生成三节九段草稿
          </button>
        </template>
      </BioAlertBanner>

      <BioAlertBanner v-else-if="aiChannel === 'electron_window'" tone="info" compact>
        <div style="display: flex; flex-direction: column; gap: 8px">
          <div class="dr-bar-left" style="flex-wrap: wrap">
            <select v-model="selectedProviderId" class="dr-input" style="max-width: 220px" aria-label="选择 AI 平台">
              <option v-for="p in providers" :key="p.id" :value="p.id">{{ p.name }}</option>
            </select>
            <button
              type="button"
              class="dr-btn"
              :disabled="busy"
              data-testid="electron-open-login-btn"
              @click="emit('electron-open-login', selectedProviderId)"
            >
              打开登录窗口
            </button>
            <button type="button" class="dr-btn" :disabled="busy" @click="emit('electron-probe', selectedProviderId)">
              通信探针自检
            </button>
            <button type="button" class="dr-btn primary" :disabled="busy" @click="emit('electron-run', selectedProviderId)">
              在内置窗口生成并回传
            </button>
            <span v-if="probeState" style="font-size: 12px">{{ probeState.message }}</span>
          </div>
          <span style="font-size: 12px; color: #334155">
            首次使用先点击「打开登录窗口」登录对应官网；登录态按平台独立保留并与下方协同执行器共享。发送后自动等待回复稳定并回传草稿。
          </span>
        </div>
      </BioAlertBanner>

      <BioAlertBanner v-else-if="aiChannel === 'browser_extension'" tone="info" compact>
        <div class="dr-bar-left" style="flex-wrap: wrap">
          <a :href="extensionZipUrl()" class="dr-btn" download="biostation-ai-extension.zip">下载扩展 ZIP</a>
          <button type="button" class="dr-btn" :disabled="busy" @click="emit('pair-bridge')">获取/刷新配对码</button>
          <span v-if="pairingCode" style="font-size: 12px">配对码：<code>{{ pairingCode }}</code></span>
        </div>
      </BioAlertBanner>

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
            <div class="dr-bar-right" style="gap: 6px">
              <button
                v-if="collabRun.status === 'queued' || collabRun.status === 'running'"
                type="button"
                class="dr-btn sm danger-outline"
                data-testid="cancel-collab-btn"
                @click="emit('cancel-collab')"
              >
                取消任务
              </button>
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
          </div>
          <BioAlertBanner
            v-if="stoppedRunningProviders.length > 0"
            tone="warning"
            compact
            style="margin-top: 4px"
            data-testid="collab-worker-stopped-warn"
          >
            {{ stoppedRunningProviders.join('、') }} 执行器已停止，可点击下方「启动」继续或点击「取消任务」。
          </BioAlertBanner>
          <div v-for="st in collabRun.run.steps" :key="st.id" style="font-size: 12px">
            步骤 <strong>{{ st.id }}</strong> ({{ st.agent_id }})：{{ st.status }}
            <span v-if="st.error" style="color: #b91c1c"> · {{ st.error }}</span>
          </div>
          <div v-if="collabRun.status === 'failed' || collabRun.status === 'cancelled'" class="dr-bar-left" style="margin-top: 4px; flex-wrap: wrap">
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
        <BioTabs
          :model-value="knowledgeDraft.reference_mode === 'none' ? 'none' : 'cited'"
          :items="refModeTabs"
          variant="pill"
          size="sm"
          aria-label="引用参考资料模式"
          @update:model-value="onSelectRefMode"
        />
      </div>

      <div class="dr-field">
        <label for="dr-k-interp">4.1 检出菌解读（重点检出解读 / 常见风险与影响 / 样本情况说明）</label>
        <textarea id="dr-k-interp" v-model="knowledgeDraft.interpretation" class="dr-textarea" style="min-height: 112px" />
      </div>
      <div class="dr-field">
        <label for="dr-k-limit">4.2 方法局限说明（16S 鉴定局限 / 数量与对比说明 / 质控情况说明）</label>
        <textarea id="dr-k-limit" v-model="knowledgeDraft.limitations" class="dr-textarea" style="min-height: 112px" />
      </div>
      <div class="dr-field">
        <label for="dr-k-rec">4.3 下一步建议（建议优先核查 / 建议补充检查 / 结果参考提醒）</label>
        <textarea id="dr-k-rec" v-model="knowledgeDraft.recommendations" class="dr-textarea" style="min-height: 112px" />
      </div>

      <div
        v-if="knowledgeDraft.reference_mode !== 'none'"
        class="dr-subpanel"
        data-testid="ai-references-panel"
      >
        <h4>参考资料与双核对（1-4 条）</h4>
        <BioEmptyState
          v-if="knowledgeDraft.references.length === 0"
          title="尚未添加参考资料"
          description="可在下方新增或切换为「不引用参考资料」。"
          :compact="true"
          icon="document"
        />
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
  </div>
</template>
