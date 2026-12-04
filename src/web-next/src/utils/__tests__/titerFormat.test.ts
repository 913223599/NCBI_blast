import { describe, expect, it } from 'vitest'

import { formatTiterScientific, formatTiterWithUnit } from '../titerFormat'

describe('titerFormat 效价科学计数法展示', () => {
  it('将长整数收敛为大写 E 记数法', () => {
    expect(formatTiterScientific('8800000000')).toBe('8.8E+9')
    expect(formatTiterScientific('20000000000')).toBe('2E+10')
    expect(formatTiterScientific(382000000000)).toBe('3.82E+11')
    expect(formatTiterScientific(1500000)).toBe('1.5E+6')
  })

  it('归一化 e 记数与 x10^ 写法', () => {
    expect(formatTiterScientific('2e10')).toBe('2E+10')
    expect(formatTiterScientific('3e10')).toBe('3E+10')
    expect(formatTiterScientific('8.8x10^9')).toBe('8.8E+9')
    expect(formatTiterScientific('8.8×10^9')).toBe('8.8E+9')
    expect(formatTiterScientific('8.8E+9')).toBe('8.8E+9')
    expect(formatTiterScientific('5.0E+9')).toBe('5E+9')
    expect(formatTiterScientific('1.5e-3')).toBe('1.5E-3')
  })

  it('常规读数与非数值文本原样保留', () => {
    expect(formatTiterScientific('8800')).toBe('8800')
    expect(formatTiterScientific('1.2,300')).toBe('1.2,300')
    expect(formatTiterScientific('未测定')).toBe('未测定')
    expect(formatTiterScientific('')).toBe('')
    expect(formatTiterScientific(null)).toBe('')
  })

  it('formatTiterWithUnit 拼接单位并避免重复', () => {
    expect(formatTiterWithUnit('8800000000', 'PFU/mL')).toBe('8.8E+9 PFU/mL')
    expect(formatTiterWithUnit('8.8E+9 PFU/mL', 'PFU/mL')).toBe('8.8E+9 PFU/mL')
    expect(formatTiterWithUnit('', 'PFU/mL')).toBe('-')
  })
})
