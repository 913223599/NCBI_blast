import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'

vi.mock('../wsClient', () => ({
  bridgeSignals: {
    recall_event: { connect: vi.fn(), disconnect: vi.fn() },
    blast_event: { connect: vi.fn(), disconnect: vi.fn() },
    sync_event: { connect: vi.fn(), disconnect: vi.fn() },
    phylo_event: { connect: vi.fn(), disconnect: vi.fn() },
  },
  connectWebSocket: vi.fn(),
  onEvent: vi.fn(() => () => {}),
}))

describe('electron-bridge initBridge 连通性探测边界', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    vi.resetModules()
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('后端持续返回非 2xx (503) 时必须在有限次重试后退出，不得陷入死循环', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 503,
    } as Response)
    globalThis.fetch = fetchMock

    const { initBridge } = await import('../electron-bridge')
    const initPromise = initBridge()

    // 推进足够时间以完成全部有界重试（若为死循环此处调用次数会远超 15 且 Promise 永不 resolve）
    await vi.advanceTimersByTimeAsync(20_000)

    const bridge = await initPromise
    expect(bridge).toBeTruthy()
    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(1)
    expect(fetchMock.mock.calls.length).toBeLessThanOrEqual(15)
  })

  it('后端先返回 503 后恢复 200 时应正常就绪并停止重试', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 503 } as Response)
      .mockResolvedValueOnce({ ok: true, status: 200 } as Response)
    globalThis.fetch = fetchMock

    const { initBridge } = await import('../electron-bridge')
    const initPromise = initBridge()

    await vi.advanceTimersByTimeAsync(2_000)

    const bridge = await initPromise
    expect(bridge).toBeTruthy()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
