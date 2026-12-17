import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

function mockErrorResponse(status: number, body: unknown, contentType = 'application/json'): Response {
  const jsonText = typeof body === 'string' ? body : JSON.stringify(body)
  return {
    ok: false,
    status,
    headers: new Headers({ 'content-type': contentType }),
    json: async () => body,
    text: async () => jsonText,
  } as unknown as Response
}

describe('httpClient 错误详情提取与 FastAPI 422 格式化', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    vi.resetModules()
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('apiPost 遇到 FastAPI 422 Pydantic detail 数组时应格式化字段与原因而非 [object Object]', async () => {
    const fastapi422 = {
      detail: [
        {
          type: 'less_than_equal',
          loc: ['body', 'max_labels'],
          msg: 'Input should be less than or equal to 60',
          input: 99,
          ctx: { le: 60 },
        },
      ],
    }
    globalThis.fetch = vi.fn().mockResolvedValue(mockErrorResponse(422, fastapi422))

    const { apiPost } = await import('../httpClient')
    const res = await apiPost<{ success: boolean; error?: string; status?: number }>(
      '/api/figure-studio/render/genome-map',
      { max_labels: 99 }
    )

    expect(res.success).toBe(false)
    expect(res.status).toBe(422)
    expect(res.error).toBeDefined()
    expect(res.error).not.toContain('[object Object]')
    expect(res.error).toContain('max_labels')
    expect(res.error).toContain('Input should be less than or equal to 60')
  })

  it('apiGet 与 apiDelete 面对对象或数组 detail 也应格式化可读文本', async () => {
    globalThis.fetch = vi
      .fn()
      .mockResolvedValueOnce(
        mockErrorResponse(422, {
          detail: [
            { loc: ['query', 'limit'], msg: 'Input should be greater than 0' },
            { loc: ['query', 'offset'], msg: 'Input should be >= 0' },
          ],
        })
      )
      .mockResolvedValueOnce(
        mockErrorResponse(400, {
          detail: { message: '记录锁定，禁止删除' },
        })
      )

    const { apiGet, apiDelete } = await import('../httpClient')

    const getRes = await apiGet<{ success: boolean; error?: string }>('/api/demo?limit=-1')
    expect(getRes.success).toBe(false)
    expect(getRes.error).not.toContain('[object Object]')
    expect(getRes.error).toContain('limit: Input should be greater than 0')
    expect(getRes.error).toContain('offset: Input should be >= 0')

    const delRes = await apiDelete<{ success: boolean; error?: string }>('/api/demo/1')
    expect(delRes.success).toBe(false)
    expect(delRes.error).not.toContain('[object Object]')
    expect(delRes.error).toContain('记录锁定，禁止删除')
  })
})
