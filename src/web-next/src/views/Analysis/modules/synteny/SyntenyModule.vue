<script setup lang="ts">
/**
 * SyntenyModule - 基因组共线性比较分析工作台主组件
 * 依托 AnalysisWorkbenchShell (layoutMode="sticky") 提供历史侧栏 + 多源配置 + 异步队列 + 交互式共线性视图。
 */
import AnalysisWorkbenchShell from '../../../../components/workbench/AnalysisWorkbenchShell.vue'
import { useSynteny } from './composables/useSynteny'
import SyntenyHistoryPanel from './components/SyntenyHistoryPanel.vue'
import SyntenySetup from './components/SyntenySetup.vue'
import SyntenyQueueCard from './components/SyntenyQueueCard.vue'
import SyntenyProgress from './components/SyntenyProgress.vue'
import SyntenyResults from './components/SyntenyResults.vue'

const {
  sources,
  isSourcesLoading,
  historyTasks,
  isHistoryLoading,
  queueStatus,
  activeTaskId,
  currentTask,
  currentResult,
  isResultLoading,
  isSubmitting,
  error,
  viewState,
  draftGenomes,
  draftTaskName,
  draftParams,
  draftParamsVersion,
  pendingBusNotice,
  fetchSources,
  fetchHistory,
  selectTask,
  startNewAnalysis,
  reuseTaskConfig,
  submitAnalysis,
  cancelTask,
  renameTask,
  deleteTask,
  pauseQueue,
  resumeQueue,
  downloadExport,
  downloadReorderedFasta,
  sendToFigureStudio,
  extractAndSendToBlast,
} = useSynteny()
</script>

<template>
  <AnalysisWorkbenchShell
    layout-mode="sticky"
    :compact="true"
    sidebar-title="共线性历史"
    :sidebar-width="268"
    :queue-count="queueStatus.waiting_count || 0"
    :queue-count-text="`排队中 ${queueStatus.waiting_count || 0}`"
    new-button-label="新建比较"
    new-button-title="新建基因组共线性比较任务"
    workspace-aria-label="基因组共线性分析工作区"
    :error="error"
    :view-state="viewState"
    :state-key="currentTask?.task_id || ''"
    @new-task="startNewAnalysis()"
  >
    <template #sidebar>
      <SyntenyHistoryPanel
        :tasks="historyTasks"
        :active-id="activeTaskId"
        :is-loading="isHistoryLoading"
        @select="selectTask"
        @rename="renameTask"
        @reuse="reuseTaskConfig"
        @delete="deleteTask"
        @cancel="cancelTask"
        @refresh="fetchHistory(false)"
      />
    </template>

    <template #setup>
      <SyntenySetup
        :sources="sources"
        :is-sources-loading="isSourcesLoading"
        :is-submitting="isSubmitting"
        :selected-genomes="draftGenomes"
        :task-name="draftTaskName"
        :preset-params="draftParams"
        :preset-version="draftParamsVersion"
        :handoff-notice="pendingBusNotice"
        @update:selected-genomes="draftGenomes = $event"
        @update:task-name="draftTaskName = $event"
        @refresh-sources="fetchSources"
        @submit="submitAnalysis"
      />
    </template>

    <template #queued>
      <SyntenyQueueCard
        v-if="currentTask"
        :task="currentTask"
        :queue-status="queueStatus"
        @cancel="cancelTask(currentTask.task_id)"
        @pause="pauseQueue"
        @resume="resumeQueue"
        @new-task="startNewAnalysis()"
      />
    </template>

    <template #running>
      <SyntenyProgress
        v-if="currentTask"
        :task="currentTask"
        @cancel="cancelTask(currentTask.task_id)"
      />
    </template>

    <template #failed>
      <div v-if="currentTask" class="syn-failed-card">
        <h3>{{ currentTask.task_name }} ({{ currentTask.status === 'cancelled' ? '已取消' : '分析失败' }})</h3>
        <p>{{ currentTask.error_msg || currentTask.current_step || '任务未能完成，请检查输入序列或调整阈值后重试。' }}</p>
        <div class="failed-btns">
          <button type="button" class="btn-pri" @click="reuseTaskConfig(currentTask)">载入参数重试</button>
          <button type="button" class="btn-sec" @click="startNewAnalysis()">新建比较</button>
        </div>
      </div>
    </template>

    <template #results>
      <div v-if="isResultLoading" class="loading-box">正在加载共线性分析结果...</div>
      <SyntenyResults
        v-else-if="currentResult"
        :result="currentResult"
        @send-studio="sendToFigureStudio(currentResult)"
        @export-tsv="downloadExport(currentResult.task_id, 'tsv')"
        @export-paf="downloadExport(currentResult.task_id, 'paf')"
        @download-reordered="(gid, lbl) => downloadReorderedFasta(currentResult!.task_id, gid, lbl)"
        @extract-region="
          (p) =>
            extractAndSendToBlast(
              currentResult!.task_id,
              p.genomeId,
              p.label,
              p.start,
              p.end,
              p.contigId
            )
        "
      />
    </template>
  </AnalysisWorkbenchShell>
</template>

<style scoped>
.syn-failed-card {
  background: #fff;
  border: 1px solid #fecaca;
  border-radius: 10px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.syn-failed-card h3 {
  margin: 0;
  font-size: 15px;
  color: #991b1b;
}
.syn-failed-card p {
  margin: 0;
  font-size: 13px;
  color: #7f1d1d;
}
.failed-btns {
  display: flex;
  gap: 8px;
}
.btn-pri,
.btn-sec {
  height: 32px;
  padding: 0 12px;
  border-radius: 6px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}
.btn-pri { border: none; background: #2563eb; color: #fff; }
.btn-sec { border: 1px solid #cbd5e1; background: #fff; color: #334155; }
.loading-box {
  padding: 40px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
}
</style>
