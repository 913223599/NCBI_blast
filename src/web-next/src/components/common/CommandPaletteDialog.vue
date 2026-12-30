<script setup lang="ts">
/**
 * CommandPaletteDialog - 全局 Ctrl+K 命令与导航面板
 * 遵循 Modern Web Guidance `dialog` 与 `ime-safe-enter-submit` 准则：
 * - 原生 <dialog> + showModal() + closedby="any" + pointerdown/pointerup 回退
 * - 关闭时立即重置 dialog.returnValue = ''
 * - 上下方向键选择、Enter 执行时严格守卫中文输入法组字状态
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { safeCloseDialog, safeShowModal } from '../../utils/dialogHelper'
import { shouldSubmitOnEnter } from '../../utils/ime'
import { useI18n } from '../../locales'
import { useTaskCenterStore } from '../../stores/taskCenter'

export type PaletteAction = 'citations' | 'toggle-locale' | 'probe-health' | 'open-task-center'

export interface PaletteCommand {
  id: string
  label: string
  group: string
  keywords: string
  shortcut?: string
  route?: string
  action?: PaletteAction
}

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  (e: 'update:open', val: boolean): void
  (e: 'navigate', route: string, title: string): void
  (e: 'action', action: PaletteAction): void
}>()

const { t } = useI18n()
const activePinia = getActivePinia()
const taskCenter = activePinia ? useTaskCenterStore(activePinia) : null
const dialogRef = ref<HTMLDialogElement | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)
const query = ref('')
const activeIndex = ref(0)
let pressedOutside = false

const commands = computed<PaletteCommand[]>(() => {
  const taskItems: PaletteCommand[] = (taskCenter?.tasks ?? []).map((task) => ({
    id: `task-${task.uid}`,
    label: `${task.engineLabel}: ${task.name} (${task.progress}%)`,
    group: t('palette.group_tasks'),
    keywords: `${task.name} ${task.engineLabel} ${task.engine} ${task.stageText} ${task.status} task 任务`,
    route: task.routePath,
  }))

  return [
    ...taskItems,
    // 主路由工作台
    { id: 'nav-dashboard', label: t('palette.cmd_dashboard'), group: t('palette.group_modules'), keywords: 'dashboard home 首页 概览 工作台', route: '/' },
    { id: 'nav-blast', label: t('palette.cmd_blast'), group: t('palette.group_modules'), keywords: 'blast 16s sequence alignment 比对 序列 鉴定', route: '/sequence/blast' },
    { id: 'nav-assembly', label: t('palette.cmd_assembly'), group: t('palette.group_modules'), keywords: 'assembly ngcs genome 拼接 组装 fastq', route: '/genome/assembly' },
    { id: 'nav-analysis', label: t('palette.cmd_analysis'), group: t('palette.group_modules'), keywords: 'analysis hub workbench 分析 工作台', route: '/analysis' },
    { id: 'nav-phylo', label: t('palette.cmd_phylo'), group: t('palette.group_modules'), keywords: 'phylo tree comparative iqtree mafft 进化树 系统发育', route: '/comparative/phylo' },
    { id: 'nav-tree', label: t('palette.cmd_tree'), group: t('palette.group_modules'), keywords: 'figure studio publication plot 科研绘图 工坊', route: '/studio' },
    { id: 'nav-strain', label: t('palette.cmd_strain'), group: t('palette.group_modules'), keywords: 'strain freezer 3d biobank 菌种 冰箱', route: '/strain' },
    { id: 'nav-other', label: t('palette.cmd_other'), group: t('palette.group_modules'), keywords: 'automation pipeline 自动化 流水线', route: '/automation' },
    { id: 'nav-help', label: t('palette.cmd_help'), group: t('palette.group_modules'), keywords: 'help docs manual 帮助 手册', route: '/help' },
    { id: 'nav-settings', label: t('palette.cmd_settings'), group: t('palette.group_modules'), keywords: 'settings config update lan 设置 配置 更新', route: '/settings' },

    // Analysis 6 个二级子工具
    { id: 'sub-sanger', label: t('analysis.tool.sanger_trace.title'), group: t('palette.group_analysis_tools'), keywords: 'sanger ab1 chromatogram snv indel 测序 峰图 突变', route: '/sequence/sanger' },
    { id: 'sub-annotation', label: t('analysis.tool.annotation.title'), group: t('palette.group_analysis_tools'), keywords: 'annotation prokka pharokka cds trna 注释 功能注释', route: '/genome/annotation' },
    { id: 'sub-phage-discovery', label: t('analysis.tool.phage_discovery.title'), group: t('palette.group_analysis_tools'), keywords: 'prophage phage discovery scan 前噬菌体 发现 扫描', route: '/genome/phage-discovery' },
    { id: 'sub-phage-structure', label: t('analysis.tool.phage_structure.title'), group: t('palette.group_analysis_tools'), keywords: 'phage structure tail morphotype virfam tmp 噬菌体 结构 尾型', route: '/genome/phage-structure' },
    { id: 'sub-pan-genomics', label: t('analysis.tool.pan_genomics.title'), group: t('palette.group_analysis_tools'), keywords: 'pangenome pan genomics core accessory 泛基因组 比较', route: '/comparative/pan-genomics' },
    { id: 'sub-synteny', label: t('analysis.tool.synteny.title'), group: t('palette.group_analysis_tools'), keywords: 'synteny collinearity inversion dotplot blastn assembly 共线性 倒位 易位 点阵图 拼接比较', route: '/comparative/synteny' },
    { id: 'sub-viewer', label: t('analysis.tool.viewer.title'), group: t('palette.group_analysis_tools'), keywords: 'genome viewer genbank gff3 map 图谱 浏览器 可视化', route: '/genome/viewer' },

    // FigureStudio 7 个二级子工具
    { id: 'sub-studio-phylo', label: t('studio.tool.phylo_tree.title'), group: t('palette.group_studio_tools'), keywords: 'phylo tree circular multi-ring itol terl 进化树 多环', route: '/studio/phylo-tree' },
    { id: 'sub-studio-viridic', label: t('studio.tool.viridic_heatmap.title'), group: t('palette.group_studio_tools'), keywords: 'viridic ani heatmap similarity 热图 相似性', route: '/studio/viridic' },
    { id: 'sub-studio-genome-map', label: t('studio.tool.genome_map.title'), group: t('palette.group_studio_tools'), keywords: 'cgview proksee circular map gc skew 圈图', route: '/studio/genome-map' },
    { id: 'sub-studio-synteny', label: t('studio.tool.synteny_ribbon.title'), group: t('palette.group_studio_tools'), keywords: 'synteny ribbon lovis4u clinker 共线性 丝带图', route: '/studio/synteny' },
    { id: 'sub-studio-diversity', label: t('studio.tool.diversity_window.title'), group: t('palette.group_studio_tools'), keywords: 'diversity pi sliding window hotspot 多样性 热点图', route: '/studio/diversity' },
    { id: 'sub-studio-gene-network', label: t('studio.tool.gene_network.title'), group: t('palette.group_studio_tools'), keywords: 'gene network vcontact2 waffle 基因共享网络 华夫格', route: '/studio/gene-network' },
    { id: 'sub-studio-host-matrix', label: t('studio.tool.host_matrix.title'), group: t('palette.group_studio_tools'), keywords: 'host matrix eop depocatalog 宿主谱 矩阵', route: '/studio/host-matrix' },

    // Strain 6 个二级子模块
    { id: 'sub-strain-storage', label: t('strain.tool.storage.title'), group: t('palette.group_strain_tools'), keywords: 'freezer storage box topology 冰箱 保藏 冻存盒 拓扑', route: '/strain/storage' },
    { id: 'sub-strain-catalog', label: t('strain.tool.catalog.title'), group: t('palette.group_strain_tools'), keywords: 'strain catalog table import ncbi fasta 台账 列表 入库', route: '/strain/catalog' },
    { id: 'sub-strain-matching', label: t('strain.tool.matching.title'), group: t('palette.group_strain_tools'), keywords: 'matching host range eop spot od600 cocktail 配型谱 宿主谱 噬菌体', route: '/strain/matching' },
    { id: 'sub-strain-connectors', label: t('strain.tool.connectors.title'), group: t('palette.group_strain_tools'), keywords: 'tencent docs feishu connector plugin sync 腾讯文档 飞书 在线文档 插件', route: '/strain/connectors' },
    { id: 'sub-strain-analytics', label: t('strain.tool.analytics.title'), group: t('palette.group_strain_tools'), keywords: 'strain analytics stats coverage 统计 看板 覆盖率', route: '/strain/analytics' },
    { id: 'sub-strain-taxonomy', label: t('strain.tool.taxonomy.title'), group: t('palette.group_strain_tools'), keywords: 'genus rules coding taxonomy preservation 属码 编码 保藏 规则 分类', route: '/strain/taxonomy' },

    // OtherTools 3 个二级子工具
    { id: 'sub-auto-mail', label: t('other.tool.mail_pipeline.title'), group: t('palette.group_automation_tools'), keywords: 'mail imap smtp word report 邮件 自动 注释 报告', route: '/automation/mail' },
    { id: 'sub-auto-sangon', label: t('other.tool.sangon_16s.title'), group: t('palette.group_automation_tools'), keywords: 'sangon 16s csv blast 生工 测序', route: '/automation/sangon-16s' },
    { id: 'sub-auto-report', label: t('other.tool.detection_report.title'), group: t('palette.group_automation_tools'), keywords: 'detection report docx html pathogen ai 检测报告 复核 病原 报告', route: '/automation/detection-report' },

    // 快捷动作
    { id: 'act-citations', label: t('palette.cmd_citations'), group: t('palette.group_actions'), keywords: 'citation bibtex reference doi 引文 文献', action: 'citations' },
    { id: 'act-tasks', label: t('palette.cmd_tasks'), group: t('palette.group_actions'), keywords: 'task center drawer queue 任务中心 队列 抽屉', action: 'open-task-center' },
    { id: 'act-locale', label: t('palette.cmd_locale'), group: t('palette.group_actions'), keywords: 'locale language zh en 语言 中英文', action: 'toggle-locale' },
    { id: 'act-health', label: t('palette.cmd_health'), group: t('palette.group_actions'), keywords: 'health ping cpu gpu metrics 检测 健康', action: 'probe-health' },
  ]
})

const filteredCommands = computed<PaletteCommand[]>(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return commands.value

  const scored: Array<{ cmd: PaletteCommand; score: number; order: number }> = []
  commands.value.forEach((cmd, index) => {
    const labelLower = cmd.label.toLowerCase()
    const groupLower = cmd.group.toLowerCase()
    const keywordsLower = cmd.keywords.toLowerCase()

    if (labelLower.startsWith(q)) {
      scored.push({ cmd, score: 0, order: index })
    } else if (labelLower.includes(q)) {
      scored.push({ cmd, score: 1, order: index })
    } else if (keywordsLower.includes(q) || groupLower.includes(q)) {
      scored.push({ cmd, score: 2, order: index })
    }
  })

  scored.sort((a, b) => a.score - b.score || a.order - b.order)
  return scored.map((entry) => entry.cmd)
})

watch(filteredCommands, () => {
  activeIndex.value = 0
})

function closeDialog(): void {
  const dialog = dialogRef.value
  if (dialog && typeof dialog.close === 'function' && dialog.open) {
    safeCloseDialog(dialog, 'close')
  } else {
    safeCloseDialog(dialog, 'close')
    handleDialogClose()
  }
}

function handleDialogClose(): void {
  const dialog = dialogRef.value
  if (dialog) {
    dialog.returnValue = ''
  }
  query.value = ''
  activeIndex.value = 0
  emit('update:open', false)
}

function executeCommand(cmd: PaletteCommand): void {
  closeDialog()
  if (cmd.route) {
    emit('navigate', cmd.route, cmd.label)
  } else if (cmd.action) {
    emit('action', cmd.action)
  }
}

function handleInputKeydown(event: KeyboardEvent): void {
  const total = filteredCommands.value.length
  if (event.key === 'ArrowDown' && total > 0) {
    event.preventDefault()
    activeIndex.value = (activeIndex.value + 1) % total
    return
  }
  if (event.key === 'ArrowUp' && total > 0) {
    event.preventDefault()
    activeIndex.value = (activeIndex.value - 1 + total) % total
    return
  }
  if (shouldSubmitOnEnter(event) && total > 0) {
    event.preventDefault()
    const target = filteredCommands.value[activeIndex.value] ?? filteredCommands.value[0]
    if (target) executeCommand(target)
  }
}

function isPointerOutside(event: PointerEvent, dialog: HTMLDialogElement): boolean {
  const rect = dialog.getBoundingClientRect()
  return (
    event.clientX < rect.left ||
    event.clientX > rect.right ||
    event.clientY < rect.top ||
    event.clientY > rect.bottom
  )
}

function handlePointerDown(event: PointerEvent): void {
  const dialog = dialogRef.value
  if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return
  pressedOutside = isPointerOutside(event, dialog)
}

function handlePointerUp(event: PointerEvent): void {
  const dialog = dialogRef.value
  if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return
  if (pressedOutside && isPointerOutside(event, dialog)) {
    closeDialog()
  }
  pressedOutside = false
}

watch(
  () => props.open,
  async (val) => {
    await nextTick()
    const dialog = dialogRef.value
    if (!dialog) return
    if (val) {
      if (safeShowModal(dialog)) {
        searchInputRef.value?.focus()
      }
    } else {
      safeCloseDialog(dialog, 'close')
    }
  }
)

onMounted(() => {
  const dialog = dialogRef.value
  if (!dialog) return
  dialog.addEventListener('pointerdown', handlePointerDown)
  dialog.addEventListener('pointerup', handlePointerUp)
  if (props.open && safeShowModal(dialog)) {
    searchInputRef.value?.focus()
  }
})

onUnmounted(() => {
  const dialog = dialogRef.value
  if (!dialog) return
  dialog.removeEventListener('pointerdown', handlePointerDown)
  dialog.removeEventListener('pointerup', handlePointerUp)
})
</script>

<template>
  <dialog
    ref="dialogRef"
    class="command-palette-dialog"
    closedby="any"
    aria-labelledby="command-palette-title"
    @close="handleDialogClose"
  >
    <div class="palette-shell">
      <div class="palette-input-row">
        <span id="command-palette-title" class="sr-only">{{ t('palette.title') }}</span>
        <svg class="palette-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <input
          ref="searchInputRef"
          v-model="query"
          type="search"
          class="palette-input"
          :placeholder="t('palette.placeholder')"
          :aria-label="t('palette.search_aria')"
          @keydown="handleInputKeydown"
        />
        <kbd class="esc-hint">ESC</kbd>
      </div>

      <div class="palette-list" role="listbox" :aria-label="t('palette.list_aria')">
        <div v-if="filteredCommands.length === 0" class="palette-empty">
          {{ t('palette.empty') }}
        </div>
        <button
          v-for="(cmd, idx) in filteredCommands"
          :key="cmd.id"
          type="button"
          class="palette-item"
          :class="{ active: idx === activeIndex }"
          @mouseenter="activeIndex = idx"
          @click="executeCommand(cmd)"
        >
          <span class="palette-item-label">{{ cmd.label }}</span>
          <span class="palette-item-group">{{ cmd.group }}</span>
        </button>
      </div>

      <footer class="palette-footer">
        <span>{{ t('palette.footer_nav') }}</span>
        <span>{{ t('palette.footer_enter') }}</span>
        <span>{{ t('palette.footer_shortcut') }}</span>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
}

.command-palette-dialog {
  padding: 0;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  color: var(--text-primary);
  width: min(580px, calc(100vw - 32px));
  max-height: 70vh;
  margin: 12vh auto auto;
  box-shadow: var(--shadow-lg);
  overflow: hidden;
}

.command-palette-dialog:modal {
  overscroll-behavior: contain;
}

.command-palette-dialog::backdrop {
  background: rgba(15, 23, 42, 0.42);
  overflow: hidden;
  overscroll-behavior: contain;
}

.palette-shell {
  display: flex;
  flex-direction: column;
  max-height: 70vh;
}

.palette-input-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border-color);
}

.palette-icon {
  color: var(--text-muted);
  flex-shrink: 0;
}

.palette-input {
  flex: 1;
  border: none;
  background: transparent;
  font-size: 0.92rem;
  color: var(--text-primary);
  outline: none;
}

.esc-hint {
  font-size: 0.7rem;
  font-weight: 600;
  color: var(--text-muted);
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  border-radius: 4px;
  padding: 2px 6px;
}

.palette-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.palette-empty {
  text-align: center;
  color: var(--text-muted);
  padding: 28px 0;
  font-size: 0.85rem;
}

.palette-item {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 9px 12px;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-primary);
  text-align: left;
  font-size: 0.86rem;
}

.palette-item.active,
.palette-item:hover {
  background: var(--accent-blue-soft);
  color: var(--accent-blue-hover);
}

.palette-item-label {
  font-weight: 500;
}

.palette-item-group {
  font-size: 0.72rem;
  color: var(--text-muted);
  background: var(--bg-subtle);
  padding: 2px 8px;
  border-radius: 999px;
  flex-shrink: 0;
}

.palette-footer {
  padding: 8px 16px;
  border-top: 1px solid var(--border-color);
  background: var(--bg-surface);
  display: flex;
  gap: 16px;
  font-size: 0.72rem;
  color: var(--text-muted);
}
</style>
