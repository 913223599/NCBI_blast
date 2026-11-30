import { getBridge } from '../../bridge'
import type {
  ImportStrainApiResponse,
  ImportStrainNcbiPayload,
  ImportStrainTextPayload,
} from '../../bridge/domains/settingsAndStrain'
import { createLogger } from '../../utils/logger'
import type { ImportTask, StrainRecord } from './types'
import type { StrainState } from './state'

const logger = createLogger('StrainImport')

export interface StrainImportActionResult {
  success: boolean
  count: number
  records: StrainRecord[]
  error?: string
}

export function useImportActions(
  state: StrainState,
  refreshDatabase?: () => Promise<void>
) {
  const { files, importTasks, activeTaskId, inputMode, importText } = state

  function addFile(file: string) {
    if (!files.value.includes(file)) {
      files.value.push(file)
    }
  }

  function addFiles(newFiles: string[]) {
    newFiles.forEach(f => addFile(f))
  }

  function removeFile(file: string) {
    files.value = files.value.filter((f: string) => f !== file)
  }

  function clearFiles() {
    files.value = []
  }

  function addTask(task: ImportTask) {
    importTasks.value = [task, ...importTasks.value]
    activeTaskId.value = task.taskId
  }

  function updateTaskStatus(taskId: string, updates: Partial<ImportTask>) {
    importTasks.value = importTasks.value.map((t: ImportTask) => 
      t.taskId === taskId ? { ...t, ...updates } : t
    )
  }

  function removeTask(taskId: string) {
    importTasks.value = importTasks.value.filter((t: ImportTask) => t.taskId !== taskId)
    if (activeTaskId.value === taskId) {
      activeTaskId.value = importTasks.value[0]?.taskId || null
    }
  }

  function switchInputMode(mode: 'file' | 'text' | 'ncbi') {
    inputMode.value = mode
  }

  function clearImportInput() {
    importText.value = ''
  }

  async function importStrainText(payload: ImportStrainTextPayload): Promise<StrainImportActionResult> {
    try {
      const bridge = getBridge()
      if (typeof bridge.importStrainText !== 'function') {
        return { success: false, count: 0, records: [], error: '文本导入桥接接口未就绪' }
      }
      const res: ImportStrainApiResponse = await bridge.importStrainText(payload)
      if (res && res.success) {
        if (refreshDatabase) {
          await refreshDatabase()
        }
        return {
          success: true,
          count: res.count ?? res.records?.length ?? 0,
          records: res.records || [],
        }
      }
      const errMsg = res?.detail || res?.error || '文本序列导入失败'
      logger.warn('文本导入返回失败:', errMsg)
      return { success: false, count: 0, records: [], error: errMsg }
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : String(err)
      logger.error('文本序列导入异常:', err)
      return { success: false, count: 0, records: [], error: errMsg }
    }
  }

  async function importStrainNcbi(payload: ImportStrainNcbiPayload): Promise<StrainImportActionResult> {
    try {
      const bridge = getBridge()
      if (typeof bridge.importStrainNcbi !== 'function') {
        return { success: false, count: 0, records: [], error: 'NCBI 导入桥接接口未就绪' }
      }
      const res: ImportStrainApiResponse = await bridge.importStrainNcbi(payload)
      if (res && res.success) {
        if (refreshDatabase) {
          await refreshDatabase()
        }
        const importedRecords = res.records || (res.record ? [res.record] : [])
        return {
          success: true,
          count: res.count ?? importedRecords.length,
          records: importedRecords,
        }
      }
      const errMsg = res?.detail || res?.error || 'NCBI 下载导入失败'
      logger.warn('NCBI 导入返回失败:', errMsg)
      return { success: false, count: 0, records: [], error: errMsg }
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : String(err)
      logger.error('NCBI 导入异常:', err)
      return { success: false, count: 0, records: [], error: errMsg }
    }
  }

  return {
    addFile,
    addFiles,
    removeFile,
    clearFiles,
    addTask,
    updateTaskStatus,
    removeTask,
    clearTasks() {
      importTasks.value = []
    },
    switchInputMode,
    clearImportInput,
    importStrainText,
    importStrainNcbi,
  }
}
