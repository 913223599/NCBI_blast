<script setup lang="ts">
/**
 * SyncConflictDialog - 在线表格三方同步冲突对比与处置弹窗
 * 支持两种场景：
 * 1. strain_push: 推送菌株台账遇同列双向修改或缺少基线，展示三方值对比并支持跳过冲突/强覆/取消
 * 2. pull_conflict: 拉取合并时检测到本地未推送修改与远端冲突，保留本地值并支持跳转向导处理
 */
import { computed } from 'vue'
import type {
  StrainPushConflictItem,
  SyncConflictDetailItem,
} from '../../../../../bridge/domains/biobankConnectors'
import { BioAlertBanner, BioDialog, BioStatusBadge } from '../../../../../components/ui'

export type SyncConflictDialogMode = 'strain_push' | 'pull_conflict'

const props = withDefaults(
  defineProps<{
    open: boolean
    mode: SyncConflictDialogMode
    connectorName: string
    message?: string
    conflicts: SyncConflictDetailItem[]
    remoteNewerSkipped?: StrainPushConflictItem[]
    safePushCount?: number
    preservedLocalCount?: number
    busy?: boolean
  }>(),
  {
    message: '',
    remoteNewerSkipped: () => [],
    safePushCount: 0,
    preservedLocalCount: 0,
    busy: false,
  }
)

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'skip-conflicts'): void
  (e: 'force-overwrite'): void
  (e: 'open-wizard'): void
}>()

const dialogTitle = computed(() =>
  props.mode === 'strain_push'
    ? '推送台账前检测到远端冲突'
    : '拉取同步已保护本地未推送冲突'
)

const dialogSubtitle = computed(() =>
  props.connectorName ? `数据源：${props.connectorName}` : '在线表格协同防覆盖保护'
)

const isAssayConflictList = computed(() =>
  props.conflicts.length > 0 &&
  props.conflicts.every((item) => Boolean(item.phage_name || item.host_name) && !item.sample_code)
)

function formatValue(val: unknown): string {
  if (val === null || val === undefined || String(val).trim() === '') return '（空）'
  return String(val)
}

function formatReasonLabel(reason?: string): string {
  if (reason === 'both_modified') return '本地与远端同时改写'
  if (reason === 'no_baseline_mismatch') return '缺少上次基线且远端已有值'
  if (reason === 'local_unsynced_assay') return '本地有未推送读数修改'
  if (reason === 'remote_newer') return '远端他人有新改动'
  return '存在版本差异'
}

function formatAssayReading(grade?: string, score?: string | number | null): string {
  const parts: string[] = []
  if (grade && String(grade).trim()) parts.push(String(grade).trim())
  if (score !== null && score !== undefined && String(score).trim() !== '') {
    parts.push(`评分 ${score}`)
  }
  return parts.length > 0 ? parts.join(' / ') : '（空）'
}
</script>

<template>
  <BioDialog
    :open="open"
    size="xl"
    :title="dialogTitle"
    :subtitle="dialogSubtitle"
    dialog-test-id="sync-conflict-dialog"
    @close="emit('close')"
  >
    <div class="conflict-dialog-body">
      <BioAlertBanner
        tone="warning"
        :title="mode === 'strain_push' ? '已暂停写入，避免覆盖他人线上修改' : '已自动保留本地值，未推进远端基线'"
        :message="
          message ||
          (mode === 'strain_push'
            ? `发现 ${conflicts.length} 处字段存在双向改写或基线缺失，请选择后续处理方式。`
            : `智能合并保留了 ${Math.max(conflicts.length, preservedLocalCount)} 处本地未推送修改，请按需在向导中选择覆盖或保持本地。`)
        "
      />

      <BioAlertBanner
        v-if="mode === 'strain_push' && remoteNewerSkipped.length > 0"
        tone="info"
        compact
        :message="`另有 ${remoteNewerSkipped.length} 处字段仅在远端被他人修改（本地未改动），本次推送会自动跳过保留，不会覆盖他人内容；推送后建议点「立即检查并同步」拉回最新值。`"
      />

      <div
        v-if="conflicts.length > 0"
        class="conflict-table-wrap"
        tabindex="0"
        role="region"
        aria-label="同步冲突字段明细"
      >
        <table class="conflict-table">
          <thead>
            <tr v-if="isAssayConflictList">
              <th scope="col">噬菌体 × 宿主菌</th>
              <th scope="col">本地未推送读数</th>
              <th scope="col">远端在线读数</th>
              <th scope="col">冲突原因</th>
            </tr>
            <tr v-else>
              <th scope="col">菌株编号</th>
              <th scope="col">工作表 / 行</th>
              <th scope="col">冲突字段</th>
              <th scope="col">上次同步值</th>
              <th scope="col">本地当前值</th>
              <th scope="col">远端在线值</th>
              <th scope="col">原因</th>
            </tr>
          </thead>
          <tbody>
            <template v-if="isAssayConflictList">
              <tr v-for="(item, idx) in conflicts" :key="`assay-${idx}`">
                <td class="cell-code">{{ item.phage_name || '-' }} × {{ item.host_name || '-' }}</td>
                <td class="cell-local">{{ formatAssayReading(item.local_grade, item.local_score) }}</td>
                <td class="cell-remote">{{ formatAssayReading(item.remote_grade, item.remote_score) }}</td>
                <td>
                  <BioStatusBadge status="warning" :label="formatReasonLabel(item.reason)" size="xs" />
                </td>
              </tr>
            </template>
            <template v-else>
              <tr v-for="(item, idx) in conflicts" :key="`strain-${item.sample_code}-${item.field}-${idx}`">
                <td class="cell-code">{{ item.sample_code || '-' }}</td>
                <td>
                  <template v-if="item.sheet_name">
                    {{ item.sheet_name }}{{ item.excel_row ? ` #${item.excel_row}` : '' }}
                  </template>
                  <template v-else>-</template>
                </td>
                <td class="cell-field">{{ item.field || '-' }}</td>
                <td class="cell-muted">{{ formatValue(item.baseline) }}</td>
                <td class="cell-local">{{ formatValue(item.local) }}</td>
                <td class="cell-remote">{{ formatValue(item.remote) }}</td>
                <td>
                  <BioStatusBadge status="warning" :label="formatReasonLabel(item.reason)" size="xs" />
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>

      <details v-if="mode === 'strain_push' && remoteNewerSkipped.length > 0" class="skipped-details">
        <summary>查看将自动保留的远端他人修改（{{ remoteNewerSkipped.length }} 处）</summary>
        <div
          class="conflict-table-wrap skipped-table-wrap"
          tabindex="0"
          role="region"
          aria-label="自动保留的远端他人修改"
        >
          <table class="conflict-table">
            <thead>
              <tr>
                <th scope="col">菌株编号</th>
                <th scope="col">冲突字段</th>
                <th scope="col">上次同步值</th>
                <th scope="col">本地值（未改）</th>
                <th scope="col">远端他人新值（自动保留）</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="(item, idx) in remoteNewerSkipped"
                :key="`remote-newer-${item.sample_code}-${item.field}-${idx}`"
              >
                <td class="cell-code">{{ item.sample_code }}</td>
                <td class="cell-field">{{ item.field }}</td>
                <td class="cell-muted">{{ formatValue(item.baseline) }}</td>
                <td>{{ formatValue(item.local) }}</td>
                <td class="cell-remote">{{ formatValue(item.remote) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </details>
    </div>

    <template #footer>
      <div class="conflict-dialog-footer">
        <template v-if="mode === 'strain_push'">
          <button
            type="button"
            class="wb-btn-outline"
            :disabled="busy"
            @click="emit('close')"
          >
            取消（先去拉取同步）
          </button>
          <button
            v-if="safePushCount > 0"
            type="button"
            class="wb-btn-primary"
            :disabled="busy"
            data-testid="conflict-skip-push-btn"
            @click="emit('skip-conflicts')"
          >
            {{ busy ? '推送中...' : `仅推送无冲突项（${safePushCount} 处）` }}
          </button>
          <button
            type="button"
            class="wb-btn-outline danger"
            :disabled="busy"
            data-testid="conflict-force-push-btn"
            @click="emit('force-overwrite')"
          >
            {{ busy ? '推送中...' : '仍以本地覆盖冲突项' }}
          </button>
        </template>
        <template v-else>
          <button
            type="button"
            class="wb-btn-outline"
            @click="emit('close')"
          >
            关闭（保持本地现状）
          </button>
          <button
            type="button"
            class="wb-btn-primary"
            data-testid="conflict-open-wizard-btn"
            @click="emit('open-wizard')"
          >
            打开向导同步处理
          </button>
        </template>
      </div>
    </template>
  </BioDialog>
</template>

<style scoped>
.conflict-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.conflict-table-wrap {
  max-height: 320px;
  overflow: auto;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-card);
}

.conflict-table-wrap:focus-visible {
  outline: 2px solid var(--accent-blue);
  outline-offset: 2px;
}

.conflict-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
  color: var(--text-primary);
}

.conflict-table th,
.conflict-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border-light);
  text-align: left;
  vertical-align: top;
}

.conflict-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-weight: 600;
  white-space: nowrap;
}

.cell-code {
  font-family: var(--font-mono);
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
}

.cell-field {
  font-weight: 600;
  white-space: nowrap;
}

.cell-muted {
  color: var(--text-muted);
}

.cell-local {
  color: var(--tone-info-fg);
  background: var(--tone-info-bg);
  font-weight: 600;
}

.cell-remote {
  color: var(--tone-warning-fg);
  background: var(--tone-warning-bg);
  font-weight: 600;
}

.skipped-details {
  font-size: 0.8rem;
  color: var(--text-secondary);
}

.skipped-details summary {
  cursor: pointer;
  font-weight: 600;
  padding: 4px 0;
  color: var(--text-primary);
}

.skipped-table-wrap {
  margin-top: 8px;
  max-height: 200px;
}

.conflict-dialog-footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}
</style>
