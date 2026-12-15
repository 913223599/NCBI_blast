import { afterEach, describe, expect, it, vi } from 'vitest'
import { copyTextToClipboard } from '../clipboard'

describe('copyTextToClipboard', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('在 navigator.clipboard.writeText 可用时直接写入并返回 true', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })

    const ok = await copyTextToClipboard('ATGCCC')
    expect(ok).toBe(true)
    expect(writeText).toHaveBeenCalledWith('ATGCCC')
  })

  it('在 clipboard API 拒绝时安全降级且不抛出未捕获异常', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('NotAllowedError'))
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    const execMock = vi.fn().mockReturnValue(true)
    Object.defineProperty(document, 'execCommand', {
      value: execMock,
      configurable: true,
      writable: true,
    })

    const ok = await copyTextToClipboard('GATTACA')
    expect(ok).toBe(true)
    expect(execMock).toHaveBeenCalledWith('copy')
  })

  it('在所有方式均不可用时静默返回 false', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      value: undefined,
      configurable: true,
    })
    Object.defineProperty(document, 'execCommand', {
      value: vi.fn().mockReturnValue(false),
      configurable: true,
      writable: true,
    })

    const ok = await copyTextToClipboard('NNNN')
    expect(ok).toBe(false)
  })
})
