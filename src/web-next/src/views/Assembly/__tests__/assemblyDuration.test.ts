import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import AssemblyResults from '../components/AssemblyResults.vue'
import { useAssembly } from '../composables/useAssembly'
import type { AssemblyResultData, AssemblyTaskItem } from '../types'

const wsListeners: Array<(eventType: string, data: unknown) => void> = []
const apiGetMock = vi.fn()
const apiPostMock = vi.fn()
const apiDeleteMock = vi.fn()

vi.mock('../../../bridge/electron-bridge', () => ({
  API_BASE: '',
  onEvent: (handler: (eventType: string, data: unknown) => void) => {
    wsListeners.push(handler)
    return () => {
      const idx = wsListeners.indexOf(handler)
      if (idx >= 0) wsListeners.splice(idx, 1)
    }
  },
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
  apiDelete: (...args: unknown[]) => apiDeleteMock(...args),
}))

vi.mock('../../../utils/fileDownloader', () => ({
  downloadFileFromUrl: vi.fn(),
  downloadFileFromText: vi.fn(),
}))

function makeTask(overrides: Partial<AssemblyTaskItem> = {}): AssemblyTaskItem {
  return {
    id: 'Assembly_Dur_1',
    name: '1_asm',
    sample_type: 'BACTERIA',
    tech: 'ILLUMINA',
    status: 'completed',
    progress: 100,
    created_at: 1798274256,
    updated_at: 1798274351,
    results: {
      total_length: 5282973,
      contigs: 49,
      n50: 458685,
      gc_percent: 45,
      avg_depth: 180,
      max_contig_length: 1359797,
      is_circular: false,
    },
    ...overrides,
  }
}

function makeResult(overrides: Partial<AssemblyResultData> = {}): AssemblyResultData {
  return {
    task_id: 'Assembly_Dur_1',
    name: '1_asm',
    status: 'completed',
    stats: {
      total_length: 5282973,
      contigs: 49,
      n50: 458685,
      gc_percent: 45,
      avg_depth: 180,
      max_contig_length: 1359797,
      is_circular: false,
    },
    contigs: [],
    fasta_exists: true,
    fasta_path: 'results/assembly/Assembly_Dur_1/assembly.fasta',
    ...overrides,
  }
}

function mountAssemblyComposable() {
  let state!: ReturnType<typeof useAssembly>
  const Harness = defineComponent({
    setup() {
      state = useAssembly()
      return () => null
    },
  })
  const wrapper = mount(Harness)
  return { state, wrapper }
}

describe('基因组拼接耗时计算、同步与格式化展示', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    wsListeners.length = 0
    vi.clearAllMocks()
  })

  it('AssemblyResults 应格式化秒/分/小时耗时，并优先回退读取 result.duration_seconds', () => {
    const cases: Array<{
      taskDur?: number | null
      resultDur?: number | null
      expected: string
    }> = [
      { taskDur: undefined, resultDur: 95.38, expected: '1m 35s' },
      { taskDur: 181.76, resultDur: null, expected: '3m 2s' },
      { taskDur: 12, resultDur: undefined, expected: '12s' },
      { taskDur: 59.6, resultDur: undefined, expected: '1m' },
      { taskDur: 0.42, resultDur: undefined, expected: '0.4s' },
      { taskDur: 0.02, resultDur: undefined, expected: '< 0.1s' },
      { taskDur: 3665, resultDur: undefined, expected: '1h 1m 5s' },
      { taskDur: 3600, resultDur: undefined, expected: '1h' },
    ]

    for (const c of cases) {
      const wrapper = mount(AssemblyResults, {
        props: {
          task: makeTask({ duration_seconds: c.taskDur }),
          result: makeResult({ duration_seconds: c.resultDur }),
        },
      })
      const durEl = wrapper.find('[data-testid="assembly-duration-value"]')
      expect(durEl.exists()).toBe(true)
      expect(durEl.text()).toBe(c.expected)
      wrapper.unmount()
    }
  })

  it('缺失有效耗时时不得显示“完成”或“Done”，而应显示占位符 --', () => {
    const wrapper = mount(AssemblyResults, {
      props: {
        task: makeTask({ duration_seconds: null }),
        result: makeResult({ duration_seconds: null }),
      },
    })
    const durEl = wrapper.find('[data-testid="assembly-duration-value"]')
    expect(durEl.exists()).toBe(true)
    expect(durEl.text()).toBe('--')
    expect(durEl.text()).not.toContain('完成')
    expect(durEl.text()).not.toContain('Done')
    wrapper.unmount()
  })

  it('useAssembly 在 loadTaskResult、WS 终态事件与历史自愈时应同步 duration_seconds', async () => {
    apiGetMock.mockImplementation((url: string) => {
      if (url === '/api/assembly/history') {
        return Promise.resolve({
          data: [
            makeTask({ id: 'Asm_Sync_Dur', status: 'completed', duration_seconds: undefined }),
          ],
        })
      }
      if (url === '/api/assembly/queue') {
        return Promise.resolve({
          data: { running_task: null, waiting_count: 0, waiting_tasks: [], is_busy: false },
        })
      }
      if (url === '/api/assembly/result/Asm_Sync_Dur') {
        return Promise.resolve({
          data: makeResult({ task_id: 'Asm_Sync_Dur', duration_seconds: 95.38 }),
        })
      }
      return Promise.resolve({ data: {} })
    })

    const { state, wrapper } = mountAssemblyComposable()
    await flushPromises()

    await state.loadTaskResult('Asm_Sync_Dur')
    expect(state.currentTask.value?.duration_seconds).toBe(95.38)
    expect(state.historyTasks.value[0]?.duration_seconds).toBe(95.38)

    // 模拟另一运行中任务收到 WS 完成事件（携带 duration_seconds）
    const runningTask = makeTask({
      id: 'Asm_Ws_Dur',
      status: 'running',
      progress: 80,
      duration_seconds: undefined,
    })
    state.historyTasks.value = [runningTask, ...state.historyTasks.value]
    state.activeTaskId.value = 'Asm_Ws_Dur'
    state.currentTask.value = { ...runningTask }

    apiGetMock.mockImplementation((url: string) => {
      if (url === '/api/assembly/result/Asm_Ws_Dur') {
        return Promise.resolve({
          data: makeResult({ task_id: 'Asm_Ws_Dur', duration_seconds: 42.5 }),
        })
      }
      if (url === '/api/assembly/history') {
        return Promise.resolve({
          data: [makeTask({ id: 'Asm_Ws_Dur', status: 'completed', duration_seconds: 42.5 })],
        })
      }
      return Promise.resolve({ data: {} })
    })

    for (const listener of wsListeners) {
      listener('assembly_progress', {
        task_id: 'Asm_Ws_Dur',
        step: '组装完成',
        progress: 100,
        status: 'success',
        duration_seconds: 42.5,
      })
    }
    await flushPromises()

    expect(state.currentTask.value?.duration_seconds).toBe(42.5)
    expect(state.historyTasks.value.find((t) => t.id === 'Asm_Ws_Dur')?.duration_seconds).toBe(42.5)
    wrapper.unmount()
  })
})
