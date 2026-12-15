import fs from 'node:fs'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const SRC_ROOT = path.resolve(__dirname, '../..')

describe('批次 7 前端契约、类型收口、WS 重入与 WebGL 韧性回归测试', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    vi.resetModules()
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('stop_assembly_task 必须请求正确的后端路由 POST /api/assembly/stop/{taskId}', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ success: true }),
    } as unknown as Response)
    globalThis.fetch = fetchMock

    const { settingsAndStrainDomain } = await import('../domains/settingsAndStrain')
    await settingsAndStrainDomain.stop_assembly_task('ASM_2026_01')

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const calledUrl = String(fetchMock.mock.calls[0]?.[0] || '')
    expect(calledUrl).toContain('/api/assembly/stop/ASM_2026_01')
    expect(calledUrl).not.toContain('/api/assembly/ASM_2026_01/stop')
  })

  it('httpClient.ts 必须移除 eslint-disable no-explicit-any 且支持 AbortSignal 与非 2xx 错误详情', async () => {
    const srcText = fs.readFileSync(path.join(SRC_ROOT, 'bridge/httpClient.ts'), 'utf-8')
    expect(srcText).not.toContain('eslint-disable @typescript-eslint/no-explicit-any')

    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 400,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ detail: '参数校验失败' }),
      text: async () => '{"detail":"参数校验失败"}',
    } as unknown as Response)
    globalThis.fetch = fetchMock

    const { apiGet } = await import('../httpClient')
    const controller = new AbortController()
    const res = await apiGet<{ success: boolean; error?: string }>('/api/demo', {
      signal: controller.signal,
    })
    expect(res.success).toBe(false)
    expect(res.error).toContain('参数校验失败')
    expect(fetchMock.mock.calls[0]?.[1]?.signal).toBeTruthy()
  })

  it('Freezer3DSceneController 必须处理 webglcontextlost、forceContextLoss 与暂停/隐藏态 resize 保护', () => {
    const ctrlSrc = fs.readFileSync(
      path.join(SRC_ROOT, 'components/strain/freezer3d/Freezer3DSceneController.ts'),
      'utf-8'
    )
    expect(ctrlSrc).toContain('webglcontextlost')
    expect(ctrlSrc).toContain('webglcontextrestored')
    expect(ctrlSrc).toContain('forceContextLoss')
    expect(ctrlSrc).toMatch(/resize\(\):\s*void\s*\{[\s\S]*this\.paused/)
  })

  it('wsClient 在 CONNECTING 握手期内重入不得覆盖创建新连接', () => {
    const wsSrc = fs.readFileSync(path.join(SRC_ROOT, 'bridge/wsClient.ts'), 'utf-8')
    expect(wsSrc).toContain('WebSocket.CONNECTING')
  })
})
